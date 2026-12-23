"""M83 training selection ports (contracts/training_selection.md).

Exports select_batch, practice_spec, metadata loading/validation and their frozen records.
"""

from .model import (
    BatchSelection, DiagnosticProbe, PassGap, PracticeSpec, RequirementMeta, SelectedItem,
    load_metadata, validate_metadata,
)
from .practice import practice_spec
from .select import select_batch

__all__ = [
    "BatchSelection", "DiagnosticProbe", "PassGap", "PracticeSpec", "RequirementMeta",
    "SelectedItem", "load_metadata", "practice_spec", "select_batch", "validate_metadata",
]
