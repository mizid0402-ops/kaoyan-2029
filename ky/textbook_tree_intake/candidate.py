"""M73 candidate inputs (contracts/textbook_tree_intake.md); internal, no public ports."""

from dataclasses import dataclass
import json
from pathlib import Path
import re

import yaml

from ky.intake_draft import Draft, read_draft
from ky.ledger import LEDGER_SUBJECT_CATEGORIES, Material, load_ledger
from ky.models import ContractError
from ky.workspace import Workspace

TREE = "knowledge_tree.yaml"
KIND = "textbook-tree"


class TextbookIntakeProblems(ValueError):
    """An intake failed a business check (CLI exit 1)."""

    def __init__(self, *problems: str) -> None:
        self.problems = problems
        super().__init__("\n".join(problems))


@dataclass(frozen=True)
class Mode:
    name: str
    key: str
    grammar: str
    registered: Path | None
    default_target: str


def current_mode(ws: Workspace, subject: str, book: str, view: str | None) -> Mode:
    if not isinstance(subject, str) or subject not in ws.subject_profiles:
        raise ContractError("科目未登记", "subject")
    profile = ws.subject_profiles[subject]
    effective = ws.knowledge_trees.get(subject)
    directory = f"data/structured_materials/{subject}"
    if view is None:
        if effective is not None and subject in ws.syllabus_versions:
            raise TextbookIntakeProblems("大纲树有多版本登记，不能直接扩；用 --view 建一棵教材树")
        return Mode("new_tree" if effective is None else "extend_tree",
                    f"reference.knowledge_trees.{subject}", profile.tree_grammar or "flat",
                    effective, f"{directory}/{TREE}")
    if not isinstance(view, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", view):
        raise ContractError("无效的补充视图名称", "view")
    if effective is None:
        raise TextbookIntakeProblems(f"{subject} 尚无生效树，不能建教材视图")
    registered = ws.supplementary.get(view)
    if registered is not None and (registered.kind != "textbook_tree"
                                   or registered.subject != subject):
        raise TextbookIntakeProblems(f"视图 {view} 不是 {subject} 的教材树视图")
    return Mode("new_view" if registered is None else "extend_view",
                f"supplementary.{view}.files.tree", "flat",
                registered.files["tree"] if registered is not None else None,
                f"{directory}/textbook_{book}.yaml")


def read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ContractError(f"无法读取文件：{exc}", str(path)) from exc


def json_bytes(document: dict) -> bytes:
    return (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def tree_bytes(document: dict | list) -> bytes:
    return yaml.safe_dump(document, allow_unicode=True, sort_keys=False,
                          width=float("inf")).encode("utf-8")


def workspace_path(ws: Workspace, relative: object, field: str) -> Path:
    if not isinstance(relative, str):
        raise ContractError("应填写以 / 分隔的工作区相对路径", field)
    segments = relative.split("/")
    if ("\\" in relative or ":" in relative
            or any(part in {"", ".", ".."} for part in segments)):
        raise ContractError("应填写以 / 分隔的工作区相对路径", field)
    target = ws.root.joinpath(*segments)
    if not target.resolve().is_relative_to(ws.root.resolve()):
        raise ContractError("路径超出工作区", field)
    return target


def materials(ws: Workspace) -> tuple[Material, ...]:
    path = ws.require("reference.ledger")
    try:
        return load_ledger(path, subject_ids=frozenset(ws.subjects) | LEDGER_SUBJECT_CATEGORIES)
    except (OSError, ValueError) as exc:
        raise ContractError(str(exc), str(path)) from exc


def textbook(ledger: tuple[Material, ...], resource: str) -> Material:
    for material in ledger:
        if material.resource_id == resource:
            return material
    raise ContractError(f"资料未登记：{resource}", "reference.ledger")


def chapter_range(chapters: list[int] | tuple[int, int] | None) -> str:
    return "all" if chapters is None else f"{chapters[0]}-{chapters[1]}"


def read_textbook_draft(ws: Workspace, intake_id: str) -> Draft:
    draft = read_draft(ws, intake_id)
    if draft.record["kind"] != KIND:
        raise ContractError("不是教材建树接入单", intake_id)
    return draft
