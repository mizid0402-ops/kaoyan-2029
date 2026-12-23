"""M57 saved content and read views (contracts/lesson_blocks.md).

Public ports: check_saved_blocks, fill_blocks, task_blocks, task_cards.
"""

import re
from copy import deepcopy

from ky.card_formats import validate_cards
from ky.models import ContractError

from .schema import VOCABULARY_FORMAT, check_entries, fields, text, version_one


_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
_FENCE = re.compile(r"[ \t]*(?:(?:[-*+]|[0-9]+[.)])[ \t]+)?(`{3,}|~{3,})(.*)")
_LEGACY_HEADING = re.compile(r"(?m)^##\s+(.+?)\s*$")


def _has_heading(markdown: str, level: int, title: str) -> bool:
    in_section = False
    fence = ""
    for line in markdown.splitlines():
        marker = _FENCE.fullmatch(line)
        if marker is not None:
            run, info = marker.groups()
            if not fence and (run[0] == "~" or "`" not in info):
                fence = run
                continue
            if fence and run[0] == fence[0] and len(run) >= len(fence) and not info.strip():
                fence = ""
                continue
        heading = None if fence else _HEADING.fullmatch(line)
        if heading:
            depth = len(heading[1])
            if depth <= level:
                name = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", heading[2] or "").strip()
                in_section = depth == level and name == title
        elif in_section and line.strip():
            return True
    return False


def _check_markdown(value: object, checks: list, path: str) -> None:
    markdown = text(value, path)
    if markdown.strip() == "待确认" or "{{" in markdown:
        raise ContractError("teaching section must contain actual content", path)
    for rule in checks:
        if "contains_text" in rule:
            literal = rule["contains_text"]
            if literal not in markdown:
                raise ContractError(f"missing required text {literal!r}", path)
        else:
            heading = rule["has_heading"]
            if not _has_heading(markdown, heading["level"], heading["text"]):
                raise ContractError(f"missing non-empty heading {heading['text']!r}", path)


def check_saved_blocks(value: object, path: str) -> None:
    """Validate the saved definitions and payloads, independent of today's configuration."""
    wrapper = fields(value, {"schema_version", "entries"}, path)
    version_one(wrapper["schema_version"], path + ".schema_version")
    entries = check_entries(wrapper["entries"], path + ".entries", shape="saved")
    for index, entry in enumerate(entries):
        field = f"{path}.entries[{index}].payload"
        if entry["kind"] == "markdown":
            payload = fields(entry["payload"], {"markdown"}, field)
            _check_markdown(payload["markdown"], entry["checks"], field + ".markdown")
        else:
            payload = fields(entry["payload"], {"cards"}, field)
            validate_cards(entry["card_format"], payload["cards"], field + ".cards")


def fill_blocks(entries: object, layout: list[dict], path: str) -> dict:
    """Bind proposal payloads to the exact frozen ID sequence (D4)."""
    if not isinstance(entries, list):
        raise ContractError("expected a list", path + ".entries")
    filled = []
    for index, (entry, definition) in enumerate(zip(entries, layout)):
        field = f"{path}.entries[{index}]"
        row = fields(entry, {"id", "payload"}, field)
        if row["id"] != definition["id"]:
            raise ContractError(f"expected lesson block {definition['id']!r}", field)
        saved = deepcopy(definition)
        del saved["writing_instructions"]
        if saved["kind"] == "cards":
            del saved["checks"]
        saved["payload"] = deepcopy(row["payload"])
        filled.append(saved)
    if len(entries) != len(layout):
        field = f"{path}.entries[{len(filled)}]"
        raise ContractError("lesson blocks must match the frozen layout", field)
    return {"schema_version": 1, "entries": filled}


def task_cards(task: dict) -> list[dict] | None:
    """Read cards from a valid new or legacy task without a configuration lookup."""
    if "lesson_blocks" in task:
        for entry in task["lesson_blocks"]["entries"]:
            if entry["kind"] == "cards":
                return entry["payload"]["cards"]
        return None
    return task.get("vocabulary_cards")


def task_blocks(task: dict) -> list[dict]:
    """Return new entries as stored, or project legacy sections and trailing cards (D3)."""
    if "lesson_blocks" in task:
        return task["lesson_blocks"]["entries"]
    body = task.get("body", "")
    headings = list(_LEGACY_HEADING.finditer(body))
    blocks = []
    intro = body[:headings[0].start()].strip() if headings else ""
    if intro:
        blocks.append({
            "id": None, "title": None, "kind": "markdown", "checks": [],
            "display": {"default_open": False}, "payload": {"markdown": intro},
        })
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(body)
        blocks.append({
            "id": None, "title": heading[1], "kind": "markdown", "checks": [],
            "display": {"default_open": index == 0},
            "payload": {"markdown": body[heading.end():end].strip()},
        })
    if "vocabulary_cards" in task:
        blocks.append({
            "id": None, "kind": "cards", "card_format": VOCABULARY_FORMAT,
            "display": {"default_open": False}, "payload": {"cards": task["vocabulary_cards"]},
        })
    return blocks
