"""M0 candidate views and registry writes (``contracts/workspace.md`` §6.6).

Public interfaces: ``candidate_workspace``, ``RegistrationChange``,
``prepare_registration``, and ``apply_registration``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Sequence

import yaml
from yaml.nodes import MappingNode, Node, SequenceNode

from ky.models import ContractError
from ky.file_io.atomic import replace_bytes
from ky.workspace import SubjectProfile, SupplementaryView, Workspace, workspace_from_bytes

_EXAM_INDEXES = "reference.exam_indexes"
_PAPER_SHAPES = "reference.paper_shapes."
_KNOWLEDGE_TREES = "reference.knowledge_trees."
_WEIGHT_BATCHES = "reference.weight_batches"
_TOPIC_WEIGHTS = "reference.topic_weights"


def _check_subject(workspace: Workspace, subject: str, key: str) -> None:
    if subject not in workspace.subjects:
        raise ContractError("subject is not declared", key)


def _check_path_key(workspace: Workspace, key: str, *, candidate: bool) -> None:
    if key.startswith(_PAPER_SHAPES):
        _check_subject(workspace, key[len(_PAPER_SHAPES):], key)
    elif key.startswith(_KNOWLEDGE_TREES):
        _check_subject(workspace, key[len(_KNOWLEDGE_TREES):], key)
    elif key.startswith("supplementary.") and key.endswith(".files.mapping"):
        name = key[len("supplementary."):-len(".files.mapping")]
        view = workspace.supplementary.get(name)
        if view is None or view.kind != "textbook_tree" or "mapping" in view.files:
            raise ContractError("path cannot be registered through this port", key)
    elif key != _WEIGHT_BATCHES and not (candidate and key == _TOPIC_WEIGHTS):
        raise ContractError("path cannot be registered through this port", key)


def candidate_workspace(
    workspace: Workspace,
    *,
    replace_paths: Mapping[str, Path] | None = None,
    append_exam_indexes: Mapping[str, Sequence[Path]] | None = None,
) -> Workspace:
    """View draft paths as registered, without changing the workspace or the registry."""
    paper_shapes = dict(workspace.paper_shapes)
    knowledge_trees = dict(workspace.knowledge_trees)
    exam_indexes = dict(workspace.exam_indexes)
    paths = replace_paths or {}
    for key, path in paths.items():
        _check_path_key(workspace, key, candidate=True)
        if key.startswith(_PAPER_SHAPES):
            paper_shapes[key[len(_PAPER_SHAPES):]] = path
        elif key.startswith(_KNOWLEDGE_TREES):
            knowledge_trees[key[len(_KNOWLEDGE_TREES):]] = path
    for subject, indexes in (append_exam_indexes or {}).items():
        _check_subject(workspace, subject, f"{_EXAM_INDEXES}.{subject}")
        if indexes:
            exam_indexes[subject] = exam_indexes.get(subject, ()) + tuple(indexes)
    return replace(
        workspace,
        paper_shapes=MappingProxyType(paper_shapes),
        knowledge_trees=MappingProxyType(knowledge_trees),
        exam_indexes=MappingProxyType(exam_indexes),
        weight_batches=paths.get(_WEIGHT_BATCHES, workspace.weight_batches),
        topic_weights=paths.get(_TOPIC_WEIGHTS, workspace.topic_weights),
    )


@dataclass(frozen=True)
class RegistrationChange:
    path: Path
    old_bytes: bytes
    new_bytes: bytes
    changed_keys: tuple[str, ...]


def _read_registry(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ContractError(f"cannot read workspace file: {exc}", str(path)) from exc


def _manual_registration(key: str) -> ContractError:
    return ContractError("unsupported YAML layout; register this key manually", key)


def _child(node: MappingNode, key: str) -> Node | None:
    return next((value for label, value in node.value if label.value == key), None)


def _parent_mapping(node: Node | None, keys: list[str], field: str) -> MappingNode:
    for key in keys:
        if not isinstance(node, MappingNode):
            raise _manual_registration(field)
        node = _child(node, key)
    if not isinstance(node, MappingNode):
        raise _manual_registration(field)
    return node


def _last_content(node: Node) -> Node:
    # Block collection end marks may be on the next sibling, past comments and blank lines.
    while isinstance(node, (MappingNode, SequenceNode)) and not node.flow_style:
        node = node.value[-1][1] if isinstance(node, MappingNode) else node.value[-1]
    return node


def _block_insertion(text: str, last: Node, rows: str, newline: str) -> tuple[int, str]:
    end = _last_content(last).end_mark
    line_end = text.find("\n", end.index)
    if line_end == -1:
        return len(text), newline + rows
    if text[line_end - 1] == "\r":
        line_end -= 1
    return line_end, newline + rows


def _flow_insertion(
    node: SequenceNode, paths: tuple[str, ...], newline: str,
) -> tuple[int, str]:
    if not node.value:
        return node.end_mark.index - 1, ", ".join(paths)
    separator = "," + newline + " " * node.value[0].start_mark.column
    # Insert right after the last item: everything the user wrote up to it stays byte-identical.
    return node.value[-1].end_mark.index, separator + separator.join(paths)


def _plan_insertion(
    text: str, document: Node | None, field: str, value: str | tuple[str, ...], newline: str,
) -> tuple[int, int, str]:
    *parents, key = field.split(".")
    parent = _parent_mapping(document, parents, field)
    target = _child(parent, key)
    depth = len(parents)
    if target is not None:
        if isinstance(value, str):
            raise ContractError("path is already registered", field)
        if not isinstance(target, SequenceNode):
            raise _manual_registration(field)
        if target.flow_style:
            position, fragment = _flow_insertion(target, value, newline)
        else:
            indent = " " * target.start_mark.column
            rows = newline.join(f"{indent}- {path}" for path in value)
            position, fragment = _block_insertion(text, target, rows, newline)
        return position, depth + 1, fragment

    if parent.flow_style and not parent.value and isinstance(value, str):
        return parent.end_mark.index - 1, depth, f"{key}: {value}"
    if parent.flow_style:
        raise _manual_registration(field)
    indent = " " * parent.value[0][0].start_mark.column
    scalar = value if isinstance(value, str) else f"[{', '.join(value)}]"
    position, fragment = _block_insertion(text, parent, f"{indent}{key}: {scalar}", newline)
    return position, depth, fragment


def _insert_text(text: str, insertions: Sequence[tuple[int, int, str]]) -> str:
    pieces = []
    start = 0
    # At a shared end of line, the inner block must be extended before the outer one.
    for position, _, fragment in sorted(insertions, key=lambda item: (item[0], -item[1])):
        pieces.extend((text[start:position], fragment))
        start = position
    pieces.append(text[start:])
    return "".join(pieces)


def _simple_insertion(
    text: str, node: Node | None, field: str, rows: Sequence[str], newline: str,
) -> tuple[int, int, str]:
    if not isinstance(node, MappingNode) or node.flow_style:
        raise _manual_registration(field)
    indent = " " * node.value[0][0].start_mark.column
    value = newline.join(indent + row for row in rows)
    position, fragment = _block_insertion(text, node, value, newline)
    return position, field.count(".") + 1, fragment


def _expected_workspace(
    old: Workspace,
    edits: Mapping[str, str | tuple[str, ...]], subjects: Mapping[str, Mapping[str, str]],
    grammars: Mapping[str, str], views: Mapping[str, Mapping],
) -> Workspace:
    paths = {field: old.root / value for field, value in edits.items() if isinstance(value, str)}
    expected = candidate_workspace(
        old,
        replace_paths=paths,
        append_exam_indexes={
            field[len(_EXAM_INDEXES) + 1:]: [old.root / path for path in value]
            for field, value in edits.items()
            if isinstance(value, tuple)
        },
    )
    profiles = dict(expected.subject_profiles)
    for subject, profile in subjects.items():
        profiles[subject] = SubjectProfile(
            name=profile["name"], tree_grammar=profile.get("tree_grammar"),
            domain_segment=False, features=(),
            question_source=profile["question_source"],
        )
    for subject, grammar in grammars.items():
        profiles[subject] = replace(profiles[subject], tree_grammar=grammar)
    supplementary = dict(expected.supplementary)
    for name, view_data in views.items():
        supplementary[name] = SupplementaryView(
            name, view_data["kind"], view_data["subject"], view_data["description"],
            MappingProxyType({role: expected.root / path
                              for role, path in view_data["files"].items()}),
        )
    for field, path in paths.items():
        if field.startswith("supplementary.") and field.endswith(".files.mapping"):
            name = field[len("supplementary."):-len(".files.mapping")]
            view = supplementary[name]
            files = {**view.files, "mapping": path}
            supplementary[name] = replace(view, files=MappingProxyType(files))
    return replace(
        expected, subjects=(*expected.subjects, *subjects),
        subject_profiles=MappingProxyType(profiles), supplementary=MappingProxyType(supplementary),
    )


def _check_inserted(
    source: Path, old_bytes: bytes, new_bytes: bytes,
    edits: Mapping[str, str | tuple[str, ...]], subjects: Mapping[str, Mapping[str, str]],
    grammars: Mapping[str, str], views: Mapping[str, Mapping],
) -> None:
    # Comparing parsed workspaces also catches layouts the insertion rules do not anticipate.
    old = workspace_from_bytes(source, old_bytes)
    new = workspace_from_bytes(source, new_bytes)
    expected = _expected_workspace(old, edits, subjects, grammars, views)
    if replace(new, sha256=old.sha256) != expected:
        raise ContractError("inserted paths do not match the requested edits", str(source))


def _check_request(
    workspace: Workspace,
    append_exam_indexes: Mapping[str, Sequence[str]], add_paths: Mapping[str, str],
    subjects: Mapping[str, Mapping[str, str]], grammars: Mapping[str, str],
    views: Mapping[str, Mapping],
) -> dict[str, str | tuple[str, ...]]:
    edits: dict[str, str | tuple[str, ...]] = {}
    for subject, paths in append_exam_indexes.items():
        field = f"{_EXAM_INDEXES}.{subject}"
        _check_subject(workspace, subject, field)
        if paths:
            edits[field] = tuple(paths)
    for field, path in add_paths.items():
        _check_path_key(workspace, field, candidate=False)
        edits[field] = path

    for subject, profile in subjects.items():
        if subject in workspace.subjects:
            raise ContractError("subject is already declared", f"subjects.{subject}")
        if "question_source" not in profile:
            raise ContractError(
                "required subject profile field is missing",
                f"subjects.{subject}.question_source",
            )
    for subject in grammars:
        _check_subject(workspace, subject, f"subjects.{subject}")
        if workspace.subject_profiles[subject].tree_grammar is not None:
            raise ContractError(
                "tree grammar is already registered", f"subjects.{subject}.tree_grammar",
            )
    for name, view in views.items():
        subject = str(view.get("subject"))
        _check_subject(workspace, subject, f"subjects.{subject}")
        if name in workspace.supplementary:
            raise ContractError("supplementary view is already registered", f"supplementary.{name}")
        if view.get("kind") != "textbook_tree":
            raise ContractError("unsupported supplementary kind", f"supplementary.{name}.kind")
    return edits


def _subject_insertion(
    text: str, document: MappingNode, subjects: Mapping[str, Mapping[str, str]], newline: str,
) -> tuple[int, int, str]:
    rows = []
    for subject, profile in subjects.items():
        ordered = {
            key: profile[key]
            for key in ("name", "tree_grammar", "question_source") if key in profile
        }
        dumped = yaml.safe_dump(
            ordered, default_flow_style=True, allow_unicode=True,
            sort_keys=False, width=float("inf"),
        ).strip()
        rows.append(f"{subject}: {dumped}")
    return _simple_insertion(text, _child(document, "subjects"), "subjects", rows, newline)


def _grammar_insertion(
    text: str, document: Node | None, subject: str, grammar: str, newline: str,
) -> tuple[int, int, str]:
    field = f"subjects.{subject}"
    node = _parent_mapping(document, ["subjects", subject], field)
    row = f"tree_grammar: {grammar}"
    if not node.flow_style:
        return _simple_insertion(text, node, field, [row], newline)
    # Flow profile syntax is updated in place so all existing bytes remain untouched.
    close = node.end_mark.index - 1
    previous = text[node.start_mark.index:close].rstrip()
    separator = "" if previous.endswith("{") else ", "
    return close, 2, separator + row


def _view_insertion(
    text: str, document: MappingNode, views: Mapping[str, Mapping], newline: str,
) -> tuple[int, int, str]:
    rows = []
    for name, view in views.items():
        ordered = {
            key: view[key] for key in ("kind", "subject", "description", "files") if key in view
        }
        dumped = yaml.safe_dump(
            ordered, default_flow_style=False, allow_unicode=True,
            sort_keys=False, width=float("inf"),
        ).rstrip()
        rows.append(f"{name}:")
        rows.extend("  " + line for line in dumped.splitlines())

    supplementary = _child(document, "supplementary")
    if supplementary is not None:
        return _simple_insertion(text, supplementary, "supplementary", rows, newline)
    if document.flow_style:
        raise _manual_registration("supplementary")
    nested = newline.join(["supplementary:", *("  " + row for row in rows)])
    position, fragment = _block_insertion(text, document, nested, newline)
    return position, 0, fragment


def prepare_registration(
    workspace: Workspace,
    *,
    append_exam_indexes: Mapping[str, Sequence[str]] | None = None,
    add_paths: Mapping[str, str] | None = None,
    add_subjects: Mapping[str, Mapping[str, str]] | None = None,
    add_tree_grammar: Mapping[str, str] | None = None,
    add_views: Mapping[str, Mapping] | None = None,
) -> RegistrationChange:
    """Plan insertions into the main registry and validate them without writing."""
    subjects = dict(add_subjects or {})
    grammars = dict(add_tree_grammar or {})
    views = dict(add_views or {})
    edits = _check_request(
        workspace, append_exam_indexes or {}, add_paths or {}, subjects, grammars, views,
    )

    old_bytes = _read_registry(workspace.source)
    text = old_bytes.decode("utf-8")
    document = yaml.compose(text, Loader=yaml.SafeLoader)
    newline = "\r\n" if "\r\n" in text else "\n"
    insertions = [
        _plan_insertion(text, document, field, value, newline) for field, value in edits.items()
    ]
    if subjects:
        insertions.append(_subject_insertion(text, document, subjects, newline))
    insertions.extend(
        _grammar_insertion(text, document, subject, grammar, newline)
        for subject, grammar in grammars.items()
    )
    if views:
        insertions.append(_view_insertion(text, document, views, newline))
    new_bytes = _insert_text(text, insertions).encode("utf-8")
    _check_inserted(workspace.source, old_bytes, new_bytes, edits, subjects, grammars, views)
    keys = [*edits, *(f"subjects.{subject}" for subject in subjects),
            *(f"subjects.{subject}.tree_grammar" for subject in grammars),
            *(f"supplementary.{name}" for name in views)]
    return RegistrationChange(workspace.source, old_bytes, new_bytes, tuple(keys))


def apply_registration(change: RegistrationChange) -> str:
    """Publish a prepared registration, or recognize that it has already been published."""
    current = _read_registry(change.path)
    if current == change.new_bytes:
        return "already"
    if current != change.old_bytes:
        raise ContractError("workspace registry changed; prepare again", str(change.path))
    try:
        replace_bytes(change.path, change.new_bytes)
    except OSError as exc:
        raise ContractError(f"cannot write workspace file: {exc}", str(change.path)) from exc
    return "written"
