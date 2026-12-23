"""M67 landing helpers (contracts/exam_year_intake.md), internal to the annual intake port."""

from pathlib import Path
from typing import Mapping

from ky.intake_draft import Draft, preview_state
from ky.models import ContractError
from ky.unit_landing import FileTarget, UnitKey, file_item, prepare_unit, resume_unit
from ky.workspace import Workspace

from .candidate import IntakeProblems, read_bytes, workspace_path

_ROOT_KEY = "state.unit_landings"
_REGISTRY = "intake.registry"
_REFERENCE = "intake.reference"


def _unit(draft: Draft) -> UnitKey:
    return UnitKey("intake", (draft.record["intake_id"],))


def require_unstarted(draft: Draft) -> None:
    ws = draft.workspace
    # M0 allows workspaces with no landing root; they can still use the manual path.
    if ws.unit_landings is None:
        return
    root = ws.write_target(_ROOT_KEY)
    if (root / _unit(draft).as_text() / "plan.json").exists():
        raise IntakeProblems(f"已开始落地，请用 `ky intake land {draft.record['intake_id']}` 续做")


def _resolve_target(ws: Workspace, target: Mapping[str, str]) -> Path:
    key = target["key"]
    if key not in (_REGISTRY, _REFERENCE):
        raise ContractError("不是年度接入落地目标键", key)
    path = workspace_path(ws, target["name"], key)
    if key == _REGISTRY and path != ws.source:
        raise ContractError("不是预览指定的主注册表", str(path))
    return path


def _approved_items(draft: Draft) -> list[dict]:
    state = preview_state(draft)
    if not state.approved:
        raise IntakeProblems("当前预览未获批准", *state.reasons)
    if state.reasons:
        raise IntakeProblems(*state.reasons)
    items = []
    for row in state.checklist["items"]:
        key = _REGISTRY if row["operation"] == "register" else _REFERENCE
        before = read_bytes(draft.path / row["before"]) if row["before"] is not None else None
        after = read_bytes(draft.path / row["source"])
        items.append(file_item(key, row["target"], data=after, previous=before))
    return items


def land(draft: Draft) -> str:
    ws = draft.workspace
    root = ws.write_target(_ROOT_KEY)
    unit = _unit(draft)
    unit_dir = root / unit.as_text()
    if not (unit_dir / "done.json").is_file():
        targets = {"file": FileTarget(lambda target: _resolve_target(ws, target))}
        if not (unit_dir / "plan.json").exists():
            prepare_unit(root, unit, _approved_items(draft), targets)
        # The published plan, not an editable draft, is the source of bytes on replay.
        resume_unit(root, unit, targets)
    return unit.as_text()
