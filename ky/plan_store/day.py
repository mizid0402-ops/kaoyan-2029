"""M11 versioned day-plan storage; see ``contracts/day_plan_store.md`` and
``contracts/state_sources.md``.

Public interface: ``DayPlanRecord``, ``parse_day_plan``, and ``DayPlanStore`` (write and load
plans, report provenance, and read current plans with hashes for M61).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from ky.availability import Availability
from ky.file_io.atomic import replace_checked
from ky.file_io.records import (
    StorageError, WriteReport, read_yaml, reject_unknown, require_mapping,
    sha256_hex, yaml_bytes, yaml_from_bytes,
)
from ky.schedule.longitudinal import DayPlan, check_invariants

__all__ = ["DayPlanRecord", "DayPlanStore", "parse_day_plan"]

_DAY_PLAN_SCHEMA_VERSION = 1
_DAY_PLAN_KEYS = frozenset({
    "schema_version", "day", "available_minutes", "knowledge_minutes", "vocab_minutes",
    "vocab_new_items", "phrase_minutes", "backlog_minutes", "subject_minutes", "notes",
})


@dataclass(frozen=True)
class DayPlanRecord:
    """One current plan and the provenance committed with its manifest entry."""

    plan: DayPlan
    version: int
    actor: str
    input_hash: str | None


def _day_plan_mapping(plan: DayPlan) -> dict[str, Any]:
    return {
        "schema_version": _DAY_PLAN_SCHEMA_VERSION,
        "day": plan.day.isoformat(),
        "available_minutes": plan.available_minutes,
        "knowledge_minutes": plan.knowledge_minutes,
        "vocab_minutes": plan.vocab_minutes,
        "vocab_new_items": plan.vocab_new_items,
        "phrase_minutes": plan.phrase_minutes,
        "backlog_minutes": plan.backlog_minutes,
        "subject_minutes": dict(plan.subject_minutes),
        "notes": plan.notes,
    }


def _plan_day(value: Any, path: str) -> date:
    """Accept the ``day`` of a plan as an ISO string or an unquoted YAML date.

    A hand-written ``day: 2026-09-15`` loads as a ``date`` scalar; route plans, availability
    and completion events already accept that form, so day plans do too (round 153 D2). A
    ``datetime`` is not a day and keeps the old rejection. An impossible date string used to
    escape as a ``ValueError`` traceback from ``day-plan submit``.
    """
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise StorageError("expected an ISO date (YYYY-MM-DD)", path)
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise StorageError(f"expected an ISO date (YYYY-MM-DD), got {value!r}", path) from exc


def _plan_int(value: Any, path: str) -> int:
    """Require an integer quantity; sign is left to ``check_invariants``.

    A string would reach ``check_invariants`` and raise ``TypeError``; a boolean or float
    would be stored as a minute count (round 153 D3).
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise StorageError(f"expected an integer, got {type(value).__name__}", path)
    return value


def _plan_quantity(node: Mapping[str, Any], name: str, path: str) -> int:
    """One optional top-level quantity; an absent field is 0, as before."""
    return _plan_int(node.get(name, 0), f"{path}.{name}")


def _plan_subject_minutes(value: Any, path: str) -> dict[str, int]:
    subject_minutes = {} if value is None else value
    if not isinstance(subject_minutes, Mapping):
        raise StorageError("expected a mapping", path)
    return {
        subject: _plan_int(minutes, f"{path}.{subject}")
        for subject, minutes in subject_minutes.items()
    }


def parse_day_plan(raw: Any, path: str) -> DayPlan:
    node = require_mapping(raw, path)
    reject_unknown(node, _DAY_PLAN_KEYS, path)
    schema = node.get("schema_version", _DAY_PLAN_SCHEMA_VERSION)
    if schema != _DAY_PLAN_SCHEMA_VERSION:
        raise StorageError(f"unsupported schema_version {schema}", f"{path}.schema_version")
    day = _plan_day(node.get("day"), f"{path}.day")
    subject_minutes = _plan_subject_minutes(
        node.get("subject_minutes"), f"{path}.subject_minutes"
    )
    return DayPlan(
        day=day,
        available_minutes=_plan_quantity(node, "available_minutes", path),
        knowledge_minutes=_plan_quantity(node, "knowledge_minutes", path),
        vocab_minutes=_plan_quantity(node, "vocab_minutes", path),
        vocab_new_items=_plan_quantity(node, "vocab_new_items", path),
        phrase_minutes=_plan_quantity(node, "phrase_minutes", path),
        backlog_minutes=_plan_quantity(node, "backlog_minutes", path),
        subject_minutes=subject_minutes,
        notes=node.get("notes", ""),
    )


