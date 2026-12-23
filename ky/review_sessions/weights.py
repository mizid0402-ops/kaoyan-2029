"""M44 time evidence and load weights; contracts/review_sessions.md.

Public port: review_time_weight. Other helpers remain internal to M44.
"""

from datetime import date

from ky.models import ContractError
from ky.learning_record_scope import visible_learning_notes

from .policy import _validate


def review_time_weight(days, policy):
    """Combine a recent-consolidation term with a bounded stale-review term."""
    if type(days) is not int or days < 0:
        raise ContractError("expected nonnegative days", "days")
    checked = _validate(policy)
    return 1 + checked["recent_strength"] / (days + 1) + min(days / checked["stale_days"], 1)


def note_contacts(workspace, learning, day):
    """Use interpreted study-note dates as explicitly labelled proxies, never title parsing."""
    result = {}
    notes = visible_learning_notes(workspace, (learning or {}).get("notes", []))
    for note in notes:
        interpretation = note.get("interpretation") or {}
        for point in interpretation.get("knowledge_points", []):
            if point["activity"] == "unknown" or point.get("uncertainty"):
                continue
            key = point.get("knowledge_point_id")
            if key is None:
                continue
            recorded = date.fromisoformat(note["recorded_on"])
            if recorded > day:
                raise ContractError("future note date", "learning.notes.recorded_on")
            if key not in result or recorded > result[key]:
                result[key] = recorded
    return result


def topic_load(item, day, contacts, policy):
    contact = item.last_reviewed_on or item.introduced_on
    basis = "last_reviewed_on" if item.last_reviewed_on else "introduced_on"
    proxy = contacts.get(item.knowledge_point_id)
    if proxy is not None and proxy > contact:
        contact, basis = proxy, "note_recorded_on_proxy"
    if contact > day:
        raise ContractError("future review contact", f"items.{item.review_id}.date")
    factor = 1 + policy["lapse_step"] * min(item.schedule.lapses, policy["lapse_cap"])
    if item.last_quality is not None and item.last_quality < 3:
        factor *= policy["incorrect_factor"]
    return {"review_id": item.review_id, "knowledge_point_id": item.knowledge_point_id,
            "weight": review_time_weight((day - contact).days, policy) * factor,
            "contact_on": contact.isoformat(), "date_basis": basis}


def vocabulary_load(candidates, day, policy):
    rows = []
    for row in candidates:
        contact = max(row["source_date"], row.get("last_reviewed_on") or "")
        age = (day - date.fromisoformat(contact)).days
        rows.append({**row, "base_weight": row["weight"],
                     "weight": row["weight"] * review_time_weight(age, policy)})
    return rows
