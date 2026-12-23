"""M84 score-band reference ports (contracts/score_band.md).

Exports load_reference, validate_reference, eligible_band and their frozen records.
"""

from .model import (
    IndependentVerification, Provenance, ProvenanceSource, QualityAssessment,
    ReviewAssessment, ScoreBand, ScoreBandContext, ScoreBandReference, ScoreInterval,
    SourceLocator, Statistic, SubjectDistribution, load_reference, validate_reference,
)
from .eligibility import (
    BandDecision, EligibilityReport, RejectionReason, ScoreBandQuery, eligible_band,
)

__all__ = [
    "SourceLocator", "ProvenanceSource", "IndependentVerification", "Provenance",
    "ReviewAssessment", "QualityAssessment", "ScoreBandContext", "ScoreInterval",
    "Statistic", "SubjectDistribution", "ScoreBand", "ScoreBandReference", "ScoreBandQuery",
    "RejectionReason", "BandDecision", "EligibilityReport", "load_reference",
    "validate_reference", "eligible_band",
]
