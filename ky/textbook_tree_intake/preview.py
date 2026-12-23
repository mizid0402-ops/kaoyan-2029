"""M73 preview (contracts/textbook_tree_intake.md); shared renderer: render_preview."""

from difflib import SequenceMatcher
import json
from pathlib import Path

import yaml

from ky.intake_draft import Draft, draft_inputs, prepare_preview, save_preview
from ky.ledger import LedgerError
from ky.models import ContractError
from ky.workspace import Workspace
from ky.workspace_registration import RegistrationChange, prepare_registration

from .candidate import (
    TREE, Mode, TextbookIntakeProblems, chapter_range, current_mode, materials, read_bytes,
    textbook, tree_bytes, workspace_path,
)
from .checks import citation_problems, old_node_problems, page_problems, parse_points, tree_problems

MODE_LABELS = {"new_tree": "新建生效树", "extend_tree": "扩充生效树",
               "new_view": "新建教材树视图", "extend_view": "扩充教材树视图"}


def _draft_target(draft: Draft, mode: Mode, inputs: dict[str, bytes]) -> Path:
    field = "draft/targets.json:tree"
    try:
        document = json.loads(inputs["targets.json"].decode("utf-8"))
        if not isinstance(document, dict):
            raise TextbookIntakeProblems("draft/targets.json: 应为对象")
        target = workspace_path(draft.workspace, document.get("tree"), field)
    except (UnicodeError, json.JSONDecodeError, ContractError) as exc:
        raise TextbookIntakeProblems(f"{field}: {exc}") from exc
    if mode.registered is not None and target != mode.registered:
        raise TextbookIntakeProblems(f"{field}: 扩树目标必须等于已登记路径 {mode.registered}")
    subject = draft.record["identity"]["subject_id"]
    if mode.name.endswith("_view"):
        effective = draft.workspace.knowledge_trees[subject]
        if target.resolve() == effective.resolve():
            raise TextbookIntakeProblems(f"{field}: 教材视图不能与生效树共用文件")
    return target


def _baseline(ws: Workspace, mode: Mode) -> bytes | None:
    return None if mode.registered is None else read_bytes(ws.require(mode.key))


def _check_draft(draft: Draft, mode: Mode, tree: bytes, baseline: bytes | None) -> tuple:
    ws, identity = draft.workspace, draft.record["identity"]
    ledger = materials(ws)
    material = textbook(ledger, identity["resource_id"])
    try:
        points = parse_points(tree, f"draft/{TREE}")
    except ContractError as exc:
        raise TextbookIntakeProblems(str(exc)) from exc
    problems = tree_problems(points, identity["subject_id"], mode.grammar)
    try:
        problems.extend(citation_problems(ws, points, ledger))
    except LedgerError as exc:
        problems.append(str(exc))
    problems.extend(page_problems(ws, points, material))
    old_points = () if baseline is None else parse_points(baseline, str(mode.registered))
    problems.extend(old_node_problems(points, old_points, mode.grammar))
    if problems:
        raise TextbookIntakeProblems(*problems)
    return points, old_points, material


def _registration(draft: Draft, mode: Mode, target: str, title: str) -> RegistrationChange | None:
    ws, identity = draft.workspace, draft.record["identity"]
    subject = identity["subject_id"]
    if mode.name == "new_tree":
        grammar = {subject: "flat"} if ws.subject_profiles[subject].tree_grammar is None else {}
        return prepare_registration(ws, add_paths={mode.key: target}, add_tree_grammar=grammar)
    if mode.name == "new_view":
        return prepare_registration(ws, add_views={identity["view"]: {
            "kind": "textbook_tree", "subject": subject, "description": title,
            "files": {"tree": target},
        }})
    return None


def _skipped(draft: Draft) -> int | None:
    try:
        data = (draft.hints / "toc.json").read_bytes()
    except FileNotFoundError:
        return None
    rows = json.loads(data)["entries"]
    return sum(not row["used"] for row in rows)


