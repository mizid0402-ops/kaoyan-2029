"""Shared fixed-baseline test mechanics (AGENTS.md 12 and 12a).

This module resolves immutable commit sources, checks caller-supplied legacy identity,
loads baseline modules in isolation, and compares raw process and output-tree bytes.
It contains no port-specific fixture data.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Callable, Iterator


LEGACY_STORAGE_REVISION = "b597f09a406935197feae31b8642f0b294c21085"
_STORAGE_MARKERS = {
    "atomic": b"def replace_bytes(",
    "canonical_json": b"def canonical_json_bytes(",
    "day_plan_store": b"class DayPlanStore:",
    "route_store": b"class RoutePlanStore:",
}


@dataclass(frozen=True)
class ProcessResult:
    """Raw command outcome required for byte-for-byte baseline comparison."""

    returncode: int
    stdout: bytes
    stderr: bytes


def fixed_source(
    repository: Path,
    commit: str,
    relative_path: str,
    identity: Callable[[bytes], bool],
) -> bytes:
    """Read a source from a fixed commit and reject mutable refs or wrong identities."""
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", commit):
        raise ValueError("baseline must be a fixed commit hash")
    kind = subprocess.run(
        ["git", "cat-file", "-t", f"{commit}^{{commit}}"],
        cwd=repository,
        check=True,
        capture_output=True,
    ).stdout.strip()
    if kind != b"commit":
        raise ValueError("baseline hash does not resolve to a commit")
    source = subprocess.run(
        ["git", "show", f"{commit}:{relative_path}"],
        cwd=repository,
        check=True,
        capture_output=True,
    ).stdout
    if not identity(source):
        raise AssertionError(f"baseline identity check failed: {relative_path}")
    return source


def load_isolated(source: bytes, name: str) -> ModuleType:
    """Execute source in a uniquely named module so its imports do not collide."""
    module_name = f"_baseline_{name}_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_loader(module_name, loader=None)
    if spec is None:
        raise ImportError(f"cannot create isolated module: {name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        exec(compile(source, f"<{module_name}>", "exec"), module.__dict__)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    return module


@contextmanager
def legacy_storage_imports(repository: Path, *modules: str) -> Iterator[None]:
    """Temporarily supply the storage modules moved out of the live package.

    Always use the last pre-split revision, not the archived caller's commit:
    older commits may lack these files or use different formats. The storage-split
    baseline test compares this revision's written bytes with the split stores.
    """
    # The archived package's own submodules must remain loaded after its loader returns.
    with ExitStack() as cleanup:
        for name, source in _legacy_storage_sources(
            repository, LEGACY_STORAGE_REVISION, modules,
        ):
            alias = f"ky.storage.{name}"
            legacy = load_isolated(source, name)
            if alias in sys.modules:
                cleanup.callback(sys.modules.__setitem__, alias, sys.modules[alias])
            else:
                cleanup.callback(sys.modules.pop, alias, None)
            cleanup.callback(sys.modules.pop, legacy.__name__, None)
            sys.modules[alias] = legacy
        yield


def _legacy_storage_sources(
    repository: Path, commit: str, modules: tuple[str, ...],
) -> Iterator[tuple[str, bytes]]:
    required = set(modules or _STORAGE_MARKERS)
    if "route_store" in required:
        required.update(("atomic", "day_plan_store"))
    # Route imports atomic and day_plan_store, so load them first.
    for name, marker in _STORAGE_MARKERS.items():
        if name in required:
            yield name, fixed_source(repository, commit, f"ky/storage/{name}.py",
                                     lambda raw: marker in raw)


def legacy_cli_command(repository: Path, script: Path) -> list[str]:
    """Run the unchanged archived CLI with pre-split storage in its temp directory.

    As with ``legacy_storage_imports``, use the byte-checked pre-split revision,
    even when the CLI is pinned to an earlier commit.
    """
    storage = script.parent / "legacy_storage"
    storage.mkdir(exist_ok=True)
    for name, source in _legacy_storage_sources(repository, LEGACY_STORAGE_REVISION, ()):
        (storage / f"{name}.py").write_bytes(source)
    # Extend ky.storage only in this child; stub removed legacy CLIs for top-level imports.
    launcher = (
        "import runpy, sys, types, ky.storage\n"
        "ky.storage.__path__.insert(0, sys.argv.pop(1))\n"
        "def _removed_cli(*_a, **_kw):\n"
        "    raise RuntimeError('legacy CLI package was removed')\n"
        "for _pkg, _fn in (('ky.charts', 'chart_main'), ('ky.web', 'web_main')):\n"
        "    _p = types.ModuleType(_pkg)\n"
        "    _c = types.ModuleType(_pkg + '.cli')\n"
        "    setattr(_c, _fn, _removed_cli)\n"
        "    _p.cli = _c\n"
        "    sys.modules.setdefault(_pkg, _p)\n"
        "    sys.modules.setdefault(_pkg + '.cli', _c)\n"
        "sys.argv.pop(0)\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    return [sys.executable, "-c", launcher, str(storage), str(script)]


def output_tree(root: Path) -> dict[str, bytes]:
    """Return every file under root as relative POSIX path to original bytes."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def compare_results(
    old: ProcessResult,
    new: ProcessResult,
    old_files: dict[str, bytes] | None = None,
    new_files: dict[str, bytes] | None = None,
) -> None:
    """Raise an assertion on any raw process or generated-file difference."""
    if old != new:
        raise AssertionError(f"process bytes differ: old={old!r}; new={new!r}")
    if old_files != new_files:
        raise AssertionError("written file tree bytes differ")


def compare_runs(
    old_run: Callable[[], tuple[ProcessResult, dict[str, bytes]]],
    new_run: Callable[[], tuple[ProcessResult, dict[str, bytes]]],
) -> tuple[ProcessResult, dict[str, bytes]]:
    """Run both prepared sides and compare process and generated-file bytes."""
    old_result, old_files = old_run()
    new_result, new_files = new_run()
    compare_results(old_result, new_result, old_files, new_files)
    return new_result, new_files
