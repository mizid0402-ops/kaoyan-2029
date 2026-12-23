"""M48 argument checks, page ranges and resource resolution; see contracts/textbook_text.md.

Public to the package: ``check_*`` validators (always run before any work, AGENTS.md defect 6),
``resolve_resource`` (ledger row -> opened PDF, with the fixed error order of the contract) and
the page-list helpers. Pages are PDF page numbers: 1-based, inclusive intervals.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from ky.ledger import LEDGER_SUBJECT_CATEGORIES, LedgerError, Material, load_ledger
from ky.models import ContractError
from ky.workspace import Workspace

from .errors import (
    CODE_BAD_ARGUMENT, CODE_FILE_MISSING, CODE_NOT_FOUND, CODE_NOT_PDF, CODE_NOT_USABLE,
    CODE_OUTSIDE_WORKSPACE, TextbookTextError,
)

# One call never starts more pages than this: a scanned page costs about 10 s, so the cap keeps
# a single call within the unattended 30-minute window. Callers continue in batches.
MAX_PAGES_PER_CALL = 40

# The id becomes a cache directory name. A leading or trailing dot is refused so ``..`` and the
# lock file name ``.lock`` can never be a directory (and Windows never strips a trailing dot).
_RESOURCE_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,80}")


@dataclass(frozen=True)
class Resource:
    """A usable teaching PDF, opened once per operation (AGENTS.md defect 2)."""

    resource_id: str
    path: Path
    sha256: str
    source_key: str
    page_count: int
    reader: PdfReader


def check_resource_id(resource_id: object) -> str:
    text = resource_id if isinstance(resource_id, str) else repr(resource_id)
    if (not isinstance(resource_id, str) or _RESOURCE_ID_RE.fullmatch(resource_id) is None
            or resource_id.startswith(".") or resource_id.endswith(".")):
        raise TextbookTextError(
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
        raise TextbookTextError(
            "max_seconds must be None or a positive number", resource_id, CODE_BAD_ARGUMENT,
        )
    return float(max_seconds)


def _is_page_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_ranges(ranges: object, resource_id: str) -> tuple[tuple[int, int], ...]:
    """Every interval is two integers with ``1 <= first <= last`` (the upper bound comes later)."""
    if not isinstance(ranges, (list, tuple)) or not ranges:
        raise TextbookTextError(
            "expected a non-empty list of (first, last) page intervals",
            resource_id, CODE_BAD_ARGUMENT,
        )
    checked = []
    for index, item in enumerate(ranges):
        pair_ok = isinstance(item, (list, tuple)) and len(item) == 2
        if not pair_ok or not all(_is_page_number(value) for value in item):
            raise TextbookTextError(
                f"pages[{index}] must be two integers", resource_id, CODE_BAD_ARGUMENT,
            )
        first, last = item
        if first < 1 or last < first:
            raise TextbookTextError(
                f"pages[{index}] must satisfy 1 <= first <= last", resource_id,
                CODE_BAD_ARGUMENT,
            )
        checked.append((first, last))
    return tuple(checked)


def check_within_page_count(
    ranges: Sequence[tuple[int, int]], page_count: int, resource_id: str,
) -> None:
    for _first, last in ranges:
        if last > page_count:
            raise TextbookTextError(
                f"page {last} is beyond the page count {page_count}",
                resource_id, CODE_BAD_ARGUMENT,
            )


def expand_pages(ranges: Sequence[tuple[int, int]]) -> tuple[int, ...]:
    """All pages in the order given, each once (the order decides what over_limit cuts)."""
    seen: set[int] = set()
    ordered: list[int] = []
    for first, last in ranges:
        for page in range(first, last + 1):
            if page not in seen:
                seen.add(page)
                ordered.append(page)
    return tuple(ordered)


def split_over_limit(pages: Sequence[int]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """``(pages to process, pages beyond MAX_PAGES_PER_CALL)``, both in the order given."""
    return tuple(pages[:MAX_PAGES_PER_CALL]), tuple(pages[MAX_PAGES_PER_CALL:])


def describe_pages(pages: Sequence[int]) -> str:
    """``12, 15-18`` style text for error messages (page numbers only)."""
    parts: list[str] = []
    ordered = sorted(set(pages))
    index = 0
    while index < len(ordered):
        end = index
        while end + 1 < len(ordered) and ordered[end + 1] == ordered[end] + 1:
            end += 1
        start_page, end_page = ordered[index], ordered[end]
        parts.append(str(start_page) if start_page == end_page else f"{start_page}-{end_page}")
        index = end + 1
    return ", ".join(parts)


def _load_materials(workspace: Workspace) -> tuple[Material, ...]:
    # The ledger accepts only registered subjects plus its own category ids (e.g. "general");
    # any other subject id in a row would make the whole ledger invalid, so the allowed set
    # is exactly the registry's subjects plus those categories, as in M36's material catalog.
    try:
        return load_ledger(
            workspace.require("reference.ledger"),
            subject_ids=frozenset(workspace.subjects) | LEDGER_SUBJECT_CATEGORIES,
        )
    except LedgerError as exc:
        raise ContractError(str(exc), "reference.ledger") from exc


def _material_file(workspace: Workspace, material: Material) -> tuple[Path, str]:
    """The PDF file path and its ``source_key``; errors follow the contract's fixed order."""
    resource_id = material.resource_id
    path = workspace.root / str(material.storage.path)
    try:
        path.resolve().relative_to(workspace.root.resolve())
    except (ValueError, OSError, RuntimeError) as exc:
        raise TextbookTextError(
            "file resolves outside the workspace", resource_id, CODE_OUTSIDE_WORKSPACE,
        ) from exc
    try:
        info = path.stat()
    except OSError as exc:
        raise TextbookTextError("file is missing", resource_id, CODE_FILE_MISSING) from exc
    if not path.is_file():
        raise TextbookTextError("file is missing", resource_id, CODE_FILE_MISSING)
    if path.suffix.lower() != ".pdf":
        raise TextbookTextError("file is not a PDF", resource_id, CODE_NOT_PDF)
    # One stat, no re-hash: a restored backup changes the mtime and is simply re-recognised.
    return path, f"{material.storage.sha256}-{info.st_size}-{info.st_mtime_ns}"


def resolve_resource(workspace: Workspace, resource_id: str) -> Resource:
    """Ledger lookup then file checks: not found, not usable, then file problems (in order)."""
    materials = _load_materials(workspace)
    material = next((row for row in materials if row.resource_id == resource_id), None)
    if material is None:
        raise TextbookTextError("resource not found in the ledger", resource_id, CODE_NOT_FOUND)
    if not material.may_be_structured():
        raise TextbookTextError(
            "resource is not usable (not a local file, no sha256, or rights do not allow it)",
            resource_id, CODE_NOT_USABLE,
        )
    path, source_key = _material_file(workspace, material)
    try:
        reader = PdfReader(path)
        page_count = len(reader.pages)
    except (OSError, ValueError, PyPdfError) as exc:
        raise TextbookTextError(
            f"file cannot be read as a PDF ({type(exc).__name__})", resource_id, CODE_NOT_PDF,
        ) from exc
    return Resource(
        resource_id=resource_id, path=path, sha256=str(material.storage.sha256),
        source_key=source_key, page_count=page_count, reader=reader,
    )
