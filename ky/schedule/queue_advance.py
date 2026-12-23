"""M10 review queue advancement; see ``contracts/review_progress.md``.

Public interface: ``ReviewQueueAdvanceReport``, ``FsrsLateCheck``,
``preflight_review_queue``, ``advance_review_queue``, and ``advance_with``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from ky.file_io.records import StorageError
from ky.models import ReviewItem
from ky.schedule.completion import (
    CompletionEvent, ReviewAlgorithm, ReviewCompletion, create_review_algorithm,
)
from ky.storage.review_shards import ReviewShardStore
from ky.storage.review_shards import WriteReport as ReviewQueueWriteReport

__all__ = [
    "FsrsLateCheck", "ReviewQueueAdvanceReport", "advance_review_queue", "preflight_review_queue",
    "advance_with",
]

# --------------------------------------------------------------------------
# CompletionEvent -> ReviewShardStore (round-38: the missing half of round-37's state machine)
# --------------------------------------------------------------------------
#
# ``ky.schedule.completion.advance_review_item`` computes the next state of one ``ReviewItem``
# from one ``ReviewCompletion`` -- but a pure function that nobody calls against the real queue
# changes nothing. This is the wiring: for every ``ReviewCompletion`` in a ``CompletionEvent``,
# look the item up in a ``ReviewShardStore``, advance it, and write the whole queue back through
# the store's own atomic ``write()`` (never a bespoke write path). It fails closed: if any
# ``review_id`` named by the event has no matching item, nothing is written. A completion earlier
# than the stored date is reported out of order; an equal date with equal algorithm quality is
# replayed; an equal date with different quality is rejected before any queue write.


@dataclass(frozen=True)
class ReviewQueueAdvanceReport:
    """What advancing a review queue for one ``CompletionEvent`` actually did.

    ``replayed`` identifies stable completion records already committed. ``late`` completions
    predate the stored review date but still advance state. ``needs_check_review_ids`` marks
    unchecked basic/fluent lenient self-ratings for upstream question generation.
    """

    advanced_review_ids: tuple[str, ...]
    replayed_review_ids: tuple[str, ...]
    late_review_ids: tuple[str, ...]
    needs_check_review_ids: tuple[str, ...]
    fsrs_late_checks: tuple["FsrsLateCheck", ...]
    write_report: ReviewQueueWriteReport | None


@dataclass(frozen=True)
class FsrsLateCheck:
    """A checked completion skipped because it predates the FSRS memory clock."""

    review_id: str
    completion_id: str | None
    completed_on: date
    fsrs_reviewed_on: date


def preflight_review_queue(
    review_store: ReviewShardStore,
    event: CompletionEvent,
    *,
    source_state=None,
) -> None:
    """Check unknown queue IDs and duplicate completion IDs without writing."""
    _review_queue_plan(review_store, event, source_state=source_state)


def advance_with(
    algorithm: ReviewAlgorithm, item: ReviewItem, completion: ReviewCompletion,
) -> ReviewItem:
    """Advance one item without moving its last review date backwards."""
    advanced = algorithm.advance(item, completion)
    if item.last_reviewed_on is None:
        return advanced
    return replace(advanced, last_reviewed_on=max(item.last_reviewed_on, completion.completed_on))


def advance_review_queue(
    review_store: ReviewShardStore,
    event: CompletionEvent,
    *,
    algorithm: ReviewAlgorithm | None = None,
    source_state=None,
) -> ReviewQueueAdvanceReport:
    """Advance new completion records and report replays and late completions."""
    active_algorithm = algorithm or create_review_algorithm("ladder", "strict")
    current, actions = _review_queue_plan(review_store, event, source_state=source_state)
    by_id = {item.review_id: item for item in current}
    advanced: list[str] = []
    replayed: list[str] = []
    late: list[str] = []
    needs_check: list[str] = []
    fsrs_late_checks: list[FsrsLateCheck] = []

    for completion, action in actions:
        if action == "replayed":
            replayed.append(completion.review_id)
        else:
            original = by_id[completion.review_id]
            if completion.completed_on < (original.last_reviewed_on or completion.completed_on):
                late.append(completion.review_id)
            is_late_check = getattr(active_algorithm, "is_late_check", None)
            if is_late_check is not None and is_late_check(original, completion):
                assert original.schedule.fsrs_reviewed_on is not None
                fsrs_late_checks.append(FsrsLateCheck(
                    completion.review_id,
                    completion.completion_id,
                    completion.completed_on,
                    original.schedule.fsrs_reviewed_on,
                ))
            advanced_item = advance_with(active_algorithm, original, completion)
            by_id[completion.review_id] = advanced_item
            advanced.append(completion.review_id)
            if (getattr(active_algorithm, "self_rating_mode", "strict") == "lenient"
                    and completion.check == "none"
                    and completion.self_rating in {"basic", "fluent", None}):
                needs_check.append(completion.review_id)

    if not advanced:
        return ReviewQueueAdvanceReport(
            (), tuple(replayed), tuple(late), tuple(needs_check),
            tuple(fsrs_late_checks), None
        )

    calculated = set(
        source_state.calculated_completion_ids if source_state is not None
        else review_store.calculated_completion_ids()
    )
    calculated.update(completion.completion_id for completion, action in actions
                      if action == "advance")
    write_report = review_store.write(
        by_id.values(), calculated_completion_ids=calculated,
        source_state=source_state,
    )
    return ReviewQueueAdvanceReport(
        tuple(advanced), tuple(replayed), tuple(late), tuple(needs_check),
        tuple(fsrs_late_checks), write_report
    )


def _review_queue_plan(
    review_store: ReviewShardStore,
    event: CompletionEvent,
    *,
    source_state=None,
) -> tuple[list[ReviewItem], list[tuple[ReviewCompletion, str]]]:
    """Classify stable completion IDs and reject queue references before writing."""
    if source_state is None:
        current = list(review_store.load()) if review_store.manifest_path.exists() else []
        schema_version = review_store.manifest_schema_version() \
            if review_store.manifest_path.exists() else None
        calculated_completion_ids = review_store.calculated_completion_ids()
    else:
        current = list(source_state.items)
        schema_version = source_state.schema_version
        calculated_completion_ids = source_state.calculated_completion_ids
    # Checked here, not only when advancing, so that `day-plan record` refuses before it writes
    # the write-once completion event (sol round 60, C2). The whole queue is refused -- not just
    # the reviewed items in this event -- because committing any fresh item would upgrade the
    # manifest and erase the fact that its older history is unproven.
    if (schema_version == 1
            and any(item.last_reviewed_on is not None for item in current)):
        raise StorageError(
            "旧版队列无已计算记录，无法保证只算一次；请先升级队列",
            "calculated_completion_ids",
        )
    by_id = {item.review_id: item for item in current}
    seen_completion_ids: set[str] = set()
    actions: list[tuple[ReviewCompletion, str]] = []

    for index, completion in enumerate(event.reviews):
        completion_id = completion.completion_id or f"{event.day}#{index}"
        if completion_id in seen_completion_ids:
            raise StorageError("duplicate completion_id in event",
                               f"reviews[{index}].completion_id")
        seen_completion_ids.add(completion_id)
        item = by_id.get(completion.review_id)
        path = f"reviews[{index}]"
        if item is None:
            raise StorageError(
                f"unknown review_id {completion.review_id!r}, not present in the review queue",
                f"{path}.review_id",
            )
        identified = replace(completion, completion_id=completion_id)
        if completion_id in calculated_completion_ids:
            actions.append((identified, "replayed"))
        else:
            actions.append((identified, "advance"))

    return current, actions
