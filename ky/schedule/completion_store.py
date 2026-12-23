"""M10 completion event storage; see ``contracts/day_plan_store.md`` and
``contracts/state_sources.md``.

Public interface: ``CompletionStore`` (serialize, write and load events, read delivered words,
and read completion sources with hashes for M61).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from ky.file_io.atomic import replace_checked
from ky.file_io.records import (
    StorageError, WriteReport, read_yaml, sha256_hex, yaml_bytes,
    yaml_from_bytes,
)
from ky.schedule.completion import CompletionEvent, ReviewCompletion, parse_completion_event

__all__ = ["CompletionStore"]


def _completion_event_mapping(event: CompletionEvent) -> dict[str, Any]:
    node = {
        "schema_version": 2 if event.study_minutes is None else 3,
        "day": event.day.isoformat(),
        "reviews": [_review_completion_mapping(review) for review in event.reviews],
        "vocab": {
            "delivered_words": list(event.vocab.delivered_words),
            "practiced_words": list(event.vocab.practiced_words),
        },
    }
    if event.study_minutes is not None:
        node["study_minutes"] = event.study_minutes
    return node


def _review_completion_mapping(review: ReviewCompletion) -> dict[str, Any]:
    node: dict[str, Any] = {
        "review_id": review.review_id,
        "completed_on": review.completed_on.isoformat(),
        "check": review.check,
    }
    if review.outcome is not None:
        node["outcome"] = review.outcome
    if review.question_ref is not None:
        node["question_ref"] = review.question_ref
    if review.self_rating is not None:
        node["self_rating"] = review.self_rating
    if review.completion_id is not None:
        node["completion_id"] = review.completion_id
    return node


class CompletionStore:
    """Read and write the write-once completion event for each day."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _month_dir(self, year: int, month: int) -> Path:
        return self.root / f"{year:04d}-{month:02d}"

    def _completion_event_path(self, day: date) -> Path:
        return self._month_dir(day.year, day.month) / f"completion--{day.isoformat()}.yaml"

    def event_file(self, event: CompletionEvent) -> tuple[str, bytes]:
        """Return the relative filename and the bytes used by the event writer."""
        path = self._completion_event_path(event.day)
        data = yaml_bytes(_completion_event_mapping(event))
        return path.relative_to(self.root).as_posix(), data

    def write_completion_event(self, event: CompletionEvent) -> WriteReport:
        path = self._completion_event_path(event.day)
        if path.exists():
            raise StorageError(
                "a completion event has already been written for this day and is append-only; "
                "it cannot be overwritten",
                path.as_posix(),
            )
        _, data = self.event_file(event)
        digest = sha256_hex(data)

        def _reread(temp_path: Path) -> None:
            parse_completion_event(read_yaml(temp_path), source=temp_path.as_posix())

        replace_checked(path, data, reread_check=_reread)
        return WriteReport(path=path.as_posix(), sha256=digest, version=None)

    def load_completion_event(self, day: date) -> CompletionEvent | None:
        path = self._completion_event_path(day)
        if not path.is_file():
            return None
        return parse_completion_event(read_yaml(path), source=path.as_posix())

    def load_month_completions(self, year: int, month: int) -> tuple[CompletionEvent, ...]:
        """Every completion event recorded for this month, sorted by day.

        A month directory with no ``completion--*.yaml`` files returns ``()`` -- a real, looked-
        at "zero events", the same distinction ``close_month``'s ``completions`` parameter relies
        on to tell "no data" apart from "confirmed nothing happened".
        """
        month_dir = self._month_dir(year, month)
        if not month_dir.is_dir():
            return ()
        return tuple(
            parse_completion_event(read_yaml(path), source=path.as_posix())
            for path in sorted(month_dir.glob("completion--*.yaml"))
        )

    def delivered_words(self) -> frozenset[str]:
        """Return the union of delivered word forms in all stored completion events.

        Only files at the path this store writes for their own ``day`` count. A
        ``completion--*.yaml`` anywhere else, or named for another day, is refused rather than
        silently counted: it would shrink the daily-word pool (sol round 86, M1).
        """
        if not self.root.is_dir():
            return frozenset()
        words: set[str] = set()
        # rglob, not "*/…": a misplaced file at the root or deeper must be refused too (sol 87).
        for event_path in sorted(self.root.rglob("completion--*.yaml")):
            event = parse_completion_event(read_yaml(event_path), source=event_path.as_posix())
            if event_path != self._completion_event_path(event.day):
                raise StorageError(
                    f"completion event for {event.day.isoformat()} is not at its store path",
                    event_path.as_posix(),
                )
            words.update(event.vocab.delivered_words)
        return frozenset(words)

    def read_sources(
        self, event_paths: list[Path], sources: dict[str, str]
    ) -> list[CompletionEvent]:
        """Read the enumerated completion events into the source ledger."""
        completions: list[CompletionEvent] = []
        for event_path in event_paths:
            event_bytes = event_path.read_bytes()
            event = parse_completion_event(
                yaml_from_bytes(event_bytes, event_path), source=event_path.as_posix()
            )
            if event_path != self._completion_event_path(event.day):
                raise StorageError(
                    f"completion event for {event.day.isoformat()} is not at its store path",
                    event_path.as_posix(),
                )
            completions.append(event)
            sources[event_path.relative_to(self.root).as_posix()] = sha256_hex(event_bytes)
        completions.sort(key=lambda event: event.day)
        return completions
