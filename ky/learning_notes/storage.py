"""M34 internal storage and validation for ``contracts/learning_notes.md``.

This module has no package-level public port; its helpers validate local
append-only notes, interpretation versions, and effective knowledge catalogs.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from ky.knowledge import KnowledgePointError, learnable_tree, load_knowledge_points
from ky.models import ContractError
from ky.workspace import Workspace

__all__ = [
    "append_note",
    "build_notes_input",
    "learning_context",
    "load_notes",
    "submit_interpretation",
]

_NOTE_KEYS = {"schema_version", "note_id", "recorded_on", "original_text"}
_INPUT_KEYS = {
    "schema_version", "kind", "input_id", "as_of", "knowledge_point_id",
    "knowledge_point_catalog", "notes",
}
_INPUT_NOTE_KEYS = {"note", "latest_interpretation"}
_NOTE_VIEW_KEYS = _NOTE_KEYS | {"latest_interpretation"}
_INTERPRETATION_KEYS = {
    "schema_version", "note_id", "version", "input_id", "knowledge_points",
    "difficulties", "preferences", "burdens", "review_suggestions",
}
_PROPOSAL_KEYS = {
    "schema_version", "kind", "input_id", "note_id", "based_on_version",
    "interpretation",
}
_ACTIVITIES = {"touched", "practiced", "attempted", "unknown"}
_TEMPORARY_NAME = re.compile(
    r"^\.(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|"
    r"[1-9][0-9]*)\.json\.[a-z0-9_]{8}\.tmp$"
)


class _DuplicateJsonKey(ValueError):
    pass


def _check_workspace(workspace: object) -> Workspace:
    if not isinstance(workspace, Workspace):
        raise ContractError("workspace must be a Workspace", "workspace")
    return workspace


def _check_date(value: object, path: str) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ContractError("expected a date", path)
    return value


def _nonempty(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError("expected a non-empty string", path)
    return value


def _mapping(value: object, expected: set[str], path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError("expected an object", path)
    if any(not isinstance(key, str) for key in value):
        raise ContractError("object keys must be strings", path)
    unknown = set(value) - expected
    missing = expected - set(value)
    if unknown:
        key = sorted(unknown)[0]
        raise ContractError(f"unknown field: {key}", f"{path}.{key}".strip("."))
    if missing:
        key = sorted(missing)[0]
        raise ContractError(f"required field is missing: {key}", f"{path}.{key}".strip("."))
    return value


def _version(value: object, path: str) -> int:
    if type(value) is not int or value < 1:
        raise ContractError("expected a positive integer", path)
    return value


def _schema_version(value: object, path: str) -> None:
    if type(value) is not int or value != 1:
        raise ContractError("schema_version must be integer 1", path)


def _parse_date(value: object, path: str) -> date:
    if not isinstance(value, str):
        raise ContractError("date must be an ISO date string", path)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ContractError("date must be an ISO date string", path) from exc
    if parsed.isoformat() != value:
        raise ContractError("date must be an ISO date string", path)
    return parsed


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJsonKey(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON number: {value}")


def _read_json(path: Path) -> object:
    try:
        text = path.read_bytes().decode("utf-8")
        return json.loads(
            text,
            object_pairs_hook=_strict_object,
            parse_constant=_reject_json_constant,
        )
    except (OSError, UnicodeError, json.JSONDecodeError, _DuplicateJsonKey, ValueError) as exc:
        raise ContractError(f"cannot read valid JSON: {exc}", path.as_posix()) from exc


def _json_bytes(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")


def _write_once(path: Path, data: bytes) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent,
        )
    except OSError as exc:
        raise ContractError(f"cannot prepare file: {exc}", path.as_posix()) from exc
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        if temporary.read_bytes() != data:
            raise ContractError("temporary write verification failed", path.as_posix())
        try:
            os.link(temporary, path)
        except FileExistsError as exc:
            raise ContractError("target already exists", path.as_posix()) from exc
        except OSError as exc:
            raise ContractError(f"cannot publish file: {exc}", path.as_posix()) from exc
    except OSError as exc:
        raise ContractError(f"cannot write file: {exc}", path.as_posix()) from exc
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _checked_child(parent: Path, name: str, field: str) -> Path:
    base = parent.resolve(strict=False)
    child = (parent / name).resolve(strict=False)
    try:
        child.relative_to(base)
    except ValueError as exc:
        raise ContractError("path resolves outside its registered directory", field) from exc
    return parent / name


def _notes_root(workspace: Workspace, *, writing: bool) -> Path | None:
    if workspace.learning_notes is None:
        if writing:
            raise ContractError("not registered", "state.learning_notes")
        return None
    return workspace.write_target("state.learning_notes")


def _catalog(workspace: Workspace) -> dict[str, dict[str, Any]]:
    catalog: dict[str, dict[str, Any]] = {}
    for subject in workspace.subjects:
        tree_path = workspace.knowledge_trees.get(subject)
        if tree_path is None:
            continue
        profile = workspace.subject_profiles.get(subject)
        if profile is None or profile.tree_grammar is None:
            raise ContractError("registered tree has no tree grammar", f"subjects.{subject}")
        try:
            points = load_knowledge_points(workspace.require(f"reference.knowledge_trees.{subject}"))
            outline = learnable_tree(points, profile.tree_grammar)
        except (ContractError, KnowledgePointError, OSError, ValueError) as exc:
            path = getattr(exc, "path", "") or f"reference.knowledge_trees.{subject}"
            raise ContractError(f"cannot load effective knowledge tree: {exc}", path) from exc
        trackers = set(outline.trackers)
        for point in points:
            point_id = point.knowledge_point_id
            if point_id in trackers:
                continue
            if point_id in catalog:
                raise ContractError("duplicate effective knowledge point ID", point_id)
            catalog[point_id] = {
                "knowledge_point_id": point_id,
                "title": point.title,
                "scope": point.scope,
            }
    return catalog


def _validate_quotes(value: object, original_text: str, path: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ContractError("evidence_quotes must be a non-empty list", path)
    quotes: list[str] = []
    for index, quote in enumerate(value):
        quote_path = f"{path}[{index}]"
        text = _nonempty(quote, quote_path)
        if text not in original_text:
            raise ContractError("quote is not an exact substring of the original note", quote_path)
        quotes.append(text)
    return quotes


def _validate_interpretation(
    raw: object,
    *,
    note: Mapping[str, Any],
    catalog: Mapping[str, Mapping[str, Any]],
    expected_version: int,
    expected_input_id: str,
    path: str,
) -> dict[str, Any]:
    value = _mapping(raw, _INTERPRETATION_KEYS, path)
    _schema_version(value["schema_version"], f"{path}.schema_version")
    if value["note_id"] != note["note_id"]:
        raise ContractError("note_id does not match the original note", f"{path}.note_id")
    if type(value["version"]) is not int or value["version"] != expected_version:
        raise ContractError("unexpected interpretation version", f"{path}.version")
    input_id = _nonempty(value["input_id"], f"{path}.input_id")
    if input_id != expected_input_id:
        raise ContractError("input_id does not match its package", f"{path}.input_id")

    original = note["original_text"]
    points = _validate_knowledge_points(value["knowledge_points"], original, catalog,
                                        f"{path}.knowledge_points")
    difficulties = _validate_descriptions(value["difficulties"], original,
                                          f"{path}.difficulties")
    preferences = _validate_descriptions(value["preferences"], original,
                                         f"{path}.preferences")
    burdens = _validate_descriptions(value["burdens"], original, f"{path}.burdens")
    suggestions = _validate_suggestions(value["review_suggestions"], original, catalog,
                                        f"{path}.review_suggestions")
    return {
        "schema_version": 1,
        "note_id": note["note_id"],
        "version": expected_version,
        "input_id": input_id,
        "knowledge_points": points,
        "difficulties": difficulties,
        "preferences": preferences,
        "burdens": burdens,
        "review_suggestions": suggestions,
    }


def _validate_knowledge_points(raw, original, catalog, path):
    if not isinstance(raw, list):
        raise ContractError("expected a list", path)
    values = []
    keys = {"knowledge_point_id", "activity", "mention", "evidence_quotes", "uncertainty"}
    for index, entry in enumerate(raw):
        item_path = f"{path}[{index}]"
        item = _mapping(entry, keys, item_path)
        point_id = item["knowledge_point_id"]
        if point_id is not None:
            point_id = _nonempty(point_id, f"{item_path}.knowledge_point_id")
            if point_id not in catalog:
                raise ContractError(
                    "knowledge point is not in the effective learnable catalog",
                    f"{item_path}.knowledge_point_id",
                )
        activity = item["activity"]
        if not isinstance(activity, str) or activity not in _ACTIVITIES:
            raise ContractError("unknown activity", f"{item_path}.activity")
        mention = _nonempty(item["mention"], f"{item_path}.mention")
        uncertainty = item["uncertainty"]
        if uncertainty is not None:
            uncertainty = _nonempty(uncertainty, f"{item_path}.uncertainty")
        values.append({
            "knowledge_point_id": point_id,
            "activity": activity,
            "mention": mention,
            "evidence_quotes": _validate_quotes(
                item["evidence_quotes"], original, f"{item_path}.evidence_quotes"
            ),
            "uncertainty": uncertainty,
        })
    return values


def _validate_descriptions(raw, original, path):
    if not isinstance(raw, list):
        raise ContractError("expected a list", path)
    values = []
    for index, entry in enumerate(raw):
        item_path = f"{path}[{index}]"
        item = _mapping(entry, {"description", "evidence_quotes"}, item_path)
        values.append({
            "description": _nonempty(item["description"], f"{item_path}.description"),
            "evidence_quotes": _validate_quotes(
                item["evidence_quotes"], original, f"{item_path}.evidence_quotes"
            ),
        })
    return values


def _validate_suggestions(raw, original, catalog, path):
    if not isinstance(raw, list):
        raise ContractError("expected a list", path)
    values = []
    for index, entry in enumerate(raw):
        item_path = f"{path}[{index}]"
        item = _mapping(entry, {"knowledge_point_id", "description", "evidence_quotes"},
                        item_path)
        point_id = item["knowledge_point_id"]
        if point_id is not None:
            point_id = _nonempty(point_id, f"{item_path}.knowledge_point_id")
            if point_id not in catalog:
                raise ContractError("knowledge point is not in the effective learnable catalog",
                                    f"{item_path}.knowledge_point_id")
        values.append({
            "knowledge_point_id": point_id,
            "description": _nonempty(item["description"], f"{item_path}.description"),
            "evidence_quotes": _validate_quotes(
                item["evidence_quotes"], original, f"{item_path}.evidence_quotes"
            ),
        })
    return values


def _validate_note(raw: object, *, source: Path, expected_day: date) -> dict[str, Any]:
    path = source.as_posix()
    note = _mapping(raw, _NOTE_KEYS, path)
    _schema_version(note["schema_version"], f"{path}.schema_version")
    note_id = _nonempty(note["note_id"], f"{path}.note_id")
    try:
        if str(UUID(note_id)) != note_id:
            raise ValueError("non-canonical UUID")
    except ValueError as exc:
        raise ContractError("note_id must be a canonical UUID", f"{path}.note_id") from exc
    if source.stem != note_id:
        raise ContractError("filename does not match note_id", f"{path}.note_id")
    recorded_on = _parse_date(note["recorded_on"], f"{path}.recorded_on")
    if recorded_on != expected_day or source.parent.name != recorded_on.isoformat():
        raise ContractError("note path does not match recorded_on", f"{path}.recorded_on")
    original = _nonempty(note["original_text"], f"{path}.original_text")
    return {
        "schema_version": 1,
        "note_id": note_id,
        "recorded_on": recorded_on.isoformat(),
        "original_text": original,
    }


def _load_originals(workspace: Workspace) -> tuple[dict[str, Any], ...]:
    root = _notes_root(workspace, writing=False)
    if root is None:
        return ()
    try:
        if not root.exists():
            return ()
        if not root.is_dir():
            raise ContractError("registered notes path must be a directory", "state.learning_notes")
        return tuple(_load_note_files(root).values())
    except OSError as exc:
        raise ContractError(str(exc), exc.filename or root.as_posix()) from exc


def _load_history(workspace: Workspace, *, writing: bool = False):
    root = _notes_root(workspace, writing=writing)
    catalog = _catalog(workspace)
    if root is None or not root.exists():
        return (), {}, catalog
    if not root.is_dir():
        raise ContractError("registered notes path must be a directory", "state.learning_notes")
    _validate_store_entries(root)
    notes = _load_note_files(root)
    versions = _load_interpretation_files(root, notes, catalog)
    entries = _assemble_history(notes, versions)
    return entries, versions, catalog


def _validate_store_entries(root: Path) -> None:
    allowed_root = {"notes", "interpretations", "visibility"}
    unexpected = {child.name for child in root.iterdir()} - allowed_root
    if unexpected:
        name = sorted(unexpected)[0]
        raise ContractError("unexpected entry in notes store", (root / name).as_posix())
    visibility = root / "visibility"
    if visibility.exists() and not visibility.is_dir():
        raise ContractError("visibility must be a directory", visibility.as_posix())


def _load_note_files(root: Path) -> dict[str, dict[str, Any]]:
    notes: dict[str, dict[str, Any]] = {}
    notes_dir = _checked_child(root, "notes", "state.learning_notes.notes")
    if notes_dir.exists():
        if not notes_dir.is_dir():
            raise ContractError("notes must be a directory", notes_dir.as_posix())
        for day_dir in sorted(notes_dir.iterdir(), key=lambda path: path.name):
            if not day_dir.is_dir():
                raise ContractError("date entry must be a directory", day_dir.as_posix())
            day = _parse_date(day_dir.name, day_dir.as_posix())
            for source in sorted(day_dir.iterdir(), key=lambda path: path.name):
                if _is_learning_note_temporary(source):
                    continue
                if not source.is_file() or source.suffix != ".json":
                    raise ContractError("note entry must be a JSON file", source.as_posix())
                note = _validate_note(_read_json(source), source=source, expected_day=day)
                if note["note_id"] in notes:
                    raise ContractError("duplicate note_id", f"{source.as_posix()}.note_id")
                notes[note["note_id"]] = note
    return notes


def _load_interpretation_files(root, notes, catalog):
    versions: dict[str, list[dict[str, Any]]] = {note_id: [] for note_id in notes}
    versions_dir = _checked_child(root, "interpretations", "state.learning_notes.interpretations")
    if versions_dir.exists():
        if not versions_dir.is_dir():
            raise ContractError("interpretations must be a directory", versions_dir.as_posix())
        for note_dir in sorted(versions_dir.iterdir(), key=lambda path: path.name):
            if not note_dir.is_dir() or note_dir.name not in notes:
                raise ContractError("interpretation has no matching note", note_dir.as_posix())
            files = _ordered_interpretation_files(note_dir)
            for expected_version, source in enumerate(files, start=1):
                raw = _read_json(source)
                raw_mapping = _mapping(raw, _INTERPRETATION_KEYS, source.as_posix())
                input_id = _nonempty(raw_mapping["input_id"], f"{source.as_posix()}.input_id")
                interpretation = _validate_interpretation(
                    raw,
                    note=notes[note_dir.name],
                    catalog=catalog,
                    expected_version=expected_version,
                    expected_input_id=input_id,
                    path=source.as_posix(),
                )
                versions[note_dir.name].append(interpretation)
    return versions


def _ordered_interpretation_files(note_dir: Path) -> list[Path]:
    numbered = []
    for source in note_dir.iterdir():
        if _is_learning_note_temporary(source):
            continue
        if not source.is_file() or source.suffix != ".json":
            raise ContractError("interpretation entry must be a JSON file", source.as_posix())
        try:
            version = int(source.stem)
        except ValueError as exc:
            raise ContractError("interpretation filename must be a version",
                                source.as_posix()) from exc
        if version < 1 or source.stem != str(version):
            raise ContractError("interpretation filename must be a positive version",
                                source.as_posix())
        numbered.append((version, source))
    numbered.sort(key=lambda item: item[0])
    for expected_version, (actual_version, source) in enumerate(numbered, start=1):
        if actual_version != expected_version:
            raise ContractError("interpretation versions must be contiguous", source.as_posix())
    return [source for _, source in numbered]


def _is_learning_note_temporary(path: Path) -> bool:
    return path.is_file() and _TEMPORARY_NAME.fullmatch(path.name) is not None


def _assemble_history(notes, versions):
    entries = []
    for note in notes.values():
        current = versions[note["note_id"]]
        entries.append({
            **note,
            "latest_interpretation": current[-1] if current else None,
        })
    entries.sort(key=lambda item: (item["recorded_on"], item["note_id"]))
    return tuple(entries)


def _check_knowledge_point(value, catalog, path):
    if value is None:
        return None
    point_id = _nonempty(value, path)
    if point_id not in catalog:
        raise ContractError("knowledge point is not in the effective learnable catalog", path)
    return point_id


