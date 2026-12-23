"""M37 self-reported initial stage; see contracts/initial_stage.md.

Public ports: build_initial_stage_input, submit_initial_stage,
load_initial_stage, active_learning_stage, record_stage_continuation,
stage_continuations, stage_lineage, continuing_stage, active_learning_stage_if_extended.
"""

from .continuation import record_stage_continuation, stage_continuations, stage_lineage
from .port import (
    active_learning_stage, active_learning_stage_if_extended, continuing_stage,
    submit_initial_stage,
)
from .input import build_initial_stage_input
from .storage import load_initial_stage

__all__ = ["build_initial_stage_input", "submit_initial_stage",
           "load_initial_stage", "active_learning_stage",
           "record_stage_continuation", "stage_continuations", "stage_lineage",
           "continuing_stage", "active_learning_stage_if_extended"]
