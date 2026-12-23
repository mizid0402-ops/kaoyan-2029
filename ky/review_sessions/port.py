"""M44 subject session preparation and projection; contracts/review_sessions.md.

Public ports: prepare_review_session, project_review_session, expand_session_items.
Planning units are transient; only original review identities reach completion recording.
"""

from dataclasses import replace
from datetime import date
from fractions import Fraction
import math

from ky.learning_context import planning_learning_context
from ky.models import ContractError, KaoyanConfig, ReviewItem, ReviewSchedule
from ky.schedule.budget import DayBudget, hard_review_cap_minutes
from ky.vocabulary_review import review_candidates, select_review_candidates
from ky.workspace import Workspace

from .policy import _validate, load_session_policy
from .weights import note_contacts, topic_load, vocabulary_load


def _check_items(items, field):
    if not isinstance(items, (tuple, list)) or any(not isinstance(x, ReviewItem) for x in items):
        raise ContractError("expected review items", field)


def _check_session(session):
    if not isinstance(session, dict) or not {"date", "policy", "groups"} <= session.keys():
        raise ContractError("expected prepared review session", "session")
    _validate(session["policy"])
    try:
        date.fromisoformat(session["date"])
    except (TypeError, ValueError) as exc:
        raise ContractError("expected ISO date", "session.date") from exc
    required = {"unit_id", "member_review_ids", "vocabulary", "subject_id",
                "candidates", "target_count"}
    groups = session["groups"]
    if not isinstance(groups, list) or any(
        not isinstance(group, dict) or not required <= group.keys() for group in groups
    ):
        raise ContractError("expected prepared subject groups", "session.groups")


