"""M64 workspace targets (contracts/unit_landing.md). Public interface: workspace_targets."""

from pathlib import Path
from typing import Any, Mapping

from ky.models import ContractError
from ky.storage.review_item_target import ReviewItemTarget
from ky.storage.review_shards import ReviewShardStore
from ky.workspace import Workspace

from .engine import Target
from .file_target import FileTarget


def _landing_file_path(workspace: Workspace, target: Mapping[str, Any]) -> Path:
    key, name = target.get("key"), target.get("name")
    if not isinstance(key, str) or not isinstance(name, str) or Path(name).anchor:
        raise ContractError("expected a registered key and relative name", "file.target")
    root = workspace.write_target(key)
    try:
        bound = root.resolve()
        path = (bound / name).resolve()
        path.relative_to(bound)
    except ValueError as exc:
        raise ContractError("file target resolves outside its registered path", key) from exc
    except (OSError, RuntimeError) as exc:
        raise ContractError(f"cannot resolve file target: {exc}", key) from exc
    return path


class _QueueItemTarget:
    """Resolve ``state.review_queue`` only when a plan reaches a review item.

    A file-only unit (or a finished one) must not fail on an unrelated queue path
    (Astra p2 r1).
    """

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace
        self._target: ReviewItemTarget | None = None

    def _resolved(self) -> ReviewItemTarget:
        if self._target is None:
            root = self._workspace.write_target("state.review_queue")
            self._target = ReviewItemTarget(ReviewShardStore(root))
        return self._target

    def observe(self, item: Mapping[str, Any]) -> str:
        return self._resolved().observe(item)

    def apply(self, item: Mapping[str, Any]) -> None:
        self._resolved().apply(item)

    def describe(self, item: Mapping[str, Any]) -> str:
        return self._resolved().describe(item)


def workspace_targets(workspace: Workspace) -> dict[str, Target]:
    return {
        "file": FileTarget(lambda target: _landing_file_path(workspace, target)),
        "review_item": _QueueItemTarget(workspace),
    }
