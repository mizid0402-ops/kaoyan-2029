"""M48 data types shared by the textbook-text modules; see contracts/textbook_text.md.

Plain frozen dataclasses only: no behaviour lives here, so any module can import them without
creating a cycle. The constants name the closed sets of ``method``, failure reasons and
warning prefixes that the contract promises.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, NamedTuple

METHOD_TEXT_LAYER = "text_layer"
METHOD_OCR = "ocr"

FAILURE_OVER_LIMIT = "over_limit"
FAILURE_TEXT_LAYER = "text_layer_failed"
FAILURE_OCR = "ocr_failed"
FAILURE_CACHE_WRITE = "cache_write_failed"

WARNING_CACHE_CORRUPT = "cache_corrupt"


@dataclass(frozen=True)
class PageText:
    """One page's text. ``confidence`` and ``engine`` are ``None`` for text-layer pages."""

    resource_id: str
    page: int
    method: str
    text: str
    confidence: float | None
    engine: str | None


@dataclass(frozen=True)
class PageFailure:
    """Why a page is missing. ``detail`` is an exception type name, never textbook text."""

    page: int
    reason: str
    detail: str = ""


@dataclass(frozen=True)
class PageResult:
    """Outcome of one read: finished pages, unfinished pages, and why."""

    pages: tuple[PageText, ...]
    missing: tuple[int, ...]
    failures: tuple[PageFailure, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class OutlineEntry:
    """One usable bookmark: ``page`` is the 1-based PDF page, ``depth`` starts at 0."""

    title: str
    page: int
    depth: int


class SeedRange(NamedTuple):
    """A page interval (1-based, inclusive); ``coarse`` marks a chapter-head pointer."""

    first: int
    last: int
    coarse: bool


@dataclass(frozen=True)
class SeedPlan:
    """Seed page intervals derived from one M36 input package (see ``plan.seed_ranges``)."""

    ranges: Mapping[str, tuple[SeedRange, ...]]
    skipped: tuple[str, ...]
    truncated: tuple[tuple[str, int, int], ...]
    subject_resources: Mapping[str, tuple[str, ...]]
