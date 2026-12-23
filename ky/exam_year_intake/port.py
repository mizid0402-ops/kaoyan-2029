"""M67 annual exam intake (contracts/exam_year_intake.md).

Public ports: open, preview, approve, show, land, register and verify an annual exam intake.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

from ky.exam.index_verify import verify
from ky.intake_draft import (
    ApprovalError, approve_preview, open_draft, preview_state, read_draft, record_verification,
)
from ky.knowledge import KnowledgePointError
from ky.models import ContractError
from ky.workspace import Workspace, load_workspace
from ky.workspace_registration import RegistrationChange, apply_registration

from .candidate import (
    NATIONAL, WEIGHTS, IntakeProblems, checked_paper_key, json_bytes, matching_indexes, materials,
    object_document, paper_key, read_baseline, read_bytes, recompute_weights, registered_indexes,
)
from .checks import duplicates, weight_differences
from .landing import land, require_unstarted
from .preview import preview_exam_year as _build_preview
from .preview import source_summary

_KIND = "exam-year"


def open_exam_year(
    ws: Workspace, *, subject: str, year: int, paper: str, answers: str,
    paper_source: str = NATIONAL, confirm: bool = False,
) -> dict:
    if not isinstance(subject, str) or subject not in ws.subject_profiles:
        raise ContractError("科目未登记", "subject")
    if ws.subject_profiles[subject].question_source != "full_exam":
        raise IntakeProblems(f"subjects.{subject}.question_source — 年度整卷入口只接整卷真题")
    identity = {"subject_id": subject, "exam_year": year, "paper_source": paper_source}
    key = checked_paper_key(identity, "identity")
    for role, value in (("paper", paper), ("answers", answers)):
        if not isinstance(value, str) or not value:
            raise ContractError("应填写资料 ID", role)
    sources = {"paper": paper, "answer": answers}
    summary = source_summary(materials(ws), sources)
    baseline = read_baseline(ws, subject)
    problems = duplicates(baseline, key)
    if problems:
        raise IntakeProblems(*problems)
    intake_id = f"exam-{subject}-{paper_source}-{year}"
    result = {"intake_id": intake_id, "identity": identity, "sources": summary, "draft": None}
    if confirm:
        targets = {"index": ""}
        initial = {}
        if baseline.shape_path is None:
            targets["paper_shape"] = ""
        else:
            initial["shape.yaml"] = baseline.shape_bytes
        if baseline.batch_path is not None:
            initial["batches.yaml"] = baseline.batch_bytes
        initial["targets.json"] = json_bytes(targets, newline=True)
        draft = open_draft(ws, intake_id, kind=_KIND, identity=identity, sources=sources,
                           initial_files=initial)
        result["draft"] = str(draft.path / "draft")
    return result


def _annual_draft(ws: Workspace, intake_id: str):
    draft = read_draft(ws, intake_id)
    if draft.record["kind"] != _KIND:
        raise ContractError("不是年度真题接入单", intake_id)
    return draft


def preview_exam_year(ws: Workspace, intake_id: str) -> dict:
    draft = _annual_draft(ws, intake_id)
    require_unstarted(draft)
    return _build_preview(draft, paper_key(draft.record["identity"]))


def approve_exam_year(ws: Workspace, intake_id: str, preview_id: int) -> None:
    if type(preview_id) is not int or preview_id < 1:
        raise ContractError("应为正整数", "preview_id")
    draft = _annual_draft(ws, intake_id)
    require_unstarted(draft)
    try:
        approve_preview(draft, preview_id)
    except ApprovalError as exc:
        raise IntakeProblems(str(exc)) from exc


def show_exam_year(ws: Workspace, intake_id: str) -> dict:
    draft = _annual_draft(ws, intake_id)
    state = preview_state(draft)
    return {**draft.record, "approved": state.approved, "stale": bool(state.reasons),
            "stale_reasons": state.reasons}


def register_exam_year(ws: Workspace, intake_id: str) -> str:
    draft = _annual_draft(ws, intake_id)
    require_unstarted(draft)
    state = preview_state(draft)
    if not state.approved:
        raise IntakeProblems("当前预览未获批准")
    if state.registry_conflict:
        raise ContractError("注册表与预览前态及后态均不同，不能登记", str(ws.source))
    if state.reasons:
        raise IntakeProblems(*state.reasons)
    *copies, registry = state.checklist["items"]
    registry_path = ws.root / registry["target"]
    if registry_path != ws.source:
        raise ContractError("不是预览指定的主注册表", str(ws.source))
    pending = [f"{item['target']}: 未复制预览的最终字节" for item in copies
               if item["target"] not in state.copied_targets]
    if pending:
        raise IntakeProblems(*pending)
    before, after = state.registry_bytes
    return apply_registration(RegistrationChange(
        registry_path, before, after, tuple(registry["changed_keys"]),
    ))


def _verify_index(ws, indexes: dict, key: tuple, target: str) -> list[str]:
    paths = matching_indexes(indexes, key)
    expected = ws.root / target
    if paths != [expected]:
        found = ", ".join(str(path) for path in paths) or "无"
        return [f"{target}: 正式注册表应按卷键唯一定位此路径；实际：{found}"]
    return [f"{target}:{problem}" for problem in verify(expected, ws, materials(ws))]


def _verify_weights(ws) -> list[str]:
    path = ws.require(WEIGHTS)
    actual = object_document(read_bytes(path), path)
    return [f"{path}:{problem}" for problem in weight_differences(recompute_weights(ws), actual)]


def _verify_old_indexes(draft, snapshots: dict, indexes: dict) -> list[str]:
    # Only the formal registry counts: an old index still on disk but dropped from the
    # registry is no longer read by anyone (Astra J2b r1 #4).
    problems = []
    for target, relative in snapshots.items():
        path = draft.workspace.root / target
        if path not in indexes:
            problems.append(f"{target}: 旧索引已不在正式注册表中")
        elif indexes[path] != read_bytes(draft.path / relative):
            problems.append(f"{target}: 旧索引原字节已改变")
    return problems


def _verification_result(check, *args) -> dict:
    try:
        problems = check(*args)
    except (ContractError, KnowledgePointError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"status": "error", "problems": [str(exc)]}
    return {"status": "failed" if problems else "passed", "problems": problems}


def _verify_exam_year(
    workspace_path: str | Path | None, intake_id: str, *, unit: str | None = None,
) -> dict:
    ws = load_workspace(workspace_path)
    draft = _annual_draft(ws, intake_id)
    preview_id = draft.record["current_preview"]
    if preview_id is None:
        raise IntakeProblems("没有可复核的预览")
    path = draft.path / "previews" / str(preview_id) / "checklist.json"
    checklist = object_document(read_bytes(path), path)
    suffix = f"previews/{preview_id}/files/index.json"
    target = next(row["target"] for row in checklist["items"] if row["source"] == suffix)
    key = paper_key(draft.record["identity"])
    try:
        indexes = registered_indexes(ws, key[0])
    except ContractError as exc:
        index_result = old_result = {"status": "error", "problems": [str(exc)]}
    else:
        index_result = _verification_result(_verify_index, ws, indexes, key, target)
        old_result = _verification_result(
            _verify_old_indexes, draft, checklist["old_indexes"], indexes,
        )
    result = {"preview_id": preview_id, "verified_at": datetime.now(UTC).isoformat(), "checks": {
        "index": index_result,
        "topic_weights": _verification_result(_verify_weights, ws),
        "old_indexes": old_result,
    }}
    if unit is not None:
        result["unit"] = unit
    record_verification(draft, result)
    return result


def verify_exam_year(workspace_path: str | Path | None, intake_id: str) -> dict:
    return _verify_exam_year(workspace_path, intake_id)


def _completed_verification(draft, unit: str) -> dict | None:
    record = draft.record
    verification = record.get("verification")
    if verification is None or verification.get("unit") != unit:
        return None
    if verification["preview_id"] != record["approvals"][-1]["preview_id"]:
        return None
    checks = verification["checks"]
    required = ("index", "topic_weights", "old_indexes")
    if all(checks[name]["status"] == "passed" for name in required):
        return verification
    return None


def land_exam_year(workspace_path: str | Path | None, intake_id: str) -> dict:
    ws = load_workspace(workspace_path)
    draft = read_draft(ws, intake_id)
    # A non-annual draft is a business refusal for land (exit 1), Astra J3 r1.
    if draft.record["kind"] != _KIND:
        raise IntakeProblems(f"{intake_id}: 不是年度真题接入单，不能用 land 落地")
    unit = land(draft)
    verification = _completed_verification(draft, unit)
    if verification is not None:
        return {**verification, "already_completed": True}
    verification = _verify_exam_year(ws.source, intake_id, unit=unit)
    return {**verification, "already_completed": False}
