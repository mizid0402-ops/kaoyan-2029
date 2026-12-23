"""M19 learning evidence response validation; see contracts/planner_port.md.

Public ports: validate_learning_response and validate_diagnostic_response.
"""

from collections.abc import Mapping
from typing import Any

from ky.models import ContractError


def validate_learning_response(
    response: object, context: Mapping[str, Any] | None,
) -> None:
    """Require an explicit handling decision for each original note in an input."""
    notes = context.get("notes", []) if context is not None else []
    originals = {note["note_id"]: note["original_text"] for note in notes}
    if response is None and not originals:
        return
    if not isinstance(response, list):
        raise ContractError("respond to every learning note", "learning_response")
    seen: set[str] = set()
    for index, row in enumerate(response):
        path = f"learning_response[{index}]"
        if not isinstance(row, Mapping) or set(row) != {
            "note_id", "decision", "reason", "evidence_quote",
        }:
            raise ContractError("invalid learning response fields", path)
        note_id = row["note_id"]
        if not isinstance(note_id, str) or note_id not in originals or note_id in seen:
            raise ContractError("unknown or repeated note", f"{path}.note_id")
        if row["decision"] not in ("adjust", "retain", "clarify"):
            raise ContractError("expected adjust, retain or clarify", f"{path}.decision")
        reason, quote = row["reason"], row["evidence_quote"]
        if not isinstance(reason, str) or not reason.strip():
            raise ContractError("explain the handling decision", f"{path}.reason")
        if not isinstance(quote, str) or not quote.strip() or quote not in originals[note_id]:
            raise ContractError("quote must come from the original note", f"{path}.evidence_quote")
        seen.add(note_id)
    if seen != set(originals):
        raise ContractError("some learning notes have no handling decision", "learning_response")


def validate_diagnostic_response(
    response: object, context: Mapping[str, Any] | None,
) -> None:
    """Keep the onboarding user's own progress statement in planning decisions."""
    diagnostic = context.get("diagnostics") if context is not None else None
    if diagnostic is None:
        if response is not None:
            raise ContractError("no diagnostic input to respond to", "diagnostic_response")
        return
    original = diagnostic["self_study_text"]
    if not original.strip() and response is None:
        return
    path = "diagnostic_response"
    if not isinstance(response, Mapping) or set(response) != {
        "session_id", "decision", "reason", "evidence_quote",
    }:
        raise ContractError("respond to the self-study statement", path)
    if response["session_id"] != diagnostic["session_id"]:
        raise ContractError("diagnostic session does not match", path)
    if response["decision"] not in ("adjust", "retain", "clarify"):
        raise ContractError("expected adjust, retain or clarify", path)
    reason, quote = response["reason"], response["evidence_quote"]
    if not isinstance(reason, str) or not reason.strip():
        raise ContractError("explain the handling decision", path)
    if not isinstance(quote, str) or not quote.strip() or quote not in original:
        raise ContractError("quote must come from the self-study statement", path)
