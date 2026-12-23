"""M54 slider plan validation; see contracts/slider_stage.md (plan shape, spec 2.4, 3, 11.3).

``check_slider_plan`` validates one plan on its own: window, parameters, the minute
snapshot, the freeze fallback record, the exclusion list and every subject's block list. It
reads no file and no clock. The M37 content items are passed in by the caller (M54 may not
import M37); without them only the index type is checked, which is what loading a saved
plan can do.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from typing import Any, Collection, Mapping, Sequence

from ky.models import ContractError

from .blocks import relay_window, subject_block_kinds
from .budget import block_caps
from .common import (
    require_fields, require_int, require_iso_day, require_text, stage_key_parts,
)
from .constants import (
    check_v3_parameters, default_buffer_days, split_learning_review, split_legacy_learning_review,
)

__all__ = ["PLAN_FIELDS", "check_slider_plan"]

PLAN_FIELDS = {
    "schema_version", "kind", "stage_key", "start", "planned_days",
    "planned_end_exclusive", "buffer_days", "window_end_exclusive", "succeeds",
    "learning_days", "review_days", "parameters", "daily_minutes", "minutes_substituted",
    "excluded_relay", "review_item_indexes", "subjects",
}
_DAY_FIELDS = {"date", "total_minutes", "base_minutes", "new_minutes_by_subject"}
_BLOCK_FIELDS = {"seq", "kind", "scope", "stage_item_index", "minutes", "origin"}


def check_slider_plan(
    plan: Mapping[str, Any],
    *,
    stage_items: Sequence[Any] | None = None,
) -> dict[str, Any]:
    """Return a copy of ``plan`` after every check; raise ``ContractError`` otherwise.

    ``stage_items`` is the M37 content item list: each block's item index must be inside
    it and name the block's own subject (``subject_id``). ``None`` (loading a saved plan)
    checks the indexes for being non-negative only. Since v2 the plan records its card subjects.
    """
    if isinstance(plan, Mapping) and type(plan.get("schema_version")) is int:
        if plan["schema_version"] == 3:
            return _check_v3_plan(plan, stage_items)
    v2 = isinstance(plan, Mapping) and plan.get("schema_version") == 2
    require_fields(plan, PLAN_FIELDS | {"card_subjects"} if v2 else PLAN_FIELDS, "plan")
    if type(plan["schema_version"]) is not int or plan["schema_version"] not in (1, 2):
        raise ContractError("expected schema_version 1 or 2", "schema_version")
    if plan["kind"] != "slider_plan":
        raise ContractError("expected kind slider_plan", "kind")
    stage_key_parts(plan["stage_key"], "stage_key")
    days = _check_window(plan)
    review_items = _check_review_items(plan, stage_items)
    subject_ids = _check_daily_minutes(plan, days)
    learning, review = split_legacy_learning_review(plan["daily_minutes"], plan["parameters"])
    if (plan["learning_days"], plan["review_days"]) != (learning, review):
        raise ContractError(
            f"learning_days / review_days must be {learning} / {review} for this snapshot",
            "learning_days")
    caps = _check_substituted(plan, subject_ids)
    _check_excluded_relay(plan, subject_ids)
    cards = _check_card_subjects(plan["card_subjects"], subject_ids) if v2 else ()
    _check_subjects(plan, caps, review_items, cards)
    if cards and stage_items is not None and any(
            stage_items[index].get("subject_id") in cards for index in review_items):
        raise ContractError("cards subjects must not have review items", "review_item_indexes")
    _check_block_indexes(plan, stage_items)
    return deepcopy(dict(plan))


def _check_v3_plan(plan: Mapping[str, Any], stage_items: Sequence[Any] | None) -> dict[str, Any]:
    require_fields(plan, PLAN_FIELDS | {"card_subjects"}, "plan")
    if plan["kind"] != "slider_plan":
        raise ContractError("expected kind slider_plan", "kind")
    stage_key_parts(plan["stage_key"], "stage_key")
    check_v3_parameters(plan["parameters"])
    planned = _check_v3_window(plan)
    review_items = _check_review_items(plan, stage_items)
    budgeted = _budget_subjects(plan, planned)
    subjects = _v3_subject_order(plan["subjects"], budgeted)
    cards = _check_card_subjects(plan["card_subjects"], subjects)
    uses_split = _check_v3_subject_shapes(plan["subjects"], cards)
    _check_v3_split(plan, uses_split)
    caps = _check_substituted(plan, subjects)
    _check_v3_subject_blocks(plan, caps, review_items)
    if cards and stage_items is not None:
        for index in review_items:
            item = stage_items[index]
            if not isinstance(item, Mapping):
                raise ContractError("expected a content item mapping", f"stage_items[{index}]")
            if item.get("subject_id") in cards:
                raise ContractError("cards subjects must not have review items",
                                    "review_item_indexes")
    _check_block_indexes(plan, stage_items)
    return deepcopy(dict(plan))


def _check_v3_window(plan: Mapping[str, Any]) -> int:
    start = require_iso_day(plan["start"], "start")
    planned = require_int(plan["planned_days"], "planned_days", minimum=1)
    planned_end = require_iso_day(plan["planned_end_exclusive"], "planned_end_exclusive")
    if (planned_end - start).days != planned:
        raise ContractError("planned_end_exclusive must be start + planned_days",
                            "planned_end_exclusive")
    buffer = require_int(plan["buffer_days"], "buffer_days", minimum=0)
    window_end = require_iso_day(plan["window_end_exclusive"], "window_end_exclusive")
    if (window_end - planned_end).days != buffer:
        raise ContractError("buffer_days does not match the window", "buffer_days")
    if plan["succeeds"] is not None:
        raise ContractError("v3 must not succeed another stage", "succeeds")
    if plan["excluded_relay"] != []:
        raise ContractError("v3 must have an empty relay exclusion list", "excluded_relay")
    if plan["parameters"]["buffer_rule"] == "hard_fit":
        # Stage intent §2: give any leftover day to the buffer, not to a block.
        expected = 2 * (planned + buffer) // 3
        if planned != expected:
            raise ContractError(f"planned_days must be {expected} for the hard-fit window",
                                "planned_days")
    else:
        expected = default_buffer_days(planned)
        if buffer != expected:
            raise ContractError(f"buffer_days must be {expected} for ceil_half", "buffer_days")
    return planned


def _v3_subject_order(entries: object, budgeted: set[str]) -> list[str]:
    if not isinstance(entries, list) or not entries:
        raise ContractError("expected participating subjects", "subjects")
    order = []
    seen = set()
    for index, entry in enumerate(entries):
        path = f"subjects[{index}].subject_id"
        subject = require_text(entry.get("subject_id") if isinstance(entry, Mapping) else None,
                               path)
        if subject not in budgeted or subject in seen:
            raise ContractError("expected a budgeted subject not yet listed", path)
        order.append(subject)
        seen.add(subject)
    return order


def _check_v3_subject_shapes(entries: list, cards: Collection[str]) -> bool:
    """Stage intent §4: validate the declared shapes, not membership in the tree."""
    if len(entries) == len(cards):
        raise ContractError("expected at least one non-cards subject", "subjects")
    uses_split = False
    for index, entry in enumerate(entries):
        path = f"subjects[{index}]"
        fields = {"subject_id", "blocks"}
        if entry["subject_id"] in cards:
            require_fields(entry, fields, path)
            continue
        require_fields(entry, fields | {"pattern", "learn_scope", "review_scope"}, path)
        kind = _check_pattern(entry["pattern"], f"{path}.pattern")
        learn_sources = ("none",) if kind == "review_only" else ("tree_next", "selected")
        review_sources = ("selected",) if kind == "review_only" else ("stage_studied", "selected")
        _check_scope(entry["learn_scope"], learn_sources, f"{path}.learn_scope")
        _check_scope(entry["review_scope"], review_sources, f"{path}.review_scope")
        uses_split = uses_split or kind == "learn_then_review"
    return uses_split


def _check_pattern(value: object, path: str) -> str:
    kind = value.get("kind") if isinstance(value, Mapping) else None
    if kind == "cycle":
        fields = require_fields(value, {"kind", "learn", "review"}, path)
        require_int(fields["learn"], f"{path}.learn", minimum=1)
        require_int(fields["review"], f"{path}.review", minimum=1)
    elif kind in ("learn_then_review", "review_only"):
        require_fields(value, {"kind"}, path)
    else:
        raise ContractError("expected learn_then_review, cycle or review_only", f"{path}.kind")
    return kind


def _check_scope(value: object, sources: tuple[str, ...], path: str) -> None:
    source = value.get("source") if isinstance(value, Mapping) else None
    if source not in sources:
        raise ContractError(f"expected one of {list(sources)}", f"{path}.source")
    if source != "selected":
        require_fields(value, {"source"}, path)
        return
    fields = require_fields(value, {"source", "point_ids"}, path)
    points = fields["point_ids"]
    if not isinstance(points, list) or not points:
        raise ContractError("expected a non-empty list of point IDs", f"{path}.point_ids")
    for index, point in enumerate(points):
        require_text(point, f"{path}.point_ids[{index}]")


def _check_v3_split(plan: Mapping[str, Any], uses_split: bool) -> None:
    if not uses_split:
        for field in ("learning_days", "review_days"):
            if plan[field] is not None:
                raise ContractError("must be null without learn_then_review subjects", field)
        return
    # Stage intent §3.2: cycle and review_only never use the share to split days.
    counts = split_learning_review(plan["daily_minutes"], plan["parameters"])
    for field, expected in zip(("learning_days", "review_days"), counts):
        if require_int(plan[field], field, minimum=1) != expected:
            raise ContractError(f"must be {expected} for this snapshot", field)


def _check_v3_subject_blocks(
    plan: Mapping[str, Any], caps: Mapping[str, Sequence[int]], review_items: frozenset[int],
) -> None:
    for index, entry in enumerate(plan["subjects"]):
        subject = entry["subject_id"]
        path = f"subjects[{index}].blocks"
        blocks = entry["blocks"]
        kinds = subject_block_kinds(plan, subject)
        _check_v3_blocks(blocks, kinds, path, review_items)
        _check_v3_relay(blocks, relay_window(plan, subject), path)
        _check_v3_minutes(blocks, caps[subject], path)
        if subject in plan["card_subjects"]:
            budget = sum(row["new_minutes_by_subject"][subject] for row in plan["daily_minutes"])
            if sum(block["minutes"] for block in blocks) > budget:
                raise ContractError("cards blocks exceed the planned days' new-content budget",
                                    path)


def _check_v3_blocks(
    blocks: object, kinds: Sequence[str], path: str, review_items: frozenset[int],
) -> None:
    planned = len(kinds)
    if not isinstance(blocks, list) or len(blocks) != planned:
        raise ContractError(f"expected exactly {planned} blocks", path)
    for seq, (block, kind) in enumerate(zip(blocks, kinds)):
        prefix = f"{path}[{seq}]"
        require_fields(block, _BLOCK_FIELDS, prefix)
        if type(block["seq"]) is not int or block["seq"] != seq:
            raise ContractError("seq must run 0, 1, 2, ... without gaps", f"{prefix}.seq")
        if block["kind"] != kind:
            raise ContractError(f"block kind must be {kind!r} for this position", f"{prefix}.kind")
        require_text(block["scope"], f"{prefix}.scope")
        require_int(block["minutes"], f"{prefix}.minutes", minimum=1)
        require_int(block["stage_item_index"], f"{prefix}.stage_item_index", minimum=0)
        if block["origin"] not in ("relay", "plan"):
            raise ContractError("expected origin relay or plan", f"{prefix}.origin")
        _check_item(block, review_items, prefix)


def _check_v3_relay(blocks: Sequence[Mapping[str, Any]], window: int, path: str) -> None:
    # Stage intent §6: intervening review blocks do not end the relay prefix.
    seen_planned_learning = False
    relay_count = 0
    for seq, block in enumerate(blocks):
        origin_path = f"{path}[{seq}].origin"
        if block["kind"] == "review":
            if block["origin"] == "relay":
                raise ContractError("review blocks must have origin plan", origin_path)
            continue
        if block["origin"] == "plan":
            seen_planned_learning = True
            continue
        if seen_planned_learning:
            raise ContractError("relay blocks must precede planned learning blocks", origin_path)
        relay_count += 1
        if relay_count > window:
            raise ContractError(f"relay exceeds the subject's relay window ({window})", origin_path)


def _check_v3_minutes(
    blocks: Sequence[Mapping[str, Any]], caps: Sequence[int], path: str,
) -> None:
    # Stage intent §3.3: each kind uses the budget of its own projection days.
    for kind, label in (("learn", "learning"), ("review", "review")):
        days = [(block["minutes"], cap) for block, cap in zip(blocks, caps)
                if block["kind"] == kind]
        if sum(minutes for minutes, _cap in days) > sum(cap for _minutes, cap in days):
            raise ContractError(f"{label} blocks exceed the {label} days' new-content budget", path)
    _check_block_minutes([block["minutes"] for block in blocks], caps, path)


def _check_card_subjects(value: object, subject_ids: Collection[str]) -> frozenset[str]:
    if not isinstance(value, list):
        raise ContractError("expected a list", "card_subjects")
    for index, subject in enumerate(value):
        path = f"card_subjects[{index}]"
        if require_text(subject, path) not in subject_ids:
            raise ContractError("subject is not in the slider plan", path)
    unique = frozenset(value)
    if value != sorted(unique):
        raise ContractError("expected ascending subjects without duplicates", "card_subjects")
    return unique


def _check_window(plan: Mapping[str, Any]) -> int:
    """Check the dates and the buffer (spec 2.1); return the planned day count N."""
    start = require_iso_day(plan["start"], "start")
    planned = require_int(plan["planned_days"], "planned_days", minimum=2)
    planned_end = start + timedelta(days=planned)
    if require_iso_day(plan["planned_end_exclusive"], "planned_end_exclusive") != planned_end:
        raise ContractError("planned_end_exclusive must be start + planned_days",
                            "planned_end_exclusive")
    buffer_days = require_int(plan["buffer_days"], "buffer_days", minimum=0)
    window_end = require_iso_day(plan["window_end_exclusive"], "window_end_exclusive")
    succeeds = plan["succeeds"]
    if succeeds is None:
        expected_buffer = default_buffer_days(planned)
        if buffer_days != expected_buffer:
            raise ContractError(f"buffer_days must be {expected_buffer} for a plan that "
                                "succeeds no stage", "buffer_days")
    else:
        require_fields(succeeds, {"stage_key", "window_end_exclusive"}, "succeeds")
        stage_key_parts(succeeds["stage_key"], "succeeds.stage_key")
        if succeeds["stage_key"] == plan["stage_key"]:
            raise ContractError("a plan cannot succeed itself", "succeeds.stage_key")
        inherited = require_iso_day(succeeds["window_end_exclusive"],
                                    "succeeds.window_end_exclusive")
        if inherited != window_end:
            raise ContractError("window_end_exclusive must equal succeeds.window_end_exclusive",
                                "window_end_exclusive")
    if window_end != planned_end + timedelta(days=buffer_days):
        raise ContractError("buffer_days does not match the window", "buffer_days")
    return planned


def _check_review_items(plan: Mapping[str, Any], stage_items: object) -> frozenset[int]:
    """The plan's own list of review content items (M37 is not asked to label them).

    ``stage_items`` (the M37 content items) is only used to bound the indexes.
    """
    indexes = plan["review_item_indexes"]
    if not isinstance(indexes, list):
        raise ContractError("expected a list", "review_item_indexes")
    for position, index in enumerate(indexes):
        require_int(index, f"review_item_indexes[{position}]", minimum=0)
    if indexes != sorted(set(indexes)):
        raise ContractError("expected ascending indexes without duplicates",
                            "review_item_indexes")
    if stage_items is not None:
        if not isinstance(stage_items, Sequence) or isinstance(stage_items, (str, bytes)):
            raise ContractError("expected a list of content items", "stage_items")
        if indexes and indexes[-1] >= len(stage_items):
            raise ContractError("index is not a stage content item", "review_item_indexes")
    return frozenset(indexes)


def _check_block_indexes(plan: Mapping[str, Any], stage_items: object) -> None:
    """With the M37 content items: each block's item exists and belongs to its subject.

    M36 refuses a task whose content item is another subject's, which would block that
    day's lesson for good once the plan is saved (write-once), so it is refused here.
    """
    if stage_items is None:
        return
    for index, entry in enumerate(plan["subjects"]):
        for seq, block in enumerate(entry["blocks"]):
            path = f"subjects[{index}].blocks[{seq}].stage_item_index"
            item_index = block["stage_item_index"]
            if item_index >= len(stage_items):
                raise ContractError("stage_item_index is not a stage content item", path)
            item = stage_items[item_index]
            if not isinstance(item, Mapping) or item.get("subject_id") != entry["subject_id"]:
                raise ContractError("stage content item belongs to another subject", path)


def _check_daily_minutes(plan: Mapping[str, Any], planned: int) -> list[str]:
    """Check the minute snapshot; return the enabled subjects (its subject keys)."""
    return _plan_subject_order(plan, _budget_subjects(plan, planned))


def _budget_subjects(plan: Mapping[str, Any], planned: int) -> set[str]:
    rows = plan["daily_minutes"]
    if not isinstance(rows, list) or len(rows) != planned:
        raise ContractError("expected one entry per planned day", "daily_minutes")
    start = require_iso_day(plan["start"], "start")
    subject_ids: set[str] | None = None
    for index, row in enumerate(rows):
        prefix = f"daily_minutes[{index}]"
        require_fields(row, _DAY_FIELDS, prefix)
        if require_iso_day(row["date"], f"{prefix}.date") != start + timedelta(days=index):
            raise ContractError("days must be consecutive from start", f"{prefix}.date")
        require_int(row["total_minutes"], f"{prefix}.total_minutes", minimum=0)
        require_int(row["base_minutes"], f"{prefix}.base_minutes", minimum=0)
        budgets = row["new_minutes_by_subject"]
        if not isinstance(budgets, Mapping) or not budgets:
            raise ContractError("expected subject budgets", f"{prefix}.new_minutes_by_subject")
        for subject_id, minutes in budgets.items():
            require_int(minutes, f"{prefix}.new_minutes_by_subject.{subject_id}", minimum=0)
        if subject_ids is None:
            subject_ids = set(budgets)
        elif set(budgets) != subject_ids:
            raise ContractError("every day must budget the same subjects",
                                f"{prefix}.new_minutes_by_subject")
    return subject_ids or set()


def _plan_subject_order(plan: Mapping[str, Any], enabled: set[str]) -> list[str]:
    """The plan's subject list order, which must be exactly the enabled subjects."""
    entries = plan["subjects"]
    if not isinstance(entries, list) or not entries:
        raise ContractError("expected subjects", "subjects")
    order = [entry.get("subject_id") if isinstance(entry, Mapping) else None
             for entry in entries]
    if len(set(order)) != len(order) or set(order) != enabled:
        raise ContractError("subjects must be the budgeted subjects, each once", "subjects")
    return order