class DayPlanStore:
    """Read and atomically update a directory of versioned day plans.

    ``subject_weights`` / ``max_single_item_minutes`` are the guard-rail inputs handed to
    ``check_invariants`` on every ``write_day_plan`` call -- the caller (the CLI, in practice)
    supplies them from the loaded config, the store does not invent a default for either.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        subject_weights: Mapping[str, float] | None = None,
        max_single_item_minutes: int | None = None,
        availability: Availability | None = None,
        freeze_gate: Callable[[date], None] | None = None,
    ) -> None:
        self.root = Path(root)
        self.subject_weights = dict(subject_weights) if subject_weights is not None else {}
        self.max_single_item_minutes = max_single_item_minutes
        self.availability = availability
        self.freeze_gate = freeze_gate

    def _check_availability(self, day_plan: DayPlan) -> None:
        """Apply the registered per-day ceiling outside longitudinal invariants."""
        if self.availability is None:
            return
        maximum = self.availability.days.get(day_plan.day)
        if maximum is not None and day_plan.available_minutes > maximum:
            raise StorageError(
                f"available_minutes ({day_plan.available_minutes}) exceeds hand-entered "
                f"availability ({maximum})",
                "day_plan.available_minutes",
            )

    def _month_dir(self, year: int, month: int) -> Path:
        return self.root / f"{year:04d}-{month:02d}"

    def _day_plans_manifest_path(self, year: int, month: int) -> Path:
        return self._month_dir(year, month) / "day_plans_manifest.yaml"

    def read_plan_sources(
        self, manifest_paths: list[Path], sources: dict[str, str]
    ) -> list[DayPlanRecord]:
        """Read the enumerated manifests and their current plans into the source ledger."""
        plans: list[DayPlanRecord] = []
        for manifest_path in manifest_paths:
            manifest_bytes = manifest_path.read_bytes()
            sources[manifest_path.relative_to(self.root).as_posix()] = sha256_hex(
                manifest_bytes
            )
            entries = self._parse_day_plans_manifest(manifest_bytes, manifest_path)

            month_dir = manifest_path.parent
            for date_key in sorted(entries):
                entry = entries[date_key]
                plan_path = month_dir / entry["path"]
                try:
                    plan_bytes = plan_path.read_bytes()
                except OSError as exc:
                    # A registered current version that cannot be read is invalid state,
                    # reported with its path rather than as a traceback (sol round 136, M1).
                    raise StorageError(
                        f"cannot read registered day plan: {exc}", plan_path.as_posix()
                    ) from exc
                actual_hash = sha256_hex(plan_bytes)
                if actual_hash != entry["sha256"]:
                    raise StorageError(
                        f"SHA-256 mismatch (manifest {entry['sha256']}, actual {actual_hash})",
                        plan_path.as_posix(),
                    )
                plan = parse_day_plan(
                    yaml_from_bytes(plan_bytes, plan_path), plan_path.as_posix()
                )
                plans.append(DayPlanRecord(
                    plan=plan,
                    version=entry["version"],
                    actor=entry.get("actor", "unknown"),
                    input_hash=entry.get("input_hash"),
                ))
                sources[plan_path.relative_to(self.root).as_posix()] = actual_hash
        return plans

    def _parse_day_plans_manifest(
        self, data: bytes, manifest_path: Path
    ) -> dict[str, dict[str, Any]]:
        """Validate and normalize manifest entries from bytes already read once."""
        raw = require_mapping(yaml_from_bytes(data, manifest_path), manifest_path.as_posix())
        entries: dict[str, dict[str, Any]] = {}
        for entry in (raw.get("days") or []):
            normalized = dict(entry)
            normalized.setdefault("actor", "unknown")
            normalized.setdefault("input_hash", None)
            entries[entry["date"]] = normalized
        return entries

    def _load_day_plans_manifest(self, year: int, month: int) -> dict[str, dict[str, Any]]:
        manifest_path = self._day_plans_manifest_path(year, month)
        if not manifest_path.is_file():
            return {}
        return self._parse_day_plans_manifest(
            manifest_path.read_bytes(), manifest_path
        )

    def write_day_plan(
        self,
        day_plan: DayPlan,
        *,
        actor: str = "unknown",
        input_hash: str | None = None,
    ) -> WriteReport:
        """Validate ``day_plan`` via ``check_invariants`` and commit it, or reject with the
        exact violated field(s) and touch nothing."""
        self._check_day_plan_before_write(day_plan)
        return self._commit_day_plan(day_plan, actor=actor, input_hash=input_hash)

    def _check_day_plan_before_write(self, day_plan: DayPlan) -> None:
        result = check_invariants(
            day_plan,
            subject_weights=self.subject_weights,
            max_single_item_minutes=self.max_single_item_minutes,
        )
        if not result.ok:
            raise StorageError("; ".join(result.violations), "day_plan")
        self._check_availability(day_plan)
        if self.freeze_gate is not None:
            self.freeze_gate(day_plan.day)

    def _commit_day_plan(
        self,
        day_plan: DayPlan,
        *,
        actor: str,
        input_hash: str | None,
    ) -> WriteReport:
        year, month = day_plan.day.year, day_plan.day.month
        manifest = self._load_day_plans_manifest(year, month)
        date_key = day_plan.day.isoformat()
        previous = manifest.get(date_key)
        version = (previous["version"] + 1) if previous else 1

        data = yaml_bytes(_day_plan_mapping(day_plan))
        digest = sha256_hex(data)
        rel_path = f"day_plans/{date_key}--v{version}.yaml"
        final_path = self._month_dir(year, month) / rel_path

        def _reread(temp_path: Path) -> None:
            reread = parse_day_plan(read_yaml(temp_path), temp_path.as_posix())
            reread_result = check_invariants(
                reread, subject_weights=self.subject_weights,
                max_single_item_minutes=self.max_single_item_minutes,
            )
            if not reread_result.ok:  # pragma: no cover - defensive, mirrors the pre-write check
                raise StorageError("; ".join(reread_result.violations), "day_plan")
            self._check_availability(reread)
            if self.freeze_gate is not None:
                self.freeze_gate(reread.day)

        replace_checked(final_path, data, reread_check=_reread)

        manifest[date_key] = {
            "date": date_key,
            "path": rel_path,
            "sha256": digest,
            "version": version,
            "actor": actor,
            "input_hash": input_hash,
        }
        manifest_payload = {
            "schema_version": 2,
            "days": [manifest[key] for key in sorted(manifest)],
        }
        manifest_data = yaml_bytes(manifest_payload)
        replace_checked(
            self._day_plans_manifest_path(year, month), manifest_data,
            reread_check=lambda p: read_yaml(p),
        )
        return WriteReport(path=final_path.as_posix(), sha256=digest, version=version)

    def day_plan_provenance(
        self, day: date,
    ) -> tuple[int, str, str | None] | None:
        """Return the current plan version and its proposal source, if one exists."""
        entry = self._load_day_plans_manifest(day.year, day.month).get(day.isoformat())
        if entry is None:
            return None
        return entry["version"], entry.get("actor", "unknown"), entry.get("input_hash")

    def load_day_plan(self, day: date) -> DayPlan | None:
        manifest = self._load_day_plans_manifest(day.year, day.month)
        entry = manifest.get(day.isoformat())
        if entry is None:
            return None
        file_path = self._month_dir(day.year, day.month) / entry["path"]
        data = file_path.read_bytes()
        if sha256_hex(data) != entry["sha256"]:
            raise StorageError(
                f"SHA-256 mismatch (manifest {entry['sha256']}, actual {sha256_hex(data)})",
                file_path.as_posix(),
            )
        return parse_day_plan(read_yaml(file_path), file_path.as_posix())

    def load_month(self, year: int, month: int) -> tuple[DayPlan, ...]:
        manifest = self._load_day_plans_manifest(year, month)
        plans = [self.load_day_plan(date.fromisoformat(key)) for key in sorted(manifest)]
        return tuple(plan for plan in plans if plan is not None)
