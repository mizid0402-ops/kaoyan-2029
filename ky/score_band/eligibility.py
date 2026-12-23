"""M84 eligibility decisions (contracts/score_band.md).

Public ports are eligible_band and its frozen query and report records.
"""

from dataclasses import dataclass, fields
import math

from ky.models import ContractError
from .model import STATISTIC_NAMES, ScoreBand, ScoreBandContext, ScoreBandReference


@dataclass(frozen=True)
class ScoreBandQuery:
    context: ScoreBandContext
    required_subjects: tuple[str, ...]
    required_statistics: tuple[str, ...]
    minimum_sample_size: int
    target_total_score: float | None = None


@dataclass(frozen=True)
class RejectionReason:
    code: str
    message: str


@dataclass(frozen=True)
class BandDecision:
    band_id: str
    eligible: bool
    reasons: tuple[RejectionReason, ...]


@dataclass(frozen=True)
class EligibilityReport:
    reference_id: str
    context_matches: bool
    decisions: tuple[BandDecision, ...]


def _validate_query(reference: object, query: object) -> None:
    if not isinstance(reference, ScoreBandReference):
        raise ContractError("expected ScoreBandReference", "reference")
    if not isinstance(query, ScoreBandQuery):
        raise ContractError("expected ScoreBandQuery", "query")
    if not isinstance(query.context, ScoreBandContext):
        raise ContractError("expected ScoreBandContext", "query.context")
    for field in fields(ScoreBandContext):
        value = getattr(query.context, field.name)
        path = f"query.context.{field.name}"
        if field.name == "exam_year":
            if type(value) is not int or value < 1:
                raise ContractError("expected an integer >= 1", path)
        elif not isinstance(value, str) or not value.strip():
            raise ContractError("expected non-empty text", path)
    for name in ("required_subjects", "required_statistics"):
        values = getattr(query, name)
        path = f"query.{name}"
        if not isinstance(values, tuple) or not values:
            raise ContractError("expected a non-empty tuple", path)
        for index, value in enumerate(values):
            if not isinstance(value, str) or not value.strip():
                raise ContractError("expected non-empty text", f"{path}[{index}]")
            if name == "required_statistics" and value not in STATISTIC_NAMES:
                raise ContractError("unknown statistic", f"{path}[{index}]")
        if len(set(values)) != len(values):
            raise ContractError("duplicate value", path)
    if type(query.minimum_sample_size) is not int or query.minimum_sample_size < 1:
        raise ContractError("expected an integer >= 1", "query.minimum_sample_size")
    score = query.target_total_score
    if score is not None and (
        isinstance(score, bool) or not isinstance(score, (int, float))
        or score < 0 or (isinstance(score, float) and not math.isfinite(score))
    ):
        raise ContractError("expected a finite non-negative number", "query.target_total_score")


def _subject_reasons(band: ScoreBand, query: ScoreBandQuery) -> list[RejectionReason]:
    reasons = []
    subjects = {subject.subject_id: subject for subject in band.subjects}
    for subject_id in query.required_subjects:
        subject = subjects.get(subject_id)
        if subject is None:
            reasons.append(RejectionReason("missing_subject", f"missing subject {subject_id}"))
            continue
        names = {stat.name for stat in subject.statistics}
        for name in query.required_statistics:
            if name not in names:
                reasons.append(RejectionReason(
                    "missing_statistic", f"subject {subject_id} missing statistic {name}"))
        if subject.n < query.minimum_sample_size:
            reasons.append(RejectionReason(
                "subject_sample_size_below_minimum",
                f"subject {subject_id} n={subject.n}, minimum={query.minimum_sample_size}"))
    return reasons


def _band_decision(reference: ScoreBandReference, query: ScoreBandQuery,
                   band: ScoreBand) -> BandDecision:
    reasons = []
    interval = band.total_score_band
    if (query.target_total_score is not None and interval is not None
            and not interval.minimum <= query.target_total_score <= interval.maximum):
        reasons.append(RejectionReason("target_score_outside_band", "target score outside band"))
    if reference.granularity != "banded_individual":
        reasons.append(RejectionReason("not_band_level_individual", "not band-level individual"))
    primary = next(source for source in reference.provenance.sources if source.role == "primary")
    if primary.authority != "official":
        reasons.append(RejectionReason("primary_source_not_official", "primary is not official"))
    verification = reference.provenance.independent_verification
    independent = any(source.id in verification.source_ids and source.role == "independent"
                      and source.publisher != primary.publisher
                      for source in reference.provenance.sources)
    if verification.status == "conflict":
        reasons.append(RejectionReason("independent_verification_conflict",
                                       "verification conflict"))
    elif (verification.status != "confirmed" or verification.scope != "full_table"
          or not independent):
        reasons.append(RejectionReason("independent_verification_missing", "verification missing"))
    if reference.quality.review.rating != "high":
        reasons.append(RejectionReason("review_not_high", "review rating is not high"))
    if band.sample_size < query.minimum_sample_size:
        reasons.append(RejectionReason("sample_size_below_minimum",
                                       "band sample size below minimum"))
    reasons.extend(_subject_reasons(band, query))
    return BandDecision(band.id, not reasons, tuple(reasons))


def eligible_band(reference: ScoreBandReference, query: ScoreBandQuery) -> EligibilityReport:
    """Evaluate each band in file order without changing either input."""
    _validate_query(reference, query)
    mismatches = [field.name for field in fields(ScoreBandContext)
                  if getattr(reference.context, field.name) != getattr(query.context, field.name)]
    if mismatches:
        reason = RejectionReason("context_mismatch", f"mismatched fields: {', '.join(mismatches)}")
        return EligibilityReport(reference.reference_id, False, tuple(
            BandDecision(band.id, False, (reason,)) for band in reference.bands))
    return EligibilityReport(reference.reference_id, True, tuple(
        _band_decision(reference, query, band) for band in reference.bands))
