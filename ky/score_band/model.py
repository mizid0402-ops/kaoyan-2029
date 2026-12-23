"""M84 score-band models and validation (contracts/score_band.md).

Public ports are load_reference, validate_reference and the frozen records.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
import math
from pathlib import Path

from ky.models import ContractError, load_yaml_text

STATISTIC_NAMES = ("mean", "median", "p25", "p75", "min", "max", "stddev")


@dataclass(frozen=True)
class SourceLocator:
    kind: str
    value: str
    detail: str


@dataclass(frozen=True)
class ProvenanceSource:
    id: str
    role: str
    authority: str
    publisher: str
    title: str
    locator: SourceLocator


@dataclass(frozen=True)
class IndependentVerification:
    status: str
    scope: str
    source_ids: tuple[str, ...]


@dataclass(frozen=True)
class Provenance:
    sources: tuple[ProvenanceSource, ...]
    independent_verification: IndependentVerification


@dataclass(frozen=True)
class ReviewAssessment:
    rating: str
    reviewer: str | None
    reviewed_on: str | None
    note: str | None


@dataclass(frozen=True)
class QualityAssessment:
    review: ReviewAssessment


@dataclass(frozen=True)
class ScoreBandContext:
    region: str
    institution: str
    program: str
    exam_year: int
    exam_combination: str
    population: str


@dataclass(frozen=True)
class ScoreInterval:
    minimum: float
    maximum: float


@dataclass(frozen=True)
class Statistic:
    name: str
    value: float


@dataclass(frozen=True)
class SubjectDistribution:
    subject_id: str
    n: int
    statistics: tuple[Statistic, ...]


@dataclass(frozen=True)
class ScoreBand:
    id: str
    total_score_band: ScoreInterval | None
    sample_size: int
    subjects: tuple[SubjectDistribution, ...]


@dataclass(frozen=True)
class ScoreBandReference:
    schema_version: int
    kind: str
    reference_id: str
    context: ScoreBandContext
    granularity: str
    provenance: Provenance
    quality: QualityAssessment
    bands: tuple[ScoreBand, ...]


def _mapping(raw: object, path: str, keys: tuple[str, ...]) -> Mapping:
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", path)
    for key in raw:
        if key not in keys:
            field = str(key) or repr(key)
            raise ContractError("unknown field", f"{path}.{field}" if path else field)
    for key in keys:
        if key not in raw:
            raise ContractError("required field is missing", f"{path}.{key}" if path else key)
    return raw


def _text(raw: object, path: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ContractError("expected non-empty text", path)
    return raw


def _choice(raw: object, choices: tuple[str, ...], path: str) -> str:
    if not isinstance(raw, str) or raw not in choices:
        raise ContractError(f"expected one of {', '.join(choices)}", path)
    return raw


def _integer(raw: object, path: str, minimum: int = 1) -> int:
    if type(raw) is not int or raw < minimum:
        raise ContractError(f"expected an integer >= {minimum}", path)
    return raw


def _number(raw: object, path: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ContractError("expected a finite non-negative number", path)
    try:
        value = float(raw)
    except OverflowError as exc:
        raise ContractError("expected a finite non-negative number", path) from exc
    if not math.isfinite(value) or value < 0:
        raise ContractError("expected a finite non-negative number", path)
    return value


def _source_ids(raw: object, path: str) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise ContractError("expected a list", path)
    values = tuple(_text(value, f"{path}[{index}]") for index, value in enumerate(raw))
    if len(set(values)) != len(values):
        raise ContractError("duplicate value", path)
    return values


def _parse_provenance(raw: object) -> Provenance:
    node = _mapping(raw, "provenance", ("sources", "independent_verification"))
    if not isinstance(node["sources"], list) or not node["sources"]:
        raise ContractError("expected a non-empty list", "provenance.sources")
    sources = []
    source_ids: set[str] = set()
    independent_ids: set[str] = set()
    for index, item in enumerate(node["sources"]):
        path = f"provenance.sources[{index}]"
        row = _mapping(item, path, ("id", "role", "authority", "publisher", "title", "locator"))
        source_id = _text(row["id"], f"{path}.id")
        if source_id in source_ids:
            raise ContractError("duplicate source id", f"{path}.id")
        source_ids.add(source_id)
        role = _choice(row["role"], ("primary", "independent"), f"{path}.role")
        if role == "independent":
            independent_ids.add(source_id)
        locator = _mapping(row["locator"], f"{path}.locator", ("kind", "value", "detail"))
        sources.append(ProvenanceSource(
            source_id, role,
            _choice(row["authority"], ("official", "institutional", "third_party"),
                    f"{path}.authority"),
            _text(row["publisher"], f"{path}.publisher"),
            _text(row["title"], f"{path}.title"),
            SourceLocator(
                _choice(locator["kind"], ("url", "publication", "archive", "other"),
                        f"{path}.locator.kind"),
                _text(locator["value"], f"{path}.locator.value"),
                _text(locator["detail"], f"{path}.locator.detail"),
            ),
        ))
    if sum(source.role == "primary" for source in sources) != 1:
        raise ContractError("expected exactly one primary source", "provenance.sources")
    verification = _mapping(node["independent_verification"],
                            "provenance.independent_verification",
                            ("status", "scope", "source_ids"))
    ids = _source_ids(verification["source_ids"],
                      "provenance.independent_verification.source_ids")
    for index, source_id in enumerate(ids):
        if source_id not in independent_ids:
            raise ContractError("expected an independent source id",
                                f"provenance.independent_verification.source_ids[{index}]")
    status = _choice(verification["status"], ("confirmed", "not_confirmed", "conflict"),
                     "provenance.independent_verification.status")
    if status == "confirmed" and not ids:
        raise ContractError("confirmed verification requires source_ids",
                            "provenance.independent_verification.source_ids")
    return Provenance(tuple(sources), IndependentVerification(
        status,
        _choice(verification["scope"], ("full_table", "partial", "none"),
                "provenance.independent_verification.scope"),
        ids,
    ))


def _parse_quality(raw: object) -> QualityAssessment:
    quality = _mapping(raw, "quality", ("review",))
    review = _mapping(quality["review"], "quality.review",
                      ("rating", "reviewer", "reviewed_on", "note"))
    rating = _choice(review["rating"], ("high", "medium", "low", "unrated"),
                     "quality.review.rating")
    reviewer = review["reviewer"]
    reviewed_on = review["reviewed_on"]
    if reviewer is not None or rating != "unrated":
        reviewer = _text(reviewer, "quality.review.reviewer")
    if reviewed_on is not None or rating != "unrated":
        reviewed_on = _text(reviewed_on, "quality.review.reviewed_on")
        try:
            if len(reviewed_on) != 10 or date.fromisoformat(reviewed_on).isoformat() != reviewed_on:
                raise ValueError
        except ValueError as exc:
            raise ContractError("expected a valid YYYY-MM-DD date",
                                "quality.review.reviewed_on") from exc
    note = review["note"]
    if note is not None:
        note = _text(note, "quality.review.note")
    return QualityAssessment(ReviewAssessment(rating, reviewer, reviewed_on, note))


def _parse_bands(raw: object, granularity: str) -> tuple[ScoreBand, ...]:
    if not isinstance(raw, list) or not raw:
        raise ContractError("expected a non-empty list", "bands")
    if granularity == "whole_cohort_aggregate" and len(raw) != 1:
        raise ContractError("aggregate reference must contain exactly one band", "bands")
    bands: list[ScoreBand] = []
    ids: set[str] = set()
    intervals: list[ScoreInterval] = []
    for index, item in enumerate(raw):
        path = f"bands[{index}]"
        row = _mapping(item, path, ("id", "total_score_band", "sample_size", "subjects"))
        band_id = _text(row["id"], f"{path}.id")
        if band_id in ids:
            raise ContractError("duplicate band id", f"{path}.id")
        ids.add(band_id)
        sample_size = _integer(row["sample_size"], f"{path}.sample_size")
        raw_interval = row["total_score_band"]
        interval = None
        if granularity == "whole_cohort_aggregate":
            if raw_interval is not None:
                raise ContractError("aggregate band requires null total_score_band",
                                    f"{path}.total_score_band")
        else:
            values = _mapping(raw_interval, f"{path}.total_score_band", ("min", "max"))
            minimum = _number(values["min"], f"{path}.total_score_band.min")
            maximum = _number(values["max"], f"{path}.total_score_band.max")
            if minimum > maximum:
                raise ContractError("minimum exceeds maximum", f"{path}.total_score_band")
            interval = ScoreInterval(minimum, maximum)
            if any(minimum <= old.maximum and old.minimum <= maximum for old in intervals):
                raise ContractError("score intervals must not overlap",
                                    f"{path}.total_score_band")
            intervals.append(interval)
        bands.append(ScoreBand(band_id, interval, sample_size,
                               _parse_subjects(row["subjects"], sample_size, path)))
    return tuple(bands)


def _parse_subjects(
    raw: object, sample_size: int, band_path: str,
) -> tuple[SubjectDistribution, ...]:
    path = f"{band_path}.subjects"
    if not isinstance(raw, Mapping) or not raw:
        raise ContractError("expected a non-empty mapping", path)
    subjects = []
    for subject_id, item in raw.items():
        subject_path = f"{path}.{subject_id}"
        _text(subject_id, subject_path)
        row = _mapping(item, subject_path, ("n", "statistics"))
        n = _integer(row["n"], f"{subject_path}.n")
        if n > sample_size:
            raise ContractError("n exceeds band sample_size", f"{subject_path}.n")
        raw_stats = row["statistics"]
        if not isinstance(raw_stats, Mapping) or not raw_stats:
            raise ContractError("expected a non-empty mapping", f"{subject_path}.statistics")
        stats = []
        for name, value in raw_stats.items():
            if name not in STATISTIC_NAMES:
                raise ContractError("unknown statistic", f"{subject_path}.statistics.{name}")
            stats.append(Statistic(name, _number(value, f"{subject_path}.statistics.{name}")))
        values = {stat.name: stat.value for stat in stats}
        _check_statistic_order(values, f"{subject_path}.statistics")
        subjects.append(SubjectDistribution(subject_id, n, tuple(stats)))
    return tuple(subjects)


def _check_statistic_order(values: dict[str, float], path: str) -> None:
    ordered = [values[name] for name in ("min", "p25", "median", "p75", "max")
               if name in values]
    if ordered != sorted(ordered):
        raise ContractError("statistics violate min/p25/median/p75/max order", path)
    if "mean" in values and "min" in values and values["mean"] < values["min"]:
        raise ContractError("mean is below min", path)
    if "mean" in values and "max" in values and values["mean"] > values["max"]:
        raise ContractError("mean is above max", path)


def validate_reference(raw: object, *, source: str = "<score_band>") -> ScoreBandReference:
    """Validate one complete score-band reference mapping."""
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", source)
    root = _mapping(raw, "", ("schema_version", "kind", "reference_id", "context",
                               "granularity", "provenance", "quality", "bands"))
    version = _integer(root["schema_version"], "schema_version")
    if version != 1:
        raise ContractError("expected schema_version 1", "schema_version")
    kind = _choice(root["kind"], ("score_band_reference",), "kind")
    reference_id = _text(root["reference_id"], "reference_id")
    context_raw = _mapping(root["context"], "context", (
        "region", "institution", "program", "exam_year", "exam_combination", "population"))
    context = ScoreBandContext(
        _text(context_raw["region"], "context.region"),
        _text(context_raw["institution"], "context.institution"),
        _text(context_raw["program"], "context.program"),
        _integer(context_raw["exam_year"], "context.exam_year"),
        _text(context_raw["exam_combination"], "context.exam_combination"),
        _text(context_raw["population"], "context.population"),
    )
    granularity = _choice(root["granularity"],
                          ("banded_individual", "whole_cohort_aggregate"), "granularity")
    return ScoreBandReference(version, kind, reference_id, context, granularity,
                              _parse_provenance(root["provenance"]),
                              _parse_quality(root["quality"]),
                              _parse_bands(root["bands"], granularity))


def load_reference(path: Path) -> ScoreBandReference:
    """Read and validate a UTF-8 score-band YAML file once."""
    if not isinstance(path, Path):
        raise ContractError("expected a Path", "path")
    source = str(path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read reference YAML: {exc}", source) from exc
    raw = load_yaml_text(text, source=source)
    return validate_reference(raw, source=source)
