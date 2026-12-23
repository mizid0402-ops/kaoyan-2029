"""M67 cross-file checks (contracts/exam_year_intake.md); internal to the intake port."""

from collections import Counter

from ky.models import ContractError

from .candidate import (
    Baseline, IntakeProblems, checked_paper_key, formal_rows, matching_indexes, object_document,
    paper_key,
)


def draft_rows(document: dict, field: str, file: str) -> list[dict]:
    rows = document.get(field)
    if not isinstance(rows, list):
        raise IntakeProblems(f"{file}:{field} — 应填写列表")
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise IntakeProblems(f"{file}:{field}[{index}] — 应填写对象")
    return rows


def duplicates(baseline: Baseline, key: tuple) -> list[str]:
    subject, _, _ = key
    problems = []
    for path in matching_indexes(baseline.indexes, key):
        problems.append(f"{path}:$ — 索引已登记此卷")
    for path, content, field in (
        (baseline.shape_path, baseline.shape_bytes, "papers"),
        (baseline.batch_path, baseline.batch_bytes, "batches"),
    ):
        if path is None:
            continue
        owner = subject if field == "papers" else None
        document = object_document(content, path)
        for index, row in enumerate(formal_rows(document, path, field)):
            location = f"{path}:{field}[{index}]"
            if checked_paper_key(row, location, subject=owner) == key:
                problems.append(f"{location} — 已登记此卷")
    return problems


def _require_key(document: dict, key: tuple, where: str) -> None:
    actual = paper_key(document)
    for field, value, expected in zip(("subject_id", "exam_year", "paper_source"), actual, key):
        if value != expected or type(value) is not type(expected):
            raise IntakeProblems(f"{where}.{field} — 卷键应为 {expected!r}，得到 {value!r}")


def _check_globals(old: dict, new: dict, rows: str, file: str) -> None:
    for field in sorted((old.keys() | new.keys()) - {rows}):
        if field not in old or field not in new or old[field] != new[field]:
            raise IntakeProblems(f"{file}:{field} — 不能改动正式文件的全局字段")


def check_shapes(document: dict, baseline: Baseline, key: tuple) -> dict:
    file = "draft/shape.yaml"
    papers = draft_rows(document, "papers", file)
    if document.get("subject_id") != key[0]:
        raise IntakeProblems(f"{file}:subject_id — 应为 {key[0]}")
    expected = []
    if baseline.shape_path is not None:
        old = object_document(baseline.shape_bytes, baseline.shape_path)
        expected = formal_rows(old, baseline.shape_path, "papers")
        _check_globals(old, document, "papers", file)
    owner = key[0]
    actual = {}
    for index, row in enumerate(papers):
        try:
            row_key = checked_paper_key(row, f"{file}:papers[{index}]", subject=owner)
        except ContractError as exc:
            raise IntakeProblems(str(exc)) from exc
        if row_key in actual:
            raise IntakeProblems(f"{file}:papers[{index}] — 卷键重复 {row_key}")
        actual[row_key] = row
    for index, row in enumerate(expected):
        old_key = checked_paper_key(row, f"{baseline.shape_path}:papers[{index}]", subject=owner)
        if old_key == key or actual.pop(old_key, None) != row:
            raise IntakeProblems(f"{file}:papers — 旧卷不能更改或重复接入 {old_key}")
    if set(actual) != {key}:
        raise IntakeProblems(f"{file}:papers — 应恰好新增卷 {key}，得到 {list(actual)}")
    return actual[key]


