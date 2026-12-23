"""M85 step inference (contracts/stage_ladder.md).

Public ports: ScoreTarget, OrderedStepCandidate, InferenceResult, infer_step_prefix.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math

from ky.models import ContractError


@dataclass(frozen=True)
class ScoreTarget:
    label: str
    target_score: float
    maximum_score: float | None = None


@dataclass(frozen=True)
class OrderedStepCandidate:
    requirement_id: str
    contribution: float


@dataclass(frozen=True)
class InferenceResult:
    label: str
    basis: str
    target_score: float
    maximum_score: float | None
    accumulated: float
    target_reached: bool
    selected_requirement_ids: tuple[str, ...]


def _score(value: object, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractError("expected a finite positive number", path)
    if not math.isfinite(value) or value <= 0:
        raise ContractError("expected a finite positive number", path)
    return float(value)


def infer_step_prefix(
    candidates: Sequence[OrderedStepCandidate], target: ScoreTarget,
) -> InferenceResult:
    """Accumulate ordered contributions until the target score is reached."""
    if not isinstance(target, ScoreTarget):
        raise ContractError("expected a ScoreTarget", "target")
    if not isinstance(target.label, str) or not target.label.strip():
        raise ContractError("expected non-empty text", "target.label")
    score = _score(target.target_score, "target.target_score")
    maximum = None if target.maximum_score is None else _score(
        target.maximum_score, "target.maximum_score")
    if maximum is not None and maximum < score:
        raise ContractError("must be >= target_score", "target.maximum_score")
    if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
        raise ContractError("expected a sequence", "candidates")
    validated = []
    seen: set[str] = set()
    for index, item in enumerate(candidates):
        path = f"candidates[{index}]"
        if not isinstance(item, OrderedStepCandidate):
            raise ContractError("expected an OrderedStepCandidate", path)
        requirement = item.requirement_id
        if not isinstance(requirement, str) or not requirement.strip():
            raise ContractError("expected non-empty text", f"{path}.requirement_id")
        if requirement in seen:
            raise ContractError("duplicate requirement", f"{path}.requirement_id")
        seen.add(requirement)
        contribution = _score(item.contribution, f"{path}.contribution")
        validated.append((requirement, contribution))

    selected = []
    accumulated = 0.0
    for requirement, contribution in validated:
        accumulated += contribution
        selected.append(requirement)
        if accumulated >= score:
            break
    return InferenceResult(target.label, "inferred", score, maximum, accumulated,
                           accumulated >= score, tuple(selected))
