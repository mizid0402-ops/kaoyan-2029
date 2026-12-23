"""M27 freeze and resume event storage (review scheduling); see ``contracts/freeze.md``
and ``contracts/state_sources.md``.

Public interface: ``FreezeEventStore`` (append and read freeze/resume events, read relearning
resets, and read freeze sources with hashes for M61).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Mapping

from ky.file_io.atomic import PublishError, write_once_checked
from ky.file_io.records import (
    StorageError, WriteReport, require_mapping, sha256_hex, yaml_bytes,
    yaml_from_bytes,
)
from ky.freeze.port import FreezeEvent, ResumeReset

__all__ = ["FreezeEventStore"]


def _resume_resets_of(day: date, resume: Mapping[str, Any], path: str) -> list[ResumeReset]:
    """Pick the ``reset_for_relearning`` items of one resume payload (shape: freeze.md)."""
    if "items" not in resume:
        return []
    items = resume["items"]
    if not isinstance(items, list):
        raise StorageError("resume.items must be a list", f"{path}.resume.items")
    resets = []
    for index, entry in enumerate(items):
        entry_path = f"{path}.resume.items[{index}]"
        if not isinstance(entry, Mapping):
            raise StorageError("expected a mapping", entry_path)
        review_id = entry.get("review_id")
        if not isinstance(review_id, str) or not review_id:
            raise StorageError("review_id must be a non-empty string", f"{entry_path}.review_id")
        flag = entry.get("reset_for_relearning")
        if type(flag) is not bool:
            raise StorageError("reset_for_relearning must be a boolean",
                               f"{entry_path}.reset_for_relearning")
        if flag:
            resets.append(ResumeReset(day, review_id))
    return resets


class FreezeEventStore:
    """Append and read the globally sequenced freeze and resume records."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _event_path(self, event: FreezeEvent) -> Path:
        name = f"{event.sequence:06d}-{event.kind}--{event.day.isoformat()}.yaml"
        return self.root / "freeze" / name

    def _next_event_sequence(self) -> int:
        events = self.freeze_events()
        return max((event.sequence for event in events), default=0) + 1

    def _read_freeze_event(
        self, record_path: Path, *, verify_path: bool = True,
    ) -> FreezeEvent:
        return self._read_freeze_record(record_path, verify_path=verify_path)[0]

    def _read_freeze_record(
        self, record_path: Path, *, verify_path: bool = True,
    ) -> tuple[FreezeEvent, Mapping[str, Any]]:
        if not record_path.is_file():
            raise StorageError(f"file does not exist: {record_path}", record_path.as_posix())
        return self._parse_freeze_record_bytes(
            record_path, record_path.read_bytes(), verify_path=verify_path
        )

    def _parse_freeze_event_bytes(
        self, record_path: Path, data: bytes, *, verify_path: bool = True,
    ) -> FreezeEvent:
        """Parse and validate one freeze event from bytes already read by its caller."""
        return self._parse_freeze_record_bytes(record_path, data, verify_path=verify_path)[0]

    def _parse_freeze_record_bytes(
        self, record_path: Path, data: bytes, *, verify_path: bool = True,
    ) -> tuple[FreezeEvent, Mapping[str, Any]]:
        """Validate one freeze record's path and sequence; return the event and its mapping.

        ``resume_resets`` needs the payload too, so the shared checks live here once (M50-A1).
        """
        record = require_mapping(yaml_from_bytes(data, record_path), record_path.as_posix())
        sequence = record.get("sequence")
        kind = record.get("kind")
        day_text = record.get("day")
        try:
            record_day = date.fromisoformat(day_text)
        except (TypeError, ValueError) as exc:
            raise StorageError("expected an ISO date", f"{record_path.as_posix()}.day") from exc
        if not isinstance(day_text, str) or record_day.isoformat() != day_text:
            raise StorageError("expected an ISO date", f"{record_path.as_posix()}.day")
        payload_key = "status" if kind == "freeze" else "resume"
        if (type(record.get("schema_version")) is not int or record.get("schema_version") != 1
                or type(sequence) is not int or sequence < 1
                or kind not in ("freeze", "resume")
                or not isinstance(record.get(payload_key), Mapping)):
            raise StorageError("invalid freeze event", record_path.as_posix())
        event = FreezeEvent(sequence, kind, record_day)
        if verify_path and record_path != self._event_path(event):
            raise StorageError(
                f"event {sequence} is not at its store path", record_path.as_posix(),
            )
        return event, record

    def _append_freeze_event(
        self, kind: str, day: date, mapping: Mapping[str, Any],
    ) -> WriteReport:
        payload_key = "status" if kind == "freeze" else "resume"
        if not isinstance(mapping, Mapping):
            raise StorageError("expected a mapping", f"{kind}.{payload_key}")
        event = FreezeEvent(self._next_event_sequence(), kind, day)
        path = self._event_path(event)
        data = yaml_bytes({
            "schema_version": 1, "sequence": event.sequence, "kind": event.kind,
            "day": day.isoformat(), payload_key: dict(mapping),
        })
        digest = sha256_hex(data)

        def _reread(temp_path: Path) -> None:
            if self._read_freeze_event(temp_path, verify_path=False) != event:
                raise StorageError("invalid freeze event", temp_path.as_posix())

        try:
            write_once_checked(path, data, reread_check=_reread)
        except PublishError as exc:
            link_error = exc.__cause__
            if isinstance(link_error, FileExistsError):
                raise StorageError("序号已被占用，请重试", path.as_posix()) from link_error
            raise StorageError(
                f"cannot publish event with a hard link: {link_error}", path.as_posix()
            ) from link_error
        return WriteReport(path=path.as_posix(), sha256=digest, version=None)

    def write_freeze_record(
        self, day: date, status_mapping: Mapping[str, Any],
    ) -> WriteReport:
        """Append one globally sequenced freeze event with its triggering status."""
        return self._append_freeze_event("freeze", day, status_mapping)

    def write_resume_record(self, day: date, mapping: Mapping[str, Any]) -> WriteReport:
        """Append one globally sequenced resume event; R2 owns its operational meaning."""
        return self._append_freeze_event("resume", day, mapping)

    def freeze_events(self) -> tuple[FreezeEvent, ...]:
        """Read globally ordered events, rejecting malformed and misplaced records."""
        return tuple(event for event, _record in self._freeze_records())

    def _freeze_records(self) -> list[tuple[FreezeEvent, Mapping[str, Any]]]:
        """Read every freeze record once, ordered by sequence, with the shared checks."""
        event_root = self.root / "freeze"
        if not event_root.is_dir():
            return []
        records = [
            self._read_freeze_record(path)
            for path in sorted(event_root.rglob("*.yaml"))
        ]
        records.sort(key=lambda pair: pair[0].sequence)
        sequences = [event.sequence for event, _record in records]
        if len(sequences) != len(set(sequences)):
            raise StorageError("duplicate freeze event sequence", event_root.as_posix())
        return records

    def resume_resets(self) -> tuple[ResumeReset, ...]:
        """Return the items each resume record reset for relearning (M50-A1).

        Ordered by (day, sequence); items inside one record keep their stored order. A record
        without ``items`` (older or empty plan) contributes nothing; a malformed ``items`` is a
        ``StorageError`` naming the record, never silently skipped.
        """
        records = [
            (event, record) for event, record in self._freeze_records()
            if event.kind == "resume"
        ]
        records.sort(key=lambda pair: (pair[0].day, pair[0].sequence))
        resets: list[ResumeReset] = []
        for event, record in records:
            path = self._event_path(event).as_posix()
            resets.extend(_resume_resets_of(event.day, record["resume"], path))
        return tuple(resets)

    def read_sources(
        self, event_paths: list[Path], sources: dict[str, str]
    ) -> list[FreezeEvent]:
        """Read the enumerated freeze and resume events into the source ledger."""
        events: list[FreezeEvent] = []
        for event_path in event_paths:
            event_bytes = event_path.read_bytes()
            event = self._parse_freeze_event_bytes(event_path, event_bytes)
            events.append(event)
            sources[event_path.relative_to(self.root).as_posix()] = sha256_hex(event_bytes)
        events.sort(key=lambda event: event.sequence)
        sequences = [event.sequence for event in events]
        if len(sequences) != len(set(sequences)):
            raise StorageError(
                "duplicate freeze event sequence", (self.root / "freeze").as_posix()
            )
        return events
