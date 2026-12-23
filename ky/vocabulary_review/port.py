"""M41 confirmed vocabulary, word events and weighted review selection.

Spec: contracts/vocabulary_review.md. Public ports: confirm_batch,
record_word_event, review_candidates, select_review_cards, and the read-only
word_events_between / confirmed_batches added for the daily orchestration
(design draft §3.7). Never writes FSRS, M33 completion events or mastery.
Candidate eligibility requires explicit evidence.
"""

from datetime import date
import math
import random
from uuid import UUID

from ky.card_formats import check_card_format, review_key, validate_cards
from ky.models import ContractError
from ky.workspace import Workspace

from .storage import insert_record, read_records


_DAILY_CARD_LIMIT = 50
_WORD_FORMAT = "vocabulary_v1"


def _check(workspace, subject_id, day, *, card_format=None):
    _check_subject(workspace, subject_id)
    # P4a-5: vocabulary writes still require the feature; concepts do not need a card source.
    if (card_format == _WORD_FORMAT
            and "vocabulary" not in workspace.subject_profiles[subject_id].features):
        raise ContractError("expected vocabulary subject", "subject_id")
    _check_date(day, "date")


def _check_subject(workspace, subject_id):
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    _text(subject_id, "subject_id")
    if subject_id not in workspace.subject_profiles:
        raise ContractError("unknown subject", "subject_id")


def _check_date(value, field):
    if type(value) is not date:
        raise ContractError("expected date", field)


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ContractError("expected non-empty text", field)
    return value


def confirm_batch(workspace, subject_id, learned_on, batch_id, cards, *, evidence,
                  card_format=_WORD_FORMAT):
    """Register only a batch explicitly confirmed learned; retain source and evidence."""
    _check(workspace, subject_id, learned_on, card_format=card_format)
    validate_cards(card_format, cards, _cards_path(card_format))
    _text(batch_id, "batch_id")
    _text(evidence, "evidence")
    record = {
        "record_id": f"batch:{subject_id}:{batch_id}", "kind": "confirmed_batch",
        "subject_id": subject_id, "date": learned_on.isoformat(), "batch_id": batch_id,
        "cards": cards, "evidence": evidence,
    }
    return insert_record(workspace, _with_format(record, card_format))


def record_word_event(workspace, subject_id, day, batch_id, card, *,
                      event_id, action, mode, evidence="browser practice",
                      card_format=_WORD_FORMAT):
    """Store one actual action; retrying its UUID cannot count it twice."""
    _check(workspace, subject_id, day, card_format=card_format)
    validate_cards(card_format, [card], _cards_path(card_format))
    _text(batch_id, "batch_id")
    _text(evidence, "evidence")
    try:
        if str(UUID(event_id)) != event_id:
            raise ValueError("noncanonical UUID")
    except (ValueError, TypeError, AttributeError) as exc:
        raise ContractError("expected UUID", "event_id") from exc
    if action not in {"skipped", "revealed", "remembered", "forgotten"}:
        raise ContractError("invalid word action", "action")
    if mode not in {"learning", "review", "feedback"}:
        raise ContractError("invalid practice mode", "mode")
    record = {
        "record_id": event_id, "kind": "word_event", "subject_id": subject_id,
        "date": day.isoformat(), "batch_id": batch_id, "card": card,
        "action": action, "mode": mode, "evidence": evidence,
    }
    return insert_record(workspace, _with_format(record, card_format))


def _cards_path(card_format):
    return "vocabulary_cards" if card_format == _WORD_FORMAT else "cards"


def _with_format(row, card_format):
    # P4a-5: the default must not change the payload of an existing UUID.
    if card_format != _WORD_FORMAT:
        row["card_format"] = card_format
    return row


def word_events_between(workspace, subject_id, start, end):
    """Read one subject's word events with ``start <= date <= end`` (design §3.7).

    M45's daily orchestration needs the range's real practice actions without
    reading M41's private records; ISO date strings compare in order, and both
    endpoints are included. Each row is a copy so callers cannot mutate storage.
    """
    _check_subject(workspace, subject_id)
    _check_date(start, "start")
    _check_date(end, "end")
    if start > end:
        raise ContractError("expected start <= end", "start")
    first, last = start.isoformat(), end.isoformat()
    events = []
    for record in read_records(workspace):
        if record["subject_id"] != subject_id or record["kind"] != "word_event":
            continue
        if first <= record["date"] <= last:
            events.append(dict(record))
    return events


def confirmed_batches(workspace, subject_id):
    """Read one subject's confirmed batches ordered by ``(date, batch_id)``.

    Design draft §3.7 has no public read for review batches, so prepare (M45)
    cannot tell the confirmed list from the newest unconfirmed batch; this is the
    minimal read. Unconfirmed batches are word events and never appear here.
    """
    _check_subject(workspace, subject_id)
    batches = [
        dict(record)
        for record in read_records(workspace)
        if record["subject_id"] == subject_id and record["kind"] == "confirmed_batch"
    ]
    return sorted(batches, key=lambda record: (record["date"], record["batch_id"]))


