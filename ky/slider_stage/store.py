"""M54 slider plan storage; see contracts/slider_stage.md (storage, spec 2.4).

Plans live in the optional registered directory ``state.slider_plans`` as
``slider--<plan_id>--<revision>--<phase_index>.json``, written once: the bytes go to a
temporary file, are read back and checked, then ``os.link`` publishes them (a target that
already exists fails atomically; AGENTS.md known defect 1). An unregistered directory or a
missing file is "no slider plan" (``None``); a file that is there but invalid is a
``ContractError`` (known defect 4).
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

from ky.models import ContractError
from ky.workspace import Workspace

from .common import require_int, require_text, stage_key_parts
from .plan import check_slider_plan

__all__ = ["block_of", "load_slider_plan", "save_slider_plan"]


def _plan_path(workspace: Workspace, stage_key: str) -> Path:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    plan_id, revision, index = stage_key_parts(stage_key, "stage_key")
    root = workspace.write_target("state.slider_plans")
    return root / f"slider--{plan_id}--{revision}--{index}.json"


def _read_plan(path: Path, stage_key: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ContractError(f"cannot read slider plan: {exc}", path.as_posix()) from exc
    try:
        plan = check_slider_plan(value)
    except ContractError as exc:
        raise ContractError(f"invalid slider plan: {exc}", path.as_posix()) from exc
    if plan["stage_key"] != stage_key:
        raise ContractError("slider plan file does not match its stage key",
                            path.as_posix())
    return plan


def load_slider_plan(workspace: Workspace, stage_key: str) -> dict[str, Any] | None:
    """The saved plan for ``stage_key``; ``None`` if nothing is registered or saved."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    stage_key_parts(stage_key, "stage_key")
    if workspace.slider_plans is None:
        return None
    path = _plan_path(workspace, stage_key)
    if not path.exists():
        return None
    return _read_plan(path, stage_key)


def save_slider_plan(
    workspace: Workspace,
    plan: Mapping[str, Any],
    *,
    stage_items: Sequence[Any],
) -> dict[str, Any]:
    """Validate ``plan`` against the M37 content items and publish it once.

    The same content again returns the saved plan; different content for the same stage
    key is refused, the saved file is never replaced.
    """
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if stage_items is None:
        raise ContractError("stage_items are required to adopt a plan", "stage_items")
    checked = check_slider_plan(plan, stage_items=stage_items)
    path = _plan_path(workspace, checked["stage_key"])
    payload = (json.dumps(checked, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    # Compare and return the JSON form (tuples become lists), the same as a saved read.
    checked = json.loads(payload)
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".", suffix=".tmp",
                                         delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
        if temporary.read_bytes() != payload:
            raise OSError("temporary slider plan verification failed")
        try:
            os.link(temporary, path)
        except FileExistsError:
            return _same_plan_or_refuse(path, checked)
    except OSError as exc:
        raise ContractError(f"cannot publish slider plan: {exc}", path.as_posix()) from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return checked


def _same_plan_or_refuse(path: Path, checked: Mapping[str, Any]) -> dict[str, Any]:
    saved = _read_plan(path, checked["stage_key"])
    if saved != checked:
        raise ContractError("a different slider plan is already saved for this stage",
                            path.as_posix())
    return saved


def block_of(
    workspace: Workspace,
    stage_key: str,
    subject_id: str,
    seq: int,
) -> dict[str, Any]:
    """One block of the saved plan (M36 checks ``slider_seq`` against it)."""
    require_text(subject_id, "subject_id")
    require_int(seq, "seq", minimum=0)
    plan = load_slider_plan(workspace, stage_key)
    if plan is None:
        raise ContractError("no slider plan for this stage", stage_key)
    for entry in plan["subjects"]:
        if entry["subject_id"] != subject_id:
            continue
        if seq >= len(entry["blocks"]):
            raise ContractError("seq is outside the subject's blocks", "seq")
        return dict(entry["blocks"][seq])
    raise ContractError("subject is not in the slider plan", "subject_id")
