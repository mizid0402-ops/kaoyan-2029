"""goal_delivery response submission (contracts/goal_delivery.md).

Public ports: load_response_file and submit_response.
"""

from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from pathlib import Path

from ky.goal_store import ResponseReceipt, load_day_plan_mapping, validate_response_receipt
from ky.learner_profile import record_step_attempts
from ky.models import ContractError, load_yaml_text
from ky.requirement_graph import RequirementGraph
from ky.step_evidence import assess_attempt, locate_frontier, validate_log

from .model import AttemptEvaluation, ResponseSubmissionResult


_RESPONSE_KEYS = (
    "schema_version", "kind", "response_id", "plan_id", "subject_id", "day", "graph_id",
    "graph_revision", "attempts",
)


def _response_mapping(raw: object, source: str) -> Mapping:
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", source)
    for key in raw:
        if key not in _RESPONSE_KEYS:
            raise ContractError("unknown field", f"{source}.{key}")
    for key in _RESPONSE_KEYS:
        if key not in raw:
            raise ContractError("required field is missing", f"{source}.{key}")
    if type(raw["schema_version"]) is not int or raw["schema_version"] != 1:
        raise ContractError("expected schema version 1", f"{source}.schema_version")
    if raw["kind"] != "goal_response":
        raise ContractError("expected 'goal_response'", f"{source}.kind")
    for key in ("response_id", "plan_id", "subject_id", "graph_id"):
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise ContractError("expected non-empty text", f"{source}.{key}")
    if not isinstance(raw["attempts"], list) or not raw["attempts"]:
        raise ContractError("expected a non-empty list", f"{source}.attempts")
    return raw


def _response_day(raw: object, path: str) -> date:
    if not isinstance(raw, str):
        raise ContractError("expected an ISO date string (YYYY-MM-DD)", path)
    try:
        day = date.fromisoformat(raw)
    except ValueError as exc:
        raise ContractError("expected an ISO date string (YYYY-MM-DD)", path) from exc
    if day.isoformat() != raw:
        raise ContractError("expected an ISO date string (YYYY-MM-DD)", path)
    return day


def _reject_placeholders(row: Mapping, source: str) -> None:
    for key, value in row.items():
        if isinstance(value, str) and value.strip().startswith("<fill:"):
            raise ContractError("模板占位符未填写", f"{source}.{key}")
    for index, attempt in enumerate(row["attempts"]):
        if isinstance(attempt, Mapping):
            for key, value in attempt.items():
                if isinstance(value, str) and value.strip().startswith("<fill:"):
                    raise ContractError("模板占位符未填写", f"{source}.attempts[{index}].{key}")


def load_response_file(path: Path, *, graph: RequirementGraph) -> ResponseReceipt:
    """Read one strict UTF-8 response YAML and validate its M82 attempts."""
    if not isinstance(path, Path):
        raise ContractError("expected a Path", "path")
    if not isinstance(graph, RequirementGraph):
        raise ContractError("expected a RequirementGraph", "graph")
    source = path.as_posix()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read response YAML: {exc}", source) from exc
    row = _response_mapping(load_yaml_text(text, source=source), source)
    _reject_placeholders(row, source)
    day = _response_day(row["day"], f"{source}.day")
    try:
        log = validate_log({
            "schema_version": 1, "kind": "step_evidence", "subject_id": row["subject_id"],
            "graph_id": row["graph_id"], "graph_revision": row["graph_revision"],
            "attempts": row["attempts"],
        }, graph=graph, source=source)
    except ContractError as exc:
        raise ContractError(exc.message, f"{source}.{exc.path}") from exc
    return ResponseReceipt(1, "goal_response", row["response_id"], row["plan_id"],
                           row["subject_id"], day, row["graph_id"], row["graph_revision"],
                           log.attempts)


def _validate_submission(store_root, receipt, graph, profile_root, landing_root, dry_run) -> None:
    for value, expected, field in (
        (store_root, Path, "store_root"), (receipt, ResponseReceipt, "receipt"),
        (graph, RequirementGraph, "graph"),
    ):
        if not isinstance(value, expected):
            raise ContractError(f"expected a {expected.__name__}", field)
    if landing_root is not None and not isinstance(landing_root, Path):
        raise ContractError("expected a Path or None", "landing_root")
    if profile_root is not None and not isinstance(profile_root, Path):
        raise ContractError("expected a Path or None", "profile_root")
    if type(dry_run) is not bool:
        raise ContractError("expected a boolean", "dry_run")
    validate_response_receipt(receipt, graph=graph)


def _evaluate(base_log, receipt, graph):
    current = base_log
    evaluations = []
    for attempt in receipt.attempts:
        current, assessment, status = assess_attempt(current, attempt, graph=graph)
        evaluations.append(AttemptEvaluation(
            attempt.id, attempt.requirement_id, attempt.evidence_source, attempt.outcome,
            assessment.counts_for_pass, status.state, assessment.ignored_reason or "",
        ))
    return current, tuple(evaluations)


def submit_response(
    store_root: Path, receipt: ResponseReceipt, *, graph: RequirementGraph,
    profile_root: Path | None = None, landing_root: Path | None = None,
    dry_run: bool = False,
) -> ResponseSubmissionResult:
    """Persist M82 attempts in learner_profile and return their assessment."""
    _validate_submission(store_root, receipt, graph, profile_root, landing_root, dry_run)
    plan = load_day_plan_mapping(store_root, subject_id=receipt.subject_id, day=receipt.day)
    if plan is None:
        raise ContractError("missing day plan", "plan")
    if plan.get("plan_id") != receipt.plan_id:
        raise ContractError("plan_id does not match day plan", "receipt.plan_id")

    resolved_profile = profile_root if profile_root is not None else store_root
    record_result = record_step_attempts(
        resolved_profile, graph=graph, attempts=receipt.attempts,
        landing_root=landing_root, dry_run=dry_run,
    )
    attempt_ids = {attempt.id for attempt in receipt.attempts}
    # Later submissions must not enter the baseline when replaying this batch (WP3).
    prefix = []
    for attempt in record_result.evidence_log.attempts:
        if attempt.id in attempt_ids:
            break
        prefix.append(attempt)
    base_log = replace(record_result.evidence_log, attempts=tuple(prefix))
    after_log, evaluations = _evaluate(base_log, receipt, graph)
    frontier = locate_frontier(graph, after_log, as_of=receipt.day)
    return ResponseSubmissionResult(
        receipt.response_id, receipt.plan_id, receipt.subject_id, receipt.day,
        record_result.unit, record_result.done, dry_run, evaluations,
        frontier.verified, frontier.needs_retest,
    )