def review_candidates(workspace, subject_id, day, *, prior_days_only=False):
    """Read eligible cards and retained priority without creating a database."""
    _check(workspace, subject_id, day)
    if type(prior_days_only) is not bool:
        raise ContractError("expected boolean", "prior_days_only")
    candidates = {}
    events = []
    for record in read_records(workspace):
        if record["subject_id"] != subject_id or record["date"] > day.isoformat():
            continue
        if prior_days_only and record["date"] == day.isoformat():
            continue
        if record["kind"] == "confirmed_batch":
            card_format = record.get("card_format", _WORD_FORMAT)
            for card in record["cards"]:
                key = (card_format, review_key(card_format, card))
                candidates[key] = _candidate(record, card, card_format)
        else:
            if record["mode"] != "learning" or record["date"] < day.isoformat():
                events.append(record)
    for event in sorted(events, key=lambda row: row["date"]):
        card_format = event.get("card_format", _WORD_FORMAT)
        card = event["card"]
        key = (card_format, review_key(card_format, card))
        row = candidates.setdefault(key, _candidate(event, card, card_format))
        if event["mode"] == "review":
            row["last_reviewed_on"] = max(row["last_reviewed_on"] or "", event["date"])
        if event["action"] == "skipped":
            row["skip_count"] += 1
        if event["action"] in {"skipped", "forgotten"}:
            row["weight"] = 3
        elif event["action"] == "remembered":
            row["weight"] = 1
    return [candidates[key] for key in sorted(candidates)]


def _candidate(record, card, card_format):
    return _with_format({
        "card": card, "source_date": record["date"],
        "batch_id": record["batch_id"], "evidence": record["evidence"],
        "weight": 1, "skip_count": 0, "last_reviewed_on": None,
    }, card_format)


def select_review_cards(workspace, subject_id, day, minutes, *, cards_per_minute=3):
    """Weighted sampling without replacement; a stable daily seed prevents refresh churn."""
    _check(workspace, subject_id, day)
    _selection_budget(minutes, cards_per_minute)
    pool = review_candidates(workspace, subject_id, day)
    return select_review_candidates(subject_id, day, minutes, pool,
                                    cards_per_minute=cards_per_minute)


def _selection_budget(minutes, cards_per_minute):
    if type(minutes) is not int or minutes < 0:
        raise ContractError("expected nonnegative minutes", "minutes")
    if type(cards_per_minute) is not int or cards_per_minute < 1:
        raise ContractError("expected positive card rate", "cards_per_minute")


def _weighted_draw(rng, pool, count):
    """Draw ``count`` rows by weight without replacement."""
    available = list(pool)
    chosen = []
    for _ in range(count):
        target = rng.random() * sum(row["weight"] for row in available)
        index = 0
        for index, row in enumerate(available):
            target -= row["weight"]
            if target < 0:
                break
        chosen.append(available.pop(index))
    return chosen


def _validate_candidates(candidates):
    if not isinstance(candidates, list):
        raise ContractError("expected candidate list", "candidates")
    groups = {}
    for index, row in enumerate(candidates):
        if not isinstance(row, dict) or "card" not in row:
            raise ContractError("invalid candidate", f"candidates[{index}]")
        weight = row.get("weight")
        if (isinstance(weight, bool) or not isinstance(weight, (float, int))
                or not math.isfinite(weight) or weight <= 0):
            raise ContractError("expected positive finite weight", f"candidates[{index}].weight")
        card_format = row.get("card_format", _WORD_FORMAT)
        check_card_format(card_format, f"candidates[{index}].card_format")
        groups.setdefault(card_format, []).append(row["card"])
    # P4a-5: retain uniqueness within each format without conflating identical keys.
    for card_format, cards in groups.items():
        validate_cards(card_format, cards, _cards_path(card_format))


def select_review_candidates(subject_id, day, minutes, candidates, *, cards_per_minute=3,
                             target_count=None, unreviewed_first=False):
    """Select from one loaded candidate snapshot without reading storage again.

    ``unreviewed_first`` empties the never-reviewed cards before drawing any other
    (user 2026-11-23); weights then rank cards only inside each tier.
    """
    _text(subject_id, "subject_id")
    if type(day) is not date:
        raise ContractError("expected date", "date")
    _selection_budget(minutes, cards_per_minute)
    if target_count is not None and (type(target_count) is not int or target_count < 0):
        raise ContractError("expected nonnegative count", "target_count")
    if type(unreviewed_first) is not bool:
        raise ContractError("expected boolean", "unreviewed_first")
    _validate_candidates(candidates)
    pool = candidates
    rng = random.Random(f"{subject_id}:{day.isoformat()}")
    count = min(len(pool), minutes * cards_per_minute, _DAILY_CARD_LIMIT)
    if target_count is not None:
        count = min(count, target_count)
    tiers = [pool]
    if unreviewed_first:
        tiers = [[row for row in pool if row.get("last_reviewed_on") is None],
                 [row for row in pool if row.get("last_reviewed_on") is not None]]
    chosen = []
    for tier in tiers:
        chosen += _weighted_draw(rng, tier, min(len(tier), count - len(chosen)))
    return {
        "subject_id": subject_id, "date": day.isoformat(), "minutes": minutes,
        "cards_per_minute": cards_per_minute, "candidate_count": len(pool),
        "card_limit": _DAILY_CARD_LIMIT,
        "cards": [row["card"] for row in chosen], "selected": chosen,
        "candidates": pool,
    }