def _integer_shares(total, weights):
    if not weights or total == 0:
        return {key: 0 for key in weights}
    exact_weights = {key: Fraction(str(value)) for key, value in weights.items()}
    combined = sum(exact_weights.values())
    if combined <= 0:
        return {key: 0 for key in weights}
    exact = {key: total * weight / combined for key, weight in exact_weights.items()}
    result = {key: value.numerator // value.denominator for key, value in exact.items()}
    order = sorted(weights, key=lambda key: (-(exact[key] - result[key]), key))
    for key in order[:total - sum(result.values())]:
        result[key] += 1
    return result


def _vocabulary_demand(workspace, subject, day, policy):
    """Return M41 learned words with loads, the word target and the minutes it needs."""
    pool = review_candidates(workspace, subject, day, prior_days_only=True)
    candidates = vocabulary_load(pool, day, policy)
    load = sum(row["weight"] for row in candidates)
    target = min(50, math.ceil(load / policy["word_load_divisor"]))
    return candidates, target, math.ceil(target / policy["cards_per_minute"])


def _vocabulary_unit(subject, day, cost):
    """One transient unit for learned words when no queued word item is due.

    User 2026-11-23: the queue item covers only its own batch, so its due date must not
    hide every learned word. Borrowing that item would show it as selected today.
    """
    unit_id = f"vocabulary-session:{subject}"
    return ReviewItem(
        review_id=unit_id, revision=1, subject_id=subject, knowledge_point_id=unit_id,
        title="已学词卡复习", granularity="vocabulary_batch", state="queued",
        estimated_minutes=cost, introduced_on=day, due_date=day, last_reviewed_on=None,
        schedule=ReviewSchedule(mode="fixed_bootstrap", phase=0, interval_days=1,
                                ease_factor=2.5, repetitions=0, lapses=0),
        defer_count=0, last_quality=None,
    )


def _subject_group(workspace, subject, name, members, day, contacts, policy):
    profile = workspace.subject_profiles[subject]
    vocabulary = "vocabulary" in profile.features
    loads = [topic_load(item, day, contacts, policy) for item in members]
    loads.sort(key=lambda row: (-row["weight"], row["review_id"]))
    group = {"subject_id": subject, "name": name, "vocabulary": vocabulary,
             "member_review_ids": [row["review_id"] for row in loads],
             "evidence": loads, "unit_id": None, "requested_minutes": 0,
             "allocated_minutes": 0, "target_count": 0, "candidates": []}
    if vocabulary:
        (group["candidates"], group["target_count"],
         group["requested_minutes"]) = _vocabulary_demand(workspace, subject, day, policy)
    elif members:
        unique = {}
        for row in loads:
            key = row["knowledge_point_id"]
            unique[key] = max(unique.get(key, 0), row["weight"])
        load = sum(unique.values())
        group["requested_minutes"] = max(1, math.ceil(
            policy["group_base_minutes"] + policy["group_load_minutes"] * math.sqrt(load),
        ))
    return group


def _planning_units(groups, items, cap, day):
    by_id = {item.review_id: item for item in items}
    weights = {group["subject_id"]: group["requested_minutes"] for group in groups}
    quotas = (weights if sum(weights.values()) <= cap else _integer_shares(cap, weights))
    covered = set()
    units = []
    for group in groups:
        members = [by_id[key] for key in group["member_review_ids"]]
        covered.update(group["member_review_ids"])
        group["allocated_minutes"] = quotas[group["subject_id"]]
        if group["requested_minutes"] == 0:
            continue
        cost = group["allocated_minutes"] or group["requested_minutes"]
        if not members:
            unit = _vocabulary_unit(group["subject_id"], day, cost)
            group["unit_id"] = unit.review_id
            units.append(unit)
            continue
        first = min(members, key=lambda item: (item.due_date, item.review_id))
        group["unit_id"] = first.review_id
        units.append(replace(
            first, estimated_minutes=cost, due_date=min(item.due_date for item in members),
            defer_count=max(item.defer_count for item in members),
            schedule=replace(first.schedule, lapses=max(item.schedule.lapses for item in members)),
        ))
    units.extend(item for item in items if item.review_id not in covered)
    return tuple(units), quotas


def prepare_review_session(workspace, items, day, budget, config, *, learning=None, policy=None):
    """Build one transient capacity unit per subject from a consistent source snapshot."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if type(day) is not date:
        raise ContractError("expected date", "date")
    _check_items(items, "items")
    if (not isinstance(budget, DayBudget) or type(budget.total_minutes) is not int
            or budget.total_minutes < 0):
        raise ContractError("expected nonnegative DayBudget", "budget")
    if not isinstance(config, KaoyanConfig):
        raise ContractError("expected KaoyanConfig", "config")
    if learning is not None and not isinstance(learning, dict):
        raise ContractError("expected learning context mapping", "learning")
    checked = load_session_policy(workspace) if policy is None else _validate(policy)
    if checked is None or not checked["enabled"]:
        return items, budget, None
    if learning is None:
        learning = planning_learning_context(workspace, day)
    contacts = note_contacts(workspace, learning, day)
    groups = []
    for subject in config.active_subjects():
        members = [item for item in items
                   if item.subject_id == subject.subject_id and item.is_due(day)]
        groups.append(_subject_group(workspace, subject.subject_id, subject.display_name,
                                     members, day, contacts, checked))
    order = {subject: index for index, subject in enumerate(dict.fromkeys(
        item.subject_id for item in items
    ))}
    groups.sort(key=lambda group: (not group["vocabulary"],
                                   order.get(group["subject_id"], len(order))))
    cap = hard_review_cap_minutes(budget.total_minutes, config.hard_max_ratio)
    units, quotas = _planning_units(groups, items, cap, day)
    session = {"date": day.isoformat(), "policy": checked, "groups": groups,
               "snapshot_before": day.isoformat(), "hard_cap_minutes": cap}
    return units, replace(budget, subject_review_quotas=quotas), session


def project_review_session(session, selected):
    """Attach only selected reference windows and sample each vocabulary snapshot once."""
    _check_session(session)
    _check_items(selected, "selected")
    chosen = {item.review_id: item.estimated_minutes for item in selected}
    groups = []
    rate = session["policy"]["cards_per_minute"]
    for original in session["groups"]:
        group = dict(original)
        active = group["unit_id"] in chosen
        group["minutes"] = chosen.get(group["unit_id"], 0)
        group["review_ids"] = group["member_review_ids"] if active else []
        group["pending_review_ids"] = [] if active else group["member_review_ids"]
        if group["vocabulary"]:
            group["vocabulary_review"] = select_review_candidates(
                group["subject_id"], date.fromisoformat(session["date"]), group["minutes"],
                group["candidates"], cards_per_minute=rate, target_count=group["target_count"],
                unreviewed_first=True,
            )
        groups.append(group)
    return {**session, "groups": groups, "minutes": sum(group["minutes"] for group in groups)}


def expand_session_items(session, units, originals):
    """Restore all original identities for selected/deferred units without inventing completion."""
    _check_session(session)
    _check_items(units, "units")
    _check_items(originals, "originals")
    by_id = {item.review_id: item for item in originals}
    members = {group["unit_id"]: group["member_review_ids"] for group in session["groups"]
               if group["unit_id"] is not None}
    result = []
    seen = set()
    for unit in units:
        for key in members.get(unit.review_id, [unit.review_id]):
            if key not in seen:
                if key not in by_id:
                    raise ContractError("missing original review", f"originals.{key}")
                result.append(by_id[key])
                seen.add(key)
    return tuple(result)
