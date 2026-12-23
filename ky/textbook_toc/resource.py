"""M49 resource resolution; see contracts/textbook_toc.md ("参数校验" and "索引文件").

M48 does not publish its resource resolution, so M49 resolves the ledger row itself with the same
rules and the same fixed error order (not found, not usable, then file problems), reading only
public ports (``ky.ledger``, ``ky.workspace``). Recorded in the contract: a public resource-info
port in M48 would replace this copy.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from ky.ledger import LEDGER_SUBJECT_CATEGORIES, LedgerError, Material, load_ledger
from ky.models import ContractError
from ky.workspace import Workspace

from .errors import (
    CODE_FILE_MISSING, CODE_NOT_FOUND, CODE_NOT_PDF, CODE_NOT_USABLE, CODE_OUTSIDE_WORKSPACE,
    TextbookTocError,
)


@dataclass(frozen=True)
class Resource:
    """A usable teaching PDF: its page count and the key its index is valid for."""

    resource_id: str
    source_key: str
    page_count: int


def _load_materials(workspace: Workspace) -> tuple[Material, ...]:
    # The ledger accepts only registered subjects plus its own category ids; any other subject id
    # in a row would make the whole ledger invalid (same allowed set as M36 and M48).
    try:
        return load_ledger(
            workspace.require("reference.ledger"),
            subject_ids=frozenset(workspace.subjects) | LEDGER_SUBJECT_CATEGORIES,
        )
    except LedgerError as exc:
        raise ContractError(str(exc), "reference.ledger") from exc


def _source_key(workspace: Workspace, material: Material) -> tuple[Path, str]:
    """The PDF path and ``<ledger sha256>-<size>-<mtime_ns>`` (one stat, no re-hash, as M48)."""
    resource_id = material.resource_id
    path = workspace.root / str(material.storage.path)
    try:
        path.resolve().relative_to(workspace.root.resolve())
    except (ValueError, OSError, RuntimeError) as exc:
        raise TextbookTocError(
            "file resolves outside the workspace", resource_id, CODE_OUTSIDE_WORKSPACE,
        ) from exc
    try:
        info = path.stat()
    except OSError as exc:
        raise TextbookTocError("file is missing", resource_id, CODE_FILE_MISSING) from exc
    if not path.is_file():
        raise TextbookTocError("file is missing", resource_id, CODE_FILE_MISSING)
    if path.suffix.lower() != ".pdf":
        raise TextbookTocError("file is not a PDF", resource_id, CODE_NOT_PDF)
    return path, f"{material.storage.sha256}-{info.st_size}-{info.st_mtime_ns}"


def resolve_resource(workspace: Workspace, resource_id: str) -> Resource:
    materials = _load_materials(workspace)
    material = next((row for row in materials if row.resource_id == resource_id), None)
    if material is None:
        raise TextbookTocError("resource not found in the ledger", resource_id, CODE_NOT_FOUND)
    if not material.may_be_structured():
        raise TextbookTocError(
            "resource is not usable (not a local file, no sha256, or rights do not allow it)",
            resource_id, CODE_NOT_USABLE,
        )
    path, source_key = _source_key(workspace, material)
    try:
        page_count = len(PdfReader(path).pages)
    except (OSError, ValueError, PyPdfError) as exc:
        raise TextbookTocError(
            f"file cannot be read as a PDF ({type(exc).__name__})", resource_id, CODE_NOT_PDF,
        ) from exc
    return Resource(resource_id=resource_id, source_key=source_key, page_count=page_count)
