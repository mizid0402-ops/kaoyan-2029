"""M67 preview assembly (contracts/exam_year_intake.md).

The intake port uses ``preview_exam_year`` and ``render_preview``; the checklist is the only
source for both renderings and landing.
"""

from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

from ky.exam.index_verify import verify
from ky.exam.paper_shape import load_paper_shapes
from ky.exam.topic_weights import (
    aggregate_topic_weights, apply_distributions_to_index, distributions_from_weights,
)
from ky.intake_draft import draft_inputs, prepare_preview, save_preview
from ky.models import ContractError
from ky.workspace_registration import candidate_workspace, prepare_registration

from .candidate import (
    BATCHES, NATIONAL, WEIGHTS, IntakeProblems, draft_document, json_bytes, matching_indexes,
    materials, object_document, read_baseline, read_bytes, weight_inputs, workspace_path,
)
from .checks import (
    check_batches, check_index, check_question_weights, check_shapes, coverage_issues, draft_rows,
    question_numbers,
)

_TOP_CHANGES = 5


def source_summary(ledger: dict, sources: dict) -> dict:
    result = {}
    for role in ("paper", "answer"):
        rid = sources[role]
        material = ledger.get(rid)
        if material is None:
            raise IntakeProblems(f"reference.ledger:{role} — 先登记台账：{rid}")
        rights = material.rights
        result[role] = {
            "resource_id": rid, "source_tier": material.provenance.source_tier,
            "rights_status": rights.status, "may_store": rights.may_store,
            "may_display": rights.may_display, "may_redistribute": rights.may_redistribute,
            "may_be_structured": rights.may_be_structured,
            "structurable_now": material.may_be_structured(),
        }
    return result


def _draft_target(ws, relative: object, field: str) -> Path:
    try:
        return workspace_path(ws, relative, field)
    except ContractError as exc:
        raise IntakeProblems(str(exc)) from exc


def _new_targets(ws, baseline, inputs: dict, coder_targets: dict) -> dict[str, Path]:
    targets = draft_document(inputs, "targets.json")
    index = _draft_target(ws, targets.get("index"), "draft/targets.json:index")
    shapes = baseline.shape_path
    if shapes is None:
        shapes = _draft_target(ws, targets.get("paper_shape"), "draft/targets.json:paper_shape")
    elif "paper_shape" in targets:
        raise IntakeProblems("draft/targets.json:paper_shape — 已登记形状，必须使用正式路径")
    new = {**coder_targets, "index.json": index}
    if baseline.shape_path is None:
        new["shape.yaml"] = shapes
    seen = set()
    for name, target in new.items():
        if target.exists() or target in seen:
            raise IntakeProblems(f"draft/{name}:target — 只新建的目标已存在或重复：{target}")
        seen.add(target)
    return {**coder_targets, "shape.yaml": shapes, "index.json": index,
            "batches.yaml": baseline.batch_path, "topic_weights.json": ws.topic_weights}


def _new_coders(ws, inputs: dict, manifest: dict, batch: dict) -> tuple[dict, dict, dict, dict]:
    field = f"draft/batches.yaml:batches[{len(manifest['batches']) - 1}].coders"
    coders, paths = manifest.get("coders"), batch.get("coders")
    if (not isinstance(coders, list) or not coders
            or any(not isinstance(coder, str) or not coder for coder in coders)):
        raise ContractError("应为非空的编码者列表", BATCHES)
    if not isinstance(paths, dict) or set(paths) != set(coders):
        raise IntakeProblems(f"{field} — 应为每个登记编码者填写正式路径")
    documents, targets, entries, names = {}, {}, {}, {}
    for coder in coders:
        name = f"coders/{coder}.json"
        relative = paths[coder]
        targets[name] = _draft_target(ws, relative, f"{field}.{coder}")
        doc = draft_document(inputs, name)
        entries[name] = draft_rows(doc, "entries", f"draft/{name}")
        documents[relative] = doc
        names[relative] = f"draft/{name}"
    return documents, targets, entries, names


