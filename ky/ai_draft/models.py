"""M74 drafting port types (contracts/ai_draft.md).

Public: TaskSpec, Problem, Validate, Pack, Profiles, Executor, DraftOutcome, AiDraftProblems.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping


@dataclass(frozen=True)
class TaskSpec:
    kind: str
    instructions: str
    schema: Mapping
    example: Mapping


@dataclass(frozen=True)
class Problem:
    code: str
    field: str
    hint: str


Validate = Callable[[Mapping], list[Problem]]


@dataclass(frozen=True)
class Pack:
    path: Path
    pack_id: str
    spec: TaskSpec
    payload: Mapping


@dataclass(frozen=True)
class Profiles:
    default: str | None
    profiles: Mapping[str, Mapping]


@dataclass(frozen=True)
class Executor:
    name: str
    kind: str
    processing: str
    profile: Mapping
    unconfigured: bool = False


@dataclass(frozen=True)
class DraftOutcome:
    status: str
    result: Mapping | None
    problems: tuple[Problem, ...]
    attempts: int
    executor: str
    reply_path: Path


class AiDraftProblems(ValueError):
    """A business refusal (CLI exit 1)."""

    def __init__(self, *problems: str) -> None:
        self.problems = problems
        super().__init__("\n".join(problems))


class TransportFailure(Exception):
    """Internal outcome from an executor that did not return a complete reply."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)
