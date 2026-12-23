"""M48 textbook-text acceptance; see contracts/textbook_text.md.

Every PDF, ledger, workspace and input package below is a synthetic temporary fixture. The OCR
engine and the page renderer are replaced by in-memory fakes, so no OCR library is needed and
nothing here touches ``data/personal`` or the network. Locks are exercised with the real
``filelock`` and a real child process. The last class is the optional integration test for a
real RapidOCR (``KY_TEXTBOOK_OCR_INTEGRATION=1``).
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from ky.models import ContractError
from ky.textbook_text import (
    LockTimeoutError, PageText, TextbookTextError, cached_pages, format_pages,
    outline_entries, pages_cover, read_page_ranges, read_pages, search_pages, seed_ranges,
)
from ky.textbook_text import cache as cache_module
from ky.textbook_text import errors, extract, locate, pages as pages_module, plan
from ky.textbook_text.cli import textbook_text_main
from ky.textbook_text.model import METHOD_OCR, METHOD_TEXT_LAYER
from ky.workspace import WORKSPACE_FILENAME, load_workspace

BOOK = "textbook-a"
OTHER_BOOK = "textbook-b"
GARBLED_CODE = 4
CJK_CODES = {"中": 1, "文": 2, "词": 3}
# A font whose ToUnicode map yields Chinese characters and the replacement character, so a
# hand-built page can carry a Chinese text layer and a garbled one.
TO_UNICODE = b"""/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CMapName /Test def
/CMapType 2 def
1 begincodespacerange
<00> <FF>
endcodespacerange
4 beginbfchar
<01> <4E2D>
<02> <6587>
<03> <8BCD>
<04> <FFFD>
endbfchar
endcmap
end
end"""
NO_OCR_LIBRARIES = {"rapidocr_onnxruntime": None, "pypdfium2": None}


# ---------------------------------------------------------------- synthetic PDFs

def _string_operand(data: bytes) -> bytes:
    return b"(" + b"".join(b"\\%03o" % byte for byte in data) + b")"


def _line_bytes(kind: str, line: str | int) -> bytes:
    if kind == "garbled":
        return bytes([GARBLED_CODE]) * int(line)
    if kind == "cjk":
        return bytes(CJK_CODES[char] for char in str(line))
    return str(line).encode("latin-1")


def _add_font(writer: PdfWriter, special: bool):
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    if special:
        stream = DecodedStreamObject()
        stream.set_data(TO_UNICODE)
        font[NameObject("/ToUnicode")] = writer._add_object(stream)
    return writer._add_object(font)


def _add_image(writer: PdfWriter):
    image = DecodedStreamObject()
    image.set_data(b"\xff")
    image.update({
        NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(1), NameObject("/Height"): NumberObject(1),
        NameObject("/ColorSpace"): NameObject("/DeviceGray"),
        NameObject("/BitsPerComponent"): NumberObject(8),
    })
    return writer._add_object(image)


def _add_page(writer: PdfWriter, spec: dict) -> None:
    """``spec``: optional ``latin`` / ``cjk`` (list of lines), ``garbled`` (count), ``image``."""
    page = writer.add_blank_page(200, 200)
    content = b""
    resources = DictionaryObject()
    for kind in ("latin", "cjk", "garbled"):
        if kind not in spec:
            continue
        lines = spec[kind] if isinstance(spec[kind], list) else [spec[kind]]
        resources[NameObject("/Font")] = DictionaryObject(
            {NameObject("/F1"): _add_font(writer, kind != "latin")})
        content += b"BT /F1 12 Tf 10 180 Td "
        content += b" 0 -14 Td ".join(
            _string_operand(_line_bytes(kind, line)) + b" Tj" for line in lines)
        content += b" ET\n"
    if spec.get("image"):
        resources[NameObject("/XObject")] = DictionaryObject(
            {NameObject("/Im1"): _add_image(writer)})
        content += b"q 100 0 0 100 10 10 cm /Im1 Do Q\n"
    if content:
        stream = DecodedStreamObject()
        stream.set_data(content)
        page[NameObject("/Contents")] = writer._add_object(stream)
        page[NameObject("/Resources")] = resources


def _add_outline(writer: PdfWriter, entries: list, parent=None) -> None:
    for title, page_index, children in entries:
        item = writer.add_outline_item(title, page_index, parent=parent)
        _add_outline(writer, children, item)


def build_pdf(pages: list[dict], outline: list | None = None) -> bytes:
    writer = PdfWriter()
    for spec in pages:
        _add_page(writer, spec)
    _add_outline(writer, outline or [])
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


LONG_TEXT = "This page carries a plain text layer that is long enough to count."
HIDDEN_TEXT = "A scanned page whose scanner added a hidden text layer of real length."
MIXED_PAGES = [
    {"latin": LONG_TEXT},                      # 1: text layer
    {"image": True},                           # 2: scan, no text -> OCR
    {},                                        # 3: blank page
    {"latin": "Chapter 1"},                    # 4: chapter title only
    {"latin": HIDDEN_TEXT, "image": True},     # 5: image plus enough hidden text
    {"garbled": 40},                           # 6: only replacement characters -> OCR
]
SCAN_PAGES = [{"image": True} for _ in range(6)]
TEXT_PAGES = [{"latin": f"{LONG_TEXT} Page marker {n}."} for n in range(1, 6)]


# ---------------------------------------------------------------- fixtures and fakes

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


@contextmanager
def quiet_pypdf():
    logger = logging.getLogger("pypdf")
    previous = logger.level
    logger.setLevel(logging.CRITICAL)
    try:
        yield
    finally:
        logger.setLevel(previous)


class FakeClock:
    """Real time plus a manual offset: a fake engine 'takes' seconds without sleeping."""

    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.offset


class Killed(BaseException):
    """Stands in for the process being killed mid-page (not an ordinary exception)."""


class FakeEngine:
    name = "fake-ocr 1"

    def __init__(self, *, clock: FakeClock | None = None, delay: float = 0.0,
                 fail_pages=(), kill_on: int | None = None, name: str | None = None) -> None:
        self.calls: list[int] = []
        self.clock, self.delay = clock, delay
        self.fail_pages, self.kill_on = set(fail_pages), kill_on
        if name is not None:
            self.name = name

    def recognize(self, image):
        page = image  # the fake renderer hands the page number through as the "image"
        self.calls.append(page)
        if self.clock is not None:
            self.clock.offset += self.delay
        if page == self.kill_on:
            raise Killed()
        if page in self.fail_pages:
            raise RuntimeError("engine failure with SENTINEL-textbook-line")
        return [(f"ocr text page {page}", 0.9), ("second line", 0.8)]


def fake_renderer(_path, page_number):
    return page_number


class TextbookCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = make_workspace(self.root)
        self.rows: list[dict] = []

    def write_ledger(self) -> None:
        (self.root / "data" / "materials.yaml").write_text(
            yaml.safe_dump(self.rows, allow_unicode=True), encoding="utf-8")

    def add_book(self, resource_id: str, pages: list[dict], outline: list | None = None,
                 **overrides) -> Path:
        path = self.root / "books" / f"{resource_id}.pdf"
        path.parent.mkdir(exist_ok=True)
        data = build_pdf(pages, outline)
        path.write_bytes(data)
        self.rows.append(material_row(
            resource_id, path.relative_to(self.root).as_posix(),
            hashlib.sha256(data).hexdigest(), **overrides))
        self.write_ledger()
        return path

    def read(self, resource_id: str, first: int, last: int, **kwargs):
        kwargs.setdefault("engine", FakeEngine())
        kwargs.setdefault("renderer", fake_renderer)
        return read_pages(self.workspace, resource_id, first, last, **kwargs)

    @property
    def cache_dir(self) -> Path:
        return self.root / "staging" / "textbook_text"

    def page_file(self, page: int, resource_id: str = BOOK) -> Path:
        return self.cache_dir / resource_id / f"page-{page:04d}.json"

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = textbook_text_main([*args, "--workspace", str(self.workspace.source)])
        return code, out.getvalue(), err.getvalue()


def hold_lock(workspace_root: Path, seconds: float) -> subprocess.Popen:
    """A child process that holds the recognition lock for ``seconds``, then exits."""
    directory = workspace_root / "staging" / "textbook_text"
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


class LockHolderCase(TextbookCase):
    def hold(self, seconds: float) -> subprocess.Popen:
        process = hold_lock(self.root, seconds)

        def stop() -> None:
            process.kill()
            process.wait()
            process.stdout.close()

        self.addCleanup(stop)
        return process


# ---------------------------------------------------------------- text layer tiers

class TextLayerTierTests(TextbookCase):
    def test_pages_by_tier_and_engine_use(self) -> None:
        self.add_book(BOOK, MIXED_PAGES)
        engine = FakeEngine()
        result = self.read(BOOK, 1, len(MIXED_PAGES), engine=engine)
        methods = {page.page: page.method for page in result.pages}
        ocr_pages = {2, 6}
        self.assertEqual(sorted(engine.calls), sorted(ocr_pages))
        for page in range(1, len(MIXED_PAGES) + 1):
            expected = METHOD_OCR if page in ocr_pages else METHOD_TEXT_LAYER
            self.assertEqual(methods[page], expected, f"page {page}")
        self.assertEqual((result.missing, result.failures, result.warnings), ((), (), ()))
        by_page = {page.page: page for page in result.pages}
        self.assertIn(LONG_TEXT, by_page[1].text)
        self.assertEqual(by_page[3].text.strip(), "")
        self.assertEqual(by_page[4].text.strip(), "Chapter 1")
        self.assertIn(HIDDEN_TEXT, by_page[5].text)

    def test_ocr_page_keeps_every_line_and_records_engine(self) -> None:
        self.add_book(BOOK, MIXED_PAGES)
        page = self.read(BOOK, 2, 2).pages[0]
        self.assertEqual(page.text, "ocr text page 2\nsecond line")
        self.assertAlmostEqual(page.confidence, 0.85)
        self.assertEqual(page.engine, FakeEngine.name)

    def test_text_layer_pages_need_no_engine_or_library(self) -> None:
        self.add_book(BOOK, MIXED_PAGES)
        with patch.dict(sys.modules, NO_OCR_LIBRARIES):
            result = read_pages(self.workspace, BOOK, 3, 5)
        self.assertEqual([page.page for page in result.pages], [3, 4, 5])
        self.assertEqual({page.method for page in result.pages}, {METHOD_TEXT_LAYER})

    def test_missing_library_is_a_contract_error_naming_the_pages(self) -> None:
        self.add_book(BOOK, MIXED_PAGES)
        with patch.dict(sys.modules, NO_OCR_LIBRARIES):
            with self.assertRaises(TextbookTextError) as caught:
                read_pages(self.workspace, BOOK, 1, len(MIXED_PAGES))
        error = caught.exception
        self.assertEqual(error.code, errors.CODE_OCR_UNAVAILABLE)
        self.assertEqual(error.path, BOOK)
        self.assertIn("2", str(error))
        self.assertIn("pip install", str(error))

    def test_decide_method_garbled_share(self) -> None:
        wide = "�" * extract.TEXT_LAYER_MIN_CHARS
        self.assertEqual(extract.decide_method(wide, False), METHOD_OCR)
        clean = "a" * extract.TEXT_LAYER_MIN_CHARS
        self.assertEqual(extract.decide_method(clean, True), METHOD_TEXT_LAYER)
        self.assertEqual(extract.decide_method("", False), METHOD_TEXT_LAYER)
        self.assertEqual(extract.decide_method("", True), METHOD_OCR)


# ---------------------------------------------------------------- cache

class CacheTests(TextbookCase):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.add_book(BOOK, SCAN_PAGES)

    def test_second_read_does_not_recognise_again(self) -> None:
        first_engine = FakeEngine()
        first = self.read(BOOK, 1, 3, engine=first_engine)
        second_engine = FakeEngine()
        second = self.read(BOOK, 1, 3, engine=second_engine)
        self.assertEqual(first_engine.calls, [1, 2, 3])
        self.assertEqual(second_engine.calls, [])
        self.assertEqual(second.pages, first.pages)
        self.assertTrue(self.page_file(1).is_file())
        self.assertEqual(self.page_file(1).name, "page-0001.json")

    def test_page_file_is_utf8_json_with_the_documented_fields(self) -> None:
        self.read(BOOK, 1, 1)
        data = json.loads(self.page_file(1).read_text(encoding="utf-8"))
        self.assertEqual(set(data), {
            "schema_version", "resource_id", "page", "method", "text", "confidence",
            "engine", "source_key"})
        info = self.path.stat()
        digest = self.rows[0]["storage"]["sha256"]
        self.assertEqual(data["source_key"], f"{digest}-{info.st_size}-{info.st_mtime_ns}")

    def test_changed_ledger_sha256_recognises_again(self) -> None:
        self.read(BOOK, 1, 2)
        self.rows[0]["storage"]["sha256"] = "b" * 64
        self.write_ledger()
        engine = FakeEngine()
        self.read(BOOK, 1, 2, engine=engine)
        self.assertEqual(engine.calls, [1, 2])

    def test_changed_mtime_alone_recognises_again(self) -> None:
        self.read(BOOK, 1, 2)
        info = self.path.stat()
        os.utime(self.path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
        engine = FakeEngine()
        self.read(BOOK, 1, 2, engine=engine)
        self.assertEqual(engine.calls, [1, 2])

    def test_changed_size_alone_recognises_again(self) -> None:
        self.read(BOOK, 1, 2)
        info = self.path.stat()
        with self.path.open("ab") as stream:
            stream.write(b"\n% trailing comment\n")
        os.utime(self.path, ns=(info.st_atime_ns, info.st_mtime_ns))
        engine = FakeEngine()
        self.read(BOOK, 1, 2, engine=engine)
        self.assertEqual(engine.calls, [1, 2])

    def test_corrupt_entries_are_redone_with_a_warning_not_a_failure(self) -> None:
        self.read(BOOK, 1, 4)
        valid = json.loads(self.page_file(1).read_text(encoding="utf-8"))
        self.page_file(1).write_bytes(b"{not json")
        self.page_file(2).write_text(json.dumps({"page": 2}), encoding="utf-8")
        self.page_file(3).write_text(
            json.dumps({**valid, "page": 4}), encoding="utf-8")  # page differs from file name
        engine = FakeEngine()
        result = self.read(BOOK, 1, 4, engine=engine)
        self.assertEqual(engine.calls, [1, 2, 3])
        self.assertEqual(result.warnings, ("cache_corrupt:1", "cache_corrupt:2",
                                           "cache_corrupt:3"))
        self.assertEqual((result.failures, result.missing), ((), ()))
        self.assertEqual(len(result.pages), 4)
        self.assertEqual(json.loads(self.page_file(1).read_text(encoding="utf-8"))["page"], 1)

    def test_corrupt_entry_keeps_cli_exit_code_zero(self) -> None:
        self.read(BOOK, 1, 1)
        self.page_file(1).write_bytes(b"\xff\xfe")
        with patch("ky.textbook_text.reader.RapidOcrEngine", FakeEngine), \
                patch("ky.textbook_text.reader.pdfium_renderer", lambda: fake_renderer):
            code, out, _err = self.run_cli("ensure", "--resource", BOOK, "--pages", "1")
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["warnings"], ["cache_corrupt:1"])
        self.assertEqual(payload["failures"], [])

    def test_engine_name_change_does_not_redo_but_refresh_does(self) -> None:
        self.read(BOOK, 1, 2)
        renamed = FakeEngine(name="fake-ocr 2")
        kept = self.read(BOOK, 1, 2, engine=renamed)
        self.assertEqual(renamed.calls, [])
        self.assertEqual({page.engine for page in kept.pages}, {"fake-ocr 1"})
        redone = self.read(BOOK, 1, 2, engine=renamed, refresh=True)
        self.assertEqual(renamed.calls, [1, 2])
        self.assertEqual({page.engine for page in redone.pages}, {"fake-ocr 2"})

    def test_cached_pages_never_recognise(self) -> None:
        self.read(BOOK, 1, 2)
        result = cached_pages(self.workspace, BOOK, [(1, 3)])
        self.assertEqual([page.page for page in result.pages], [1, 2])
        self.assertEqual(result.missing, (3,))

    def test_only_staging_is_written(self) -> None:
        before = {path for path in self.root.rglob("*") if path.is_file()}
        self.read(BOOK, 1, 2)
        created = {path for path in self.root.rglob("*") if path.is_file()} - before
        self.assertTrue(created)
        for path in created:
            path.relative_to(self.cache_dir)  # raises ValueError outside staging/textbook_text


# ---------------------------------------------------------------- arguments and resolution

class ArgumentTests(TextbookCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_book(BOOK, TEXT_PAGES)
        self.page_count = len(TEXT_PAGES)

    def assert_contract_error(self, resource_id: str, call) -> None:
        with self.assertRaises(ContractError) as caught:
            call()
        self.assertEqual(caught.exception.path, resource_id)

    def test_page_arguments(self) -> None:
        cases = {
            "first after last": (3, 2), "zero": (0, 2), "negative": (-1, 2),
            "beyond page count": (1, self.page_count + 1),
            "text": ("1", 2), "float": (1.0, 2), "bool": (True, 2), "none": (None, 2),
            "text last": (1, "2"),
        }
        for label, (first, last) in cases.items():
            with self.subTest(label):
                self.assert_contract_error(
                    BOOK, lambda f=first, l=last: read_pages(self.workspace, BOOK, f, l))

    def test_max_seconds_must_be_none_or_positive(self) -> None:
        for value in (0, -1, 0.0, float("nan"), float("inf"), True, "5"):
            with self.subTest(value=value):
                self.assert_contract_error(
                    BOOK, lambda v=value: read_pages(self.workspace, BOOK, 1, 1, max_seconds=v))

    def test_resource_id_must_be_a_safe_directory_name(self) -> None:
        for bad in ("a/b", "..", "a:b", "", ".lock", "a\\b", "x" * 81, "trailing.", None, 7):
            with self.subTest(bad=bad):
                with self.assertRaises(ContractError) as caught:
                    read_pages(self.workspace, bad, 1, 1)
                self.assertEqual(getattr(caught.exception, "code", None), errors.CODE_BAD_ARGUMENT)
        self.assertFalse((self.root / "staging").exists())

    def test_search_arguments_are_checked(self) -> None:
        for phrases, limit in (([], 5), ([""], 5), (["a", 3], 5), ("abc", 5), (["a"], 0),
                               (["a"], True)):
            with self.subTest(phrases=phrases, limit=limit):
                with self.assertRaises(ContractError):
                    search_pages(self.workspace, BOOK, phrases, limit=limit)


class ResolutionOrderTests(TextbookCase):
    def code_of(self, resource_id: str) -> str:
        with self.assertRaises(TextbookTextError) as caught:
            read_pages(self.workspace, resource_id, 1, 1)
        self.assertEqual(caught.exception.path, resource_id)
        return caught.exception.code

    def test_not_found(self) -> None:
        self.add_book(BOOK, TEXT_PAGES)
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
        self.rows.append(material_row("gone-book", "books/gone.pdf", "a" * 64))
        (self.root / "books").mkdir()
        (self.root / "books" / "notes.txt").write_text("plain text", encoding="utf-8")
        (self.root / "books" / "broken.pdf").write_bytes(b"this is not a pdf")
        self.rows.append(material_row("text-book", "books/notes.txt", "a" * 64))
        self.rows.append(material_row("broken-book", "books/broken.pdf", "a" * 64))
        self.write_ledger()
        self.assertEqual(self.code_of("gone-book"), errors.CODE_FILE_MISSING)
        self.assertEqual(self.code_of("text-book"), errors.CODE_NOT_PDF)
        with quiet_pypdf():  # pypdf logs the parse error of the broken file
            self.assertEqual(self.code_of("broken-book"), errors.CODE_NOT_PDF)

    def test_not_a_material_kind_filter(self) -> None:
        self.add_book(BOOK, TEXT_PAGES, material_kind="reference_notes")
        self.assertEqual(len(read_pages(self.workspace, BOOK, 1, 1).pages), 1)


# ---------------------------------------------------------------- budget, failures, limits

class BudgetTests(TextbookCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_book(BOOK, SCAN_PAGES)
        self.count = len(SCAN_PAGES)

    def test_no_new_page_after_the_deadline_and_the_run_resumes(self) -> None:
        clock = FakeClock()
        engine = FakeEngine(clock=clock, delay=10.0)
        result = self.read(BOOK, 1, self.count, engine=engine, clock=clock, max_seconds=25)
        self.assertEqual(engine.calls, [1, 2, 3])  # starts at 0, 10 and 20 s; 30 s is too late
        self.assertEqual(result.missing, tuple(range(4, self.count + 1)))
        self.assertEqual(result.failures, ())
        for page in (1, 2, 3):
            self.assertTrue(self.page_file(page).is_file())
        self.assertFalse(self.page_file(4).exists())
        resumed = FakeEngine()
        final = self.read(BOOK, 1, self.count, engine=resumed)
        self.assertEqual(resumed.calls, list(range(4, self.count + 1)))
        self.assertEqual(final.missing, ())

    def test_killed_run_keeps_finished_pages_and_releases_the_lock(self) -> None:
        with self.assertRaises(Killed):
            self.read(BOOK, 1, self.count, engine=FakeEngine(kill_on=3))
        self.assertTrue(self.page_file(1).is_file())
        self.assertTrue(self.page_file(2).is_file())
        self.assertFalse(self.page_file(3).exists())
        resumed = FakeEngine()
        result = self.read(BOOK, 1, self.count, engine=resumed)
        self.assertEqual(resumed.calls, list(range(3, self.count + 1)))
        self.assertEqual(result.missing, ())

    def test_cached_pages_are_served_after_the_budget_is_spent(self) -> None:
        self.read(BOOK, 1, 2)
        def spent_clock():
            ticks = iter([0.0])  # the call starts at 0 s; every later look is 100 s on
            return lambda: next(ticks, 100.0)

        engine = FakeEngine()
        with patch.dict(sys.modules, NO_OCR_LIBRARIES):  # loading the default engine would fail
            result = read_pages(self.workspace, BOOK, 1, self.count, max_seconds=5,
                                clock=spent_clock(), renderer=fake_renderer)
            with_engine = self.read(BOOK, 1, self.count, max_seconds=5, clock=spent_clock(),
                                    engine=engine)
        for outcome in (result, with_engine):
            self.assertEqual([page.page for page in outcome.pages], [1, 2])
            self.assertEqual(outcome.missing, tuple(range(3, self.count + 1)))
            self.assertEqual(outcome.failures, ())
        self.assertEqual(engine.calls, [])

    def test_failed_cache_write_makes_only_that_page_missing(self) -> None:
        original = cache_module.replace_bytes

        def flaky(path, data, **kwargs):
            if Path(path).name == "page-0002.json":
                raise OSError("disk full")
            return original(path, data, **kwargs)

        with patch.object(cache_module, "replace_bytes", flaky):
            result = self.read(BOOK, 1, 3)
        self.assertEqual([page.page for page in result.pages], [1, 3])
        self.assertEqual(result.missing, (2,))
        self.assertEqual([(f.page, f.reason, f.detail) for f in result.failures],
                         [(2, "cache_write_failed", "OSError")])
        self.assertFalse(self.page_file(2).exists())

    def test_one_failed_page_only_affects_that_page(self) -> None:
        engine = FakeEngine(fail_pages={2})
        result = self.read(BOOK, 1, 3, engine=engine)
        self.assertEqual(engine.calls, [1, 2, 3])
        self.assertEqual([page.page for page in result.pages], [1, 3])
        self.assertEqual(result.missing, (2,))
        self.assertEqual([(f.page, f.reason) for f in result.failures], [(2, "ocr_failed")])
        self.assertTrue({f.page for f in result.failures} <= set(result.missing))
        self.assertNotIn("SENTINEL", repr(result.failures))
        self.assertFalse(self.page_file(2).exists())


class OverLimitTests(TextbookCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_book(BOOK, TEXT_PAGES)
        self.limit = 3
        patcher = patch.object(pages_module, "MAX_PAGES_PER_CALL", self.limit)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.count = len(TEXT_PAGES)

    def test_pages_beyond_the_cap_are_missing_with_over_limit(self) -> None:
        result = self.read(BOOK, 1, self.count)
        self.assertEqual([page.page for page in result.pages], list(range(1, self.limit + 1)))
        self.assertEqual(result.missing, tuple(range(self.limit + 1, self.count + 1)))
        self.assertEqual({(f.page, f.reason) for f in result.failures},
                         {(page, "over_limit") for page in result.missing})

    def test_the_cut_follows_the_order_the_pages_were_given(self) -> None:
        given = [self.count - 1, self.count, 1, 2, 3]  # (count-1, count) first, then 1..3
        result = read_page_ranges(
            self.workspace, BOOK, [(self.count - 1, self.count), (1, self.count)])
        self.assertEqual([page.page for page in result.pages], sorted(given[: self.limit]))
        self.assertEqual(result.missing, tuple(sorted(given[self.limit:])))
        self.assertEqual({f.page for f in result.failures}, set(result.missing))

    def test_cached_pages_do_not_count_towards_the_cap(self) -> None:
        self.read(BOOK, 1, self.limit)  # fills the cache with exactly one call's worth
        engine = FakeEngine()
        result = self.read(BOOK, 1, self.count, engine=engine)
        pending = self.count - self.limit
        self.assertLessEqual(pending, self.limit)  # fixture guard: the rest fits in one call
        self.assertEqual(result.missing, ())
        self.assertEqual(result.failures, ())
        self.assertEqual([page.page for page in result.pages], list(range(1, self.count + 1)))

    def test_cap_applies_to_the_uncached_pages_only(self) -> None:
        self.read(BOOK, 1, 1)  # one cached page; the cap then admits `limit` more pages
        result = self.read(BOOK, 1, self.count)
        done = list(range(1, self.limit + 2))
        self.assertEqual([page.page for page in result.pages], done)
        self.assertEqual(result.missing, tuple(range(self.limit + 2, self.count + 1)))

    def test_cli_exits_four_not_two(self) -> None:
        code, out, _err = self.run_cli("ensure", "--resource", BOOK, "--pages", f"1-{self.count}")
        self.assertEqual(code, 4)
        payload = json.loads(out)
        self.assertEqual(payload["missing"], list(range(self.limit + 1, self.count + 1)))


# ---------------------------------------------------------------- lock

class LockTests(LockHolderCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_book(BOOK, SCAN_PAGES)

    def test_waits_for_lock_wait_seconds_then_fails(self) -> None:
        self.hold(20)
        with patch.object(cache_module, "LOCK_WAIT_SECONDS", 1.0):
            started = time.monotonic()
            with self.assertRaises(LockTimeoutError):
                self.read(BOOK, 1, 1)  # max_seconds None: the wait limit is LOCK_WAIT_SECONDS
            waited = time.monotonic() - started
        self.assertGreaterEqual(waited, 0.9)
        self.assertLess(waited, 10)

    def test_small_max_seconds_ends_the_wait_early(self) -> None:
        self.hold(20)
        with patch.object(cache_module, "LOCK_WAIT_SECONDS", 15.0):
            started = time.monotonic()
            with self.assertRaises(LockTimeoutError):
                self.read(BOOK, 1, 1, max_seconds=0.6)
            waited = time.monotonic() - started
        self.assertGreaterEqual(waited, 0.5)
        self.assertLess(waited, 8)

    def test_wait_limit_rule(self) -> None:
        with patch.object(cache_module, "LOCK_WAIT_SECONDS", 5):
            self.assertEqual(cache_module.lock_wait_limit(None, 0), 5)
            self.assertEqual(cache_module.lock_wait_limit(2, 0), 2)
            self.assertEqual(cache_module.lock_wait_limit(2, 1.5), 0.5)
            self.assertEqual(cache_module.lock_wait_limit(2, 3), 0)
            self.assertEqual(cache_module.lock_wait_limit(60, 1), 5)

    def test_lock_is_free_again_after_the_holder_exits(self) -> None:
        process = self.hold(0.5)
        process.wait(timeout=20)
        result = self.read(BOOK, 1, 2)
        self.assertEqual(len(result.pages), 2)

    def test_lock_wait_is_taken_from_the_recognition_time(self) -> None:
        self.rows.append(dict(self.rows[0], resource_id=OTHER_BOOK))
        self.write_ledger()
        window, step = 30.5, 10.0  # without any wait: starts at 0, 10, 20, 30 -> four pages
        control_clock = FakeClock()
        control = self.read(
            OTHER_BOOK, 1, 6, engine=FakeEngine(clock=control_clock, delay=step),
            clock=control_clock, max_seconds=window)
        self.hold(2.0)
        clock = FakeClock()
        waited = self.read(
            BOOK, 1, 6, engine=FakeEngine(clock=clock, delay=step), clock=clock,
            max_seconds=window)
        self.assertEqual(len(control.pages), 4)
        self.assertEqual(len(waited.pages), len(control.pages) - 1)


# ---------------------------------------------------------------- locate

class OutlineTests(TextbookCase):
    def test_real_outline_has_one_based_pages_and_depth(self) -> None:
        outline = [("Chapter One", 0, []), ("Part", 3, [("Sub", 4, [])])]
        self.add_book(BOOK, MIXED_PAGES, outline)
        entries = outline_entries(self.workspace, BOOK)
        self.assertEqual([(e.title, e.page, e.depth) for e in entries],
                         [("Chapter One", 1, 0), ("Part", 4, 0), ("Sub", 5, 1)])

    def test_page_number_bookmarks_are_filtered_and_a_mostly_numeric_outline_is_empty(self) -> None:
        numeric = [("1", 0, []), ("2", 1, []), ("page 3", 2, []), ("第 4 页", 3, []),
                   ("Real Title", 4, [])]
        self.add_book(BOOK, MIXED_PAGES, numeric)
        self.assertEqual(outline_entries(self.workspace, BOOK), ())

    def test_a_mostly_real_outline_drops_only_its_page_labels(self) -> None:
        mixed = [("First", 0, []), ("Second", 1, []), ("7", 2, [])]
        self.add_book(BOOK, MIXED_PAGES, mixed)
        self.assertEqual([e.title for e in outline_entries(self.workspace, BOOK)],
                         ["First", "Second"])

    def test_no_bookmarks_is_empty(self) -> None:
        self.add_book(BOOK, MIXED_PAGES)
        self.assertEqual(outline_entries(self.workspace, BOOK), ())


class SearchTests(TextbookCase):
    PAGES = [
        {"latin": "alpha topic on the first page, long enough to be a text layer"},
        {"image": True},
        {"cjk": ["中文", "词"]},
        {"latin": "alpha topic again on the last page, also long enough to count"},
    ]

    def setUp(self) -> None:
        super().setUp()
        self.add_book(BOOK, self.PAGES)

    def test_hits_only_text_layer_pages_and_joins_broken_chinese_words(self) -> None:
        found = search_pages(self.workspace, BOOK, ["alpha topic", "中文词", "absent phrase"])
        self.assertEqual(found, {"alpha topic": (1, 4), "中文词": (3,), "absent phrase": ()})

    def test_one_pass_serves_all_phrases(self) -> None:
        with patch.object(extract, "inspect_page", wraps=extract.inspect_page) as inspected, \
                patch.object(pages_module, "PdfReader", wraps=PdfReader) as opened:
            search_pages(self.workspace, BOOK, ["alpha", "中文词", "absent one", "absent two"])
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(inspected.call_count, len(self.PAGES))

    def test_limit_caps_each_phrase(self) -> None:
        found = search_pages(self.workspace, BOOK, ["alpha"], limit=1)
        self.assertEqual(found, {"alpha": (1,)})

    def test_normalisation_only_joins_gaps_between_chinese_characters(self) -> None:
        self.assertEqual(locate.normalize_for_search("中文\n词"), "中文词")
        self.assertEqual(locate.normalize_for_search("中 文\n \t词"), "中文词")
        self.assertEqual(locate.normalize_for_search("ab\ncd"), "ab\ncd")
        self.assertEqual(locate.normalize_for_search("中\nabc"), "中\nabc")


# ---------------------------------------------------------------- seed ranges

def input_package(items: list[dict], materials: list[dict]) -> dict:
    return {"schema_version": 1, "kind": "daily_learning_input", "input_id": "x",
            "date": "2026-11-09", "context": {"stage_items": items, "materials": materials}}


def pdf_material(resource_id: str, page_count: int) -> dict:
    return {"resource_id": resource_id, "format": "pdf", "page_count": page_count}


def stage_item(subject: str, *citations: tuple, remaining: int = 1) -> dict:
    """``citations`` are ``(resource_id, start, end)`` pages or ``(resource_id, "quote")``."""
    rows = []
    for citation in citations:
        if citation[1] == "quote":
            rows.append({"resource_id": citation[0],
                         "locator": {"type": "quote", "quote": "some quote"}})
        else:
            rows.append({"resource_id": citation[0],
                         "locator": {"type": "pages", "start": citation[1], "end": citation[2]}})
    return {"subject_id": subject, "activity": "study", "quantity": 1, "unit": "lessons",
            "estimated_minutes": 30, "knowledge_point_ids": [], "citations": rows,
            "remaining_quantity": remaining}


class SeedRangeTests(unittest.TestCase):
    PAGE_COUNT = 400

    def seeds(self, items: list[dict], extra_materials=()) -> plan.SeedPlan:
        materials = [pdf_material("book-a", self.PAGE_COUNT),
                     pdf_material("book-b", self.PAGE_COUNT), *extra_materials]
        return seed_ranges(input_package(items, materials))

    def test_remaining_items_only_and_quote_and_text_materials_are_ignored(self) -> None:
        margin = plan.PAGE_MARGIN
        result = self.seeds([
            stage_item("s1", ("book-a", 100, 101)),
            stage_item("s1", ("book-a", 200, 201), remaining=0),
            stage_item("s2", ("book-a", "quote"), ("book-b", 300, 300)),
            stage_item("s2", ("notes-text", 1, 2)),
        ], extra_materials=[{"resource_id": "notes-text", "format": "text", "excerpt": "x"}])
        self.assertEqual(result.ranges, {
            "book-a": ((100 - margin, 101 + margin, False),),
            "book-b": ((300 - margin, 300 + margin, False),),
        })
        self.assertEqual(result.skipped, ())
        self.assertEqual(result.truncated, ())

    def test_resource_missing_from_materials_is_skipped(self) -> None:
        result = self.seeds([stage_item("s1", ("unknown-book", 5, 6), ("book-a", 50, 50))])
        self.assertEqual(result.skipped, ("unknown-book",))
        self.assertEqual(list(result.ranges), ["book-a"])

    def test_margin_is_clamped_to_the_page_range(self) -> None:
        margin = plan.PAGE_MARGIN
        result = self.seeds([stage_item("s1", ("book-a", 1, 1), ("book-b", self.PAGE_COUNT,
                                                                 self.PAGE_COUNT))])
        self.assertEqual(result.ranges["book-a"], ((1, 1 + margin, False),))
        self.assertEqual(result.ranges["book-b"],
                         ((self.PAGE_COUNT - margin, self.PAGE_COUNT, False),))

    @patch.object(plan, "SEED_PAGES_PER_SUBJECT", 10_000)  # the cap is not under test here
    def test_touching_segments_merge_and_separate_ones_stay_apart(self) -> None:
        margin = plan.PAGE_MARGIN
        touching = 100 + 2 * margin + 1   # padded start is the page right after the first end
        apart = 100 + 2 * margin + 2      # one page gap remains
        merged = self.seeds([stage_item("s1", ("book-a", 100, 100)),
                             stage_item("s1", ("book-a", touching, touching))])
        self.assertEqual(merged.ranges["book-a"],
                         ((100 - margin, touching + margin, False),))
        split = self.seeds([stage_item("s1", ("book-a", 100, 100)),
                            stage_item("s1", ("book-a", apart, apart))])
        self.assertEqual(split.ranges["book-a"], (
            (100 - margin, 100 + margin, False), (apart - margin, apart + margin, False)))
        overlap = self.seeds([stage_item("s1", ("book-a", 100, 110)),
                              stage_item("s1", ("book-a", 105, 120))])
        self.assertEqual(overlap.ranges["book-a"], ((100 - margin, 120 + margin, False),))

    def test_coarse_marks_segments_shared_by_many_remaining_items(self) -> None:
        shared = [stage_item("s1", ("book-a", 50, 50)) for _ in range(plan.COARSE_SHARE_MIN)]
        shared.append(stage_item("s1", ("book-a", 300, 300)))
        result = self.seeds(shared)
        margin = plan.PAGE_MARGIN
        self.assertEqual(result.ranges["book-a"], (
            (50 - margin, 50 + margin, True), (300 - margin, 300 + margin, False)))
        too_few = [stage_item("s1", ("book-a", 50, 50)) for _ in range(plan.COARSE_SHARE_MIN - 1)]
        self.assertFalse(self.seeds(too_few).ranges["book-a"][0].coarse)
        # items with nothing remaining do not count towards sharing
        finished = too_few + [stage_item("s1", ("book-a", 50, 50), remaining=0)]
        self.assertFalse(self.seeds(finished).ranges["book-a"][0].coarse)

    def test_a_merged_segment_is_coarse_only_if_every_part_is(self) -> None:
        margin = plan.PAGE_MARGIN
        near = 100 + 2 * margin + 1
        crowd = plan.COARSE_SHARE_MIN
        both = ([stage_item("s1", ("book-a", 100, 100)) for _ in range(crowd)]
                + [stage_item("s1", ("book-a", near, near)) for _ in range(crowd)])
        mixed = ([stage_item("s1", ("book-b", 100, 100)) for _ in range(crowd)]
                 + [stage_item("s1", ("book-b", near, near))])
        result = self.seeds(both + mixed)
        self.assertEqual(len(result.ranges["book-a"]), 1)
        self.assertTrue(result.ranges["book-a"][0].coarse)
        self.assertEqual(len(result.ranges["book-b"]), 1)
        self.assertFalse(result.ranges["book-b"][0].coarse)

    def test_cap_truncates_per_subject_and_never_empties_a_subject(self) -> None:
        with patch.object(plan, "PAGE_MARGIN", 1), patch.object(plan, "SEED_PAGES_PER_SUBJECT", 5):
            result = self.seeds([
                stage_item("s1", ("book-a", 50, 50)),        # padded 49-51: three pages
                stage_item("s1", ("book-a", 100, 100)),      # 99-101: only two fit
                stage_item("s1", ("book-a", 200, 200)),      # nothing left
                stage_item("s2", ("book-b", 10, 30)),        # 9-31 alone exceeds the cap
                stage_item("s3", ("book-b", 300, 300)),      # a later subject is unaffected
            ])
        self.assertEqual(result.ranges["book-a"], ((49, 51, False), (99, 100, False)))
        self.assertEqual(result.ranges["book-b"], ((9, 13, False), (299, 301, False)))
        self.assertEqual(result.truncated, (
            ("book-a", 101, 101), ("book-a", 199, 201), ("book-b", 14, 31)))
        self.assertEqual(set(result.subject_resources), {"s1", "s2", "s3"})

    def test_no_pages_citations_gives_an_empty_plan(self) -> None:
        result = self.seeds([stage_item("s1", ("book-a", "quote"))])
        self.assertEqual((dict(result.ranges), result.skipped, result.truncated), ({}, (), ()))

    def test_interval_starting_beyond_the_pdf_is_reported_not_fatal(self) -> None:
        margin = plan.PAGE_MARGIN
        beyond = (self.PAGE_COUNT + 1, self.PAGE_COUNT + 5)
        result = self.seeds([
            stage_item("s1", ("book-a", *beyond)),
            stage_item("s1", ("book-a", 100, 100)),
            stage_item("s2", ("book-b", self.PAGE_COUNT, self.PAGE_COUNT + 4)),
        ])
        self.assertEqual(result.ranges["book-a"], ((100 - margin, 100 + margin, False),))
        self.assertEqual(result.ranges["book-b"],
                         ((self.PAGE_COUNT - margin, self.PAGE_COUNT, False),))
        self.assertEqual(result.truncated, (("book-a", *beyond),))
        self.assertEqual(result.skipped, ())

    def test_malformed_packages_are_contract_errors(self) -> None:
        good = input_package([stage_item("s1", ("book-a", 5, 6))],
                             [pdf_material("book-a", self.PAGE_COUNT)])
        bad_interval = input_package([stage_item("s1", ("book-a", 6, 5))],
                                     [pdf_material("book-a", self.PAGE_COUNT)])
        for label, package in {
            "not a mapping": ["x"], "no context": {"kind": "x"},
            "stage items not a list": {"context": {"stage_items": None, "materials": []}},
            "bad interval": bad_interval,
        }.items():
            with self.subTest(label):
                with self.assertRaises(ContractError):
                    seed_ranges(package)
        seed_ranges(good)


# ---------------------------------------------------------------- formatting and citations

class CitationTests(unittest.TestCase):
    def test_format_pages_header_and_separation(self) -> None:
        pages = [PageText(BOOK, 3, METHOD_TEXT_LAYER, "first body", None, None),
                 PageText(BOOK, 8, METHOD_OCR, "second body", 0.9, "e")]
        header = "=== textbook-a PDF 第 {} 页（引用用此页序，不是书内印刷页码）==="
        self.assertEqual(
            format_pages(pages),
            header.format(3) + "\nfirst body\n\n" + header.format(8) + "\nsecond body")
        self.assertEqual(format_pages([]), "")

    def test_pages_cover(self) -> None:
        def pages(resource_id: str, start: int, end: int) -> dict:
            return {"resource_id": resource_id,
                    "locator": {"type": "pages", "start": start, "end": end}}

        done = {BOOK: {4, 5, 6}, OTHER_BOOK: set()}
        self.assertEqual(pages_cover([pages(BOOK, 4, 6), pages(BOOK, 5, 5)], done), ())
        partial = pages_cover([pages(BOOK, 5, 7), pages(BOOK, 5, 7)], done)
        self.assertEqual(len(partial), 1)
        self.assertIn(BOOK, partial[0])
        self.assertEqual(len(pages_cover([pages(BOOK, 1, 2)], done)), 1)
        self.assertEqual(len(pages_cover([pages(OTHER_BOOK, 1, 1)], done)), 1)
        quote = {"resource_id": BOOK, "locator": {"type": "quote", "quote": "q"}}
        self.assertEqual(pages_cover([quote], done), ())
        # a pages citation of a book that was never read is not covered
        self.assertEqual(len(pages_cover([pages("not-ours", 1, 9)], done)), 1)
        self.assertIn("not-ours", pages_cover([pages("not-ours", 1, 9)], done)[0])
        with self.assertRaises(ContractError):
            pages_cover([{"resource_id": BOOK}], done)


# ---------------------------------------------------------------- CLI

class CliTests(TextbookCase):
    def test_subcommand_is_registered(self) -> None:
        from ky.__main__ import SUBCOMMANDS

        self.assertIs(SUBCOMMANDS["textbook-text"][0], textbook_text_main)

    def test_ensure_report_and_show(self) -> None:
        self.add_book(BOOK, MIXED_PAGES)
        with patch("ky.textbook_text.reader.RapidOcrEngine", FakeEngine), \
                patch("ky.textbook_text.reader.pdfium_renderer", lambda: fake_renderer):
            code, out, _err = self.run_cli(
                "ensure", "--resource", BOOK, "--pages", "1-3", "--pages", "5")
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["resource_id"], BOOK)
        self.assertEqual(report["requested"], ["1-3", "5-5"])
        self.assertEqual(report["done"], [1, 2, 3, 5])
        self.assertEqual((report["missing"], report["failures"], report["warnings"]), ([], [], []))
        self.assertEqual(report["ocr_pages"], [2])
        self.assertEqual(report["text_layer_pages"], [1, 3, 5])
        self.assertIn("seconds", report)
        code, shown, err = self.run_cli("show", "--resource", BOOK, "--pages", "1-2")
        self.assertEqual(code, 0)
        self.assertIn("=== textbook-a PDF 第 1 页", shown)
        self.assertIn("ocr text page 2", shown)
        self.assertEqual(err, "")

    def test_show_never_recognises_and_lists_missing_pages_on_stderr(self) -> None:
        self.add_book(BOOK, SCAN_PAGES)
        engine_factory = MagicMock(side_effect=AssertionError("must not recognise"))
        with patch("ky.textbook_text.reader.RapidOcrEngine", engine_factory):
            code, shown, err = self.run_cli("show", "--resource", BOOK, "--pages", "1-2")
        self.assertEqual(code, 4)
        self.assertEqual(shown.strip(), "")
        self.assertIn("1-2", err)
        engine_factory.assert_not_called()

    def test_failed_page_exits_four(self) -> None:
        self.add_book(BOOK, SCAN_PAGES)
        with patch("ky.textbook_text.reader.RapidOcrEngine",
                   lambda: FakeEngine(fail_pages={1})), \
                patch("ky.textbook_text.reader.pdfium_renderer", lambda: fake_renderer):
            code, out, _err = self.run_cli("ensure", "--resource", BOOK, "--pages", "1-2")
        self.assertEqual(code, 4)
        payload = json.loads(out)
        self.assertEqual(payload["missing"], [1])
        self.assertEqual(payload["failures"][0]["page"], 1)

    def test_contract_errors_exit_two_without_paths_or_text(self) -> None:
        self.add_book(BOOK, TEXT_PAGES)
        for args in (["ensure", "--resource", BOOK, "--pages", "5-3"],
                     ["ensure", "--resource", "no-such-book", "--pages", "1"],
                     ["ensure", "--resource", BOOK, "--pages", "1", "--max-seconds", "0"],
                     ["ensure", "--resource", "a/b", "--pages", "1"],
                     ["ensure", "--resource", BOOK, "--pages", "x"]):
            with self.subTest(args=args):
                code, out, err = self.run_cli(*args)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertNotIn(str(self.root), err)
                self.assertNotIn(LONG_TEXT, err)

    def test_missing_ocr_libraries_exit_two_naming_pages_and_install(self) -> None:
        self.add_book(BOOK, SCAN_PAGES)
        with patch.dict(sys.modules, NO_OCR_LIBRARIES):
            code, _out, err = self.run_cli("ensure", "--resource", BOOK, "--pages", "2-3")
        self.assertEqual(code, 2)
        self.assertIn("2-3", err)
        self.assertIn("pip install", err)
        self.assertNotIn(str(self.root), err)

    def test_outline_and_search(self) -> None:
        self.add_book(BOOK, SearchTests.PAGES, [("Chapter", 0, [])])
        code, out, _err = self.run_cli("outline", "--resource", BOOK)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["entries"],
                         [{"title": "Chapter", "page": 1, "depth": 0}])
        code, out, _err = self.run_cli(
            "search", "--resource", BOOK, "--phrase", "alpha", "--phrase", "中文词")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["matches"], {"alpha": [1, 4], "中文词": [3]})

    def test_seed_prints_one_json_line_even_without_page_citations(self) -> None:
        package = input_package([stage_item("s1", ("book-a", "quote"))],
                                [pdf_material("book-a", 50)])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "input.json"
            path.write_text(json.dumps(package), encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = textbook_text_main(["seed", "--from-input", str(path)])
            self.assertEqual(code, 0)
            self.assertEqual(len(out.getvalue().strip().splitlines()), 1)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["ranges"], {})
            package["context"]["stage_items"] = [stage_item("s1", ("book-a", 10, 12))]
            path.write_text(json.dumps(package), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(textbook_text_main(["seed", "--from-input", str(path)]), 0)
            margin = plan.PAGE_MARGIN
            self.assertEqual(json.loads(out.getvalue())["ranges"],
                             {"book-a": [[10 - margin, 12 + margin, False]]})
            path.write_text("{broken", encoding="utf-8")
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                self.assertEqual(textbook_text_main(["seed", "--from-input", str(path)]), 2)


class CliLockTests(LockHolderCase):
    def test_lock_wait_timeout_exits_three(self) -> None:
        self.add_book(BOOK, SCAN_PAGES)
        self.hold(20)
        with patch.object(cache_module, "LOCK_WAIT_SECONDS", 0.5):
            code, out, err = self.run_cli("ensure", "--resource", BOOK, "--pages", "1")
        self.assertEqual(code, 3)
        self.assertEqual(out, "")
        self.assertNotIn(str(self.root), err)


# ---------------------------------------------------------------- optional integration

@unittest.skipUnless(os.environ.get("KY_TEXTBOOK_OCR_INTEGRATION") == "1",
                     "set KY_TEXTBOOK_OCR_INTEGRATION=1 with rapidocr-onnxruntime installed")
class RealEngineIntegrationTests(unittest.TestCase):
    def test_known_text_is_recognised(self) -> None:
        from PIL import Image, ImageDraw, ImageFont

        from ky.textbook_text.ocr import RapidOcrEngine

        image = Image.new("RGB", (900, 200), "white")
        ImageDraw.Draw(image).text((20, 40), "HELLO TEXTBOOK", fill="black",
                                   font=ImageFont.load_default(size=72))
        engine = RapidOcrEngine()
        lines = engine.recognize(image)
        joined = "".join(text for text, _score in lines).replace(" ", "").upper()
        self.assertIn("TEXTBOOK", joined)
        self.assertTrue(engine.name.startswith("rapidocr-onnxruntime "))


if __name__ == "__main__":
    unittest.main()
