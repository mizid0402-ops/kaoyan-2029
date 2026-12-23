"""M42 outline schema and stage boundary validation; contracts/stage_outline.md.

Internal validators never infer learning completion from a planned scope.
"""

from copy import deepcopy
from datetime import date, timedelta
from uuid import UUID

from ky.models import ContractError

OUTLINE_FIELDS = {"stage_key", "title", "start", "end_exclusive", "days"}
REVISION_FIELDS = {"schema_version", "outline_id", "date", "revision", "subjects", "reason"}
EXTENSION_FIELDS = {"schema_version", "kind", "outline_id", "days", "reason"}


def text(value, path):
    if not isinstance(value, str) or not value.strip():
        raise ContractError("expected non-empty text", path)
    return value


def iso_day(value, path):
    if not isinstance(value, str):
        raise ContractError("expected ISO date", path)
    try:
        result = date.fromisoformat(value)
    except ValueError as exc:
        raise ContractError("expected ISO date", path) from exc
    if result.isoformat() != value:
        raise ContractError("expected ISO date", path)
    return result


def identifier(value):
    text(value, "outline_id")
    try:
        if str(UUID(value)) != value:
            raise ValueError("expected canonical UUID")
    except ValueError as exc:
        raise ContractError("expected outline UUID", "outline_id") from exc
    return value


def subjects(value, allowed):
    if not isinstance(value, list) or not value:
        raise ContractError("expected subjects", "subjects")
    seen = set()
    for row in value:
        if not isinstance(row, dict) or set(row) != {"subject_id", "scope"}:
            raise ContractError("invalid subject scope", "subjects")
        subject = text(row["subject_id"], "subjects.subject_id")
        if subject not in allowed or subject in seen:
            raise ContractError("unknown or duplicate subject", "subjects.subject_id")
        seen.add(subject)
        text(row["scope"], "subjects.scope")
    return deepcopy(value)


def outline(value, allowed):
    if not isinstance(value, dict) or set(value) != OUTLINE_FIELDS:
        raise ContractError("invalid outline fields", "outline")
    text(value["stage_key"], "stage_key")
    text(value["title"], "title")
    start = iso_day(value["start"], "start")
    end = iso_day(value["end_exclusive"], "end_exclusive")
    if end <= start:
        raise ContractError("end must follow start", "end_exclusive")
    rows = value["days"]
    if not isinstance(rows, list) or len(rows) != (end - start).days:
        raise ContractError("days must cover outline window", "days")
    for offset, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"date", "subjects"}:
            raise ContractError("invalid day fields", "days")
        if iso_day(row["date"], "days.date") != start + timedelta(days=offset):
            raise ContractError("days must be consecutive", "days.date")
        subjects(row["subjects"], allowed)
    return deepcopy(value)


def revision(value, baseline, expected, extension_days=()):
    """A revision targets a baseline day or an appended day (extension_days)."""
    if not isinstance(value, dict) or set(value) != REVISION_FIELDS:
        raise ContractError("invalid revision fields", "revision")
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or type(value["revision"]) is not int or value["revision"] != expected
            or value["outline_id"] != baseline["outline_id"]):
        raise ContractError("invalid revision identity", "revision")
    day = iso_day(value["date"], "revision.date")
    appended = {entry["date"] for entry in extension_days}
    if (not baseline["start"] <= day.isoformat() < baseline["end_exclusive"]
            and day.isoformat() not in appended):
        raise ContractError("revision outside outline", "revision.date")
    allowed = {row["subject_id"] for entry in [*baseline["days"], *extension_days]
               for row in entry["subjects"]}
    subjects(value["subjects"], allowed)
    text(value["reason"], "revision.reason")
    return value


def extension(value, baseline, earlier_days, allowed):
    """Appended days: strictly increasing, later than the baseline and earlier appended
    days; gaps between days are allowed (only the baseline must be continuous)."""
    if not isinstance(value, dict) or set(value) != EXTENSION_FIELDS:
        raise ContractError("invalid extension fields", "extension")
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["kind"] != "outline_extension"
            or value["outline_id"] != baseline["outline_id"]):
        raise ContractError("invalid extension identity", "extension")
    text(value["reason"], "extension.reason")
    rows = value["days"]
    if not isinstance(rows, list) or not rows:
        raise ContractError("expected extension days", "days")
    last = max([date.fromisoformat(baseline["days"][-1]["date"]),
                *(date.fromisoformat(row["date"]) for row in earlier_days)])
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"date", "subjects"}:
            raise ContractError("invalid day fields", "days")
        day = iso_day(row["date"], "days.date")
        if day <= last:
            raise ContractError("extension days must be strictly increasing and later "
                                "than the existing days", "days.date")
        last = day
        subjects(row["subjects"], allowed)
    return deepcopy(value)