def _coder_location(path: str, new_batch: str, coder_entries: dict) -> str | None:
    # M6 names a vote as batches[i].<coder>.<number>.<field> (or the coder's whole output as
    # batches[i].coders.<coder>); the user edits draft/coders/<coder>.json (Astra J2b r1 #3).
    # Coder names may contain dots (model, model.4), so split <number>.<field> off the right and
    # look the remaining name up exactly (Astra r2 #3, Sol review of 6d9d397).
    if not path.startswith(new_batch + "."):
        return None
    rest = path[len(new_batch) + 1:]
    whole = f"coders/{rest.removeprefix('coders.')}.json"
    if rest.startswith("coders.") and whole in coder_entries:
        return f"draft/{whole}"
    parts = rest.rsplit(".", 2)
    if len(parts) != 3 or not parts[1].isdecimal():
        return None
    coder, number, field = parts
    rows = coder_entries.get(f"coders/{coder}.json")
    if rows is None:
        return None
    name = f"draft/coders/{coder}.json"
    index = next((i for i, row in enumerate(rows) if row.get("number") == int(number)), None)
    return name if index is None else f"{name}:entries[{index}].{field}"


def _aggregate(ws, baseline, manifest, batches, draft_coders, names, coder_entries, shape,
               numbers):
    coders, trees = weight_inputs(ws, baseline.batch_path, batches, draft_coders=draft_coders)
    try:
        return aggregate_topic_weights(manifest, coders, trees)
    except ContractError as exc:
        new_batch = f"batches[{len(batches) - 1}]"
        for relative, name in names.items():
            if exc.path == relative or exc.path.startswith(relative + "."):
                field = exc.path[len(relative):].lstrip(".") or "$"
                raise IntakeProblems(f"{name}:{field} — {exc.message}") from exc
        if not exc.path.startswith(new_batch):
            raise ContractError(str(exc), str(baseline.batch_path)) from exc
        # M6 may reject uneven coder coverage before the planned horizontal check can run.
        count = shape.get("question_count")
        details = coverage_issues(set(range(1, count + 1)), numbers) if type(count) is int else []
        location = _coder_location(exc.path, new_batch, coder_entries)
        if location is not None:
            raise IntakeProblems(f"{location} — {exc.message}", *details) from exc
        raise IntakeProblems(f"draft/batches.yaml:{exc}", *details) from exc


def _write_files(directory: Path, files: dict[str, bytes]) -> None:
    for name, content in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(content)


def _candidate_checks(ws, directory, key, ledger, old_weights, new_weights, numbers):
    subject, year, source = key
    shape_key = f"reference.paper_shapes.{subject}"
    view = candidate_workspace(ws, replace_paths={
        shape_key: directory / "shape.yaml", BATCHES: directory / "batches.yaml",
        WEIGHTS: directory / "topic_weights.json",
    }, append_exam_indexes={subject: [directory / "index.json"]})
    try:
        shape_path = view.require(shape_key)
        shape = load_paper_shapes(shape_path, subject_id=subject).get(year, source)
    except ContractError as exc:
        raise IntakeProblems(f"draft/shape.yaml:{exc}") from exc
    problems = [f"draft/index.json:{problem}" for problem in
                verify(directory / "index.json", view, ledger)]
    expected = set(range(1, shape.question_count + 1))
    problems.extend(coverage_issues(expected, numbers))
    prefix = f"{subject}-{year}" if source == NATIONAL else f"{subject}-{source}-{year}"
    problems.extend(check_question_weights(old_weights, new_weights,
                                          {f"{prefix}-{n}" for n in expected}))
    if problems:
        raise IntakeProblems(*problems)


def _entry_summary(entries: list[dict], coder_entries: dict[str, list[dict]]) -> dict:
    nodes = [{entry["number"]: set(entry["nodes"] or []) for entry in document}
             for document in coder_entries.values()]
    disagreement = {"same": [], "different": [], "abstained": []}
    for entry in entries:
        number = entry["number"]
        choices = [coder[number] for coder in nodes]
        if not all(choices):
            disagreement["abstained"].append(number)
        elif all(choice == choices[0] for choice in choices):
            disagreement["same"].append(number)
        else:
            disagreement["different"].append(number)
    return {
        "question_count": len(entries),
        "question_types": dict(Counter(entry["question_type"] for entry in entries)),
        "known_marks": [entry["number"] for entry in entries if entry.get("marks") is not None],
        "unknown_marks": [entry["number"] for entry in entries if entry.get("marks") is None],
        "unconfirmed_answers": [
            entry["number"] for entry in entries
            if entry.get("answer_confidence") not in {"official", "cross_checked"}
        ],
        "coder_disagreement": disagreement,
    }