def _check_substituted(plan: Mapping[str, Any], subject_ids: Sequence[str]) -> dict[str, list]:
    """Recompute the freeze fallback (spec 3.3); the record must match; return the caps."""
    start = require_iso_day(plan["start"], "start")
    caps: dict[str, list[int]] = {}
    derived = []
    for subject_id in subject_ids:
        caps[subject_id], substituted = block_caps(start, plan["daily_minutes"], subject_id)
        derived.extend(substituted)
    derived.sort(key=lambda row: (row["date"], row["subject_id"]))
    recorded = plan["minutes_substituted"]
    if not isinstance(recorded, list):
        raise ContractError("expected a list", "minutes_substituted")
    for index, row in enumerate(recorded):
        require_fields(row, {"date", "subject_id", "from", "to"},
                       f"minutes_substituted[{index}]")
    if recorded != derived:
        raise ContractError("minutes_substituted must list exactly the zero-budget days "
                            "replaced by the median (sorted by date, subject_id)",
                            "minutes_substituted")
    return caps


def _check_excluded_relay(plan: Mapping[str, Any], subject_ids: Sequence[str]) -> None:
    rows = plan["excluded_relay"]
    if not isinstance(rows, list):
        raise ContractError("expected a list", "excluded_relay")
    if rows and plan["succeeds"] is None:
        raise ContractError("only a plan that succeeds a stage may exclude relay rows",
                            "excluded_relay")
    keys = []
    for index, row in enumerate(rows):
        prefix = f"excluded_relay[{index}]"
        require_fields(row, {"subject_id", "source_date"}, prefix)
        if row["subject_id"] not in subject_ids:
            raise ContractError("unknown subject", f"{prefix}.subject_id")
        require_iso_day(row["source_date"], f"{prefix}.source_date")
        keys.append((row["subject_id"], row["source_date"]))
    if keys != sorted(set(keys)):
        raise ContractError("expected ascending (subject_id, source_date) without duplicates",
                            "excluded_relay")


