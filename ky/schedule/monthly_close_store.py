"""M11′ monthly-close storage; see ``contracts/day_plan_store.md``.

Public interface: ``MonthCloseStore.write_month_close`` and ``load_month_close``.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from ky.file_io.atomic import replace_checked
from ky.file_io.records import (
    StorageError, WriteReport, read_yaml, reject_unknown, require_mapping, sha256_hex, yaml_bytes,
)
from ky.schedule.monthly_close import MonthClose

__all__ = ["MonthCloseStore"]

_MONTH_CLOSE_SCHEMA_VERSION = 1
_MONTH_CLOSE_KEYS = frozenset({
    "schema_version", "year", "month", "first_day", "last_day", "days_in_month", "days_planned",
    "days_unplanned", "available_minutes", "allocated_minutes", "by_channel",
    "vocab_items_introduced", "overshoot_days", "overshoot_minutes", "unused_minutes",
    "backlog_minutes", "backlog_days", "violations", "notes",
    "actual_data_available", "days_with_completion_events", "actual_reviews_completed",
    "actual_vocab_delivered_words", "actual_vocab_practiced_words", "vocab_delivered_vs_planned",
})


def _month_close_mapping(mc: MonthClose) -> dict[str, Any]:
    return {
        "schema_version": _MONTH_CLOSE_SCHEMA_VERSION,
        "year": mc.year,
        "month": mc.month,
        "first_day": mc.first_day.isoformat(),
        "last_day": mc.last_day.isoformat(),
        "days_in_month": mc.days_in_month,
        "days_planned": mc.days_planned,
        "days_unplanned": mc.days_unplanned,
        "available_minutes": mc.available_minutes,
        "allocated_minutes": mc.allocated_minutes,
        "by_channel": dict(mc.by_channel),
        "vocab_items_introduced": mc.vocab_items_introduced,
        "overshoot_days": mc.overshoot_days,
        "overshoot_minutes": mc.overshoot_minutes,
        "unused_minutes": mc.unused_minutes,
        "backlog_minutes": mc.backlog_minutes,
        "backlog_days": mc.backlog_days,
        "actual_data_available": mc.actual_data_available,
        "days_with_completion_events": mc.days_with_completion_events,
        "actual_reviews_completed": mc.actual_reviews_completed,
        "actual_vocab_delivered_words": mc.actual_vocab_delivered_words,
        "actual_vocab_practiced_words": mc.actual_vocab_practiced_words,
        "vocab_delivered_vs_planned": mc.vocab_delivered_vs_planned,
        "violations": list(mc.violations),
        "notes": list(mc.notes),
    }


def _month_close_from_mapping(raw: Any, path: str) -> MonthClose:
    node = require_mapping(raw, path)
    reject_unknown(node, _MONTH_CLOSE_KEYS, path)
    schema = node.get("schema_version", _MONTH_CLOSE_SCHEMA_VERSION)
    if schema != _MONTH_CLOSE_SCHEMA_VERSION:
        raise StorageError(f"unsupported schema_version {schema}", f"{path}.schema_version")
    return MonthClose(
        year=node["year"],
        month=node["month"],
        first_day=date.fromisoformat(node["first_day"]),
        last_day=date.fromisoformat(node["last_day"]),
        days_in_month=node.get("days_in_month", 0),
        days_planned=node.get("days_planned", 0),
        days_unplanned=node.get("days_unplanned", 0),
        available_minutes=node.get("available_minutes", 0),
        allocated_minutes=node.get("allocated_minutes", 0),
        by_channel=dict(node.get("by_channel") or {}),
        vocab_items_introduced=node.get("vocab_items_introduced", 0),
        overshoot_days=node.get("overshoot_days", 0),
        overshoot_minutes=node.get("overshoot_minutes", 0),
        unused_minutes=node.get("unused_minutes", 0),
        backlog_minutes=node.get("backlog_minutes", 0),
        backlog_days=node.get("backlog_days", 0),
        actual_data_available=node.get("actual_data_available", False),
        days_with_completion_events=node.get("days_with_completion_events", 0),
        actual_reviews_completed=node.get("actual_reviews_completed"),
        actual_vocab_delivered_words=node.get("actual_vocab_delivered_words"),
        actual_vocab_practiced_words=node.get("actual_vocab_practiced_words"),
        vocab_delivered_vs_planned=node.get("vocab_delivered_vs_planned"),
        violations=tuple(node.get("violations") or ()),
        notes=list(node.get("notes") or []),
    )


class MonthCloseStore:
    """Read and write the write-once close for each month."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _month_dir(self, year: int, month: int) -> Path:
        return self.root / f"{year:04d}-{month:02d}"

    def _month_close_path(self, year: int, month: int) -> Path:
        return self._month_dir(year, month) / "month_close.yaml"

    def write_month_close(self, month_close: MonthClose) -> WriteReport:
        path = self._month_close_path(month_close.year, month_close.month)
        if path.exists():
            raise StorageError(
                "month_close has already been written for this month and is append-only; "
                "it cannot be overwritten",
                path.as_posix(),
            )
        data = yaml_bytes(_month_close_mapping(month_close))
        digest = sha256_hex(data)

        def _reread(temp_path: Path) -> None:
            _month_close_from_mapping(read_yaml(temp_path), temp_path.as_posix())

        replace_checked(path, data, reread_check=_reread)
        return WriteReport(path=path.as_posix(), sha256=digest, version=None)

    def load_month_close(self, year: int, month: int) -> MonthClose | None:
        path = self._month_close_path(year, month)
        if not path.is_file():
            return None
        return _month_close_from_mapping(read_yaml(path), path.as_posix())
