"""M37 proposal validation; see contracts/initial_stage.md."""

from collections.abc import Mapping
from datetime import date

from ky.models import ContractError

from .sources import validate_initial_stage_sources


def validate_proposal(value: object, package: dict, snapshot: dict) -> dict:
    fields = {"schema_version", "kind", "input_id", "plan_id", "note_id",
              "source_kind", "start", "end_exclusive", "available_minutes",
              "overall_route", "phases"}
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ContractError("invalid proposal fields", "proposal")
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["kind"] != "initial_stage_proposal"
            or value["source_kind"] != "self_report"):
        raise ContractError("invalid proposal identity", "proposal.kind")
    for key in ("input_id", "plan_id", "note_id", "start", "end_exclusive"):
        expected = package["note"]["note_id"] if key == "note_id" else package[key]
        if value[key] != expected:
            raise ContractError("proposal does not match input", key)
    if value["available_minutes"] != snapshot["available_minutes"]:
        raise ContractError("proposal budget is stale", "available_minutes")
    if snapshot["blockers"]:
        raise ContractError("; ".join(snapshot["blockers"]), "context.blockers")
    if not isinstance(value["overall_route"], str) or not value["overall_route"].strip():
        raise ContractError("expected plan description", "overall_route")
    points = {row["knowledge_point_id"]: row for row in snapshot["knowledge_points"]}
    phases, minutes = _validate_phases(value["phases"], package, snapshot,
                                        points)
    for subject, used in minutes.items():
        if used > snapshot["available_minutes"].get(subject, 0):
            raise ContractError("stage exceeds subject budget", f"available_minutes.{subject}")
    for phase in phases:
        validate_initial_stage_sources(phase["content"], snapshot["materials"],
                                       snapshot["_source_texts"])
    return {**dict(value), "phases": phases}


def _validate_phases(phases: object, package: dict, snapshot: dict,
                     points: dict) -> tuple[list[dict], dict[str, int]]:
    if not isinstance(phases, list) or not phases:
        raise ContractError("phases must be non-empty", "phases")
    minutes = {}
    end = date.fromisoformat(package["end_exclusive"])
    start = date.fromisoformat(package["start"])
    normalized = []
    prior_end = None
    daily_budget = snapshot["daily_budget"]
    for index, phase in enumerate(phases):
        field = f"phases[{index}]"
        if not isinstance(phase, Mapping) or set(phase) != {
                "index", "start", "end_exclusive", "content"}:
            raise ContractError("invalid phase fields", field)
        if type(phase["index"]) is not int or phase["index"] != index:
            raise ContractError("phase index must be consecutive", field + ".index")
        phase_start, phase_end = _date(phase["start"], field + ".start"), _date(
            phase["end_exclusive"], field + ".end_exclusive")
        if phase_end <= phase_start or phase_start < start or phase_end > end:
            raise ContractError("phase dates outside input window", field)
        if prior_end is not None and phase_start != prior_end:
            raise ContractError("phase intervals must be consecutive", field + ".start")
        prior_end = phase_end
        content = phase["content"]
        if not isinstance(content, list) or not content:
            raise ContractError("content must be non-empty", field + ".content")
        rows = []
        phase_minutes = {}
        for item_index, item in enumerate(content):
            rows.append(_content_item(item, f"{field}.content[{item_index}]", points,
                                      snapshot["subjects"], phase_minutes))
        phase_budget = {}
        for day in _days(phase_start, phase_end):
            for subject, amount in daily_budget[day].items():
                phase_budget[subject] = phase_budget.get(subject, 0) + amount
        for subject, used in phase_minutes.items():
            if used > phase_budget.get(subject, 0):
                raise ContractError("phase exceeds subject budget",
                                    f"{field}.content.{subject}.estimated_minutes")
            minutes[subject] = minutes.get(subject, 0) + used
        normalized.append({**dict(phase), "content": rows})
    if normalized[0]["start"] != start.isoformat() or prior_end != end:
        raise ContractError("phases must cover the input window", "phases")
    return normalized, minutes


def _days(start: date, end: date):
    current = start
    while current < end:
        yield current.isoformat()
        current = date.fromordinal(current.toordinal() + 1)


def _date(value: object, path: str) -> date:
    if not isinstance(value, str):
        raise ContractError("expected ISO date", path)
    try:
        day = date.fromisoformat(value)
    except ValueError as exc:
        raise ContractError("expected ISO date", path) from exc
    if day.isoformat() != value:
        raise ContractError("expected ISO date", path)
    return day


def _content_item(item, field, points, subjects, minutes):
    required = {"subject_id", "knowledge_point_ids", "activity", "quantity", "unit",
                "estimated_minutes", "citations"}
    if not isinstance(item, Mapping) or set(item) != required:
        raise ContractError("invalid content fields", field)
    subject = item["subject_id"]
    if subject not in subjects:
        raise ContractError("unknown subject", field + ".subject_id")
    ids = item["knowledge_point_ids"]
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(point, str) or not point for point in ids)
            or len(set(ids)) != len(ids)
            or any(point not in points or points[point]["subject_id"] != subject
                   or not points[point]["day_assessable"] for point in ids)):
        raise ContractError("unknown or non-daily knowledge point",
                            field + ".knowledge_point_ids")
    for key in ("activity", "unit"):
        if not isinstance(item[key], str) or not item[key].strip():
            raise ContractError("expected non-empty text", field + "." + key)
    quantity, estimate = item["quantity"], item["estimated_minutes"]
    if type(quantity) is not int or quantity < 1:
        raise ContractError("expected positive integer", field + ".quantity")
    if type(estimate) is not int or estimate < 1:
        raise ContractError("expected positive integer", field + ".estimated_minutes")
    minutes[subject] = minutes.get(subject, 0) + estimate
    citations = item["citations"]
    if not isinstance(citations, list) or not citations:
        raise ContractError("expected source citations", field + ".citations")
    normalized_citations = []
    for index, citation in enumerate(citations):
        path = f"{field}.citations[{index}]"
        if not isinstance(citation, Mapping) or set(citation) != {"resource_id", "locator"}:
            raise ContractError("invalid citation fields", path)
        if not isinstance(citation["resource_id"], str) or not citation["resource_id"].strip():
            raise ContractError("expected resource ID", path + ".resource_id")
        locator = citation["locator"]
        if not isinstance(locator, Mapping):
            raise ContractError("expected locator", path + ".locator")
        if locator.get("type") == "pages":
            if (set(locator) != {"type", "start", "end"} or type(locator["start"]) is not int
                    or type(locator["end"]) is not int or locator["start"] < 1
                    or locator["end"] < locator["start"]):
                raise ContractError("invalid page locator", path + ".locator")
        elif locator.get("type") == "quote":
            if set(locator) != {"type", "quote"} or not isinstance(locator["quote"], str):
                raise ContractError("invalid quote locator", path + ".locator")
        else:
            raise ContractError("expected pages or quote locator", path + ".locator")
        normalized_citations.append(dict(citation))
    return {**dict(item), "citations": normalized_citations}
