"""M49 data types shared by the textbook-toc modules; see contracts/textbook_toc.md.

Plain frozen dataclasses only: no behaviour lives here, so any module can import them without
creating a cycle. The constants name the closed sets of statuses and issue reasons that the
contract promises.
"""

from __future__ import annotations

from dataclasses import dataclass

from ky.textbook_text import OutlineEntry

STATUS_VERIFIED = "verified"
STATUS_UNVERIFIED = "unverified"
STATUS_NO_TOC = "no_toc"
STATUS_INCOMPLETE = "incomplete"

# Why a parsed item did not become an entry. ``unresolved``: the item was recognised but lacks
# a part (the page is never guessed). ``dropped``: the line or entry cannot be trusted.
REASON_MISSING_PAGE = "missing_page"
REASON_MISSING_TITLE = "missing_title"
REASON_NON_MONOTONIC = "non_monotonic"
REASON_ORPHAN_PAGE = "orphan_page"
REASON_ORPHAN_TITLE = "orphan_title"
REASON_OUT_OF_RANGE = "out_of_range"


@dataclass(frozen=True)
class ParsedEntry:
    """One complete table-of-contents line: ``printed_page`` is the number printed in the book.

    ``number`` is the section or chapter number text (``None`` for ``习题`` style lines);
    ``title`` has no number in it; ``depth`` is 0 for chapters and unnumbered lines.
    """

    number: str | None
    title: str
    printed_page: int
    depth: int

    def display_title(self) -> str:
        """Number and title as one text, the form handed out in :class:`OutlineEntry`."""
        return f"{self.number} {self.title}" if self.number else self.title


@dataclass(frozen=True)
class ParseIssue:
    """A parsed item that is not an entry; any field may be ``None`` when it was never seen."""

    number: str | None
    title: str | None
    printed_page: int | None
    reason: str


@dataclass(frozen=True)
class ParseResult:
    entries: tuple[ParsedEntry, ...]
    unresolved: tuple[ParseIssue, ...]
    dropped: tuple[ParseIssue, ...]


@dataclass(frozen=True)
class Check:
    """One sampled entry: the PDF page looked at, the similarity found and the verdict."""

    title: str
    page: int
    similarity: float
    passed: bool


@dataclass(frozen=True)
class TocIndex:
    """The stored index of one resource; ``entries`` carry PDF pages (``printed_pages`` parallel).

    ``offset`` is ``None`` when no offset passed the sampling; ``entries`` is then empty, because
    a PDF page cannot be given without a verified offset.
    """

    resource_id: str
    source_key: str
    toc_pages: tuple[int, int]
    offset: int | None
    entries: tuple[OutlineEntry, ...]
    printed_pages: tuple[int, ...]
    verified: bool
    checks: tuple[Check, ...]
    unresolved: tuple[ParseIssue, ...]
    dropped: tuple[ParseIssue, ...]
    built_at: str


@dataclass(frozen=True)
class TocBuildResult:
    """``index`` is ``None`` for ``no_toc`` and ``incomplete`` (nothing is written then)."""

    index: TocIndex | None
    status: str
    notes: tuple[str, ...]
