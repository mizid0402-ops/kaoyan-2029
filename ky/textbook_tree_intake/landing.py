"""M73 landing and formal checks (contracts/textbook_tree_intake.md).

Public ports: land_textbook_tree, verify_textbook_tree.
"""

from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Mapping

from ky.intake_draft import Draft, preview_state, record_verification
from ky.ledger import LedgerError
from ky.models import ContractError
from ky.unit_landing import FileTarget, UnitKey, file_item, prepare_unit, resume_unit
from ky.workspace import Workspace, load_workspace

from .candidate import (
    TextbookIntakeProblems, current_mode, materials, read_bytes, read_textbook_draft,
    workspace_path,
)
from .checks import citation_problems, old_node_problems, parse_points, tree_problems

_NAMESPACE = "textbook-intake"
_ROOT_KEY = "state.unit_landings"
_REGISTRY = "textbook.registry"
_REFERENCE = "textbook.reference"
_CHECKS = ("tree", "citations", "old_nodes")


def _unit(draft: Draft) -> UnitKey:
    return UnitKey(_NAMESPACE, (draft.record["intake_id"],))


def require_unstarted(draft: Draft) -> None:
    ws = draft.workspace
    if ws.unit_landings is None:
        return
    root = ws.write_target(_ROOT_KEY)
    if (root / _unit(draft).as_text() / "plan.json").exists():
        raise TextbookIntakeProblems(
            f"已开始落地，请用 `ky textbook-intake land {draft.record['intake_id']}` 续做"
        )


def _resolve_target(ws: Workspace, target: Mapping[str, str]) -> Path:
    key = target["key"]
    if key not in (_REGISTRY, _REFERENCE):
        raise ContractError("不是教材接入落地目标键", key)
    path = workspace_path(ws, target["name"], key)
    if key == _REGISTRY and path.resolve() != ws.source.resolve():
        raise ContractError("不是预览指定的主注册表", str(path))
    return path


def _approved_items(draft: Draft) -> list[dict]:
    state = preview_state(draft)
    if not state.approved:
        raise TextbookIntakeProblems("当前预览未获批准", *state.reasons)
    if state.reasons:
        raise TextbookIntakeProblems(*state.reasons)
    ws, identity = draft.workspace, draft.record["identity"]
    subject = identity["subject_id"]
    mode = current_mode(ws, subject, identity["book"], identity["view"])
    checklist = state.checklist
    tree_target = workspace_path(ws, checklist["items"][0]["target"], _REFERENCE)
    if (mode.name != checklist["summary"]["mode"]
            or (mode.registered is not None and tree_target != mode.registered)):
        raise TextbookIntakeProblems("注册表中的模式或树路径已变化，请重新预览并批准")
    items = []
    for row in checklist["items"]:
        key = _REGISTRY if row["operation"] == "register" else _REFERENCE
        before = read_bytes(draft.path / row["before"]) if row["before"] is not None else None
        after = read_bytes(draft.path / row["source"])
        items.append(file_item(key, row["target"], data=after, previous=before))
    return items


def _completed_verification(draft: Draft, unit: str) -> dict | None:
    verification = draft.record.get("verification")
    if verification is None or verification.get("unit") != unit:
        return None
    if verification["preview_id"] != draft.record["current_preview"]:
        return None
    if all(verification["checks"][name]["status"] == "passed" for name in _CHECKS):
        return verification
    return None


def _formal_path(ws: Workspace, identity: dict, mode: str) -> tuple[Path, str]:
    subject = identity["subject_id"]
    if not mode.endswith("_view"):
        if subject not in ws.knowledge_trees:
            raise TextbookIntakeProblems(f"{subject} 未登记生效树")
        path = ws.require(f"reference.knowledge_trees.{subject}")
        return path, ws.subject_profiles[subject].tree_grammar or "flat"
    name = identity["view"]
    view = ws.supplementary.get(name)
    if view is None or view.kind != "textbook_tree" or view.subject != subject:
        raise TextbookIntakeProblems(f"未登记 {subject} 的教材树视图 {name}")
    return ws.require(f"supplementary.{name}.files.tree"), "flat"


