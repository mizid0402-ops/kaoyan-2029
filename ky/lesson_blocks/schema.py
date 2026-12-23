"""M57 shared shapes (contracts/lesson_blocks.md); no package-level public ports."""

import re

from ky.card_formats import check_card_format
from ky.models import ContractError


VOCABULARY_FORMAT = "vocabulary_v1"
_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*")


def fields(value: object, required: set[str], path: str, *, optional=()) -> dict:
    if not isinstance(value, dict):
        raise ContractError("expected a mapping", path)
    for key in value:
        if key not in required and key not in optional:
            raise ContractError("unknown field", f"{path}.{key}")
    for key in sorted(required - value.keys()):
        raise ContractError("missing field", f"{path}.{key}")
    return value


def version_one(value: object, path: str) -> None:
    if type(value) is not int or value != 1:
        raise ContractError("expected schema_version 1", path)


def text(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError("expected non-empty text", path)
    return value


def identifier(value: object, path: str) -> str:
    name = text(value, path)
    if _IDENTIFIER.fullmatch(name) is None:
        raise ContractError("invalid block identifier", path)
    return name


def non_empty_list(value: object, path: str) -> list:
    if not isinstance(value, list) or not value:
        raise ContractError("expected a non-empty list", path)
    return value


def check_format(value: object, path: str) -> None:
    check_card_format(value, path)


def check_definition(value: object, path: str, *, shape: str) -> dict:
    """Validate one library, frozen or saved definition (with its shape-specific keys)."""
    required = {"title", "kind"}
    optional = set()
    if shape != "library":
        required.update({"id", "display"})
    else:
        optional.add("display")
    required.add("payload" if shape == "saved" else "writing_instructions")
    kind = value.get("kind") if isinstance(value, dict) else None
    if kind == "cards":
        required.add("card_type")
        if shape != "library":
            required.add("card_format")
    elif kind != "markdown":
        raise ContractError("expected markdown or cards", path + ".kind")
    if shape == "frozen" or (shape == "saved" and kind == "markdown"):
        required.add("checks")
    elif shape == "library" and kind == "markdown":
        optional.add("checks")
    row = fields(value, required, path, optional=optional)
    text(row["title"], path + ".title")
    if shape != "library":
        identifier(row["id"], path + ".id")
    if shape != "saved":
        text(row["writing_instructions"], path + ".writing_instructions")
    if kind == "cards":
        text(row["card_type"], path + ".card_type")
        if shape != "library":
            check_format(row["card_format"], path + ".card_format")
    if "checks" in row:
        _check_rules(row["checks"], path + ".checks")
        if kind == "cards" and row["checks"]:
            raise ContractError("cards cannot have checks", path + ".checks")
    if "display" in row:
        _check_display(row["display"], path + ".display", explicit=shape != "library")
    return row


def _check_rules(value: object, path: str) -> None:
    if not isinstance(value, list):
        raise ContractError("expected a list", path)
    for index, rule in enumerate(value):
        field = f"{path}[{index}]"
        if not isinstance(rule, dict) or len(rule) != 1:
            raise ContractError("expected exactly one check operator", field)
        operator, operand = next(iter(rule.items()))
        field += f".{operator}"
        if operator == "contains_text":
            text(operand, field)
        elif operator == "has_heading":
            heading = fields(operand, {"level", "text"}, field)
            if type(heading["level"]) is not int or not 2 <= heading["level"] <= 6:
                raise ContractError("expected heading level 2 through 6", field + ".level")
            text(heading["text"], field + ".text")
        else:
            raise ContractError("unknown check operator", field)


def _check_display(value: object, path: str, *, explicit: bool) -> None:
    required = {"default_open"} if explicit else set()
    row = fields(value, required, path, optional={"default_open"})
    if "default_open" in row and type(row["default_open"]) is not bool:
        raise ContractError("expected a boolean", path + ".default_open")


def check_entries(value: object, path: str, *, shape: str) -> list:
    rows = non_empty_list(value, path)
    seen = set()
    has_cards = False
    for index, value in enumerate(rows):
        field = f"{path}[{index}]"
        row = check_definition(value, field, shape=shape)
        if row["id"] in seen:
            raise ContractError("duplicate lesson block", field + ".id")
        if row["kind"] == "cards":
            if has_cards:
                raise ContractError("expected at most one card block", field)
            has_cards = True
        seen.add(row["id"])
    return rows
