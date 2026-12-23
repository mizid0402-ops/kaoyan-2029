"""M49 textbook-toc acceptance; see contracts/textbook_toc.md.

Every PDF, ledger and workspace below is a synthetic temporary fixture (blank PDFs only: the page
text comes from a fake ``source`` that stands in for M48), so no OCR library is needed and
nothing here touches ``data/personal`` or the network. The fixture book is generated from a list
of items (chapters and sections with printed pages), so every expectation is derived from it and
no count is written as a literal. Locks are exercised with the real ``filelock`` and a real
child process.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import logging
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import yaml
from pypdf import PdfWriter

from ky.textbook_text import (
    LockTimeoutError as TextLockTimeoutError, OutlineEntry, PageFailure, PageResult, PageText,
)
from ky.textbook_toc import (
    LockTimeoutError, ParsedEntry, TextbookTocError, TocIndex, build_toc, entry_range,
    parse_toc, read_toc, toc_entries,
)
from ky.textbook_toc import checks as checks_module
from ky.textbook_toc import errors, locate, model, store, verify
from ky.textbook_toc.cli import textbook_toc_main
from ky.textbook_toc.parse import TOC_MIN_ENTRIES_PER_PAGE
from ky.textbook_toc.source import EXHAUSTED_BUDGET_SECONDS, PageFetcher, default_source
from ky.workspace import WORKSPACE_FILENAME, load_workspace

BOOK = "textbook-a"
PAGE_COUNT = 120
FIRST_TOC_PAGE = 3
SENTINEL = "SENTINEL-toc-title"

CHAPTER_TITLES = ("章节甲基础篇", "章节乙方法篇", "章节丙应用篇")
CHAPTER_NUMBERS = ("第一章", "第二章", "第三章")
SECTION_TITLES = (
    "基本概念介绍", "发展历程回顾", "基础理论框架", "核心方法详解", "典型应用场景", "实验设计原则",
    "数据处理流程", "结果分析方法", "误差来源讨论", "系统优化策略", "进阶专题探讨", "综合案例演示",
)
SECTIONS_PER_CHAPTER = len(SECTION_TITLES) // len(CHAPTER_TITLES)
FILLER = "普通正文页面内容填充文字"


# ---------------------------------------------------------------- the synthetic book

@dataclass(frozen=True)
class Item:
    number: str
    title: str
    printed: int
    depth: int

    @property
    def display(self) -> str:
        return f"{self.number} {self.title}"


def make_items() -> list[Item]:
    """Chapters at printed 1, 41, 81 and four sections each, six printed pages apart."""
    items = []
    for chapter, title in enumerate(CHAPTER_TITLES):
        base = 1 + 40 * chapter
        items.append(Item(CHAPTER_NUMBERS[chapter], title, base, 0))
        for section in range(SECTIONS_PER_CHAPTER):
            number = f"{chapter + 1}.{section + 1}"
            text = SECTION_TITLES[chapter * SECTIONS_PER_CHAPTER + section]
            items.append(Item(number, text, base + 6 * (section + 1), 1))
    return items


def toc_lines(item: Item, style: int, with_page: bool = True) -> list[str]:
    """One contents entry the way OCR splits it; ``style`` varies glue and leader dots."""
    if style % 2 == 0:
        lines = [f"{item.number}{item.title}"]
    else:
        lines = [item.number, item.title]
    if with_page:
        lines.append("." * (2 + style % 3) + str(item.printed))
    return lines


@dataclass
class Book:
    items: list[Item]
    offset: int
    page_count: int
    texts: dict[int, str]

    @property
    def sections(self) -> list[Item]:
        return [item for item in self.items if item.depth >= 1]

    def pdf_page(self, item: Item) -> int:
        return item.printed + self.offset

    def toc_texts(self) -> tuple[str, str]:
        return self.texts[FIRST_TOC_PAGE], self.texts[FIRST_TOC_PAGE + 1]


def make_book(offset: int = 4, page_count: int = PAGE_COUNT, *, marker: bool = True,
              headers: bool = False, no_page_items: range = range(0),
              own_page_numbers: bool = True) -> Book:
    items = make_items()
    half = len(items) // 2
    texts = {page: f"{FILLER}{page}" for page in range(1, page_count + 1)}
    texts[1], texts[2] = "封面", "前言 文件目录管理概述"
    for part, chunk in enumerate((items[:half], items[half:])):
        lines = ["目 录"] if marker and part == 0 else []
        for item in chunk:
            index = items.index(item)
            lines += toc_lines(item, index, with_page=index not in no_page_items)
        if own_page_numbers:
            lines.append(f"·{FIRST_TOC_PAGE + part}·")
        texts[FIRST_TOC_PAGE + part] = "\n".join(lines)
    for item in items:
        page = item.printed + offset
        if item.depth >= 1 and page <= page_count:
            texts[page] = f"{item.title}\n本节正文内容。"
    if headers:
        for page in range(FIRST_TOC_PAGE + 2, page_count + 1):
            printed = page - offset
            chapter = max((i for i in items if i.depth == 0 and i.printed <= printed),
                          key=lambda i: i.printed, default=None)
            if chapter is not None:
                texts[page] = f"{chapter.title}\n{texts[page]}"
    return Book(items, offset, page_count, texts)


# ---------------------------------------------------------------- fakes and fixtures

class FakeClock:
    """Real time plus a manual offset: a fake source 'takes' seconds without sleeping."""

    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.offset


class FakeSource:
    """Stands in for M48: a page costs ``delay`` fake seconds the first time, then is cached.

    Like M48, the budget runs from the start of the call, cached pages are returned without
    looking at the clock, and every call first spends ``call_cost`` (M48's resource lookup),
    which is what makes a tiny budget run out before the first new page.
    """

    def __init__(self, texts: dict[int, str], *, clock: FakeClock | None = None,
                 delay: float = 0.0, call_cost: float = 0.01, unreadable=(), stuck=()) -> None:
        self.texts = texts
        self.clock = clock or FakeClock()
        self.delay = delay
        self.call_cost = call_cost
        self.unreadable, self.stuck = set(unreadable), set(stuck)
        self.cache: set[int] = set()
        self.recognised: list[int] = []
        self.calls: list[tuple[int, int, float | None]] = []

    def __call__(self, first: int, last: int, max_seconds: float | None) -> PageResult:
        self.calls.append((first, last, max_seconds))
        started = self.clock()
        self.clock.offset += self.call_cost
        pages, missing, failures = [], [], []
        for page in range(first, last + 1):
            if page in self.unreadable:
                failures.append(PageFailure(page, "ocr_failed", "RuntimeError"))
                missing.append(page)
            elif page in self.stuck:
                missing.append(page)
            elif page not in self.cache and max_seconds is not None \
                    and self.clock() - started >= max_seconds:
                missing.append(page)
            else:
                if page not in self.cache:
                    self.recognised.append(page)
                    self.clock.offset += self.delay
                    self.cache.add(page)
                pages.append(PageText(BOOK, page, "ocr", self.texts.get(page, ""), 0.9, "fake"))
        return PageResult(tuple(pages), tuple(missing), tuple(failures), ())

    @property
    def fetched_pages(self) -> set[int]:
        return {page for first, last, _ in self.calls for page in range(first, last + 1)}


def fetcher_for(source: FakeSource, budget: float | None = None) -> PageFetcher:
    return PageFetcher(source, source.clock, source.clock(), budget)


def make_workspace(root: Path):
    document = {
        "schema_version": 2,
        "subjects": {"alpha": {"name": "Alpha"}},
        "reference": {
            "knowledge_trees": {}, "exam_indexes": {}, "paper_shapes": {},
            "topic_weights": "data/weights.json", "vocabulary_db": "data/vocabulary.sqlite",
            "ledger": "data/materials.yaml",
        },
        "materials": {"raw_root": "data/raw"},
        "products": {},
        "settings": {},
        "state": {"review_queue": "data/queue", "plans": "data/plans"},
        "staging": "staging",
        "projection": "data/projection.sqlite",
    }
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "data" / "materials.yaml").write_text("[]\n", encoding="utf-8")
    (root / WORKSPACE_FILENAME).write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return load_workspace(root / WORKSPACE_FILENAME)


def material_row(resource_id: str, path: str, sha256: str, **overrides) -> dict:
    row = {
        "resource_id": resource_id, "title": "Synthetic book", "material_kind": "textbook",
        "subjects": ["alpha"], "acquisition": "user_provided",
        "rights": {
            "status": "personal_use", "licence": None, "licence_url": None, "may_store": True,
            "may_display": False, "may_redistribute": False, "may_be_structured": True,
        },
        "storage": {"mode": "local_file", "path": path, "sha256": sha256,
                    "byte_size": 1, "url": None, "retrieved_on": "2026-11-09"},
        "provenance": {"source_url": "https://example.invalid/book"},
    }
    row.update(overrides)
    return row


def blank_pdf(page_count: int) -> bytes:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(200, 200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class TocCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = make_workspace(self.root)
        self.rows: list[dict] = []

    def write_ledger(self) -> None:
        (self.root / "data" / "materials.yaml").write_text(
            yaml.safe_dump(self.rows, allow_unicode=True), encoding="utf-8")

    def add_book(self, resource_id: str = BOOK, page_count: int = PAGE_COUNT,
                 **overrides) -> Path:
        path = self.root / "books" / f"{resource_id}.pdf"
        path.parent.mkdir(exist_ok=True)
        data = blank_pdf(page_count)
        path.write_bytes(data)
        self.rows.append(material_row(
            resource_id, path.relative_to(self.root).as_posix(),
            hashlib.sha256(data).hexdigest(), **overrides))
        self.write_ledger()
        return path

    def use_book(self, book: Book) -> FakeSource:
        self.add_book(page_count=book.page_count)
        return FakeSource(book.texts)

    def build(self, source, **kwargs):
        return build_toc(self.workspace, BOOK, source=source, **kwargs)

    @property
    def toc_dir(self) -> Path:
        return self.root / "staging" / "textbook_toc"

    @property
    def index_file(self) -> Path:
        return self.toc_dir / f"{BOOK}.json"

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = textbook_toc_main([*args, "--workspace", str(self.workspace.source)])
        return code, out.getvalue(), err.getvalue()


def hold_lock(workspace_root: Path, seconds: float) -> subprocess.Popen:
    """A child process that holds the index lock for ``seconds``, then exits."""
    directory = workspace_root / "staging" / "textbook_toc"
    directory.mkdir(parents=True, exist_ok=True)
    script = (
        "import sys, time\n"
        "from filelock import FileLock\n"
        "lock = FileLock(sys.argv[1])\n"
        "lock.acquire()\n"
        "print('held', flush=True)\n"
        "time.sleep(float(sys.argv[2]))\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(directory / ".lock"), str(seconds)],
        stdout=subprocess.PIPE, text=True,
    )
    assert process.stdout.readline().strip() == "held"
    return process


class LockHolderCase(TocCase):
    def hold(self, seconds: float) -> subprocess.Popen:
        process = hold_lock(self.root, seconds)

        def stop() -> None:
            process.kill()
            process.wait()
            process.stdout.close()

        self.addCleanup(stop)
        return process


def parsed(text: str):
    return parse_toc([text])


def as_tuples(entries) -> list[tuple]:
    return [(e.number, e.title, e.printed_page, e.depth) for e in entries]


def issue_reasons(issues) -> list[str]:
    return [issue.reason for issue in issues]


def first_section(entries):
    return next(entry for entry in entries if entry.depth >= 1)


# ---------------------------------------------------------------- parsing (pure)

class ParseTests(unittest.TestCase):
    def test_number_title_and_page_on_separate_lines(self) -> None:
        result = parsed("\n".join(["1.1", "绪论", "..42", "1.2", "章节甲", "...85"]))
        self.assertEqual(as_tuples(result.entries),
                         [("1.1", "绪论", 42, 1), ("1.2", "章节甲", 85, 1)])
        self.assertEqual((result.unresolved, result.dropped), ((), ()))

    def test_glued_number_title_chapter_title_on_next_line_and_varied_leaders(self) -> None:
        text = "\n".join([
            "第二章章节乙", "…32",
            "2.3章节甲内容，", ".33",
            "第 三 章", "章节丙", "407",
        ])
        result = parsed(text)
        self.assertEqual(as_tuples(result.entries), [
            ("第二章", "章节乙", 32, 0), ("2.3", "章节甲内容", 33, 1),
            ("第三章", "章节丙", 407, 0),
        ])
        self.assertEqual((result.unresolved, result.dropped), ((), ()))

    def test_depth_follows_the_number_of_dots(self) -> None:
        result = parsed("\n".join(["1.1.1", "细分标题", "..9"]))
        self.assertEqual(result.entries[0].depth, 2)
        self.assertEqual(result.entries[0].display_title(), "1.1.1 细分标题")

    def test_section_number_alone_is_not_a_page_line(self) -> None:
        result = parsed("1.1")
        self.assertEqual(result.entries, ())
        self.assertEqual([i.number for i in result.unresolved], ["1.1"])
        self.assertEqual(result.dropped, ())

    def test_title_edges_are_cleaned(self) -> None:
        result = parsed("\n".join(["1.1", "、章节甲，", "..5", "1.2  章节乙，。", "..7"]))
        self.assertEqual([e.title for e in result.entries], ["章节甲", "章节乙"])

    def test_missing_page_is_unresolved_and_never_guessed(self) -> None:
        result = parsed("\n".join(
            ["1.1", "标题甲", "..10", "1.2", "标题乙", "1.3", "标题丙", "..30"]))
        self.assertEqual([e.printed_page for e in result.entries], [10, 30])
        self.assertEqual(len(result.unresolved), 1)
        issue = result.unresolved[0]
        self.assertEqual((issue.number, issue.title, issue.printed_page, issue.reason),
                         ("1.2", "标题乙", None, model.REASON_MISSING_PAGE))

    def test_missing_title_is_unresolved(self) -> None:
        result = parsed("\n".join(["1.1", "..10", "1.2", "标题乙", "..12"]))
        self.assertEqual(as_tuples(result.entries), [("1.2", "标题乙", 12, 1)])
        issue = result.unresolved[0]
        self.assertEqual((issue.number, issue.title, issue.printed_page, issue.reason),
                         ("1.1", None, 10, model.REASON_MISSING_TITLE))

    def test_own_page_number_never_attaches_to_an_earlier_entry(self) -> None:
        # 1.1 lost its page; the contents page's own number "·3·" must not become its page.
        result = parsed("\n".join(["1.1", "标题甲", "1.2", "标题乙", "..12", "·3·"]))
        self.assertEqual(as_tuples(result.entries), [("1.2", "标题乙", 12, 1)])
        self.assertEqual([i.number for i in result.unresolved], ["1.1"])
        self.assertIsNone(result.unresolved[0].printed_page)
        self.assertEqual([(i.printed_page, i.reason) for i in result.dropped],
                         [(3, model.REASON_ORPHAN_PAGE)])

    def test_framed_page_number_never_becomes_the_page_of_a_last_entry_that_lost_its_own(
            self) -> None:
        # The last entry has no page and the contents page's own "·3·" follows it.
        result = parsed("\n".join(["1.1", "标题甲", "..10", "1.2", "标题乙", "·3·"]))
        self.assertEqual(as_tuples(result.entries), [("1.1", "标题甲", 10, 1)])
        self.assertEqual([(i.number, i.printed_page, i.reason) for i in result.unresolved],
                         [("1.2", None, model.REASON_MISSING_PAGE)])
        self.assertEqual([(i.printed_page, i.reason) for i in result.dropped],
                         [(3, model.REASON_ORPHAN_PAGE)])

    def test_leaders_on_one_side_only_are_still_page_lines(self) -> None:
        for page_line in ("..42", "…42", "42..", "42"):
            with self.subTest(page_line=page_line):
                result = parsed("\n".join(["1.1", "标题甲", page_line]))
                self.assertEqual(as_tuples(result.entries), [("1.1", "标题甲", 42, 1)])

    def test_orphan_title_line_is_dropped_and_the_page_still_attaches(self) -> None:
        result = parsed("\n".join(["1.1", "标题甲", "标题的续行", "..10"]))
        self.assertEqual(as_tuples(result.entries), [("1.1", "标题甲", 10, 1)])
        self.assertEqual([(i.title, i.reason) for i in result.dropped],
                         [("标题的续行", model.REASON_ORPHAN_TITLE)])

    def test_numberless_entries_are_kept_only_with_a_page(self) -> None:
        text = "\n".join(["前言", "..3", "1.1", "标题甲", "..10", "习题", "..11", "参考文献"])
        result = parsed(text)
        self.assertEqual(as_tuples(result.entries), [
            (None, "前言", 3, 0), ("1.1", "标题甲", 10, 1), (None, "习题", 11, 0)])
        self.assertEqual(result.dropped, ())
        self.assertEqual([(i.title, i.reason) for i in result.unresolved],
                         [("参考文献", model.REASON_MISSING_PAGE)])

    def test_marker_line_is_not_an_entry(self) -> None:
        for marker in ("目录", "目 录", "CONTENTS", "Contents"):
            with self.subTest(marker=marker):
                result = parsed("\n".join([marker, "1.1", "标题甲", "..10"]))
                self.assertEqual(as_tuples(result.entries), [("1.1", "标题甲", 10, 1)])
                self.assertEqual((result.unresolved, result.dropped), ((), ()))

    def test_non_monotonic_entries_are_dropped_not_corrected(self) -> None:
        cases = {
            "single bad value": ([10, 20, 2, 30], [2]),
            "digit lost after a run": ([38, 40, 4, 45], [4]),
            "tie keeps the earlier larger value": ([10, 4, 12], [4]),
        }
        for name, (pages, dropped_pages) in cases.items():
            with self.subTest(name):
                lines = []
                for index, page in enumerate(pages):
                    lines += [f"1.{index + 1}", f"标题{index}号", f"..{page}"]
                result = parsed("\n".join(lines))
                self.assertEqual([i.printed_page for i in result.dropped], dropped_pages)
                self.assertEqual({i.reason for i in result.dropped},
                                 {model.REASON_NON_MONOTONIC})
                kept = [e.printed_page for e in result.entries]
                self.assertEqual(kept, sorted(kept))
                self.assertEqual(len(kept) + len(dropped_pages), len(pages))

    def test_unreadable_lines_are_ignored_and_crlf_is_accepted(self) -> None:
        result = parsed("·\r\n12345\r\n1.1\r\n标题甲\r\n..10")
        self.assertEqual(as_tuples(result.entries), [("1.1", "标题甲", 10, 1)])

    def test_entries_continue_across_pages(self) -> None:
        result = parse_toc(["1.1\n标题甲", "..10\n1.2\n标题乙\n..11"])
        self.assertEqual([e.printed_page for e in result.entries], [10, 11])

    def test_the_fixture_contents_parse_back_into_the_items(self) -> None:
        book = make_book()
        result = parse_toc(book.toc_texts())
        self.assertEqual(
            [(e.display_title(), e.printed_page, e.depth) for e in result.entries],
            [(i.display, i.printed, i.depth) for i in book.items])
        self.assertEqual(issue_reasons(result.unresolved), [])
        self.assertEqual(issue_reasons(result.dropped),
                         [model.REASON_ORPHAN_PAGE] * 2)


# ---------------------------------------------------------------- parsing: M49-B layout

# The commit that introduced M49: its parse.py is the baseline for "old layouts do not change".
M49_BASELINE_COMMIT = "63c6cb0"
REPO_ROOT = Path(__file__).resolve().parents[2]


def load_baseline_parser(directory: Path):
    """The M49 ``parse.py`` of ``M49_BASELINE_COMMIT``, loaded as a sibling of the real module."""
    source = subprocess.run(
        ["git", "show", f"{M49_BASELINE_COMMIT}:ky/textbook_toc/parse.py"],
        cwd=REPO_ROOT, capture_output=True, check=True,
    ).stdout.decode("utf-8")
    path = directory / "parse_baseline.py"
    path.write_text(source, encoding="utf-8", newline="")
    # The relative ``.model`` import needs the package name; the file is not part of the package.
    name = "ky.textbook_toc.parse_baseline"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    # ``@dataclass`` looks the module up in ``sys.modules`` while the file executes.
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[name]
    return module, source


class InlineLayoutTests(unittest.TestCase):
    """Title, leaders and page on one line; Chinese-numbered sections; bracketed sub-rows."""

    def test_chinese_section_with_inline_leaders_and_page(self) -> None:
        result = parsed("第一节甲乙丙丁戊. . . . . . 1")
        self.assertEqual(as_tuples(result.entries), [("第一节", "甲乙丙丁戊", 1, 1)])
        self.assertEqual((result.unresolved, result.dropped), ((), ()))

    def test_chinese_ordinal_may_be_ocr_damage_and_is_kept_verbatim(self) -> None:
        text = "\n".join(["第K节天地甲乙. . . . 34", "第/V节宇宙乙丙丁. . . . 56", "第 七 节标题丙丁. . . 60"])
        result = parsed(text)
        self.assertEqual(as_tuples(result.entries), [
            ("第K节", "天地甲乙", 34, 1), ("第/V节", "宇宙乙丙丁", 56, 1),
            ("第七节", "标题丙丁", 60, 1)])
        self.assertEqual((result.unresolved, result.dropped), ((), ()))

    def test_leader_styles_touching_page_and_stray_quote(self) -> None:
        cases = {
            "spaced dots": "第一节标题甲. . . . . . 21",
            "ellipsis and bullets": "第一节标题甲…… . . . •••••. . . .  21",
            "page touches the dots": "第一节标题甲. . . . . .21",
            "no space at all": "第一节标题甲......21",
            "leaders and spaces mixed": "第一节标题甲 . ·· … 21",
        }
        for name, line in cases.items():
            with self.subTest(name):
                result = parsed(line)
                self.assertEqual(as_tuples(result.entries), [("第一节", "标题甲", 21, 1)])
                self.assertEqual((result.unresolved, result.dropped), ((), ()))
        with self.subTest("stray quote after the title"):
            result = parsed('第七节标题甲"   . . . . . . .52')
            # Title cleaning is unchanged (quotes are not trimmed); the page is what matters.
            self.assertEqual([(e.number, e.printed_page) for e in result.entries],
                             [("第七节", 52)])
            self.assertTrue(result.entries[0].title.startswith("标题甲"))

    def test_bracket_sub_rows_are_ignored_not_dropped(self) -> None:
        text = "\n".join([
            "第一节甲乙丙丁戊. . . . . . 1",
            "一、甲（1）二、乙（3）习题1-1（16）",
            "二、半角括号(5)三、另一项(7)",
            "第二节己庚辛壬癸. . . . . . 18",
        ])
        result = parsed(text)
        self.assertEqual(as_tuples(result.entries), [
            ("第一节", "甲乙丙丁戊", 1, 1), ("第二节", "己庚辛壬癸", 18, 1)])
        self.assertEqual((result.unresolved, result.dropped), ((), ()))

    def test_sub_row_split_over_two_lines_known_limitation(self) -> None:
        text = "\n".join([
            "第一节甲乙丙丁戊. . . . . . 1",
            "一、乙乙乙乙乙乙乙乙乙乙乙",           # first half: no bracketed page
            "性（62）三、丙丙丙（64）",   # second half: ignored
            "第二节己庚辛壬癸. . . . . . 18",
        ])
        result = parsed(text)
        self.assertEqual(as_tuples(result.entries), [
            ("第一节", "甲乙丙丁戊", 1, 1), ("第二节", "己庚辛壬癸", 18, 1)])
        # Known limitation: the first half has no bracket, so it is a numberless title line
        # after a complete entry and ends up unresolved. No guessing logic for it.
        self.assertEqual(
            [(i.number, i.title, i.printed_page, i.reason) for i in result.unresolved],
            [(None, "一、乙乙乙乙乙乙乙乙乙乙乙", None, model.REASON_MISSING_PAGE)])
        self.assertEqual(result.dropped, ())

    def test_bracketed_title_line_is_a_title_while_a_numbered_entry_waits_for_it(self) -> None:
        # Old layout: number, title and page on three lines; the title may carry a bracket.
        result = parsed("1.1\n标题丙丁（1）\n..5")
        self.assertEqual(as_tuples(result.entries), [("1.1", "标题丙丁（1）", 5, 1)])
        self.assertEqual((result.unresolved, result.dropped), ((), ()))
        result = parsed("第三章\n参考文献（2020）\n..50")
        self.assertEqual(as_tuples(result.entries), [("第三章", "参考文献（2020）", 50, 0)])
        self.assertEqual((result.unresolved, result.dropped), ((), ()))

    def test_bracketed_numberless_title_after_a_complete_entry_is_ignored_known_limitation(
            self) -> None:
        # Known limitation: after a complete entry the line looks like a sub-row and is ignored,
        # so the page on the next line has nothing to attach to.
        result = parsed("\n".join(["第一节标题甲乙. . . . 5", "附录(1)", "..80"]))
        self.assertEqual(as_tuples(result.entries), [("第一节", "标题甲乙", 5, 1)])
        self.assertEqual(result.unresolved, ())
        self.assertEqual([(i.printed_page, i.reason) for i in result.dropped],
                         [(80, model.REASON_ORPHAN_PAGE)])

    def test_sub_row_fragment_becomes_the_current_entry_known_limitation(self) -> None:
        # The first half of a split sub-row is the current entry afterwards: a later numberless
        # title is an orphan title and the page on the line after it is attached to the fragment.
        text = "\n".join(["第一节标题甲乙. . . . 5", "一、乙乙乙乙乙乙乙乙乙乙乙", "习题一", "..70"])
        result = parsed(text)
        self.assertEqual(as_tuples(result.entries), [
            ("第一节", "标题甲乙", 5, 1), (None, "一、乙乙乙乙乙乙乙乙乙乙乙", 70, 0)])
        self.assertEqual([(i.title, i.reason) for i in result.dropped],
                         [("习题一", model.REASON_ORPHAN_TITLE)])

    def test_numberless_inline_entries_and_roman_pages(self) -> None:
        result = parsed("习题一 . . . . . . . . 70")
        self.assertEqual(as_tuples(result.entries), [(None, "习题一", 70, 0)])
        self.assertEqual((result.unresolved, result.dropped), ((), ()))
        # Roman page numbers are not supported: no entry with a page comes out.
        result = parsed("前言 . . . . . i")
        self.assertEqual(result.entries, ())
        self.assertEqual([(i.number, i.printed_page, i.reason) for i in result.unresolved],
                         [(None, None, model.REASON_MISSING_PAGE)])
        self.assertEqual(result.dropped, ())

    def test_inline_chapter_line(self) -> None:
        result = parsed("第二章天地玄黄宇. . . . . . 73")
        self.assertEqual(as_tuples(result.entries), [("第二章", "天地玄黄宇", 73, 0)])
        self.assertEqual((result.unresolved, result.dropped), ((), ()))

    def test_inline_numeric_section_line(self) -> None:
        result = parsed("1.1 标题甲乙 . . . . 5")
        self.assertEqual(as_tuples(result.entries), [("1.1", "标题甲乙", 5, 1)])
        self.assertEqual((result.unresolved, result.dropped), ((), ()))

    def test_fewer_than_three_leader_characters_is_not_an_inline_entry(self) -> None:
        result = parsed("第三节 向量 2")
        self.assertEqual(result.entries, ())
        # A section line whose "title" is ``向量 2``; the 2 is not read as a page.
        self.assertEqual(
            [(i.number, i.title, i.printed_page, i.reason) for i in result.unresolved],
            [("第三节", "向量 2", None, model.REASON_MISSING_PAGE)])
        for line in ("标题甲 5", "标题甲 . 5", "标题甲 .. 5"):
            with self.subTest(line):
                result = parsed(line)
                self.assertEqual(result.entries, ())

    def test_own_page_number_still_orphan_after_inline_entries(self) -> None:
        result = parsed("\n".join(["第一节标题甲乙", "第二节标题丙丁. . . . 9", "·3·"]))
        self.assertEqual(as_tuples(result.entries), [("第二节", "标题丙丁", 9, 1)])
        # 第一节 has title but no page; the framed number must not become its page.
        self.assertEqual([(i.number, i.printed_page) for i in result.unresolved],
                         [("第一节", None)])
        self.assertEqual([(i.printed_page, i.reason) for i in result.dropped],
                         [(3, model.REASON_ORPHAN_PAGE)])
        # Same when the last entry is the one without a page.
        result = parsed("\n".join(["第一节标题甲乙. . . . 9", "第二节标题丙丁", "·3·"]))
        self.assertEqual([e.number for e in result.entries], ["第一节"])
        self.assertEqual([(i.number, i.printed_page) for i in result.unresolved],
                         [("第二节", None)])
        self.assertEqual([i.reason for i in result.dropped], [model.REASON_ORPHAN_PAGE])

    def test_chinese_section_title_may_be_on_the_next_line(self) -> None:
        result = parsed("\n".join(["第一节", "甲乙丙丁戊", "..1"]))
        self.assertEqual(as_tuples(result.entries), [("第一节", "甲乙丙丁戊", 1, 1)])

    def test_whole_contents_page_of_the_new_layout(self) -> None:
        lines = [
            "目 录",
            "前言 . . . . . . . . . . . . . . . . . . . . . . . i",                  # unresolved 1
            "第一节甲乙丙丁戊. . . . . . . . . . . . . . . . . . . 1",              # entry 1
            "一、甲（1）二、乙（3）习题1-1（16）",                               # ignored
            "第二节己庚辛壬癸…… . . . . . . . . •••••. . . . .  18",                # entry 2
            "一、丁（18）二、戊（23）习题1-2（26）",         # ignored
            "第K节子丑寅卯辰巳….  . . . . . . . ……. . . . . . . 34",               # entry 3
            "第/V节癸子丑寅卯辰巳. . . . . . . . . . . . . .  56",             # entry 4
            "第七节午未申酉戌亥\"   . . . . . . . . . . . . . .60",                # entry 5
            "一、甲甲甲甲甲甲（62）二、乙乙乙乙乙乙乙乙乙乙乙",  # ignored
            "性（62）三、丙丙丙（64）习题1-9（65）",                       # ignored
            "习题一 . . . . . . . . . . . . . . . . . . . . . . . . 70",            # entry 6
            "第二章天地玄黄宇. . . . . . . . . . . . . . . . . . . . 73",           # entry 7
            "·3·",                                                                  # dropped 1
        ]
        result = parse_toc(["\n".join(lines)])
        # Derived from the lines above: seven lines carry a leader run and an arabic page,
        # the Roman-numeral 前言 line becomes one unresolved numberless draft, the four
        # sub-rows are ignored, and only the page's own number is dropped.
        self.assertEqual([e.printed_page for e in result.entries], [1, 18, 34, 56, 60, 70, 73])
        self.assertEqual([e.depth for e in result.entries], [1, 1, 1, 1, 1, 0, 0])
        self.assertEqual(len(result.unresolved), 1)
        self.assertEqual(issue_reasons(result.unresolved), [model.REASON_MISSING_PAGE])
        self.assertEqual(issue_reasons(result.dropped), [model.REASON_ORPHAN_PAGE])


class BaselineTests(unittest.TestCase):
    """Old layouts parse exactly as at ``M49_BASELINE_COMMIT`` (AGENTS.md 12a).

    M49-B was not committed when M49-C was written, so the baseline stays the M49 commit and
    only old-layout inputs are compared. Unordered-page fixtures (M49-C) are not here; ordered
    fixtures and the M49-B synthetic inputs are covered by their own assertions in this file.
    """

    def old_layout_inputs(self) -> list[list[str]]:
        book = make_book()
        return [
            list(book.toc_texts()),
            list(make_book(marker=False, own_page_numbers=False,
                           no_page_items=range(2, 6)).toc_texts()),
            ["\n".join(["1.1", "绪论", "..42", "1.2", "章节甲", "...85"])],
            ["\n".join(["第二章章节乙", "…32", "2.3章节甲内容，", ".33",
                        "第 三 章", "章节丙", "407"])],
            ["\n".join(["1.1.1", "细分标题", "..9", "1.1", "..10", "1.2", "标题乙", "..12"])],
            ["\n".join(["1.1", "标题甲", "1.2", "标题乙", "..12", "·3·"])],
            ["\n".join(["1.1", "标题甲", "标题的续行", "..10", "前言", "..3", "习题", "..11",
                        "参考文献"])],
            ["\n".join(["目 录", "CONTENTS", "1.1", "标题甲", "10", "1.2", "标题乙", "42.."])],
            ["\n".join(["1.1", "标题甲", "..10", "1.2", "标题乙", "..4", "1.3", "标题丙", "..12"])],
            ["·\r\n12345\r\n1.1\r\n标题甲\r\n..10"],
            ["1.1\n标题甲", "..10\n1.2\n标题乙\n..11"],
            [""],
            # A sub-row-looking title line while a numbered entry waits for its title.
            ["1.1\n标题丙丁（1）\n..5"],
            ["第三章\n参考文献（2020）\n..50"],
        ]

    def test_old_layouts_parse_byte_identically_to_the_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            baseline, source = load_baseline_parser(Path(tmp))
        # The fetched file really is the old one (it has none of the M49-B names).
        self.assertNotIn("_INLINE_ENTRY", source)
        self.assertNotIn("_CN_SECTION_LINE", source)
        for index, texts in enumerate(self.old_layout_inputs()):
            with self.subTest(index=index):
                self.assertEqual(repr(parse_toc(texts)), repr(baseline.parse_toc(texts)))

    def test_the_baseline_really_differs_on_the_new_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            baseline, _ = load_baseline_parser(Path(tmp))
        texts = ["第一节甲乙丙丁戊. . . . . . 1\n1.1 标题甲乙 . . . . 5"]
        self.assertNotEqual(repr(parse_toc(texts)), repr(baseline.parse_toc(texts)))
        self.assertEqual(baseline.parse_toc(texts).entries, ())


class PageOrderTests(unittest.TestCase):
    """Contents pages scanned out of order are sorted by their page key (M49-C)."""

    def test_unordered_pages_are_sorted_and_nothing_is_dropped_as_non_monotonic(self) -> None:
        pages = [
            "第七节标题甲乙. . . . 184",     # key 184
            "第九节标题丙丁. . . . 276",     # key 276
            "第一节标题戊己. . . . 1",       # key 1
            "第三节标题庚辛. . . . 96",      # key 96
            "目 录",                          # no key, stays behind the page before it
        ]
        result = parse_toc(pages)
        self.assertEqual([e.printed_page for e in result.entries], [1, 96, 184, 276])
        self.assertEqual((result.unresolved, result.dropped), ((), ()))
        # The same pages in book order give the same result.
        self.assertEqual(repr(result), repr(parse_toc([pages[2], pages[3], pages[4],
                                                       pages[0], pages[1]])))

    def test_old_layout_pages_out_of_order_lost_entries_before_the_fix(self) -> None:
        pages = ["1.2\n标题乙乙\n..20", "1.1\n标题甲甲\n..5"]
        with tempfile.TemporaryDirectory() as tmp:
            baseline, _ = load_baseline_parser(Path(tmp))
        self.assertEqual(
            issue_reasons(baseline.parse_toc(pages).dropped), [model.REASON_NON_MONOTONIC])
        result = parse_toc(pages)
        self.assertEqual([e.printed_page for e in result.entries], [5, 20])
        self.assertEqual(result.dropped, ())

    def test_keyless_page_follows_the_page_before_it_and_a_leading_one_stays_first(self) -> None:
        first = "第一节标题戊己. . . . 1\n第二节"       # key 1, ends waiting for a title
        keyless = "标题丙丁"                              # no key: the title of 第二节
        later = "第三节标题庚辛. . . . 50"               # key 50
        result = parse_toc([later, first, keyless])
        self.assertEqual([e.printed_page for e in result.entries], [1, 50])
        # 第二节 got its title from the keyless page, so that page followed ``first``.
        self.assertEqual(
            [(i.number, i.title, i.reason) for i in result.unresolved],
            [("第二节", "标题丙丁", model.REASON_MISSING_PAGE)])
        self.assertEqual(result.dropped, ())
        # A keyless first page stays first; its title line starts a numberless entry.
        result = parse_toc([keyless, later, first])
        self.assertEqual([e.printed_page for e in result.entries], [1, 50])
        self.assertEqual(
            [(i.number, i.title) for i in result.unresolved],
            [(None, "标题丙丁"), ("第二节", None)])

    def test_pages_with_the_same_key_keep_their_relative_order(self) -> None:
        result = parse_toc([
            "第二节标题乙乙乙. . . . 5", "第二节标题甲甲甲. . . . 5", "第一节标题丙丙丙. . . . 1"])
        self.assertEqual([(e.title, e.printed_page) for e in result.entries], [
            ("标题丙丙丙", 1), ("标题乙乙乙", 5), ("标题甲甲甲", 5)])

    def test_the_pages_own_framed_number_is_not_a_page_key(self) -> None:
        # If ``·3·`` were the key of the second page the keys would read 10, 3 and the pages
        # would be swapped, dropping an entry as non-monotonic.
        pages = ["第一节标题甲乙. . . . 10", "·3·\n第二节标题丙丁. . . . 20"]
        result = parse_toc(pages)
        self.assertEqual([e.printed_page for e in result.entries], [10, 20])
        self.assertEqual([(i.printed_page, i.reason) for i in result.dropped],
                         [(3, model.REASON_ORPHAN_PAGE)])
        self.assertEqual(result.unresolved, ())

    def test_ordered_input_is_parsed_as_one_text(self) -> None:
        # Keys non-decreasing, a keyless page in the middle: no reordering at all.
        pages = ["1.1\n标题甲甲\n..10", "·3·", "1.2\n标题乙乙\n..20"]
        with tempfile.TemporaryDirectory() as tmp:
            baseline, _ = load_baseline_parser(Path(tmp))
        self.assertEqual(repr(parse_toc(pages)), repr(parse_toc(["\n".join(pages)])))
        self.assertEqual(repr(parse_toc(pages)), repr(baseline.parse_toc(pages)))

    def test_trivial_inputs_are_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            baseline, _ = load_baseline_parser(Path(tmp))
        # A single page is never reordered, even if its own lines decrease.
        single = "1.2\n标题乙乙\n..20\n1.1\n标题甲甲\n..5"
        keyless = ["1.1", "标题甲乙", "·3·"]
        for name, pages in {"empty": [], "single page": [single], "all keyless": keyless}.items():
            with self.subTest(name):
                self.assertEqual(repr(parse_toc(pages)), repr(baseline.parse_toc(pages)))
        self.assertEqual([e.printed_page for e in parse_toc([single]).entries], [20])

    def test_entry_split_over_two_pages_follows_the_new_page_order(self) -> None:
        head = "第一节标题戊己. . . . 1\n第二节标题甲乙"     # 第二节 waits for its page
        tail = "..30\n第三节标题丙丁. . . . 40"             # first line is 第二节's page
        result = parse_toc([tail, head])
        self.assertEqual([(e.number, e.printed_page) for e in result.entries],
                         [("第一节", 1), ("第二节", 30), ("第三节", 40)])
        # Known limitation: another page between them (here key 20) separates the halves, the
        # page then has no entry to attach to and the monotonic check is the safety net.
        middle = "第九节标题庚辛. . . . 20"
        result = parse_toc([tail, middle, head])
        self.assertEqual([(e.number, e.printed_page) for e in result.entries],
                         [("第一节", 1), ("第九节", 20), ("第三节", 40)])
        self.assertEqual([(i.number, i.reason) for i in result.unresolved],
                         [("第二节", model.REASON_MISSING_PAGE)])
        self.assertEqual([(i.printed_page, i.reason) for i in result.dropped],
                         [(30, model.REASON_ORPHAN_PAGE)])


# ---------------------------------------------------------------- locating the contents

class LocateTests(unittest.TestCase):
    def entries_page(self, count: int, start: int = 1) -> str:
        lines = []
        for index in range(count):
            lines += [f"{start}.{index + 1}", f"标题{index}号", f"..{index + 3}"]
        return "\n".join(lines)

    def find(self, texts: dict[int, str], page_count: int = PAGE_COUNT):
        return locate.find_toc_pages(fetcher_for(FakeSource(texts)), page_count)

    def test_given_pages_are_read_as_one_interval(self) -> None:
        source = FakeSource({3: "甲", 4: "乙"})
        found = locate.read_given_pages(fetcher_for(source), 3, 4)
        self.assertEqual((found.pages.first, found.pages.last, found.pages.texts),
                         (3, 4, ("甲", "乙")))
        self.assertEqual([call[:2] for call in source.calls], [(3, 4)])

    def test_marker_line_marks_a_page_substring_does_not(self) -> None:
        for marker in ("目 录", "目录", "CONTENTS", "Contents"):
            with self.subTest(marker=marker):
                texts = {2: "第二节 文件目录管理", 3: f"{marker}\n1.1\n标题甲\n..3",
                         4: "1.2\n标题乙\n..5"}
                found = self.find(texts)
                self.assertEqual(found.pages.first, 3)

    def test_enough_entries_without_a_marker(self) -> None:
        texts = {2: self.entries_page(TOC_MIN_ENTRIES_PER_PAGE),
                 3: self.entries_page(TOC_MIN_ENTRIES_PER_PAGE, 2)}
        found = self.find(texts)
        self.assertEqual((found.pages.first, found.pages.last), (2, 3))

    def test_too_few_entries_and_no_marker_is_not_contents(self) -> None:
        found = self.find({2: self.entries_page(TOC_MIN_ENTRIES_PER_PAGE - 1)})
        self.assertEqual(found.status, model.STATUS_NO_TOC)

    def test_one_short_page_between_contents_pages_is_kept(self) -> None:
        full = self.entries_page(TOC_MIN_ENTRIES_PER_PAGE)
        found = self.find({2: full, 4: full})
        self.assertEqual((found.pages.first, found.pages.last), (2, 4))
        self.assertEqual(len(found.pages.texts), 3)

    def test_two_pages_in_a_row_end_the_run(self) -> None:
        full = self.entries_page(TOC_MIN_ENTRIES_PER_PAGE)
        found = self.find({2: full, 5: full})
        self.assertEqual((found.pages.first, found.pages.last), (2, 2))

    def test_no_contents_found_names_the_scanned_range(self) -> None:
        found = self.find({})
        self.assertIsNone(found.pages)
        self.assertEqual(found.status, model.STATUS_NO_TOC)
        self.assertEqual(found.notes, (f"scanned_pages:1-{locate.AUTO_SCAN_PAGES}",))

    def test_pages_beyond_the_scan_range_are_not_looked_at(self) -> None:
        late = locate.AUTO_SCAN_PAGES + 1
        source = FakeSource({late: "目录"})
        found = locate.find_toc_pages(fetcher_for(source), PAGE_COUNT)
        self.assertEqual(found.status, model.STATUS_NO_TOC)
        self.assertEqual(max(source.fetched_pages), locate.AUTO_SCAN_PAGES)

    def test_scan_is_cut_to_a_short_book(self) -> None:
        found = self.find({}, page_count=5)
        self.assertEqual(found.notes, ("scanned_pages:1-5",))

    def test_scan_stops_early_once_the_contents_end(self) -> None:
        source = FakeSource({3: "目录\n1.1\n标题甲\n..3"})
        locate.find_toc_pages(fetcher_for(source), PAGE_COUNT)
        self.assertEqual(max(source.fetched_pages), 5)  # page 3, then two pages that do not

    def test_a_page_that_cannot_be_read_counts_as_not_contents(self) -> None:
        source = FakeSource({}, unreadable=[1])
        found = locate.find_toc_pages(fetcher_for(source), PAGE_COUNT)
        self.assertEqual(found.status, model.STATUS_NO_TOC)

    def test_a_page_that_is_not_done_yet_makes_the_scan_incomplete(self) -> None:
        found = locate.find_toc_pages(fetcher_for(FakeSource({}, stuck=[2])), PAGE_COUNT)
        self.assertEqual(found.status, model.STATUS_INCOMPLETE)
        self.assertIsNone(found.pages)


# ---------------------------------------------------------------- offset and sampling

class SimilarityTests(unittest.TestCase):
    def test_exact_title_in_the_page_matches_even_across_line_breaks_and_spacing(self) -> None:
        self.assertEqual(verify.window_similarity("数据处理流程", "前面的话 数据处\n理 流程。后面"), 1.0)

    def test_a_small_ocr_error_still_passes(self) -> None:
        score = verify.window_similarity("数据处理流程", "页眉 数据处里流程 页脚")
        self.assertGreaterEqual(score, verify.TITLE_MATCH_RATIO)

    def test_a_different_page_does_not_pass(self) -> None:
        score = verify.window_similarity("数据处理流程", FILLER * 20)
        self.assertLess(score, verify.TITLE_MATCH_RATIO)

    def test_letters_scattered_in_order_across_a_long_page_do_not_pass(self) -> None:
        title = "实验设计原则"
        pool = "甲乙丙丁戊己庚辛壬癸"
        text = "".join(char + pool * 2 for char in title) * 3
        remaining = iter(text)
        in_order = all(char in remaining for char in title)  # the rule the contract rejects
        self.assertTrue(in_order)
        self.assertLess(verify.window_similarity(title, text), verify.TITLE_MATCH_RATIO)

    def test_empty_inputs_score_zero(self) -> None:
        self.assertEqual(verify.window_similarity("", "文字"), 0.0)
        self.assertEqual(verify.window_similarity("标题甲乙", "  "), 0.0)


class PickSamplesTests(unittest.TestCase):
    def entry(self, title: str, depth: int, page: int) -> ParsedEntry:
        return ParsedEntry(None, title, page, depth)

    def test_chapters_and_short_titles_are_never_sampled(self) -> None:
        entries = [self.entry("章节甲基础篇", 0, 1), self.entry("甲乙", 1, 5),
                   self.entry("基本概念介绍", 1, 9), self.entry("习题", 0, 10),
                   self.entry("细分小节标题", 2, 12)]
        samples = verify.pick_samples(entries)
        self.assertEqual([s.title for s in samples], ["基本概念介绍", "细分小节标题"])
        self.assertTrue(all(s.depth >= 1 for s in samples))

    def test_at_most_the_sample_size_evenly_spaced_with_both_ends(self) -> None:
        entries = [self.entry(f"节标题{index}号", 1, index + 1) for index in range(40)]
        samples = verify.pick_samples(entries)
        self.assertEqual(len(samples), verify.VERIFY_SAMPLE)
        self.assertEqual((samples[0], samples[-1]), (entries[0], entries[-1]))
        self.assertEqual(len({s.printed_page for s in samples}), verify.VERIFY_SAMPLE)

    def test_fewer_eligible_entries_are_all_taken(self) -> None:
        entries = [self.entry(f"节标题{index}号", 1, index + 1)
                   for index in range(verify.VERIFY_SAMPLE - 1)]
        self.assertEqual(verify.pick_samples(entries), entries)


class VerifyOffsetTests(unittest.TestCase):
    def run_verify(self, book: Book, given=None, source: FakeSource | None = None,
                   toc_last: int = FIRST_TOC_PAGE + 1):
        source = source or FakeSource(book.texts)
        entries = parse_toc(book.toc_texts()).entries
        fetcher = fetcher_for(source)
        outcome = verify.verify_offset(fetcher, entries, toc_last, book.page_count, given)
        return outcome, source, fetcher, entries

    def test_given_offset_is_sample_checked(self) -> None:
        book = make_book()
        outcome, source, _fetcher, entries = self.run_verify(book, given=book.offset)
        self.assertFalse(outcome.incomplete)
        self.assertEqual(outcome.offset, book.offset)
        self.assertEqual(len(outcome.checks), len(verify.pick_samples(entries)))
        self.assertTrue(all(check.passed for check in outcome.checks))
        samples = verify.pick_samples(entries)
        self.assertEqual({c.page for c in outcome.checks},
                         {s.printed_page + book.offset for s in samples})

    def test_given_offset_that_is_wrong_is_refused(self) -> None:
        book = make_book()
        outcome, *_ = self.run_verify(book, given=book.offset + 1)
        self.assertIsNone(outcome.offset)
        self.assertIn(verify.REASON_PASS_RATIO_LOW, outcome.notes)

    def test_estimated_offset_and_how_little_it_reads(self) -> None:
        book = make_book()
        outcome, source, _fetcher, entries = self.run_verify(book)
        self.assertEqual(outcome.offset, book.offset)
        anchor = first_section(entries)
        toc_last = FIRST_TOC_PAGE + 1
        search_first = max(toc_last + 1, anchor.printed_page)
        search_last = anchor.printed_page + toc_last + verify.OFFSET_SEARCH_MAX
        sample_pages = {s.printed_page + offset for s in verify.pick_samples(entries)
                        for offset in (book.offset - 1, book.offset, book.offset + 1)}
        self.assertLessEqual(source.fetched_pages,
                             set(range(search_first, search_last + 1)) | sample_pages)
        self.assertLessEqual(len(source.fetched_pages),
                             search_last - search_first + 1 + 3 * verify.VERIFY_SAMPLE)
        self.assertTrue(all(first == last for first, last, _ in source.calls))

    def test_candidates_include_zero_for_books_that_count_the_front_matter(self) -> None:
        book = make_book(offset=0)
        outcome, *_ = self.run_verify(book)
        self.assertEqual(outcome.offset, 0)
        self.assertTrue(all(check.passed for check in outcome.checks))

    def test_no_anchor_when_the_title_is_not_in_the_search_window(self) -> None:
        book = make_book(offset=verify.OFFSET_SEARCH_MAX + FIRST_TOC_PAGE + 1 + 3)
        outcome, source, _fetcher, entries = self.run_verify(book)
        self.assertIsNone(outcome.offset)
        self.assertEqual(outcome.notes, (verify.REASON_NO_ANCHOR,))
        anchor = first_section(entries)
        self.assertLessEqual(max(source.fetched_pages),
                             anchor.printed_page + FIRST_TOC_PAGE + 1 + verify.OFFSET_SEARCH_MAX)

    def test_margin_too_small_when_neighbouring_offsets_pass_as_often(self) -> None:
        book = make_book()
        for item in book.sections:
            page = item.printed + book.offset + 1
            book.texts[page] = f"{item.title}\n{book.texts[page]}"
        outcome, *_ = self.run_verify(book)
        self.assertIsNone(outcome.offset)
        self.assertIn(verify.REASON_MARGIN_TOO_SMALL, outcome.notes)
        self.assertNotIn(verify.REASON_PASS_RATIO_LOW, outcome.notes)

    def test_pass_ratio_low_when_only_the_anchor_page_carries_its_title(self) -> None:
        book = make_book()
        samples = verify.pick_samples(parse_toc(book.toc_texts()).entries)
        anchor_page = samples[0].printed_page + book.offset
        texts = {page: f"{FILLER}{page}" for page in book.texts}
        texts[anchor_page] = f"{samples[0].title}\n正文"
        self.assertLess(1, verify.VERIFY_PASS_RATIO * len(samples))
        outcome, *_ = self.run_verify(book, source=FakeSource(texts))
        self.assertIsNone(outcome.offset)
        self.assertEqual(outcome.notes[-1], verify.REASON_PASS_RATIO_LOW)
        self.assertEqual(sum(check.passed for check in outcome.checks), 1)

    def test_running_headers_with_the_chapter_title_cannot_pass_a_wrong_offset(self) -> None:
        book = make_book(headers=True)
        outcome, *_ = self.run_verify(book, given=book.offset + 1)
        self.assertIsNone(outcome.offset)
        chapter_titles = set(CHAPTER_TITLES)
        self.assertFalse(chapter_titles & {check.title for check in outcome.checks})
        right, *_ = self.run_verify(book)
        self.assertEqual(right.offset, book.offset)

    def test_no_section_entries_means_nothing_to_check(self) -> None:
        book = make_book()
        chapters = [e for e in parse_toc(book.toc_texts()).entries if e.depth == 0]
        outcome = verify.verify_offset(
            fetcher_for(FakeSource(book.texts)), chapters, 4, book.page_count, None)
        self.assertEqual((outcome.offset, outcome.notes), (None, (verify.REASON_NO_SECTIONS,)))

    def test_a_page_not_done_yet_in_the_check_is_incomplete(self) -> None:
        book = make_book()
        samples = verify.pick_samples(parse_toc(book.toc_texts()).entries)
        stuck = samples[-1].printed_page + book.offset
        outcome, *_ = self.run_verify(book, given=book.offset,
                                      source=FakeSource(book.texts, stuck=[stuck]))
        self.assertTrue(outcome.incomplete)

    def test_a_page_not_done_yet_in_the_anchor_scan_is_incomplete(self) -> None:
        book = make_book()
        outcome, *_ = self.run_verify(book, source=FakeSource(book.texts, stuck=[8]))
        self.assertTrue(outcome.incomplete)

    def test_a_page_that_keeps_failing_is_skipped_and_noted(self) -> None:
        book = make_book()
        samples = verify.pick_samples(parse_toc(book.toc_texts()).entries)
        broken = samples[-1].printed_page + book.offset
        outcome, _source, fetcher, _entries = self.run_verify(
            book, given=book.offset, source=FakeSource(book.texts, unreadable=[broken]))
        self.assertFalse(outcome.incomplete)
        self.assertEqual(outcome.offset, book.offset)
        self.assertEqual(sum(not check.passed for check in outcome.checks), 1)
        self.assertEqual(fetcher.notes(), (f"page_unreadable:{broken}:ocr_failed",))


class FetcherBudgetTests(unittest.TestCase):
    def test_a_used_up_budget_still_returns_cached_pages_and_the_rest_is_missing(self) -> None:
        clock = FakeClock()
        source = FakeSource({5: "甲", 6: "乙"}, clock=clock)
        source.cache.add(5)
        fetcher = PageFetcher(source, clock, clock(), 10.0)
        clock.offset += 20  # the budget is gone
        fetched = fetcher.fetch(5, 6)
        self.assertEqual(dict(fetched.texts), {5: "甲"})
        self.assertEqual((fetched.missing, fetched.unreadable), ((6,), ()))
        self.assertEqual(source.recognised, [])
        self.assertEqual(source.calls[0][2], EXHAUSTED_BUDGET_SECONDS)
        self.assertGreater(EXHAUSTED_BUDGET_SECONDS, 0)  # M48 refuses max_seconds=0


# ---------------------------------------------------------------- building an index

class BuildTests(TocCase):
    def test_auto_build_is_verified_and_the_index_matches_the_book(self) -> None:
        book = make_book()
        source = self.use_book(book)
        result = self.build(source)
        self.assertEqual(result.status, model.STATUS_VERIFIED)
        index = result.index
        self.assertTrue(index.verified)
        self.assertEqual(index.offset, book.offset)
        self.assertEqual(index.toc_pages, (FIRST_TOC_PAGE, FIRST_TOC_PAGE + 1))
        self.assertEqual(
            [(e.title, e.page, e.depth) for e in index.entries],
            [(i.display, i.printed + book.offset, i.depth) for i in book.items])
        self.assertEqual(index.printed_pages, tuple(i.printed for i in book.items))
        self.assertEqual(len(index.entries), len(index.printed_pages))
        self.assertTrue(all(isinstance(e, OutlineEntry) for e in index.entries))
        self.assertEqual(read_toc(self.workspace, BOOK), index)
        self.assertEqual(toc_entries(self.workspace, BOOK), index.entries)

    def test_given_pages_and_offset_skip_the_search(self) -> None:
        book = make_book()
        source = self.use_book(book)
        result = self.build(source, toc_pages=(FIRST_TOC_PAGE, FIRST_TOC_PAGE + 1),
                            offset=book.offset)
        self.assertEqual(result.status, model.STATUS_VERIFIED)
        self.assertEqual(source.calls[0][:2], (FIRST_TOC_PAGE, FIRST_TOC_PAGE + 1))
        self.assertTrue(all(page >= FIRST_TOC_PAGE for page in source.fetched_pages))

    def test_no_contents_writes_no_index(self) -> None:
        self.add_book()
        result = self.build(FakeSource({}))
        self.assertEqual((result.status, result.index), (model.STATUS_NO_TOC, None))
        self.assertFalse(self.index_file.exists())

    def test_unverified_index_is_written_but_not_offered(self) -> None:
        book = make_book()
        source = self.use_book(book)
        result = self.build(source, offset=book.offset + 1)
        self.assertEqual(result.status, model.STATUS_UNVERIFIED)
        self.assertIn(verify.REASON_PASS_RATIO_LOW, result.notes)
        self.assertIsNone(result.index.offset)
        self.assertEqual(result.index.entries, ())
        self.assertFalse(result.index.verified)
        self.assertTrue(self.index_file.is_file())
        self.assertEqual(read_toc(self.workspace, BOOK), result.index)
        self.assertEqual(toc_entries(self.workspace, BOOK), ())

    def test_too_few_entries_is_unverified_even_when_the_sampling_passes(self) -> None:
        book = make_book()
        items = book.items[1:3]  # two sections: fewer than half the entries one page should have
        few = dict(book.texts)
        few[FIRST_TOC_PAGE] = "\n".join(
            line for index, item in enumerate(items) for line in toc_lines(item, index))
        self.add_book(page_count=book.page_count)
        self.assertLess(len(items), TOC_MIN_ENTRIES_PER_PAGE / 2)
        result = self.build(FakeSource(few), toc_pages=(FIRST_TOC_PAGE, FIRST_TOC_PAGE))
        self.assertEqual(len(result.index.entries), len(items))
        self.assertEqual(result.index.offset, book.offset)
        self.assertEqual(result.status, model.STATUS_UNVERIFIED)
        self.assertIn("too_few_entries", result.notes)
        self.assertEqual(toc_entries(self.workspace, BOOK), ())

    def test_too_many_unresolved_lines_make_the_index_unusable(self) -> None:
        total = len(make_items())
        lost = range(total - 6, total)
        book = make_book(no_page_items=lost, own_page_numbers=False)
        source = self.use_book(book)
        result = self.build(source, toc_pages=(FIRST_TOC_PAGE, FIRST_TOC_PAGE + 1),
                            offset=book.offset)
        self.assertEqual(len(result.index.unresolved), len(lost))
        self.assertGreater(len(lost) / total, 0.3)
        self.assertIn("too_many_unresolved", result.notes)
        self.assertEqual(result.status, model.STATUS_UNVERIFIED)
        self.assertEqual(toc_entries(self.workspace, BOOK), ())

    def test_entries_outside_the_book_are_dropped_as_out_of_range(self) -> None:
        book = make_book(offset=20, page_count=110)
        source = self.use_book(book)
        result = self.build(source, toc_pages=(FIRST_TOC_PAGE, FIRST_TOC_PAGE + 1),
                            offset=book.offset)
        outside = [i for i in book.items if i.printed + book.offset > book.page_count]
        self.assertTrue(outside)
        index = result.index
        self.assertEqual(
            [(i.number, i.printed_page) for i in index.dropped
             if i.reason == model.REASON_OUT_OF_RANGE],
            [(i.number, i.printed) for i in outside])
        self.assertEqual(len(index.entries), len(book.items) - len(outside))
        self.assertTrue(all(1 <= e.page <= book.page_count for e in index.entries))
        self.assertEqual(len(index.entries), len(index.printed_pages))

    def test_budget_used_up_is_incomplete_and_the_rerun_continues(self) -> None:
        book = make_book()
        self.add_book(page_count=book.page_count)
        clock = FakeClock()
        source = FakeSource(book.texts, clock=clock, delay=10.0)
        first = self.build(source, max_seconds=25, clock=clock)
        self.assertEqual((first.status, first.index), (model.STATUS_INCOMPLETE, None))
        self.assertFalse(self.index_file.exists())
        done_first = list(source.recognised)
        self.assertTrue(done_first)
        second = self.build(source, clock=clock)
        self.assertEqual(second.status, model.STATUS_VERIFIED)
        self.assertEqual(len(source.recognised), len(set(source.recognised)))
        self.assertEqual(source.recognised[:len(done_first)], done_first)

    def test_budget_used_up_during_the_check_is_incomplete_not_unverified(self) -> None:
        book = make_book()
        self.add_book(page_count=book.page_count)
        clock = FakeClock()
        contents_pages = 2  # the budget covers them and one check page, then runs out
        source = FakeSource(book.texts, clock=clock, delay=10.0)
        result = self.build(
            source, toc_pages=(FIRST_TOC_PAGE, FIRST_TOC_PAGE + 1), offset=book.offset,
            max_seconds=10.0 * contents_pages + 5, clock=clock)
        self.assertEqual((result.status, result.index), (model.STATUS_INCOMPLETE, None))
        self.assertFalse(self.index_file.exists())

    def test_a_check_page_that_is_missing_is_incomplete_then_verified_once_available(self) -> None:
        book = make_book()
        source = self.use_book(book)
        samples = verify.pick_samples(parse_toc(book.toc_texts()).entries)
        source.stuck = {samples[-1].printed_page + book.offset}
        args = dict(toc_pages=(FIRST_TOC_PAGE, FIRST_TOC_PAGE + 1), offset=book.offset)
        self.assertEqual(self.build(source, **args).status, model.STATUS_INCOMPLETE)
        self.assertFalse(self.index_file.exists())
        source.stuck = set()
        self.assertEqual(self.build(source, **args).status, model.STATUS_VERIFIED)

    def test_a_check_page_that_keeps_failing_is_noted_not_incomplete(self) -> None:
        book = make_book()
        samples = verify.pick_samples(parse_toc(book.toc_texts()).entries)
        broken = samples[-1].printed_page + book.offset
        source = self.use_book(book)
        source.unreadable = {broken}
        result = self.build(source, toc_pages=(FIRST_TOC_PAGE, FIRST_TOC_PAGE + 1),
                            offset=book.offset)
        self.assertEqual(result.status, model.STATUS_VERIFIED)
        self.assertIn(f"page_unreadable:{broken}:ocr_failed", result.notes)

    def test_an_unreadable_contents_page_blocks_verified(self) -> None:
        book = make_book()
        source = self.use_book(book)
        source.unreadable = {FIRST_TOC_PAGE + 1}
        result = self.build(source, toc_pages=(FIRST_TOC_PAGE, FIRST_TOC_PAGE + 1),
                            offset=book.offset)
        self.assertEqual(result.status, model.STATUS_UNVERIFIED)
        self.assertFalse(result.index.verified)
        self.assertIn(f"toc_page_unreadable:{FIRST_TOC_PAGE + 1}", result.notes)
        self.assertIn(f"page_unreadable:{FIRST_TOC_PAGE + 1}:ocr_failed", result.notes)
        self.assertEqual(toc_entries(self.workspace, BOOK), ())
        self.assertTrue(self.index_file.is_file())

    def test_an_unreadable_page_right_after_the_found_contents_blocks_verified(self) -> None:
        book = make_book()
        source = self.use_book(book)
        source.unreadable = {FIRST_TOC_PAGE + 1}  # a contents page the scan cut off
        result = self.build(source)
        self.assertEqual(result.index.toc_pages, (FIRST_TOC_PAGE, FIRST_TOC_PAGE))
        self.assertEqual(result.status, model.STATUS_UNVERIFIED)
        self.assertIn(f"toc_page_unreadable:{FIRST_TOC_PAGE + 1}", result.notes)

    def test_an_unreadable_front_matter_page_before_the_contents_does_not_block(self) -> None:
        book = make_book()
        source = self.use_book(book)
        source.unreadable = {1}
        result = self.build(source)
        self.assertEqual(result.status, model.STATUS_VERIFIED)
        self.assertIn("page_unreadable:1:ocr_failed", result.notes)
        self.assertFalse([note for note in result.notes if note.startswith("toc_page_")])

    def test_a_last_entry_without_a_page_stays_unresolved_next_to_the_own_page_number(self) -> None:
        total = len(make_items())
        book = make_book(no_page_items=range(total - 1, total))  # "·4·" follows the last entry
        source = self.use_book(book)
        result = self.build(source, toc_pages=(FIRST_TOC_PAGE, FIRST_TOC_PAGE + 1),
                            offset=book.offset)
        last = book.items[-1]
        index = result.index
        self.assertEqual([(i.number, i.printed_page) for i in index.unresolved],
                         [(last.number, None)])
        self.assertIn(model.REASON_ORPHAN_PAGE, issue_reasons(index.dropped))
        self.assertNotIn(model.REASON_NON_MONOTONIC, issue_reasons(index.dropped))
        self.assertEqual(len(index.entries), total - 1)

    def test_default_source_reads_pages_through_m48(self) -> None:
        self.add_book(page_count=5)  # blank pages: M48 needs no OCR library for them
        result = build_toc(self.workspace, BOOK)
        self.assertEqual(result.status, model.STATUS_NO_TOC)
        self.assertEqual(result.notes, ("scanned_pages:1-5",))

    def test_default_source_passes_the_remaining_seconds_to_read_pages(self) -> None:
        fake_result = PageResult((), (), (), ())
        with patch("ky.textbook_toc.source.read_pages", return_value=fake_result) as reader:
            self.assertIs(default_source(self.workspace, BOOK)(3, 4, 12.5), fake_result)
        reader.assert_called_once_with(self.workspace, BOOK, 3, 4, max_seconds=12.5)


# ---------------------------------------------------------------- arguments and resources

class ArgumentTests(TocCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_book()

    def assert_bad_argument(self, **kwargs) -> None:
        source = FakeSource({})
        with self.assertRaises(TextbookTocError) as caught:
            self.build(source, **kwargs)
        self.assertEqual(caught.exception.code, errors.CODE_BAD_ARGUMENT)
        self.assertEqual(caught.exception.path, BOOK)
        self.assertEqual(source.calls, [])
        self.assertFalse((self.root / "staging").exists())

    def test_bad_toc_pages(self) -> None:
        wide = checks_module.TOC_PAGES_MAX + 1
        for bad in ((3,), "3-4", (0, 3), (4, 3), (3, 3 + wide), (1.5, 3), (True, 3), (3, "4"),
                    [3, 4, 5], PAGE_COUNT, (3, PAGE_COUNT + 1)):
            with self.subTest(toc_pages=bad):
                self.assert_bad_argument(toc_pages=bad)

    def test_bad_offset(self) -> None:
        limit = checks_module.OFFSET_LIMIT
        for bad in ("3", 1.5, True, limit + 1, -limit - 1):
            with self.subTest(offset=bad):
                self.assert_bad_argument(offset=bad)

    def test_bad_max_seconds_and_source(self) -> None:
        for bad in (0, -1, True, "5", math.nan, math.inf):
            with self.subTest(max_seconds=bad):
                self.assert_bad_argument(max_seconds=bad)
        with self.assertRaises(TextbookTocError) as caught:
            build_toc(self.workspace, BOOK, source=5)
        self.assertEqual(caught.exception.code, errors.CODE_BAD_ARGUMENT)

    def test_offset_limits_themselves_are_accepted(self) -> None:
        limit = checks_module.OFFSET_LIMIT
        for good in (limit, -limit):
            result = self.build(FakeSource({}), toc_pages=(1, 1), offset=good)
            self.assertEqual(result.status, model.STATUS_UNVERIFIED)

    def test_resource_id_must_be_a_safe_file_name(self) -> None:
        for bad in ("a/b", "..", "a:b", "", ".lock", "a\\b", "x" * 81, "trailing.", None, 7):
            with self.subTest(bad=bad):
                for call in (lambda: build_toc(self.workspace, bad, source=FakeSource({})),
                             lambda: read_toc(self.workspace, bad),
                             lambda: toc_entries(self.workspace, bad)):
                    with self.assertRaises(TextbookTocError) as caught:
                        call()
                    self.assertEqual(caught.exception.code, errors.CODE_BAD_ARGUMENT)
        self.assertFalse((self.root / "staging").exists())

    def test_argument_errors_come_before_resource_errors(self) -> None:
        with self.assertRaises(TextbookTocError) as caught:
            build_toc(self.workspace, "no-such-book", offset=True, source=FakeSource({}))
        self.assertEqual(caught.exception.code, errors.CODE_BAD_ARGUMENT)


class ResolutionOrderTests(TocCase):
    def code_of(self, resource_id: str) -> str:
        source = FakeSource({})
        for call in (lambda: build_toc(self.workspace, resource_id, source=source),
                     lambda: read_toc(self.workspace, resource_id),
                     lambda: toc_entries(self.workspace, resource_id)):
            with self.assertRaises(TextbookTocError) as caught:
                call()
            self.assertEqual(caught.exception.path, resource_id)
            code = caught.exception.code
        self.assertEqual(source.calls, [])
        return code

    def test_not_found(self) -> None:
        self.add_book()
        self.assertEqual(self.code_of("no-such-book"), errors.CODE_NOT_FOUND)

    def test_not_usable_comes_before_any_file_problem(self) -> None:
        remote = material_row(
            "remote-book", "x", "a" * 64,
            rights={"status": "unknown", "licence": None, "licence_url": None,
                    "may_store": False, "may_display": False, "may_redistribute": False,
                    "may_be_structured": False},
            storage={"mode": "remote_reference", "url": "https://example.invalid/x"})
        no_rights = material_row("no-rights-book", "books/missing.pdf", "a" * 64)
        no_rights["rights"]["may_be_structured"] = False
        withdrawn = material_row("withdrawn-book", "../escape.pdf", "a" * 64,
                                 review_status="withdrawn")
        self.rows.extend([remote, no_rights, withdrawn])
        self.write_ledger()
        for resource_id in ("remote-book", "no-rights-book", "withdrawn-book"):
            with self.subTest(resource_id):
                self.assertEqual(self.code_of(resource_id), errors.CODE_NOT_USABLE)

    def test_outside_workspace_comes_before_missing_file(self) -> None:
        self.rows.append(material_row("escaping-book", "../not-there.pdf", "a" * 64))
        self.write_ledger()
        self.assertEqual(self.code_of("escaping-book"), errors.CODE_OUTSIDE_WORKSPACE)

    def test_missing_file_then_not_a_pdf(self) -> None:
        (self.root / "books").mkdir()
        (self.root / "books" / "notes.txt").write_text("plain text", encoding="utf-8")
        (self.root / "books" / "broken.pdf").write_bytes(b"this is not a pdf")
        self.rows.append(material_row("gone-book", "books/gone.pdf", "a" * 64))
        self.rows.append(material_row("text-book", "books/notes.txt", "a" * 64))
        self.rows.append(material_row("broken-book", "books/broken.pdf", "a" * 64))
        self.write_ledger()
        self.assertEqual(self.code_of("gone-book"), errors.CODE_FILE_MISSING)
        self.assertEqual(self.code_of("text-book"), errors.CODE_NOT_PDF)
        logger = logging.getLogger("pypdf")
        previous = logger.level
        logger.setLevel(logging.CRITICAL)  # pypdf logs the parse error of the broken file
        try:
            self.assertEqual(self.code_of("broken-book"), errors.CODE_NOT_PDF)
        finally:
            logger.setLevel(previous)

    def test_toc_pages_beyond_the_page_count_is_a_bad_argument_after_resolution(self) -> None:
        self.add_book(page_count=10)
        with self.assertRaises(TextbookTocError) as caught:
            self.build(FakeSource({}), toc_pages=(9, 11))
        self.assertEqual(caught.exception.code, errors.CODE_BAD_ARGUMENT)
        self.assertEqual(caught.exception.path, BOOK)


# ---------------------------------------------------------------- the stored index

class IndexFileTests(TocCase):
    def setUp(self) -> None:
        super().setUp()
        self.book = make_book()
        self.source = self.use_book(self.book)

    def build_verified(self) -> TocIndex:
        result = self.build(self.source)
        self.assertEqual(result.status, model.STATUS_VERIFIED)
        return result.index

    def test_nothing_is_written_outside_staging_textbook_toc(self) -> None:
        self.build_verified()
        # The lock file may or may not stay behind (platform and filelock version).
        written = sorted(p.relative_to(self.root).as_posix()
                         for p in (self.root / "staging").rglob("*")
                         if p.is_file() and p.name != ".lock")
        self.assertEqual(written, [f"staging/textbook_toc/{BOOK}.json"])
        path = store.index_path(self.workspace, BOOK)
        path.resolve().relative_to((self.root / "staging").resolve())

    def test_file_is_utf8_json_with_the_documented_fields(self) -> None:
        index = self.build_verified()
        data = json.loads(self.index_file.read_text(encoding="utf-8"))
        self.assertEqual(set(data), {
            "schema_version", "resource_id", "source_key", "toc_pages", "offset", "entries",
            "printed_pages", "verified", "checks", "unresolved", "dropped", "built_at"})
        self.assertEqual(data["resource_id"], BOOK)
        self.assertEqual(data["entries"][0]["title"], index.entries[0].title)
        self.assertIn(index.entries[0].title, self.index_file.read_text(encoding="utf-8"))

    def test_index_is_stale_when_the_ledger_hash_changes(self) -> None:
        self.build_verified()
        self.rows[0]["storage"]["sha256"] = "b" * 64
        self.write_ledger()
        self.assertIsNone(read_toc(self.workspace, BOOK))
        self.assertEqual(toc_entries(self.workspace, BOOK), ())

    def test_index_is_stale_when_the_file_time_or_size_changes(self) -> None:
        self.build_verified()
        path = self.root / "books" / f"{BOOK}.pdf"
        info = path.stat()
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
        self.assertIsNone(read_toc(self.workspace, BOOK))
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertIsNotNone(read_toc(self.workspace, BOOK))
        with path.open("ab") as stream:
            stream.write(b"\n")
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertIsNone(read_toc(self.workspace, BOOK))

    def test_no_file_reads_as_none(self) -> None:
        self.assertIsNone(read_toc(self.workspace, BOOK))
        self.assertEqual(toc_entries(self.workspace, BOOK), ())

    def test_damaged_files_are_contract_errors_never_swallowed(self) -> None:
        self.build_verified()
        good = json.loads(self.index_file.read_text(encoding="utf-8"))

        def variant(**changes) -> bytes:
            data = dict(good)
            data.update(changes)
            return json.dumps(data, ensure_ascii=False).encode("utf-8")

        missing_entries = {k: v for k, v in good.items() if k != "entries"}
        damaged = {
            "not json": b"not json",
            "not utf-8": b"\xff\xfe\x00",
            "not an object": b"[]",
            "missing field": json.dumps(missing_entries).encode("utf-8"),
            "unknown schema": variant(schema_version=99),
            "other resource": variant(resource_id="other-book"),
            "printed pages length": variant(printed_pages=[1]),
            "entry shape": variant(entries=[{"title": SENTINEL}]),
            "verified without offset": variant(offset=None),
            "toc pages": variant(toc_pages=[1]),
        }
        for name, content in damaged.items():
            with self.subTest(name):
                self.index_file.write_bytes(content)
                for call in (lambda: read_toc(self.workspace, BOOK),
                             lambda: toc_entries(self.workspace, BOOK)):
                    with self.assertRaises(TextbookTocError) as caught:
                        call()
                    self.assertEqual(caught.exception.code, errors.CODE_INDEX_CORRUPT)
                    self.assertEqual(caught.exception.path, BOOK)
                    self.assertNotIn(SENTINEL, str(caught.exception))

    def test_a_rebuild_replaces_a_damaged_index(self) -> None:
        self.build_verified()
        self.index_file.write_bytes(b"not json")
        index = self.build_verified()
        self.assertEqual(read_toc(self.workspace, BOOK), index)

    def test_a_rebuild_overwrites_the_previous_index(self) -> None:
        wrong = self.build(self.source, offset=self.book.offset + 1)
        self.assertEqual(wrong.status, model.STATUS_UNVERIFIED)
        self.assertEqual(read_toc(self.workspace, BOOK), wrong.index)
        right = self.build_verified()
        self.assertEqual(read_toc(self.workspace, BOOK), right)
        self.assertNotEqual(wrong.index.offset, right.offset)

    def test_a_failed_write_keeps_the_old_index_and_leaves_no_temporary(self) -> None:
        index = self.build_verified()
        before = self.index_file.read_bytes()
        with patch("ky.file_io.atomic.os.replace", side_effect=PermissionError("denied")):
            with self.assertRaises(TextbookTocError) as caught:
                self.build(self.source, offset=self.book.offset + 1)
        self.assertEqual(caught.exception.code, errors.CODE_WRITE_FAILED)
        self.assertEqual(caught.exception.path, BOOK)
        self.assertEqual(self.index_file.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.toc_dir.iterdir() if p.name != ".lock"),
                         [f"{BOOK}.json"])
        self.assertEqual(read_toc(self.workspace, BOOK), index)


class LockTests(LockHolderCase):
    def setUp(self) -> None:
        super().setUp()
        self.book = make_book()
        self.source = self.use_book(self.book)

    def test_waits_for_the_lock_wait_limit_then_fails(self) -> None:
        self.hold(8)
        started = time.monotonic()
        with patch.object(store, "LOCK_WAIT_SECONDS", 0.5):
            with self.assertRaises(LockTimeoutError) as caught:
                self.build(self.source)
        self.assertEqual(caught.exception.code, errors.CODE_LOCK_TIMEOUT)
        self.assertEqual(caught.exception.path, BOOK)
        self.assertGreaterEqual(time.monotonic() - started, 0.4)
        self.assertLess(time.monotonic() - started, 6)
        self.assertEqual(self.source.calls, [])
        self.assertFalse(self.index_file.exists())

    def test_the_lock_wait_counts_against_max_seconds(self) -> None:
        self.hold(8)
        started = time.monotonic()
        with self.assertRaises(LockTimeoutError):
            self.build(self.source, max_seconds=0.5)
        self.assertLess(time.monotonic() - started, 6)

    def test_lock_is_free_again_after_the_holder_is_gone(self) -> None:
        process = self.hold(8)
        process.kill()
        process.wait()
        self.assertEqual(self.build(self.source).status, model.STATUS_VERIFIED)

    def test_lock_wait_limit_arithmetic(self) -> None:
        with patch.object(store, "LOCK_WAIT_SECONDS", 300):
            self.assertEqual(store.lock_wait_limit(None, 50), 300.0)
            self.assertEqual(store.lock_wait_limit(100, 30), 70.0)
            self.assertEqual(store.lock_wait_limit(100, 130), 0.0)
            self.assertEqual(store.lock_wait_limit(1000, 1), 300.0)


# ---------------------------------------------------------------- entry_range

class EntryRangeTests(unittest.TestCase):
    ENTRIES = (
        OutlineEntry("第一章", 5, 0), OutlineEntry("1.1", 5, 1), OutlineEntry("1.2", 8, 1),
        OutlineEntry("1.2.1", 9, 2), OutlineEntry("1.3", 10, 1), OutlineEntry("第二章", 12, 0),
        OutlineEntry("2.1", 12, 1), OutlineEntry("2.2", 20, 1),
    )

    def test_a_chapter_covers_the_whole_chapter(self) -> None:
        self.assertEqual(entry_range(self.ENTRIES, 0, 30), (5, 12))

    def test_a_section_ends_at_the_next_section_or_chapter(self) -> None:
        self.assertEqual(entry_range(self.ENTRIES, 1, 30), (5, 8))
        self.assertEqual(entry_range(self.ENTRIES, 4, 30), (10, 12))

    def test_a_deeper_entry_ends_at_the_next_entry_that_is_not_deeper(self) -> None:
        self.assertEqual(entry_range(self.ENTRIES, 3, 30), (9, 10))
        self.assertEqual(entry_range(self.ENTRIES, 2, 30), (8, 10))

    def test_the_same_page_is_allowed(self) -> None:
        entries = (OutlineEntry("1.1", 7, 1), OutlineEntry("1.2", 7, 1))
        self.assertEqual(entry_range(entries, 0, 30), (7, 7))

    def test_the_last_chapter_and_the_last_section_end_at_the_page_count(self) -> None:
        self.assertEqual(entry_range(self.ENTRIES, 5, 30), (12, 30))
        self.assertEqual(entry_range(self.ENTRIES, 7, 30), (20, 30))
        self.assertEqual(entry_range(self.ENTRIES, 6, 30), (12, 20))

    def test_bad_arguments_are_contract_errors(self) -> None:
        for args in ((self.ENTRIES, 8, 30), (self.ENTRIES, -1, 30), (self.ENTRIES, True, 30),
                     (self.ENTRIES, 0, 0), (self.ENTRIES, 0, True), ("abc", 0, 30),
                     (self.ENTRIES, "1", 30)):
            with self.subTest(args=args[1:]):
                with self.assertRaises(TextbookTocError) as caught:
                    entry_range(*args)
                self.assertEqual(caught.exception.code, errors.CODE_BAD_ARGUMENT)


# ---------------------------------------------------------------- the CLI

class CliTests(LockHolderCase):
    def verified_cli(self, *extra: str):
        book = make_book()
        source = self.use_book(book)
        args = ["build", "--resource", BOOK, *extra]
        with patch("ky.textbook_toc.port.default_source", return_value=source):
            return book, self.run_cli(*args)

    def test_build_verified_prints_one_json_line_and_exits_zero(self) -> None:
        book, (code, out, err) = self.verified_cli()
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(len(out.strip().splitlines()), 1)
        payload = json.loads(out)
        self.assertEqual(set(payload), {
            "resource_id", "status", "toc_pages", "offset", "entries", "unresolved", "dropped",
            "verified", "checks", "notes"})
        self.assertEqual((payload["status"], payload["verified"]), ("verified", True))
        self.assertEqual(payload["offset"], book.offset)
        self.assertEqual(payload["entries"], len(book.items))
        self.assertEqual(payload["toc_pages"], [FIRST_TOC_PAGE, FIRST_TOC_PAGE + 1])
        self.assertTrue(all(check["passed"] for check in payload["checks"]))

    def test_build_arguments_reach_the_port(self) -> None:
        book, (code, out, _err) = self.verified_cli(
            "--toc-pages", f"{FIRST_TOC_PAGE}-{FIRST_TOC_PAGE + 1}", "--offset", "4",
            "--max-seconds", "600")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["offset"], 4)

    def test_unverified_exits_four(self) -> None:
        book = make_book()
        source = self.use_book(book)
        with patch("ky.textbook_toc.port.default_source", return_value=source):
            code, out, _err = self.run_cli(
                "build", "--resource", BOOK, "--offset", str(book.offset + 1))
        self.assertEqual(code, 4)
        self.assertEqual(json.loads(out)["status"], "unverified")

    def test_no_toc_and_incomplete_exit_four_with_nothing_stored(self) -> None:
        self.add_book()
        with patch("ky.textbook_toc.port.default_source", return_value=FakeSource({})):
            code, out, _err = self.run_cli("build", "--resource", BOOK)
        self.assertEqual((code, json.loads(out)["status"]), (4, "no_toc"))
        self.assertEqual(json.loads(out)["entries"], 0)
        stuck = FakeSource({}, stuck=[1])
        with patch("ky.textbook_toc.port.default_source", return_value=stuck):
            code, out, _err = self.run_cli("build", "--resource", BOOK)
        self.assertEqual((code, json.loads(out)["status"]), (4, "incomplete"))
        self.assertFalse(self.index_file.exists())

    def test_contract_errors_exit_two_without_paths_or_text(self) -> None:
        self.add_book()
        for args in (["build", "--resource", "no-such-book"],
                     ["build", "--resource", BOOK, "--toc-pages", "5-3"],
                     ["build", "--resource", BOOK, "--toc-pages", "x"],
                     ["build"], ["nothing"], []):
            with self.subTest(args=args):
                code, out, err = self.run_cli(*args)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertNotIn(str(self.root), err)
                self.assertNotIn(self.root.as_posix(), err)

    def test_damaged_index_exits_two_and_names_no_text(self) -> None:
        self.add_book()
        self.toc_dir.mkdir(parents=True)
        self.index_file.write_text(json.dumps({"entries": SENTINEL}), encoding="utf-8")
        code, out, err = self.run_cli("show", "--resource", BOOK)
        self.assertEqual(code, 2)
        self.assertIn(BOOK, err)
        self.assertNotIn(SENTINEL, err + out)
        self.assertNotIn(str(self.root), err)

    def test_lock_timeout_exits_three(self) -> None:
        self.verified_cli()
        self.hold(8)
        code, out, err = self.run_cli("build", "--resource", BOOK, "--max-seconds", "0.5")
        self.assertEqual((code, out), (3, ""))
        self.assertIn("lock", err)

    def test_a_lock_timeout_inside_m48_also_exits_three(self) -> None:
        self.add_book()
        with patch("ky.textbook_toc.port.default_source",
                   side_effect=TextLockTimeoutError(BOOK)):
            code, _out, err = self.run_cli("build", "--resource", BOOK)
        self.assertEqual(code, 3)
        self.assertIn(BOOK, err)

    def test_show_without_an_index_exits_four(self) -> None:
        self.add_book()
        code, out, err = self.run_cli("show", "--resource", BOOK)
        self.assertEqual((code, out), (4, ""))
        self.assertIn(BOOK, err)

    def test_show_prints_the_summary_and_the_entries(self) -> None:
        self.verified_cli()
        code, out, _err = self.run_cli("show", "--resource", BOOK)
        self.assertEqual(code, 0)
        payload = json.loads(out)
        index = read_toc(self.workspace, BOOK)
        self.assertEqual(payload["entries"],
                         [{"title": e.title, "page": e.page, "depth": e.depth}
                          for e in index.entries])
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["offset"], index.offset)

    def test_show_of_an_unverified_index_says_so(self) -> None:
        book = make_book()
        source = self.use_book(book)
        self.build(source, offset=book.offset + 1)
        code, out, _err = self.run_cli("show", "--resource", BOOK)
        payload = json.loads(out)
        self.assertEqual((code, payload["verified"], payload["entries"]), (0, False, []))

    def test_the_command_is_registered_in_the_top_level_table(self) -> None:
        import ky.__main__ as entry
        function, description = entry.SUBCOMMANDS["textbook-toc"]
        self.assertIs(function, textbook_toc_main)
        self.assertIn("M49", description)


if __name__ == "__main__":
    unittest.main()
