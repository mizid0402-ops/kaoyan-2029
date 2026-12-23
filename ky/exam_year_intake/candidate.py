"""M67 candidate inputs (contracts/exam_year_intake.md); internal to the annual intake port."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

from ky.exam.topic_weights import aggregate_topic_weights
from ky.knowledge import load_knowledge_points
from ky.ledger import load_ledger
from ky.models import ContractError, load_yaml_text
from ky.workspace import Workspace

BATCHES = "reference.weight_batches"
WEIGHTS = "reference.topic_weights"
NATIONAL = "national"
SOURCE_CODE = re.compile(r"[a-z][a-z0-9]*")


class IntakeProblems(ValueError):
    """A readable intake failed a business check (CLI exit 1)."""

    def __init__(self, *problems: str) -> None:
        self.problems = problems
        super().__init__("\n".join(problems))


@dataclass(frozen=True)
class Baseline:
    shape_path: Path | None
    shape_bytes: bytes | None
    batch_path: Path | None
    batch_bytes: bytes | None
    indexes: dict[Path, bytes]


def read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ContractError(f"无法读取文件：{exc}", str(path)) from exc


def object_document(content: bytes, file: str | Path, *, draft: bool = False) -> dict:
    try:
        text = content.decode("utf-8")
        data = json.loads(text) if str(file).endswith(".json") else load_yaml_text(
            text, source=str(file),
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"无法解析文件：{exc}", str(file)) from exc
    if not isinstance(data, dict):
        if draft:
            raise IntakeProblems(f"{file}:$ — 应填写对象")
        raise ContractError("应为对象", str(file))
    return data


def draft_document(inputs: dict[str, bytes], name: str) -> dict:
    if name not in inputs:
        raise IntakeProblems(f"draft/{name}:$ — 缺文件")
    return object_document(inputs[name], f"draft/{name}", draft=True)


def json_bytes(document: dict, *, newline: bool = False) -> bytes:
    text = json.dumps(document, ensure_ascii=False, indent=2)
    return (text + ("\n" if newline else "")).encode("utf-8")


def paper_key(document: dict, *, subject: str | None = None) -> tuple:
    return (subject if subject is not None else document.get("subject_id"),
            document.get("exam_year"), document.get("paper_source", NATIONAL))


def checked_paper_key(document: dict, field: str, *, subject: str | None = None) -> tuple:
    key = paper_key(document, subject=subject)
    owner, year, source = key
    if not isinstance(owner, str) or not owner:
        raise ContractError("应为科目 ID", f"{field}.subject_id")
    if type(year) is not int or not 1000 <= year <= 9999:
        raise ContractError("应为四位年份", f"{field}.exam_year")
    if not isinstance(source, str) or not SOURCE_CODE.fullmatch(source):
        raise ContractError("无效的出题单位代码", f"{field}.paper_source")
    return key


def registered_indexes(ws: Workspace, subject: str) -> dict[Path, bytes]:
    if subject not in ws.exam_indexes:
        return {}
    return {path: read_bytes(path) for path in ws.require_all(f"reference.exam_indexes.{subject}")}


def matching_indexes(indexes: dict[Path, bytes], key: tuple) -> list[Path]:
    return [path for path, content in indexes.items()
            if checked_paper_key(object_document(content, path), f"{path}:$") == key]


def read_baseline(ws: Workspace, subject: str) -> Baseline:
    shape_key = f"reference.paper_shapes.{subject}"
    shape = ws.require(shape_key) if subject in ws.paper_shapes else None
    batch = ws.require(BATCHES) if ws.weight_batches is not None else None
    return Baseline(shape, read_bytes(shape) if shape else None,
                    batch, read_bytes(batch) if batch else None, registered_indexes(ws, subject))


def formal_rows(document: dict, file: Path, field: str) -> list[dict]:
    rows = document.get(field)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ContractError("应为对象列表", f"{file}:{field}")
    return rows


def materials(ws: Workspace) -> dict:
    path = ws.require("reference.ledger")
    try:
        return {m.resource_id: m for m in load_ledger(path, subject_ids=frozenset(ws.subjects))}
    except (OSError, ValueError) as exc:
        raise ContractError(str(exc), str(path)) from exc


def workspace_path(ws: Workspace, relative: object, field: str) -> Path:
    # Same rule as tools/aggregate_topic_weights.py reads batches.yaml with (Astra J2b r1 #1,
    # r2 #1): what M67 accepts here must also pass M6 later, including the containment check.
    if not isinstance(relative, str):
        raise ContractError("应填写以 / 分隔的工作区相对路径", field)
    segments = relative.split("/")
    if ("\\" in relative or relative.startswith("/") or ":" in relative
            or any(part in {"", ".", ".."} for part in segments)):
        raise ContractError("应填写以 / 分隔的工作区相对路径", field)
    target = ws.root.joinpath(*segments)
    if not target.resolve().is_relative_to(ws.root.resolve()):
        raise ContractError("路径超出工作区", field)
    return target


def _formal_coders(ws: Workspace, path: Path, batches: list[dict]) -> dict[str, dict]:
    documents = {}
    for index, batch in enumerate(batches):
        coders = batch.get("coders")
        if not isinstance(coders, dict):
            raise ContractError("应为编码者路径映射", f"{path}:batches[{index}].coders")
        for coder, relative in coders.items():
            field = f"{path}:batches[{index}].coders.{coder}"
            target = workspace_path(ws, relative, field)
            if relative not in documents:
                documents[relative] = object_document(read_bytes(target), target)
    return documents


def _effective_trees(ws: Workspace, batches: list[dict], path: Path) -> dict:
    subjects = dict.fromkeys(checked_paper_key(batch, f"{path}:batches[{i}]")[0]
                             for i, batch in enumerate(batches))
    trees = {}
    for subject in subjects:
        tree = ws.require(f"reference.knowledge_trees.{subject}")
        try:
            points = load_knowledge_points(tree)
        except (OSError, ValueError) as exc:
            raise ContractError(str(exc), str(tree)) from exc
        by_id = {point.knowledge_point_id: point for point in points}
        if len(points) != len(by_id):
            raise ContractError("知识点 ID 重复", str(tree))
        trees[subject] = by_id
    return trees


def weight_inputs(
    ws: Workspace, path: Path, batches: list[dict], *, draft_coders: dict | None = None,
) -> tuple[dict, dict]:
    formal = batches if draft_coders is None else batches[:-1]
    coders = _formal_coders(ws, path, formal)
    coders.update(draft_coders or {})
    return coders, _effective_trees(ws, batches, path)


def recompute_weights(ws: Workspace) -> dict:
    path = ws.require(BATCHES)
    manifest = object_document(read_bytes(path), path)
    batches = formal_rows(manifest, path, "batches")
    coders, trees = weight_inputs(ws, path, batches)
    return aggregate_topic_weights(manifest, coders, trees)
