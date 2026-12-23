"""M49 table-of-contents parser; see contracts/textbook_toc.md ("解析规则").

Pure functions: page texts in, :class:`ParseResult` out. OCR spreads one contents line over
several lines (number, title, page), sometimes glues number and title, sometimes loses the page,
so every line is classified (page / inline entry / chapter / section / sub-entry / title) and a
small state machine joins the parts. An inline entry (title, leaders and page on one line) and a
sub-entry line (``一、映射（1）二、函数（3）``, ignored) came with M49-B.

The machine only ever looks at the *current* entry (the last one created): attaching a line to
an older entry could give an entry the wrong page, and the monotonic check cannot catch that.
Nothing is guessed: an entry without a page or title is ``unresolved``, a line that fits
nowhere is ``dropped``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from .model import (
    REASON_MISSING_PAGE, REASON_MISSING_TITLE, REASON_NON_MONOTONIC, REASON_ORPHAN_PAGE,
    REASON_ORPHAN_TITLE, ParsedEntry, ParseIssue, ParseResult,
)

# Entries per page below which a contents layout is probably not the supported one-column,
# one-line-per-entry kind; used to recognise contents pages and to judge a whole parse.
TOC_MIN_ENTRIES_PER_PAGE = 6

# Dots, ellipses and middle dots that leader lines and OCR put around a page number.
_LEADERS = ".．…·•・‧。"
# Inline entry (M49-B): head, a leader run of at least 3 leader characters (whitespace may sit
# between them; fewer would make ``标题 5`` an entry), then a 1-4 digit page at the end of the
# same line. The page may touch the leaders (``…52``). The head is lazy, so it ends where the
# leader run starts.
_INLINE_ENTRY = re.compile(
    rf"^(.+?)\s*[{_LEADERS}](?:\s*[{_LEADERS}]){{2,}}\s*(\d{{1,4}})$"
)
# Page line: only leaders / spaces around one 1-4 digit number (``..42``, ``.13``, ``407``,
# the contents page's own ``·3·``). Two digit groups such as ``1.1`` never match. The edges are
# captured: leaders on both sides mark the contents page's own number (see ``_Machine.feed``).
_PAGE_LINE = re.compile(rf"^([{_LEADERS}\s]*)(\d{{1,4}})([{_LEADERS}\s]*)$")
# Chapter line: ``第二章`` plus a title that may be empty (it is then on the next line).
_CHAPTER_LINE = re.compile(r"^(第\s*[一二三四五六七八九十百零〇两\d]+\s*章)\s*(.*)$")
# Section line: ``1.1`` or ``1.1.1`` (depth = number of dots), title glued on or on the next line.
_SECTION_LINE = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){1,2})(?!\d)\s*(.*)$")
# Chinese-numbered section line (M49-B): ``第一节`` plus a title that may be empty. The ordinal
# is 1-3 non-space characters, not just Chinese numerals, because OCR reads "四" / "八" as
# ``K`` / ``/V``. Lazy, so the first ``节`` closes the number.
_CN_SECTION_LINE = re.compile(r"^(第\s*\S{1,3}?\s*节)\s*(.*)$")
# Sub-entry line (M49-B): ``一、映射（1）二、函数（3）``. Only a bracketed 1-4 digit page marks it;
# such a line is known extra information that this version ignores.
_SUBROW_PAGE = re.compile(r"[（(]\d{1,4}[）)]")
# Characters trimmed from both ends of a title: leaders and the punctuation OCR adds after it.
_TITLE_EDGE = "，。、,.；;：:　 \t·…•．"
# A whole line equal to one of these (spacing and case ignored) is the heading of the contents
# itself. Never a substring test: body text and prefaces are full of words such as "文件目录".
_MARKER_LINES = frozenset({"目录", "contents"})


@dataclass
class _Draft:
    """An entry under construction (the state machine's only mutable thing)."""

    number: str | None
    title: str | None
    depth: int
    printed: int | None = None


def _clean_title(text: str) -> str | None:
    cleaned = text.strip(_TITLE_EDGE)
    return cleaned if any(char.isalpha() for char in cleaned) else None


def _lines(page_texts: Sequence[str]) -> list[str]:
    lines: list[str] = []
    for text in page_texts:
        # Lines are never merged: the line type, not the line break, carries the structure.
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            stripped = line.strip()
            if stripped:
                lines.append(stripped)
    return lines


def is_marker_line(line: str) -> bool:
    """The contents heading ("目录", "目 录", "CONTENTS"); it is no entry and marks a page."""
    # ``split`` drops every kind of whitespace, so "目 录" and "目　录" match too.
    return "".join(line.split()).casefold() in _MARKER_LINES


def _page_line(line: str) -> tuple[int, bool] | None:
    """``(number, framed)`` of a page line, ``None`` for any other line.

    ``framed`` is true when leaders stand on both sides (``·3·``). A leader line puts its dots
    in front of the page number only, so a framed number is the contents page's own number and
    must never become an entry's page, even when the last entry lost its page.
    """
    match = _PAGE_LINE.match(line)
    if match is None:
        return None
    framed = bool(match.group(1).strip()) and bool(match.group(3).strip())
    return int(match.group(2)), framed


def _numbered_draft(text: str) -> _Draft | None:
    """A chapter or section entry started by ``text`` (title may be empty), else ``None``."""
    chapter = _CHAPTER_LINE.match(text)
    if chapter is not None:
        number = re.sub(r"\s+", "", chapter.group(1))
        return _Draft(number, _clean_title(chapter.group(2)), 0)
    cn_section = _CN_SECTION_LINE.match(text)
    if cn_section is not None:
        number = re.sub(r"\s+", "", cn_section.group(1))
        return _Draft(number, _clean_title(cn_section.group(2)), 1)
    section = _SECTION_LINE.match(text)
    if section is not None:
        depth = section.group(1).count(".")
        return _Draft(section.group(1), _clean_title(section.group(2)), depth)
    return None


def _inline_draft(line: str) -> _Draft | None:
    """Complete entry from a title-leaders-page line; ``None`` if the head is only symbols."""
    match = _INLINE_ENTRY.match(line)
    if match is None:
        return None
    head = match.group(1)
    draft = _numbered_draft(head)
    if draft is None:
        title = _clean_title(head)
        if title is None:
            return None
        draft = _Draft(None, title, 0)
    draft.printed = int(match.group(2))
    return draft


class _Machine:
    """Feeds lines one by one; ``drafts`` and ``dropped`` are the result."""

    def __init__(self) -> None:
        self.drafts: list[_Draft] = []
        self.dropped: list[ParseIssue] = []

    @property
    def current(self) -> _Draft | None:
        return self.drafts[-1] if self.drafts else None

    def feed(self, line: str) -> None:
        if is_marker_line(line):
            return
        page_line = _page_line(line)
        if page_line is not None:
            self._page(*page_line)
            return
        draft = _inline_draft(line)
        if draft is not None:
            self.drafts.append(draft)
            return
        draft = _numbered_draft(line)
        if draft is not None:
            self.drafts.append(draft)
            return
        if _SUBROW_PAGE.search(line) and not self._awaits_title():
            # Neither dropped nor attached: counting it as junk would push a good contents
            # over UNUSABLE_RATIO. While a numbered entry waits for its title the line is that
            # title (``1.1`` / ``函数的极限（1）`` / ``..5``), so the old rules apply.
            return
        title = _clean_title(line)
        if title is not None:
            self._title(title)

    def _awaits_title(self) -> bool:
        current = self.current
        return current is not None and current.number is not None and current.title is None

    def _page(self, page: int, framed: bool) -> None:
        current = self.current
        if current is not None and current.printed is None and not framed:
            current.printed = page
            return
        self.dropped.append(ParseIssue(None, None, page, REASON_ORPHAN_PAGE))

    def _title(self, title: str) -> None:
        current = self.current
        if current is not None and current.number is not None and current.title is None:
            current.title = title
        elif current is None or current.printed is not None:
            # A complete entry (or none yet): a numberless line such as an exercises heading.
            self.drafts.append(_Draft(None, title, 0))
        else:
            self.dropped.append(ParseIssue(None, title, None, REASON_ORPHAN_TITLE))


def _split_drafts(
    drafts: Sequence[_Draft],
) -> tuple[list[ParsedEntry], list[ParseIssue]]:
    entries: list[ParsedEntry] = []
    unresolved: list[ParseIssue] = []
    for draft in drafts:
        if draft.title is not None and draft.printed is not None:
            entries.append(ParsedEntry(draft.number, draft.title, draft.printed, draft.depth))
            continue
        reason = REASON_MISSING_PAGE if draft.printed is None else REASON_MISSING_TITLE
        unresolved.append(ParseIssue(draft.number, draft.title, draft.printed, reason))
    return entries, unresolved


def _longest_non_decreasing(pages: Sequence[int]) -> set[int]:
    """Indexes of a longest non-decreasing run; on ties the earlier entries are kept.

    OCR usually loses digits (``42`` read as ``4``), so the smaller of two conflicting numbers is
    the suspect one: preferring earlier predecessors and the earliest end keeps the larger.
    """
    length = [1] * len(pages)
    previous = [-1] * len(pages)
    for index, page in enumerate(pages):
        for before in range(index):
            if pages[before] <= page and length[before] + 1 > length[index]:
                length[index] = length[before] + 1
                previous[index] = before
    if not pages:
        return set()
    end = max(range(len(pages)), key=lambda index: (length[index], -index))
    kept: set[int] = set()
    while end != -1:
        kept.add(end)
        end = previous[end]
    return kept


def _drop_non_monotonic(
    entries: Sequence[ParsedEntry],
) -> tuple[list[ParsedEntry], list[ParseIssue]]:
    """Printed pages must not decrease; entries outside the longest ordered run are dropped."""
    kept_indexes = _longest_non_decreasing([entry.printed_page for entry in entries])
    kept: list[ParsedEntry] = []
    dropped: list[ParseIssue] = []
    for index, entry in enumerate(entries):
        if index in kept_indexes:
            kept.append(entry)
        else:
            dropped.append(
                ParseIssue(entry.number, entry.title, entry.printed_page, REASON_NON_MONOTONIC)
            )
    return kept, dropped


def _page_key(text: str) -> int | None:
    """Printed page of the first line that carries one; ``None`` if the page has no such line.

    Only entry-bearing lines count: an inline entry or a page line. The contents page's own
    framed number (``·3·``) says nothing about the entries and is skipped.
    """
    for line in _lines([text]):
        page_line = _page_line(line)
        if page_line is not None:
            number, framed = page_line
            if not framed:
                return number
            continue
        draft = _inline_draft(line)
        if draft is not None:
            return draft.printed
    return None


def _in_printed_order(page_texts: Sequence[str]) -> list[str]:
    """Pages re-sorted by their page key, only when the keys of the input decrease anywhere.

    Scanned contents pages can be bound or scanned out of order (M49-C); the printed page
    numbers on them are the one thing that tells the true order without guessing. Ordered input
    comes back unchanged, so every layout that parsed before parses the same. A page without
    key stays right behind the page before it (it moves with that page; a leading one stays
    first); the sort is stable, so equal keys keep their relative order.
    """
    keys = [_page_key(text) for text in page_texts]
    keyed = [key for key in keys if key is not None]
    if keyed == sorted(keyed):
        return list(page_texts)
    groups: list[tuple[int, list[str]]] = []  # (key, the keyed page and the keyless ones after it)
    leading: list[str] = []
    for text, key in zip(page_texts, keys):
        if key is not None:
            groups.append((key, [text]))
        elif groups:
            groups[-1][1].append(text)
        else:
            leading.append(text)
    groups.sort(key=lambda group: group[0])
    return [*leading, *(text for _, texts in groups for text in texts)]


def parse_toc(page_texts: Sequence[str]) -> ParseResult:
    """Parse the text of the contents pages (in page order) into entries and leftovers."""
    machine = _Machine()
    for line in _lines(_in_printed_order(page_texts)):
        machine.feed(line)
    entries, unresolved = _split_drafts(machine.drafts)
    kept, non_monotonic = _drop_non_monotonic(entries)
    return ParseResult(
        entries=tuple(kept), unresolved=tuple(unresolved),
        dropped=(*machine.dropped, *non_monotonic),
    )