def _items(draft: Draft, number: int, target: str, replacing: bool,
           change: RegistrationChange | None) -> list[dict]:
    prefix = f"previews/{number}"
    rows = [{"step": 1, "operation": "replace" if replacing else "create",
             "source": f"{prefix}/files/{TREE}", "target": target,
             "before": f"{prefix}/before/{TREE}" if replacing else None}]
    if change is not None:
        left = change.old_bytes.decode("utf-8").splitlines(keepends=True)
        right = change.new_bytes.decode("utf-8").splitlines(keepends=True)
        diff = SequenceMatcher(a=left, b=right).get_opcodes()
        rows.append({"step": 2, "operation": "register", "source": f"{prefix}/registry.after",
                     "target": change.path.relative_to(draft.workspace.root).as_posix(),
                     "before": f"{prefix}/before/registry",
                     "changed_keys": list(change.changed_keys),
                     "inserted_lines": [line for op, _, _, start, end in diff if op != "equal"
                                        for line in right[start:end]]})
    return rows


def build_preview(draft: Draft) -> dict:
    ws, identity = draft.workspace, draft.record["identity"]
    subject = identity["subject_id"]
    inputs = draft_inputs(draft)
    for name in (TREE, "targets.json"):
        if name not in inputs:
            raise TextbookIntakeProblems(f"draft/{name}: 缺文件")
    mode = current_mode(ws, subject, identity["book"], identity["view"])
    target = _draft_target(draft, mode, inputs).relative_to(ws.root).as_posix()
    baseline = _baseline(ws, mode)
    points, old_points, material = _check_draft(draft, mode, inputs[TREE], baseline)
    old_ids = {p.knowledge_point_id for p in old_points}
    added = [p for p in points if p.knowledge_point_id not in old_ids]
    change = _registration(draft, mode, target, material.title)
    registry = change.new_bytes if change else read_bytes(ws.source)
    before = {TREE: baseline} if baseline is not None else {}
    if change is not None:
        before["registry"] = change.old_bytes
    with prepare_preview(draft) as prepared:
        staged = prepared.path / "files" / TREE
        staged.write_bytes(inputs[TREE])
        summary = {"mode": mode.name, "resource": {"id": material.resource_id,
                                                  "title": material.title},
                   "book": identity["book"], "chapters": identity["chapters"],
                   "added_chapters": sum(p.scope == "section" for p in added),
                   "added_sections": sum(p.scope == "item" for p in added),
                   "skipped": _skipped(draft),
                   "sequence": None,
                   "reformatted": baseline is not None
                   and tree_bytes(yaml.safe_load(baseline)) != baseline}
        number = prepared.preview_id
        checklist = {"schema_version": 1, "intake_id": draft.record["intake_id"],
                     "preview_id": number, "identity": identity, "summary": summary,
                     "items": _items(draft, number, target, baseline is not None, change)}
        save_preview(draft, prepared, inputs=inputs, before=before, registry_after=registry,
                     checklist=checklist, summary=render_preview(checklist))
    return checklist


def render_preview(checklist: dict) -> str:
    summary = checklist["summary"]
    resource = summary["resource"]
    chapters = chapter_range(summary["chapters"]) if summary["chapters"] else "全书"
    skipped = summary["skipped"] if summary["skipped"] is not None else "目录提示不可用"
    lines = [f"# 教材建树 {checklist['intake_id']} / 预览 {checklist['preview_id']}", "",
             f"模式：{MODE_LABELS[summary['mode']]}",
             f"资料：{resource['title']}（{resource['id']}）",
             f"书代号：{summary['book']}；章范围：{chapters}",
             f"新增 {summary['added_chapters']} 章、{summary['added_sections']} 节；跳过：{skipped}"]
    if summary["reformatted"]:
        lines.append("注意：扩树会重写旧文件的排版，注释可能丢失；旧节点内容保持不变。")
    lines.extend(["", "## 落地清单", ""])
    operations = {"create": "新建树", "replace": "替换树", "register": "更新注册表"}
    for row in checklist["items"]:
        lines.append(f"{row['step']}. {operations[row['operation']]}：`{row['target']}`"
                     f" ← `{row['source']}`")
        if row["before"] is not None:
            lines.append(f"   前态：`{row['before']}`")
        if row["operation"] == "register":
            lines.extend([f"   登记键：{', '.join(row['changed_keys'])}", "", "```yaml"])
            lines.extend(line.rstrip("\r\n") for line in row["inserted_lines"])
            lines.append("```")
    return "\n".join(lines) + "\n"
