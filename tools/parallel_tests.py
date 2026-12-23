"""Run unittest modules in several processes (M22; spec: contracts/test_blocks.md).

Splits test modules into units - a small module whole, a large one by test class - and runs each
unit in its own process. Processes, not threads: tests patch modules such as ``datetime``.
Every listed test must be started or reported as skipped, otherwise the unit fails.

Public functions (used by tools/select_tests.py):
    list_units(root, modules) -> list[Unit]
    run_units(root, units, jobs, on_result=None) -> list[UnitResult], in the order of ``units``
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

# Below this a module is cheaper as one process than as one interpreter start per class.
WHOLE_MODULE_TESTS = 20
# The listing imports test modules, which may print; the result is the last line with this mark.
LIST_MARK = "@@parallel-test-units@@"
LOST_TESTS_EXIT = 4


class UnitListError(Exception):
    """The listing process failed; the caller turns it into its own error."""


@dataclass(frozen=True)
class Unit:
    name: str  # what ``python -m unittest`` is given
    module: str
    ids: tuple[str, ...]  # every listed test; the unit's process must account for each

    @property
    def tests(self) -> int:
        return len(self.ids)


@dataclass(frozen=True)
class UnitResult:
    unit: Unit
    returncode: int
    stdout: str
    stderr: str
    seconds: float


def module_units(module: str) -> list[Unit]:
    """Units of one module, in this process (an import error stays inside the unit's own run)."""
    suite = unittest.defaultTestLoader.loadTestsFromName(module)
    ids = _test_ids(suite)
    total = len(ids)
    whole = [Unit(module, module, tuple(ids))] if total else []
    loaded = sys.modules.get(module)
    if total <= WHOLE_MODULE_TESTS or loaded is None or hasattr(loaded, "load_tests"):
        return whole
    units = []
    for part in suite:
        cases = list(part) if isinstance(part, unittest.TestSuite) else []
        if not cases:
            continue
        name = type(cases[0]).__name__
        # A class that the module does not hold under its own name cannot be run by name.
        if getattr(loaded, name, None) is not type(cases[0]):
            return whole
        units.append(Unit(f"{module}.{name}", module, tuple(_test_ids(part))))
    return units if sum(unit.tests for unit in units) == total else whole


def list_units(root: Path, modules: Sequence[str]) -> list[Unit]:
    """List in a child process, so the caller never imports the tests."""
    command = [sys.executable, str(Path(__file__).resolve()), "list", *modules]
    result = subprocess.run(command, cwd=root, env=_environment(), capture_output=True,
                            encoding="utf-8", errors="replace")
    marked = [line for line in result.stdout.splitlines() if line.startswith(LIST_MARK)]
    if result.returncode != 0 or not marked:
        raise UnitListError(f"cannot list tests: {result.stderr.strip()[-500:]}")
    units = [Unit(row["name"], row["module"], tuple(row["ids"]))
             for row in json.loads(marked[-1][len(LIST_MARK):])]
    missing = set(modules) - {unit.module for unit in units}
    if missing:
        raise UnitListError(f"no tests found in: {', '.join(sorted(missing))}")
    return units


def run_units(
    root: Path, units: Sequence[Unit], jobs: int,
    on_result: Callable[[UnitResult], None] | None = None,
) -> list[UnitResult]:
    """Largest units start first, so a long one does not run alone at the end."""
    results: dict[Unit, UnitResult] = {}
    with ThreadPoolExecutor(jobs) as pool:
        waiting = [pool.submit(_run_unit, root, unit)
                   for unit in sorted(units, key=lambda unit: -unit.tests)]
        try:
            for future in as_completed(waiting):
                result = future.result()
                results[result.unit] = result
                if on_result is not None:
                    on_result(result)
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    return [results[unit] for unit in units]


def _run_unit(root: Path, unit: Unit) -> UnitResult:
    started = time.monotonic()
    # The ids go through stdin: a class can hold more than a command line takes.
    command = [sys.executable, str(Path(__file__).resolve()), "run", unit.name]
    done = subprocess.run(command, cwd=root, input=json.dumps(unit.ids),
                          env=_environment(), capture_output=True,
                          encoding="utf-8", errors="replace")
    return UnitResult(unit, done.returncode, done.stdout, done.stderr,
                      time.monotonic() - started)


def _environment() -> dict[str, str]:
    return dict(os.environ, PYTHONIOENCODING="utf-8")


class _TrackingResult(unittest.TextTestResult):
    """Remembers which tests were started or skipped, the way unittest reports them."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.seen: set[str] = set()
        self.skipped_fixtures: list[str] = []

    def startTest(self, test) -> None:
        self.seen.add(test.id())
        super().startTest(test)

    def addSkip(self, test, reason) -> None:
        self.seen.add(test.id())
        # ``setUpClass (module.Class)`` / ``setUpModule (module)``: one skip for all its tests.
        if not isinstance(test, unittest.TestCase):
            self.skipped_fixtures.append(test.id().partition("(")[2].rstrip(")"))
        super().addSkip(test, reason)

    def lost(self, expected: Iterable[str]) -> list[str]:
        return sorted(test_id for test_id in set(expected) - self.seen
                      if not any(test_id.startswith(name + ".")
                                 for name in self.skipped_fixtures))


def _test_ids(suite: unittest.TestSuite) -> list[str]:
    # A suite drops its tests while running, so the ids are read before the run.
    return [test_id for part in suite
            for test_id in (_test_ids(part) if isinstance(part, unittest.TestSuite)
                            else [part.id()])]


def _run(name: str, listed: Sequence[str]) -> int:
    """Child side of one unit: like ``python -m unittest <name>``, plus the lost-test check."""
    suite = unittest.defaultTestLoader.loadTestsFromName(name)
    loaded = _test_ids(suite)
    warnings = None if sys.warnoptions else "default"
    result = unittest.TextTestRunner(resultclass=_TrackingResult, warnings=warnings).run(suite)
    if not result.wasSuccessful():
        return 1
    lost = result.lost(listed)
    if sorted(loaded) != sorted(listed) or lost:
        print(f"{name}: listed {len(listed)} tests, loaded {len(loaded)}, not run: {lost[:5]}",
              file=sys.stderr)
        return LOST_TESTS_EXIT
    return 0


def _list(modules: Iterable[str]) -> int:
    units = [unit for module in modules for unit in module_units(module)]
    print()
    print(LIST_MARK + json.dumps([asdict(unit) for unit in units]))
    return 0


def _main(argv: Sequence[str]) -> int:
    sys.path.insert(0, os.getcwd())
    if argv[0] == "run":
        return _run(argv[1], json.load(sys.stdin))
    return _list(argv[1:])


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