def _check_subjects(
    plan: Mapping[str, Any],
    caps: Mapping[str, Sequence[int]],
    review_items: frozenset[int],
    cards: Collection[str],
) -> None:
    for index, entry in enumerate(plan["subjects"]):
        prefix = f"subjects[{index}]"
        require_fields(entry, {"subject_id", "blocks"}, prefix)
        subject = entry["subject_id"]
        learning = plan["planned_days"] if subject in cards else plan["learning_days"]
        path = f"{prefix}.blocks"
        blocks = entry["blocks"]
        _check_blocks(blocks, plan["planned_days"], learning, path, review_items)
        _check_minutes(blocks, learning, caps[subject], path)
        if subject in cards:
            budget = sum(row["new_minutes_by_subject"][subject] for row in plan["daily_minutes"])
            if sum(block["minutes"] for block in blocks) > budget:
                raise ContractError("cards blocks exceed the planned days' new-content budget",
                                    path)
            if any(block["origin"] == "relay" for block in blocks[plan["learning_days"]:]):
                raise ContractError("cards batch positions after learning_days cannot be relay",
                                    path)


def _check_blocks(
    blocks: object,
    planned: int,
    learning: int,
    path: str,
    review_items: frozenset[int],
) -> None:
    if not isinstance(blocks, list) or len(blocks) != planned:
        raise ContractError(f"expected exactly {planned} blocks", path)
    seen_plan_origin = False
    for seq, block in enumerate(blocks):
        prefix = f"{path}[{seq}]"
        require_fields(block, _BLOCK_FIELDS, prefix)
        if type(block["seq"]) is not int or block["seq"] != seq:
            raise ContractError("seq must run 0, 1, 2, ... without gaps", f"{prefix}.seq")
        expected_kind = "learn" if seq < learning else "review"
        if block["kind"] != expected_kind:
            raise ContractError(f"block kind must be {expected_kind!r} (the first "
                                f"{learning} blocks learn, the rest review)", f"{prefix}.kind")
        require_text(block["scope"], f"{prefix}.scope")
        require_int(block["minutes"], f"{prefix}.minutes", minimum=1)
        require_int(block["stage_item_index"], f"{prefix}.stage_item_index", minimum=0)
        if block["origin"] not in ("relay", "plan"):
            raise ContractError("expected origin relay or plan", f"{prefix}.origin")
        if block["origin"] == "plan":
            seen_plan_origin = True
        elif seen_plan_origin:
            raise ContractError("relay blocks must come first", f"{prefix}.origin")
        _check_item(block, review_items, prefix)