def _check_result(problems: list[str]) -> dict:
    return {"status": "failed" if problems else "passed", "problems": problems}


def _error(problem: str) -> dict:
    return {"status": "error", "problems": [problem]}


def _verify_citations(ws: Workspace, points) -> dict:
    try:
        return _check_result(citation_problems(ws, points, materials(ws)))
    except (ContractError, LedgerError, OSError) as exc:
        return _error(str(exc))


def _verify_old_nodes(draft: Draft, row: dict, points, grammar: str | None) -> dict:
    if row["before"] is None:
        return _check_result([])
    if points is None:
        return _error("无法读取正式树，不能核对旧节点")
    path = draft.path / row["before"]
    try:
        before = parse_points(read_bytes(path), str(path))
        return _check_result(old_node_problems(points, before, grammar))
    except ContractError as exc:
        return _error(str(exc))


def _verify_checks(draft: Draft, row: dict, mode: str) -> dict:
    ws, identity = draft.workspace, draft.record["identity"]
    points = grammar = None
    try:
        path, grammar = _formal_path(ws, identity, mode)
        expected = workspace_path(ws, row["target"], _REFERENCE)
        if path != expected:
            raise TextbookIntakeProblems(f"正式树路径 {path} 不等于清单目标 {expected}")
        points = parse_points(read_bytes(path), str(path))
        tree = _check_result(tree_problems(points, identity["subject_id"], grammar))
    except TextbookIntakeProblems as exc:
        tree = _check_result(list(exc.problems))
    except ContractError as exc:
        tree = _error(str(exc))
    citations = (_verify_citations(ws, points) if points is not None else
                 _error("无法读取正式树，不能核对引用"))
    old_nodes = _verify_old_nodes(draft, row, points, grammar)
    return {"tree": tree, "citations": citations, "old_nodes": old_nodes}


def _record(draft: Draft, checks: dict, *, unit: str | None) -> dict:
    result = {"preview_id": draft.record["current_preview"],
              "verified_at": datetime.now(UTC).isoformat(), "checks": checks}
    if unit is not None:
        result["unit"] = unit
    record_verification(draft, result)
    return result


def _verify(draft: Draft, *, unit: str | None = None) -> dict:
    number = draft.record["current_preview"]
    if number is None:
        raise TextbookIntakeProblems("没有可复核的预览")
    path = draft.path / "previews" / str(number) / "checklist.json"
    checklist = json.loads(read_bytes(path).decode("utf-8"))
    mode = checklist["summary"]["mode"]
    checks = _verify_checks(draft, checklist["items"][0], mode)
    return _record(draft, checks, unit=unit)


def verify_textbook_tree(workspace_path: str | Path | None, intake_id: str) -> dict:
    return _verify(read_textbook_draft(load_workspace(workspace_path), intake_id))


def land_textbook_tree(workspace_path: str | Path | None, intake_id: str) -> dict:
    ws = load_workspace(workspace_path)
    draft = read_textbook_draft(ws, intake_id)
    root = ws.write_target(_ROOT_KEY)
    unit = _unit(draft)
    unit_name = unit.as_text()
    unit_dir = root / unit_name
    if (unit_dir / "done.json").is_file():
        if verification := _completed_verification(draft, unit_name):
            return {**verification, "already_completed": True}
    else:
        targets = {"file": FileTarget(lambda target: _resolve_target(ws, target))}
        if not (unit_dir / "plan.json").exists():
            prepare_unit(root, unit, _approved_items(draft), targets)
        # 续做只用已发布清单；新树登记后反而会被当前注册表判为扩树。
        resume_unit(root, unit, targets)
    try:
        formal = load_workspace(ws.source)
    except ContractError as exc:
        checks = {name: _error(str(exc)) for name in _CHECKS}
        verification = _record(draft, checks, unit=unit_name)
    else:
        verification = _verify(read_textbook_draft(formal, intake_id), unit=unit_name)
    return {**verification, "already_completed": False}
