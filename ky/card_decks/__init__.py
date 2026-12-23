"""M59 concept card decks (contracts/card_decks.md).

Ports: load_card_deck, concept_subjects, deck_candidates,
deck_candidates_from_history, and concept_task_cards.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import date

from ky.card_formats import validate_cards
from ky.daily_learning_content import load_content_history
from ky.lesson_blocks import task_blocks
from ky.models import ContractError, load_yaml_text
from ky.workspace import Workspace

__all__ = ["concept_subjects", "concept_task_cards", "deck_candidates",
           "deck_candidates_from_history", "load_card_deck"]

_CARD_ID = re.compile(r"[a-z0-9][a-z0-9_-]*")


def load_card_deck(workspace: Workspace, subject_id: str) -> list[dict]:
    """Read the registered deck; a broken source is not an exhausted deck."""
    path = workspace.require(f"reference.card_sources.{subject_id}.concept_v1.path")
    label = path.as_posix()
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read concept card deck: {exc}", label) from exc
    deck = load_yaml_text(raw, source=label)
    if not isinstance(deck, dict) or deck.keys() != {"schema_version", "cards"}:
        raise ContractError("expected schema_version and cards", label)
    if type(deck["schema_version"]) is not int or deck["schema_version"] != 1:
        raise ContractError("expected schema version 1", f"{label}.schema_version")
    _validate_deck_cards(deck["cards"], f"{label}.cards")
    return deck["cards"]


def _validate_deck_cards(cards: object, label: str) -> None:
    if not isinstance(cards, list):
        raise ContractError("expected a list", label)
    faces = []
    for index, card in enumerate(cards):
        field = f"{label}[{index}]"
        if not isinstance(card, dict):
            raise ContractError("expected a mapping", field)
        if "knowledge_point_ids" in card:
            ids = card["knowledge_point_ids"]
            if (not isinstance(ids, list) or not ids
                    or any(not isinstance(item, str) or not item.strip() for item in ids)):
                raise ContractError("expected a non-empty text list",
                                    f"{field}.knowledge_point_ids")
        faces.append({key: value for key, value in card.items() if key != "knowledge_point_ids"})
    # P4c1-2: the deck owns IDs and reference metadata, not a second card-face schema.
    validate_cards("concept_v1", faces, label)
    for index, face in enumerate(faces):
        if not _CARD_ID.fullmatch(face["card_id"]):
            raise ContractError("invalid card_id", f"{label}[{index}].card_id")


def concept_subjects(workspace: Workspace) -> list[str]:
    """Concept sources in registry subject order, regardless of subject features."""
    return [subject for subject in workspace.subjects
            if "concept_v1" in workspace.card_sources.get(subject, {})]


def concept_task_cards(task: Mapping) -> list[dict]:
    """Read concept faces from a formal task snapshot, not the current deck."""
    if "lesson_blocks" not in task:
        return []
    for block in task_blocks(task):
        if block.get("card_format") == "concept_v1":
            return block["payload"]["cards"]
    return []


def deck_candidates(workspace: Workspace, subject_id: str, *, limit: int = 20) -> list[dict]:
    """Return cards not yet issued in this subject, in deck order."""
    if type(limit) is not int or limit <= 0:
        raise ContractError("expected a positive integer", "limit")
    return deck_candidates_from_history(
        workspace, subject_id, load_content_history(workspace, date.max), limit=limit)


def deck_candidates_from_history(
    workspace: Workspace, subject_id: str, history: Iterable[Mapping], *, limit: int = 20,
) -> list[dict]:
    """Apply the same selection to the history already read by M45 (P4c1-3)."""
    if type(limit) is not int or limit <= 0:
        raise ContractError("expected a positive integer", "limit")
    cards = load_card_deck(workspace, subject_id)
    issued = {card["card_id"] for course in history for task in course["tasks"]
              if task["subject_id"] == subject_id for card in concept_task_cards(task)}
    return [card for card in cards if card["card_id"] not in issued][:limit]