def _check_item(
    block: Mapping[str, Any],
    review_items: frozenset[int],
    prefix: str,
) -> None:
    """Review blocks point at declared review items, learning blocks at the others."""
    is_review_item = block["stage_item_index"] in review_items
    if (block["kind"] == "review") != is_review_item:
        raise ContractError(f"a {block['kind']} block must not point to "
                            f"{'a learning' if block['kind'] == 'review' else 'a review'} "
                            "content item", f"{prefix}.stage_item_index")


def _check_minutes(
    blocks: Sequence[Mapping[str, Any]],
    learning: int,
    caps: Sequence[int],
    path: str,
) -> None:
    """Section totals first (spec 3.4), then each block against its own day (spec 3.3)."""
    minutes = [block["minutes"] for block in blocks]
    if sum(minutes[:learning]) > sum(caps[:learning]):
        raise ContractError("learning blocks exceed the learning days' new-content budget",
                            path)
    if sum(minutes[learning:]) > sum(caps[learning:]):
        raise ContractError("review blocks exceed the review days' new-content budget", path)
    _check_block_minutes(minutes, caps, path)


def _check_block_minutes(minutes: Sequence[int], caps: Sequence[int], path: str) -> None:
    for seq, (value, cap) in enumerate(zip(minutes, caps)):
        if value > cap:
            raise ContractError(f"minutes exceed the projected day's budget ({cap})",
                                f"{path}[{seq}].minutes")
