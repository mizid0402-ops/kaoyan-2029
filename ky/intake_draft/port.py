"""M66 draft lifecycle (contracts/intake_draft.md).

Public ports: open/read draft, snapshot inputs, prepare/save/approve preview, inspect preview
state and record verification. This module does not interpret an intake kind or identity.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Iterator

from ky.models import ContractError
from ky.workspace import Workspace

from .store import (
    document_bytes,
    read_bytes,
    read_document,
    snapshot,
    write_new_files,
    write_record,
)


@dataclass(frozen=True)
class Draft:
    workspace: Workspace
    path: Path
    record: dict

    @property
    def hints(self) -> Path:
        return self.path / "hints"


@dataclass(frozen=True)
class PreparedPreview:
    preview_id: int
    path: Path


@dataclass(frozen=True)
class PreviewState:
    preview_id: int | None
    approved: bool
    reasons: tuple[str, ...] = ()
    checklist: dict | None = None
    copied_targets: frozenset[str] = frozenset()
    registry_conflict: bool = False
    registry_bytes: tuple[bytes, bytes] | None = None


class ApprovalError(ContractError):
    """The requested preview is not current or has become stale."""


def _draft_path(ws: Workspace, intake_id: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", intake_id):
        raise ContractError("无效的接入号", "intake_id")
    return ws.write_target("staging") / "intake" / intake_id


def open_draft(
    ws: Workspace, intake_id: str, *, kind: str, identity: dict, sources: dict,
    initial_files: dict[str, bytes],
) -> Draft:
    path = _draft_path(ws, intake_id)
    if path.exists():
        raise ContractError("接入号已有草稿", str(path))
    record = {
        "schema_version": 1, "intake_id": intake_id, "kind": kind, "identity": identity,
        "sources": {**sources, "confirmed_at": datetime.now(UTC).isoformat()},
        "current_preview": None, "approvals": [], "verification": None,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent, prefix=".opening-") as directory:
        temporary = Path(directory)
        write_new_files(temporary / "draft", initial_files)
        (temporary / "hints").mkdir()
        (temporary / "previews").mkdir()
        write_record(temporary / "record.json", record)
        temporary.rename(path)
    return Draft(ws, path, record)


def read_draft(ws: Workspace, intake_id: str) -> Draft:
    path = _draft_path(ws, intake_id)
    return Draft(ws, path, read_document(path / "record.json"))


def draft_inputs(draft: Draft) -> dict[str, bytes]:
    return snapshot(draft.path / "draft")


@contextmanager
def prepare_preview(draft: Draft) -> Iterator[PreparedPreview]:
    previews = draft.path / "previews"
    # An interrupted publish may have left a complete but unreferenced numbered directory.
    latest = max((int(p.name) for p in previews.iterdir() if p.name.isdecimal()), default=0)
    with TemporaryDirectory(dir=previews, prefix=".preparing-") as directory:
        prepared = PreparedPreview(latest + 1, Path(directory))
        (prepared.path / "files").mkdir()
        yield prepared


def save_preview(
    draft: Draft, prepared: PreparedPreview, *, inputs: dict[str, bytes],
    before: dict[str, bytes], registry_after: bytes, checklist: dict, summary: str,
) -> int:
    write_new_files(prepared.path / "inputs", inputs)
    write_new_files(prepared.path / "before", before)
    write_new_files(prepared.path, {
        "registry.after": registry_after, "checklist.json": document_bytes(checklist),
        "preview.md": summary.encode("utf-8"),
    })
    prepared.path.rename(draft.path / "previews" / str(prepared.preview_id))
    # Keep the last usable preview visible until every new snapshot has been written.
    write_record(draft.path / "record.json", {
        **draft.record, "current_preview": prepared.preview_id, "verification": None,
    })
    return prepared.preview_id


def _draft_changes(draft: Draft, preview: Path) -> list[str]:
    current, expected = draft_inputs(draft), snapshot(preview / "inputs")
    return [f"draft/{name}: 与预览输入不同" for name in sorted(current.keys() | expected.keys())
            if current.get(name) != expected.get(name)]


def _compare_target(draft: Draft, row: dict, approved: bool) -> tuple:
    current = read_bytes(draft.workspace.root / row["target"], missing_ok=True)
    before = read_bytes(draft.path / row["before"]) if row["before"] else None
    after = read_bytes(draft.path / row["source"])
    copied = current == after
    # After approval an exact final copy is progress. For a new file only third bytes conflict.
    accepts_copy = approved or row["operation"] == "create"
    stale = current != before and not (accepts_copy and copied)
    return copied, stale, before, after


def preview_state(draft: Draft) -> PreviewState:
    preview_id = draft.record["current_preview"]
    if preview_id is None:
        return PreviewState(None, False)
    approvals = draft.record["approvals"]
    approved = bool(approvals and approvals[-1]["preview_id"] == preview_id)
    preview = draft.path / "previews" / str(preview_id)
    checklist = read_document(preview / "checklist.json")
    reasons = _draft_changes(draft, preview)
    copied = set()
    registry_conflict = False
    registry_bytes = None
    for row in checklist["items"]:
        target = row["target"]
        matches, stale, before, after = _compare_target(draft, row, approved)
        if matches:
            copied.add(target)
        if stale:
            reasons.append(f"{target}: 正式目标与预览允许的字节不同")
        if row["operation"] == "register":
            registry_conflict = stale
            registry_bytes = (before, after)
    return PreviewState(preview_id, approved, tuple(reasons), checklist,
                        frozenset(copied), registry_conflict, registry_bytes)


def approve_preview(draft: Draft, preview_id: int) -> None:
    # Only the current integer preview number approves: None before any preview, and 1.0 / True,
    # must not be written into the approval history (Astra J2b r1 #5, r2 #5).
    if type(preview_id) is not int or draft.record["current_preview"] != preview_id:
        raise ApprovalError("只能批准当前预览", "preview_id")
    state = preview_state(draft)
    if state.reasons:
        raise ApprovalError("；".join(state.reasons), "preview_id")
    approvals = [*draft.record["approvals"], {
        "preview_id": preview_id, "approved_at": datetime.now(UTC).isoformat(),
    }]
    write_record(draft.path / "record.json", {**draft.record, "approvals": approvals})


def record_verification(draft: Draft, verification: dict) -> None:
    write_record(draft.path / "record.json", {**draft.record, "verification": verification})
