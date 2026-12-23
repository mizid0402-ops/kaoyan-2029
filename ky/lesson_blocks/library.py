"""M57 library and subject layouts (contracts/lesson_blocks.md).

Public ports: load_lesson_block_library, resolve_lesson_layouts.
"""

from copy import deepcopy

from ky.models import ContractError, load_yaml_text
from ky.workspace import Workspace

from .schema import (VOCABULARY_FORMAT, check_definition, check_format, fields, identifier,
                     non_empty_list, text, version_one)


def load_lesson_block_library(workspace: Workspace) -> dict | None:
    """Read the optional library; a registered library must be valid."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if workspace.lesson_block_library is None:
        return None
    path = workspace.require("reference.lesson_block_library")
    try:
        data = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read lesson block library: {exc}", path.as_posix()) from exc
    return _check_library(load_yaml_text(data, source=path.as_posix()), path.as_posix())


def _check_library(value: object, path: str) -> dict:
    library = fields(value, {"schema_version", "default_layout", "card_types", "blocks"}, path)
    version_one(library["schema_version"], path + ".schema_version")
    card_types, blocks = library["card_types"], library["blocks"]
    if not isinstance(card_types, dict):
        raise ContractError("expected a mapping", path + ".card_types")
    for name, row in card_types.items():
        field = f"{path}.card_types.{name}"
        text(name, field)
        check_format(fields(row, {"format"}, field)["format"], field + ".format")
    if not isinstance(blocks, dict):
        raise ContractError("expected a mapping", path + ".blocks")
    for name, row in blocks.items():
        field = f"{path}.blocks.{name}"
        identifier(name, field)
        block = check_definition(row, field, shape="library")
        if block["kind"] == "cards" and block["card_type"] not in card_types:
            raise ContractError("unknown card type", field + ".card_type")
    _select(library["default_layout"], library, path + ".default_layout")
    return library


def _select(value: object, library: dict, path: str, *, features=None) -> list[dict]:
    selected = []
    seen = set()
    has_cards = False
    for index, item in enumerate(non_empty_list(value, path)):
        field = f"{path}[{index}]"
        name = identifier(item, field)
        block = library["blocks"].get(name)
        if block is None:
            raise ContractError("unknown lesson block", field)
        if name in seen:
            raise ContractError("duplicate lesson block", field)
        seen.add(name)
        definition = {"id": name, **deepcopy(block)}
        definition.setdefault("checks", [])
        definition.setdefault("display", {}).setdefault("default_open", False)
        if block["kind"] == "cards":
            if has_cards:
                raise ContractError("expected at most one card block", field)
            has_cards = True
            card_format = library["card_types"][block["card_type"]]["format"]
            if (card_format == VOCABULARY_FORMAT and features is not None
                    and "vocabulary" not in features):
                raise ContractError("card block requires vocabulary feature", field)
            definition["card_format"] = card_format
        selected.append(definition)
    return selected


def resolve_lesson_layouts(workspace: Workspace) -> dict:
    """Resolve the current library once into ordered, independent subject definitions."""
    library = load_lesson_block_library(workspace)
    if library is None:
        raise ContractError("no lesson block library registered", "reference.lesson_block_library")
    layouts = {}
    for subject in workspace.subjects:
        profile = workspace.subject_profiles[subject]
        selection = (library["default_layout"] if profile.lesson_blocks is None
                     else list(profile.lesson_blocks))
        layouts[subject] = _select(selection, library, f"subjects.{subject}.lesson_blocks",
                                   features=profile.features)
    return layouts