def check_batches(document: dict, baseline: Baseline, key: tuple) -> list[dict]:
    file = "draft/batches.yaml"
    old = object_document(baseline.batch_bytes, baseline.batch_path)
    old_batches = formal_rows(old, baseline.batch_path, "batches")
    batches = draft_rows(document, "batches", file)
    _check_globals(old, document, "batches", file)
    if len(batches) != len(old_batches) + 1:
        raise IntakeProblems(f"{file}:batches — 只能在尾部追加一批")
    for index, (left, right) in enumerate(zip(old_batches, batches)):
        if left != right:
            raise IntakeProblems(f"{file}:batches[{index}] — 旧批次已被修改")
        if checked_paper_key(left, f"{baseline.batch_path}:batches[{index}]") == key:
            raise IntakeProblems(f"{file}:batches[{index}] — 正式清单已登记此卷")
    _require_key(batches[-1], key, f"{file}:batches[{len(old_batches)}]")
    return batches


def check_index(index: dict, key: tuple, sources: dict) -> list[dict]:
    where = "draft/index.json:$"
    _require_key(index, key, where)
    provenance = index.get("provenance")
    for label in ("paper", "answer"):
        block = provenance.get(label) if isinstance(provenance, dict) else None
        if not isinstance(block, dict) or block.get("resource_id") != sources[label]:
            field = f"{where}.provenance.{label}.resource_id"
            raise IntakeProblems(f"{field} — 应为开单确认的资料 {sources[label]!r}")
    entries = draft_rows(index, "entries", "draft/index.json")
    for i, entry in enumerate(entries):
        if not isinstance(entry.get("question_id"), str) or not entry["question_id"]:
            raise IntakeProblems(f"{where}.entries[{i}].question_id — 应填写题目 ID")
    return entries


def question_numbers(entries: list[dict], file: str) -> Counter:
    numbers = Counter()
    for i, entry in enumerate(entries):
        number = entry.get("number")
        if type(number) is not int or number < 1:
            raise IntakeProblems(f"{file}:entries[{i}].number — 应填写正整数题号")
        numbers[number] += 1
    return numbers


def coverage_issues(expected: set[int], numbers_by_file: dict[str, Counter]) -> list[str]:
    problems = []
    for name, counts in numbers_by_file.items():
        for label, numbers in (
            ("重复题号", {n for n, count in counts.items() if count > 1}),
            ("缺题号", expected - counts.keys()),
            ("多题号", counts.keys() - expected),
        ):
            if numbers:
                problems.append(f"{name}:entries — {label} {sorted(numbers)}")
    return problems


def check_question_weights(old: dict, new: dict, allowed: set[str]) -> list[str]:
    field = "reference.topic_weights:per_question"
    previous = old.get("per_question")
    if not isinstance(previous, dict):
        raise ContractError("应为题目分布映射", field)
    candidate = new["per_question"]
    problems = [f"{field}.{qid} — 旧题分布变化或缺失" for qid, value in previous.items()
                if qid not in candidate or candidate[qid] != value]
    added = candidate.keys() - previous.keys()
    if added != allowed:
        problems.append(f"{field} — 新增题应恰好是本卷：缺 {sorted(allowed - added)}，"
                        f"多 {sorted(added - allowed)}")
    return problems


def weight_differences(expected: object, actual: object, path: str = "$") -> list[str]:
    # tools/aggregate_topic_weights.py --check: JSON types and list order matter, key order doesn't.
    if type(expected) is not type(actual):
        return [f"{path}: JSON types differ ({type(expected).__name__} != {type(actual).__name__})"]
    problems = []
    if isinstance(expected, dict):
        for key in sorted(expected.keys() | actual.keys()):
            field = f"{path}.{key}"
            if key not in expected:
                problems.append(f"{field}: unexpected {actual[key]!r}")
            elif key not in actual:
                problems.append(f"{field}: missing (expected {expected[key]!r})")
            else:
                problems.extend(weight_differences(expected[key], actual[key], field))
    elif isinstance(expected, list):
        for i, (left, right) in enumerate(zip(expected, actual)):
            problems.extend(weight_differences(left, right, f"{path}[{i}]"))
        if len(expected) != len(actual):
            problems.append(f"{path}: list lengths differ ({len(expected)} != {len(actual)})")
    elif expected != actual:
        problems.append(f"{path}: expected {expected!r}, got {actual!r}")
    return problems