def _weight_summary(old: dict, new: dict, key: tuple) -> dict:
    subject = key[0]
    previous = old.get("topic_weight", {}).get(subject, {})
    candidate = new["topic_weight"][subject]
    changes = []
    for node in previous.keys() | candidate.keys():
        before, after = previous.get(node, 0), candidate.get(node, 0)
        if before != after:
            changes.append({"node": node, "before": before, "after": after})
    changes.sort(key=lambda row: (-abs(row["after"] - row["before"]), row["node"]))
    return {"new_batch": dict(zip(("subject_id", "exam_year", "paper_source"), key)),
            "added_questions": len(new["per_question"]) - len(old["per_question"]),
            "largest_changes": changes[:_TOP_CHANGES]}


def _registration_lines(before: bytes, after: bytes) -> list[str]:
    left = before.decode("utf-8").splitlines(keepends=True)
    right = after.decode("utf-8").splitlines(keepends=True)
    return [line for operation, _, _, start, end in SequenceMatcher(a=left, b=right).get_opcodes()
            if operation != "equal" for line in right[start:end]]


def _checklist(draft, number, targets, change, before, summary, old_indexes):
    prefix = f"previews/{number}"
    items = []
    for name, path in targets.items():
        relative = path.relative_to(draft.workspace.root).as_posix()
        items.append({
            "step": len(items) + 1, "operation": "replace" if name in before else "create",
            "source": f"{prefix}/files/{name}", "target": relative,
            "before": f"{prefix}/before/{name}" if name in before else None,
        })
    items.append({
        "step": len(items) + 1, "operation": "register", "source": f"{prefix}/registry.after",
        "target": change.path.relative_to(draft.workspace.root).as_posix(),
        "before": f"{prefix}/before/registry", "changed_keys": list(change.changed_keys),
        "inserted_lines": _registration_lines(change.old_bytes, change.new_bytes),
    })
    return {"schema_version": 1, "intake_id": draft.record["intake_id"], "preview_id": number,
            "identity": draft.record["identity"], "summary": summary, "items": items,
            "old_indexes": {target: f"{prefix}/before/{snapshot}"
                            for target, snapshot in old_indexes.items()}}


def render_preview(checklist: dict) -> str:
    summary = checklist["summary"]
    intake_id = checklist["intake_id"]
    lines = [f"# {intake_id} / 预览 {checklist['preview_id']}", "",
             f"卷身份：{checklist['identity']}"]
    for role, source in summary["sources"].items():
        lines.append(f"{role}：{source}")
    lines.extend([
        f"题数：{summary['question_count']}；题型：{summary['question_types']}",
        f"已知分值：{summary['known_marks']}；未知分值：{summary['unknown_marks']}",
        f"待核实答案：{summary['unconfirmed_answers']}",
        f"编码分歧（全同／不同／有人弃权）：{summary['coder_disagreement']}",
        f"topic_weights 变化：{summary['topic_weights']}", "", "## 落地清单", "",
        "落地期间暂停每日运行，并先批准当前预览。",
        f"推荐运行 `py -3.12 -m ky intake land {intake_id}`：一条命令写入、续做并复核。",
        "中断后重跑同一命令；如果指定了 `--workspace`，始终用同一个主注册表。",
        "三项复核通过后再恢复每日运行。",
        "源和前态路径相对于接入目录，目标相对于工作区。",
    ])
    labels = {"create": "只新建", "replace": "整文件替换", "register": "登记"}
    for row in checklist["items"]:
        before = row["before"] or "不存在"
        lines.append(f"{row['step']}. {labels[row['operation']]} {row['source']} → {row['target']}"
                     f"（前态：{before}）")
        if row["operation"] == "register":
            lines.extend([f"   登记键：{', '.join(row['changed_keys'])}", "", "```yaml"])
            lines.extend(line.rstrip("\r\n") for line in row["inserted_lines"])
            lines.extend(["```", ""])
    lines.extend([
        "手工备用（仅在未开始自动落地时）：按清单逐条复制原字节。",
        "只新建项须不存在，替换前先与对应 before 文件核对。",
        f"最后一项不要手贴或复制，运行 `py -3.12 -m ky intake register {intake_id}`。",
        f"随后运行 `py -3.12 -m ky intake verify {intake_id}`。",
        "仅手工落地中途出错时逆序回退：先停止，只回退已落地且仍等于预览最终字节的项；",
        "替换和已登记项复制 before 原字节，只新建项删除。第三种字节不要覆盖，先人工核对。",
    ])
    return "\n".join(lines) + "\n"


