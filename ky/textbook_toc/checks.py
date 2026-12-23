"""M49 argument checks; see contracts/textbook_toc.md ("参数校验").

Every public port runs these before any work (AGENTS.md defect 6), so a bad value is a
resource-id-carrying :class:`TextbookTocError`, never a ``TypeError``. The checks mirror M48's.
"""

from __future__ import annotations

import math
import re

from .errors import CODE_BAD_ARGUMENT, TextbookTocError

# A table of contents longer than this is not a contents list but a misjudged range; the cap also
# bounds how many scanned pages one build may have to recognise.
TOC_PAGES_MAX = 20
# Printed page numbers are never more than a front-matter's length away from the PDF order;
# anything larger is a typing mistake rather than a real offset.
OFFSET_LIMIT = 60

# The id becomes the index file name. A leading or trailing dot is refused so ``..`` and
# the lock file name ``.lock`` can never be an index name (same rule as M48).
_RESOURCE_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,80}")


def _is_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_resource_id(resource_id: object) -> str:
    text = resource_id if isinstance(resource_id, str) else repr(resource_id)
    if (not isinstance(resource_id, str) or _RESOURCE_ID_RE.fullmatch(resource_id) is None
            or resource_id.startswith(".") or resource_id.endswith(".")):
        raise TextbookTocError(
            "resource id must match [A-Za-z0-9._-]{1,80} without a leading or trailing dot",
            text[:80], CODE_BAD_ARGUMENT,
        )
    return resource_id


def check_max_seconds(max_seconds: object, resource_id: str) -> float | None:
    if max_seconds is None:
        return None
    valid = (isinstance(max_seconds, (int, float)) and not isinstance(max_seconds, bool)
             and math.isfinite(max_seconds) and max_seconds > 0)
    if not valid:
        raise TextbookTocError(
            "max_seconds must be None or a positive number", resource_id, CODE_BAD_ARGUMENT,
        )
    return float(max_seconds)


def check_source(source: object, resource_id: str) -> None:
    if source is not None and not callable(source):
        raise TextbookTocError(
            "source must be None or a callable (first, last, max_seconds)", resource_id,
            CODE_BAD_ARGUMENT,
        )


def check_toc_pages(toc_pages: object, resource_id: str) -> tuple[int, int] | None:
    """``None`` or two integers with ``1 <= first <= last`` and at most ``TOC_PAGES_MAX`` pages."""
    if toc_pages is None:
        return None
    pair_ok = isinstance(toc_pages, (list, tuple)) and len(toc_pages) == 2
    if not pair_ok or not all(_is_integer(value) for value in toc_pages):
        raise TextbookTocError(
            "toc_pages must be None or two integers (first, last)", resource_id,
            CODE_BAD_ARGUMENT,
        )
    first, last = toc_pages
    if first < 1 or last < first:
        raise TextbookTocError(
            "toc_pages must satisfy 1 <= first <= last", resource_id, CODE_BAD_ARGUMENT,
        )
    if last - first + 1 > TOC_PAGES_MAX:
        raise TextbookTocError(
            f"toc_pages spans more than {TOC_PAGES_MAX} pages", resource_id, CODE_BAD_ARGUMENT,
        )
    return first, last


def check_toc_pages_within(toc_pages: tuple[int, int], page_count: int, resource_id: str) -> None:
    if toc_pages[1] > page_count:
        raise TextbookTocError(
            f"page {toc_pages[1]} is beyond the page count {page_count}", resource_id,
            CODE_BAD_ARGUMENT,
        )


def check_offset(offset: object, resource_id: str) -> int | None:
    if offset is None:
        return None
    if not _is_integer(offset) or abs(offset) > OFFSET_LIMIT:
        raise TextbookTocError(
            f"offset must be None or an integer within +-{OFFSET_LIMIT}", resource_id,
            CODE_BAD_ARGUMENT,
        )
    return offset