def _save_checked(draft, prepared, baseline, inputs, targets, weights_before, summary):
    ws = draft.workspace
    subject = draft.record["identity"]["subject_id"]
    shape_key = f"reference.paper_shapes.{subject}"
    add = {shape_key: targets["shape.yaml"].relative_to(ws.root).as_posix()}
    change = prepare_registration(ws, append_exam_indexes={
        subject: [targets["index.json"].relative_to(ws.root).as_posix()],
    }, add_paths=add if baseline.shape_path is None else {})
    before = {"batches.yaml": baseline.batch_bytes, "topic_weights.json": weights_before,
              "registry": change.old_bytes}
    if baseline.shape_path is not None:
        before["shape.yaml"] = baseline.shape_bytes
    old_indexes = {}
    for path, content in baseline.indexes.items():
        relative = path.relative_to(ws.root).as_posix()
        snapshot = f"old_indexes/{relative}"
        old_indexes[relative] = snapshot
        before[snapshot] = content
    checklist = _checklist(
        draft, prepared.preview_id, targets, change, before, summary, old_indexes,
    )
    save_preview(draft, prepared, inputs=inputs, before=before, registry_after=change.new_bytes,
                 checklist=checklist, summary=render_preview(checklist))
    return checklist


def preview_exam_year(draft, key: tuple) -> dict:
    ws, subject = draft.workspace, key[0]
    for registry_key, path in ((BATCHES, ws.weight_batches), (WEIGHTS, ws.topic_weights)):
        if path is None:
            raise IntakeProblems(f"{registry_key} — 先配置注册表")
    baseline = read_baseline(ws, subject)
    weights_path = ws.require(WEIGHTS)
    weights_before = read_bytes(weights_path)
    old_weights = object_document(weights_before, weights_path)
    ledger = materials(ws)
    sources = source_summary(ledger, draft.record["sources"])
    inputs = draft_inputs(draft)
    duplicates = matching_indexes(baseline.indexes, key)
    if duplicates:
        raise IntakeProblems(*(f"{path}:$ — 索引已登记此卷" for path in duplicates))
    shape = check_shapes(draft_document(inputs, "shape.yaml"), baseline, key)
    manifest = draft_document(inputs, "batches.yaml")
    batches = check_batches(manifest, baseline, key)
    index = draft_document(inputs, "index.json")
    entries = check_index(index, key, draft.record["sources"])
    coders, coder_targets, coder_entries, names = _new_coders(ws, inputs, manifest, batches[-1])
    targets = _new_targets(ws, baseline, inputs, coder_targets)
    numbers = {f"draft/{name}": question_numbers(rows, f"draft/{name}")
               for name, rows in {"index.json": entries, **coder_entries}.items()}
    weights = _aggregate(ws, baseline, manifest, batches, coders, names, coder_entries, shape,
                         numbers)
    result = apply_distributions_to_index(index, distributions_from_weights(weights))
    problems = [f"draft/index.json:entries — 缺分布：{qid}" for qid in result["missing"]]
    problems.extend(f"draft/index.json:entries — 拒绝 {qid}：{why}"
                    for qid, why in result["rejected"])
    if problems:
        count = shape.get("question_count")
        if type(count) is int:
            problems.extend(coverage_issues(set(range(1, count + 1)), numbers))
        raise IntakeProblems(*problems)
    files = {name: inputs[name] for name in (*coder_targets, "shape.yaml", "batches.yaml")}
    files.update({"index.json": json_bytes(index),
                  "topic_weights.json": json_bytes(weights, newline=True)})
    with prepare_preview(draft) as prepared:
        directory = prepared.path / "files"
        _write_files(directory, files)
        _candidate_checks(ws, directory, key, ledger, old_weights, weights, numbers)
        summary = {"sources": sources, **_entry_summary(entries, coder_entries),
                   "topic_weights": _weight_summary(old_weights, weights, key)}
        return _save_checked(draft, prepared, baseline, inputs, targets, weights_before, summary)
