"""Test-block selector and runner (M22; spec: contracts/test_blocks.md).

Splits the test modules into registered blocks (tests/blocks.yaml) and, given the changed files,
picks the blocks that need to run before a commit (decisions W1-W5, user 2026-11-12).

Public functions:
    load_registry(path) -> Registry
    block_tests(block, root) -> tuple[str, ...]
    build_import_graph(root) -> ImportGraph
    select_blocks(registry, changed_paths, graph) -> Selection
    changed_files(root, base) -> list[str]
    parse_unittest_summary(stderr_text) -> UnittestSummary | None
    main(argv=None) -> int
Helpers used by the contract tests:
    matches(patterns, path) -> str | None
    module_file_path(module) -> str
    run_unittest(root, label, unittest_args) -> RunOutcome
    format_summary(outcomes, full=...) -> str
    run_selection(root, registry, names, full, jobs=1) -> (outcomes, summary line)
    discovered_modules(root) -> tuple[str, ...]
    full_is_due(record_path, today=None) -> bool
    last_full_lines(record_path, today=None) -> list[str]

Exit codes of main: 0 = listed only / all passed, 1 = a block or the full suite failed,
2 = invalid registry, bad arguments, or git failure.
"""

from __future__ import annotations

import argparse
import ast
import datetime
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # run as a script: ``tools`` is not importable yet
    sys.path.insert(0, str(ROOT))

from tools.parallel_tests import (  # noqa: E402  (needs the path above)
    UnitListError, UnitResult, list_units, run_units,
)

DEFAULT_REGISTRY = ROOT / "tests" / "blocks.yaml"
LAST_FULL_RECORD = Path("cache") / "select_tests" / "last_full.json"
LAST_FULL_KEYS = ("last_attempt", "last_pass")
FULL_SUITE_ARGS = ("discover", "-s", "tests", "-t", ".")
STALE_FULL_DAYS = 7
DEFAULT_JOBS = min(8, os.cpu_count() or 1)
GRAPH_DIRECTORIES = ("ky", "tests", "tools")
SKIPPED_DIRECTORY_NAMES = ("__pycache__",)
SKIPPED_DIRECTORY_PATHS = ("tests/fixtures",)
BLOCK_NAME = re.compile(r"^[a-z0-9-]+$")
REGISTRY_KEYS = ("version", "full_suite", "no_tests", "hubs", "companions", "blocks")
COMPANION_KEYS = ("paths", "block")
BLOCK_KEYS = ("name", "title", "modules", "sources", "tests")


class SelectTestsError(Exception):
    """Invalid registry, bad arguments, or git failure; main() turns it into exit code 2."""


@dataclass(frozen=True)
class Block:
    name: str
    title: str
    modules: tuple[str, ...]
    sources: tuple[str, ...]
    tests: tuple[str, ...]
    pending: tuple[str, ...] = ()


@dataclass(frozen=True)
class Registry:
    full_suite: tuple[str, ...]
    no_tests: tuple[str, ...]
    hubs: tuple[str, ...]
    blocks: tuple[Block, ...]
    # Blocks run in addition when a path matches; unlike ``sources`` this is no ownership, so an
    # unregistered file still falls back to the full suite.
    companions: tuple[tuple[tuple[str, ...], str], ...] = ()


@dataclass(frozen=True)
class ImportGraph:
    """Static import graph. Modules are dotted names; `paths` maps them to repo-relative files."""

    paths: Mapping[str, str]
    imports: Mapping[str, frozenset[str]]
    importers: Mapping[str, frozenset[str]]
    broken: frozenset[str]

    def module_for_path(self, path: str) -> str | None:
        for module, module_path in self.paths.items():
            if module_path == path:
                return module
        return None


@dataclass(frozen=True)
class PathReason:
    path: str
    text: str


@dataclass(frozen=True)
class Selection:
    blocks: tuple[str, ...]
    full: bool
    reasons: tuple[PathReason, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class UnittestSummary:
    tests: int
    seconds: float
    ok: bool
    failures: int
    errors: int
    skipped: int
    expected_failures: int
    unexpected_successes: int


@dataclass(frozen=True)
class RunOutcome:
    label: str
    returncode: int
    summary: UnittestSummary | None

    @property
    def passed(self) -> bool:
        return self.returncode == 0 and self.summary is not None and self.summary.ok


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def _fail(path: Path, location: str, message: str) -> SelectTestsError:
    return SelectTestsError(f"{path}: {location}: {message}")


def _string_list(value: object, path: Path, location: str, *, allow_empty: bool) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise _fail(path, location, "must be a list")
    if not value and not allow_empty:
        raise _fail(path, location, "must not be empty")
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise _fail(path, f"{location}[{index}]", "must be a non-empty string")
    return tuple(value)


def _check_keys(mapping: object, keys: Sequence[str], path: Path, location: str,
                *, optional: Sequence[str] = ()) -> dict:
    if not isinstance(mapping, dict):
        raise _fail(path, location, "must be a mapping")
    for key in keys:
        if key not in mapping:
            raise _fail(path, location, f"missing key {key}")
    for key in mapping:
        if key not in keys and key not in optional:
            raise _fail(path, location, f"unknown key {key}")
    return mapping


def _check_test_modules(tests: Sequence[str], path: Path, location: str, seen: set[str]) -> None:
    for index, test in enumerate(tests):
        if test in seen:
            raise _fail(path, f"{location}[{index}]", f"duplicate test module {test}")
        seen.add(test)


def _parse_block(raw: object, index: int, path: Path, seen_tests: set[str],
                 seen_names: set[str]) -> Block:
    location = f"blocks[{index}]"
    mapping = _check_keys(raw, BLOCK_KEYS, path, location, optional=("pending",))
    name = mapping["name"]
    if not isinstance(name, str) or not BLOCK_NAME.match(name):
        raise _fail(path, f"{location}.name", "must match [a-z0-9-]+")
    if name in seen_names:
        raise _fail(path, f"{location}.name", f"duplicate block name {name}")
    seen_names.add(name)
    title = mapping["title"]
    if not isinstance(title, str) or not title.strip():
        raise _fail(path, f"{location}.title", "must be a non-empty string")
    modules = _string_list(mapping["modules"], path, f"{location}.modules", allow_empty=True)
    sources = _string_list(mapping["sources"], path, f"{location}.sources", allow_empty=True)
    tests = _string_list(mapping["tests"], path, f"{location}.tests", allow_empty=True)
    pending = _string_list(mapping.get("pending", []), path, f"{location}.pending",
                           allow_empty=True)
    if not (tests or pending):
        raise _fail(path, f"{location}.tests", "tests and pending must not both be empty")
    _check_test_modules(tests, path, f"{location}.tests", seen_tests)
    return Block(name, title, modules, sources, tests, pending)


def load_registry(path: Path) -> Registry:
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise SelectTestsError(f"{path}: cannot read registry: {exc}") from exc
    mapping = _check_keys(data, REGISTRY_KEYS, path, "registry")
    version = mapping["version"]
    if isinstance(version, bool) or version != 1:
        raise _fail(path, "version", "must be 1")
    raw_blocks = mapping["blocks"]
    if not isinstance(raw_blocks, list) or not raw_blocks:
        raise _fail(path, "blocks", "must be a non-empty list")
    seen_tests: set[str] = set()
    seen_names: set[str] = set()
    blocks = tuple(
        _parse_block(raw, index, path, seen_tests, seen_names)
        for index, raw in enumerate(raw_blocks)
    )
    # Check pending after all tests so a collision always points to the pending entry.
    for index, block in enumerate(blocks):
        _check_test_modules(block.pending, path, f"blocks[{index}].pending", seen_tests)
    companions = _parse_companions(mapping["companions"], path,
                                   {block.name for block in blocks})
    return Registry(
        companions=companions,
        full_suite=_string_list(mapping["full_suite"], path, "full_suite", allow_empty=True),
        no_tests=_string_list(mapping["no_tests"], path, "no_tests", allow_empty=True),
        hubs=_string_list(mapping["hubs"], path, "hubs", allow_empty=True),
        blocks=blocks,
    )


def _parse_companions(raw, path: Path, names: set[str]):
    if not isinstance(raw, list):
        raise _fail(path, "companions", "must be a list")
    parsed = []
    for index, item in enumerate(raw):
        where = f"companions[{index}]"
        mapping = _check_keys(item, COMPANION_KEYS, path, where)
        if not isinstance(mapping["block"], str) or mapping["block"] not in names:
            raise _fail(path, f"{where}.block", "unknown block")
        parsed.append((_string_list(mapping["paths"], path, f"{where}.paths", allow_empty=False),
                       mapping["block"]))
    return tuple(parsed)


def matches(patterns: Sequence[str], path: str) -> str | None:
    for pattern in patterns:
        if fnmatch.fnmatchcase(path, pattern):
            return pattern
    return None


def module_file_path(module: str) -> str:
    return module.replace(".", "/") + ".py"


def block_tests(block: Block, root: Path) -> tuple[str, ...]:
    """Return registered tests followed by pending tests whose files have arrived."""
    return block.tests + tuple(
        test for test in block.pending if (root / module_file_path(test)).is_file()
    )


# ---------------------------------------------------------------------------
# Import graph
# ---------------------------------------------------------------------------


def _module_name(relative: str) -> str:
    parts = relative[: -len(".py")].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _collect_python_files(root: Path) -> list[str]:
    found: list[str] = []
    for directory in GRAPH_DIRECTORIES:
        base = root / directory
        for current, subdirs, files in os.walk(base):
            relative_dir = Path(current).relative_to(root).as_posix()
            subdirs[:] = sorted(
                name
                for name in subdirs
                if name not in SKIPPED_DIRECTORY_NAMES
                and f"{relative_dir}/{name}" not in SKIPPED_DIRECTORY_PATHS
            )
            for name in sorted(files):
                if name.endswith(".py"):
                    found.append(f"{relative_dir}/{name}")
    return found


def _call_import_target(node: ast.Call) -> str | None:
    """`__import__("a.b")` / `importlib.import_module("a.b")` with a constant first argument."""
    func = node.func
    is_dunder = isinstance(func, ast.Name) and func.id == "__import__"
    is_importlib = (
        isinstance(func, ast.Attribute)
        and func.attr == "import_module"
        and isinstance(func.value, ast.Name)
        and func.value.id == "importlib"
    )
    if not (is_dunder or is_importlib) or not node.args:
        return None
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    return None


def _relative_base(module: str, is_package: bool, level: int) -> str | None:
    package_parts = module.split(".") if is_package else module.split(".")[:-1]
    strip = level - 1
    if strip > len(package_parts):
        return None
    return ".".join(package_parts[: len(package_parts) - strip])


def _raw_import_names(tree: ast.AST, module: str, is_package: bool, known: set[str]) -> set[str]:
    """Dotted names the file imports, before resolving them to modules in the graph."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.update(_from_import_names(node, module, is_package, known))
        elif isinstance(node, ast.Call):
            target = _call_import_target(node)
            if target:
                names.add(target)
    return names


def _from_import_names(node: ast.ImportFrom, module: str, is_package: bool, known: set[str]):
    if node.level:
        base = _relative_base(module, is_package, node.level)
        if base is None:
            return set()
        base = f"{base}.{node.module}" if node.module else base
    else:
        base = node.module or ""
    names = {base} if base else set()
    for alias in node.names:
        candidate = f"{base}.{alias.name}" if base else alias.name
        if candidate in known:
            names.add(candidate)
    return names


def _resolve(dotted: str, known: set[str]) -> set[str]:
    """The module itself plus every parent package (their __init__.py runs on import)."""
    parts = dotted.split(".")
    prefixes = {".".join(parts[:count]) for count in range(1, len(parts) + 1)}
    return prefixes & known


def build_import_graph(root: Path) -> ImportGraph:
    root = Path(root)
    files = _collect_python_files(root)
    paths = {_module_name(relative): relative for relative in files}
    known = set(paths)
    imports: dict[str, frozenset[str]] = {}
    broken: set[str] = set()
    for module, relative in paths.items():
        try:
            source = (root / relative).read_text(encoding="utf-8")
            tree = ast.parse(source, filename=relative)
        except (SyntaxError, ValueError, UnicodeDecodeError):
            broken.add(module)
            imports[module] = frozenset()
            continue
        is_package = relative.endswith("/__init__.py")
        resolved: set[str] = set()
        for dotted in _raw_import_names(tree, module, is_package, known):
            resolved |= _resolve(dotted, known)
        resolved.discard(module)
        imports[module] = frozenset(resolved)
    importers: dict[str, set[str]] = {module: set() for module in known}
    for module, targets in imports.items():
        for target in targets:
            importers[target].add(module)
    return ImportGraph(
        paths=paths,
        imports=imports,
        importers={key: frozenset(value) for key, value in importers.items()},
        broken=frozenset(broken),
    )


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def _reverse_reach(graph: ImportGraph, start: str, hubs: frozenset[str], cut_hubs: bool):
    """Modules that transitively import `start`; returns (reached, hubs that were cut)."""
    seen = {start}
    cut: set[str] = set()
    stack = [start]
    while stack:
        node = stack.pop()
        for importer in graph.importers.get(node, frozenset()):
            if importer in seen:
                continue
            seen.add(importer)
            passes_hub = importer == start or start in graph.imports.get(importer, frozenset())
            if cut_hubs and importer in hubs and not passes_hub:
                cut.add(importer)
                continue
            stack.append(importer)
    return seen, cut


def _owner_blocks(registry: Registry, path: str) -> list[str]:
    return [block.name for block in registry.blocks if matches(block.sources, path)]


def _blocks_of_tests(modules: set[str], block_of_test: Mapping[str, str]) -> set[str]:
    return {block_of_test[module] for module in modules if module in block_of_test}


def _import_blocks(registry, graph, path, block_of_test):
    """Blocks reached through imports, plus (hub path, block) pairs lost to hub cutting."""
    module = graph.module_for_path(path)
    if module is None:
        return set(), []
    hub_modules = frozenset(
        name for name in (graph.module_for_path(hub) for hub in registry.hubs) if name
    )
    reached, cut = _reverse_reach(graph, module, hub_modules, cut_hubs=True)
    everything, _ = _reverse_reach(graph, module, hub_modules, cut_hubs=False)
    hit = _blocks_of_tests(reached, block_of_test)
    lost = _blocks_of_tests(everything, block_of_test) - hit
    cut_label = ", ".join(sorted(graph.paths[name] for name in cut))
    return hit, [(cut_label, name) for name in sorted(lost)]


def _hit_text(owners: list[str], imported: set[str]) -> str:
    parts = []
    if owners:
        parts.append("源码归属 " + ", ".join(owners))
    if imported:
        parts.append("被测试 import " + ", ".join(sorted(imported)))
    return "；".join(parts)


def select_blocks(registry: Registry, changed_paths: Sequence[str], graph: ImportGraph):
    block_of_test = {
        test: block.name
        for block in registry.blocks
        for test in block.tests + tuple(test for test in block.pending if test in graph.paths)
    }
    order = [block.name for block in registry.blocks]
    selected: set[str] = set()
    reasons: list[PathReason] = []
    lost_blocks: list[tuple[str, str, str]] = []
    for path in sorted(set(changed_paths)):
        pattern = matches(registry.full_suite, path)
        if pattern:
            reasons.append(PathReason(path, f"共享底层（{pattern}）→ 全量"))
            return Selection((), True, tuple(reasons), ())
        module = graph.module_for_path(path)
        if module is not None and module in graph.broken:
            reasons.append(PathReason(path, "无法解析 import → 全量"))
            return Selection((), True, tuple(reasons), ())
        owners = _owner_blocks(registry, path)
        imported, lost = _import_blocks(registry, graph, path, block_of_test)
        hit = set(owners) | imported
        if hit:
            extra = {name for patterns, name in registry.companions if matches(patterns, path)}
            selected |= hit | extra
            text = _hit_text(owners, imported)
            added = ", ".join(sorted(extra - hit))
            reasons.append(PathReason(path, f"{text}；附带 {added}" if added else text))
            lost_blocks.extend((path, hub, name) for hub, name in lost)
        elif matches(registry.no_tests, path):
            reasons.append(PathReason(path, "不需要跑测试"))
        else:
            reasons.append(PathReason(path, "未登记 → 全量"))
            return Selection((), True, tuple(reasons), ())
    notes = tuple(
        f"{name} 未选：经枢纽 {hub} 截断，需要时加 --block {name}"
        for _path, hub, name in dict.fromkeys(lost_blocks)
        if name not in selected
    )
    chosen = tuple(name for name in order if name in selected)
    return Selection(chosen, False, tuple(reasons), notes)


# ---------------------------------------------------------------------------
# Git
# ---------------------------------------------------------------------------


def _git_names(root: Path, args: Sequence[str]) -> list[str]:
    command = ["git", "-c", "core.quotepath=off", *args]
    try:
        result = subprocess.run(command, cwd=root, capture_output=True)
    except OSError as exc:
        raise SelectTestsError(f"git failed to start: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise SelectTestsError(f"git {' '.join(args)} exited {result.returncode}: {detail}")
    try:
        text = result.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SelectTestsError(f"git {' '.join(args)} output is not UTF-8: {exc}") from exc
    return [name for name in text.split("\0") if name]


def changed_files(root: Path, base: str = "HEAD") -> list[str]:
    root = Path(root)
    tracked = _git_names(root, ["diff", "--name-only", "--no-renames", "-z", base])
    untracked = _git_names(root, ["ls-files", "--others", "--exclude-standard", "-z"])
    return sorted(set(tracked) | set(untracked))


def _head_short(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True
        )
    except OSError:
        return "unknown"
    return result.stdout.strip() if result.returncode == 0 else "unknown"


# ---------------------------------------------------------------------------
# Running unittest
# ---------------------------------------------------------------------------

_RAN = re.compile(r"^Ran (\d+) tests? in ([0-9.]+)s\s*$", re.MULTILINE)
_RESULT = re.compile(r"^(OK|FAILED)(?: \((.*)\))?\s*$", re.MULTILINE)
_COUNT = re.compile(r"([a-z ]+)=(\d+)")


def parse_unittest_summary(stderr_text: str) -> UnittestSummary | None:
    ran = None
    for ran in _RAN.finditer(stderr_text):
        pass
    if ran is None:
        return None
    result = _RESULT.search(stderr_text, ran.end())
    if result is None:
        return None
    counts = {key.strip(): int(value) for key, value in _COUNT.findall(result.group(2) or "")}
    return UnittestSummary(
        tests=int(ran.group(1)),
        seconds=float(ran.group(2)),
        ok=result.group(1) == "OK",
        failures=counts.get("failures", 0),
        errors=counts.get("errors", 0),
        skipped=counts.get("skipped", 0),
        expected_failures=counts.get("expected failures", 0),
        unexpected_successes=counts.get("unexpected successes", 0),
    )


def run_unittest(root: Path, label: str, unittest_args: Sequence[str]) -> RunOutcome:
    """One unittest subprocess; stderr is forwarded live and kept for the summary."""
    environment = dict(os.environ, PYTHONIOENCODING="utf-8")
    command = [sys.executable, "-m", "unittest", *unittest_args]
    kept: list[str] = []
    sys.stdout.flush()  # the selection text must not land after the child's progress in a pipe
    with subprocess.Popen(command, cwd=root, env=environment, stderr=subprocess.PIPE) as process:
        assert process.stderr is not None
        for raw in process.stderr:
            line = raw.decode("utf-8", errors="replace")
            kept.append(line)
            sys.stderr.write(line)
            sys.stderr.flush()
        returncode = process.wait()
    return RunOutcome(label, returncode, parse_unittest_summary("".join(kept)))


def _summed(outcomes: Sequence[RunOutcome]) -> tuple[int, float, int, int, int]:
    parsed = [outcome.summary for outcome in outcomes if outcome.summary is not None]
    return (
        sum(item.tests for item in parsed),
        sum(item.seconds for item in parsed),
        sum(item.failures for item in parsed),
        sum(item.errors for item in parsed),
        sum(item.skipped for item in parsed),
    )


def format_summary(outcomes: Sequence[RunOutcome], *, full: bool,
                   seconds: float | None = None) -> str:
    """The one line the decision maker pastes into the commit message."""
    tests, summed, failures, errors, skipped = _summed(outcomes)
    seconds = summed if seconds is None else seconds
    head = "Full suite:" if full else "Test blocks: " + ", ".join(o.label for o in outcomes) + " -"
    failed = [outcome.label for outcome in outcomes if not outcome.passed]
    if failed:
        detail = f"FAILED (failures={failures}, errors={errors}, skipped={skipped})"
        return f"{head} Ran {tests} tests in {seconds:.3f}s, {detail} in {', '.join(failed)}"
    ok = f"OK (skipped={skipped})" if skipped else "OK"
    return f"{head} Ran {tests} tests in {seconds:.3f}s, {ok}"


def _selected_test_groups(
    root: Path, registry: Registry, names: Sequence[str],
) -> list[tuple[str, tuple[str, ...]]]:
    by_name = {block.name: block for block in registry.blocks}
    groups = []
    for name in names:
        block = by_name[name]
        tests = block_tests(block, root)
        if tests:
            groups.append((name, tests))
        else:
            print(f"{name} 没有可运行的测试（待到：{', '.join(block.pending)}）")
    return groups


def run_selection(root: Path, registry: Registry, names: Sequence[str], full: bool,
                  jobs: int = 1):
    """Runs the blocks (or the full suite); returns (outcomes, summary line)."""
    if full:
        tests = discovered_modules(root) if jobs > 1 else FULL_SUITE_ARGS
        groups = [("full", tests)]
    else:
        groups = _selected_test_groups(root, registry, names)
    if jobs > 1 and groups:
        started = time.monotonic()
        outcomes = run_parallel(root, dict(groups), jobs)
        # The line reports the wall time the decision maker waited, not the sum of processes.
        return outcomes, format_summary(outcomes, full=full,
                                        seconds=time.monotonic() - started)
    outcomes = [run_unittest(root, name, tests) for name, tests in groups]
    return outcomes, format_summary(outcomes, full=full)


def discovered_modules(root: Path) -> tuple[str, ...]:
    """The modules ``unittest discover -s tests -t .`` would load: ``test*.py`` in packages."""
    top = Path(root) / "tests"
    found = []
    for path in sorted(top.rglob("test*.py")):
        folder = path.parent
        while folder != top and (folder / "__init__.py").is_file():
            folder = folder.parent
        if folder == top:
            found.append(path.relative_to(root).with_suffix("").as_posix().replace("/", "."))
    return tuple(found)


def run_parallel(root: Path, groups: Mapping[str, Sequence[str]],
                 jobs: int) -> list[RunOutcome]:
    """Run every group's modules in one pool; one outcome per group, in the given order."""
    modules = list(dict.fromkeys(name for tests in groups.values() for name in tests))
    try:
        units = list_units(root, modules)
    except UnitListError as exc:
        raise SelectTestsError(str(exc)) from exc
    print(f"并行：{len(units)} 个单元，{jobs} 个进程")
    sys.stdout.flush()
    done = 0

    def show(result: UnitResult) -> None:
        nonlocal done
        done += 1
        passed = _unit_passed(result)
        text = f"[{done}/{len(units)}] {result.unit.name} {result.seconds:.1f}s "
        sys.stderr.write(text + ("OK\n" if passed else "FAILED\n"))
        if not passed:
            sys.stderr.write(result.stdout + result.stderr + "\n")
        sys.stderr.flush()

    by_module: dict[str, list[UnitResult]] = {}
    for result in run_units(root, units, jobs, show):
        by_module.setdefault(result.unit.module, []).append(result)
    return [_group_outcome(label, [row for name in tests for row in by_module.get(name, ())])
            for label, tests in groups.items()]


def _unit_passed(result: UnitResult) -> bool:
    summary = parse_unittest_summary(result.stderr)
    # The unit's own process compares the tests it ran or skipped with the listed ones.
    return result.returncode == 0 and summary is not None and summary.ok


def _group_outcome(label: str, results: Sequence[UnitResult]) -> RunOutcome:
    parsed = [parse_unittest_summary(result.stderr) for result in results]
    known = [summary for summary in parsed if summary is not None]
    passed = bool(results) and all(_unit_passed(result) for result in results)
    total = UnittestSummary(
        tests=sum(item.tests for item in known),
        seconds=sum(item.seconds for item in known),
        ok=passed,
        failures=sum(item.failures for item in known),
        errors=sum(item.errors for item in known),
        skipped=sum(item.skipped for item in known),
        expected_failures=sum(item.expected_failures for item in known),
        unexpected_successes=sum(item.unexpected_successes for item in known),
    )
    return RunOutcome(label, 0 if passed else 1, total)


# ---------------------------------------------------------------------------
# Last full-suite record
# ---------------------------------------------------------------------------


def _read_last_full(path: Path) -> dict:
    """``{"last_attempt": …, "last_pass": …}``; a missing or damaged record is empty."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in LAST_FULL_KEYS:
            if key in data:
                datetime.date.fromisoformat(data[key]["date"])
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_last_full(root: Path, path: Path, summary: str, passed: bool) -> None:
    """A failed full run is an attempt only: it must not silence the seven-day reminder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "date": datetime.date.today().isoformat(),
        "commit": _head_short(root),
        "summary": summary,
    }
    known = _read_last_full(path)
    record = {key: known[key] for key in LAST_FULL_KEYS if key in known}
    record["last_attempt"] = entry
    if passed:
        record["last_pass"] = entry
    payload = json.dumps(record, ensure_ascii=False, indent=2) + "\n"
    handle, temp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(payload)
    os.replace(temp_name, path)


def _pass_age(record: Mapping, today: datetime.date | None) -> int | None:
    if "last_pass" not in record:
        return None
    today = today or datetime.date.today()
    return (today - datetime.date.fromisoformat(record["last_pass"]["date"])).days


def full_is_due(path: Path, today: datetime.date | None = None) -> bool:
    """No passing full run within STALE_FULL_DAYS (AGENTS.md verification rule 4)."""
    age = _pass_age(_read_last_full(path), today)
    return age is None or age >= STALE_FULL_DAYS


def last_full_lines(path: Path, today: datetime.date | None = None) -> list[str]:
    record = _read_last_full(path)
    age = _pass_age(record, today)
    if age is None:
        lines = ["上次全量通过：没有记录"]
    else:
        last = record["last_pass"]
        lines = [f"上次全量通过：{last['date']}（{age} 天前）{last.get('summary', '')}"]
    attempt = record.get("last_attempt")
    if attempt is not None and attempt != record.get("last_pass"):
        lines.append(f"其后全量没有通过：{attempt['date']} {attempt.get('summary', '')}")
    if full_is_due(path, today):
        lines.append("建议本次加 --full（周期兜底）")
    return lines


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="按改动文件选测试块并运行（M22）。")
    parser.add_argument("--run", action="store_true", help="列出并依次运行选中的块")
    parser.add_argument("--files", nargs="+", metavar="PATH", help="指定改动文件")
    parser.add_argument("--base", default="HEAD", help="改动 = 工作区相对 REV（缺省 HEAD）")
    parser.add_argument("--block", action="append", default=[], help="指定块（可多次）")
    parser.add_argument("--full", action="store_true", help="全量")
    parser.add_argument("--full-if-due", action="store_true",
                        help="有测试要跑且周期全量到期时，改跑全量")
    parser.add_argument("--full-record", type=Path, default=ROOT / LAST_FULL_RECORD,
                        help="上次全量记录的位置（工作树用主工作区的）")
    parser.add_argument("--jobs", type=int, default=DEFAULT_JOBS,
                        help=f"进程数，1 = 逐块串行（缺省 {DEFAULT_JOBS}）")
    parser.add_argument("--list", action="store_true", help="列出每块")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY, help="换登记文件")
    return parser


def _print_blocks(registry: Registry, root: Path) -> None:
    for block in registry.blocks:
        modules = ", ".join(block.modules)
        tests = block_tests(block, root)
        arrived = tests[len(block.tests):]
        pending_count = f"，待到 {len(block.pending) - len(arrived)}" if block.pending else ""
        print(f"{block.name}\t{block.title}\t{modules}\t{len(tests)} 个测试模块{pending_count}")
        for test in arrived:
            print(f"{block.name}：待到已到 {test}，可移入 tests")


def _normalize(path: str) -> str:
    text = path.replace("\\", "/")
    return text[2:] if text.startswith("./") else text


def _print_selection(selection: Selection) -> None:
    print(f"改动文件 {len(selection.reasons)} 个：")
    for reason in selection.reasons:
        print(f"  {reason.path} → {reason.text}")
    for note in selection.notes:
        print(f"  {note}")
    if selection.full:
        print("选中：全量")
    elif selection.blocks:
        print("选中块：" + ", ".join(selection.blocks))
    else:
        print("不需要跑测试")


def _choose(args, registry: Registry, root: Path):
    """Returns (block names, full) or None when there is nothing to do."""
    known = {block.name for block in registry.blocks}
    unknown = [name for name in args.block if name not in known]
    if unknown:
        raise SelectTestsError(f"unknown block: {', '.join(unknown)}")
    if args.full:
        for line in last_full_lines(args.full_record):
            print(line)
        print("选中：全量")
        return (), True
    if args.block:
        order = [block.name for block in registry.blocks if block.name in args.block]
        print("指定块：" + ", ".join(order))
        return tuple(order), False
    changed = [_normalize(p) for p in args.files] if args.files else changed_files(root, args.base)
    for line in last_full_lines(args.full_record):
        print(line)
    if not changed:
        print("没有改动")
        return None
    selection = select_blocks(registry, changed, build_import_graph(root))
    _print_selection(selection)
    if args.full_if_due and selection.blocks and full_is_due(args.full_record):
        print("周期全量到期，改跑全量")
        return (), True
    return selection.blocks, selection.full


def _execute(root: Path, registry: Registry, names, full: bool, args) -> int:
    if not full and not names:
        return 0
    outcomes, summary = run_selection(root, registry, names, full, args.jobs)
    print(summary)
    passed = all(outcome.passed for outcome in outcomes)
    if full:
        _write_last_full(root, args.full_record, summary, passed)
    return 0 if passed else 1


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.jobs < 1:
            raise SelectTestsError(f"--jobs must be at least 1: {args.jobs}")
        registry = load_registry(args.registry)
        if args.list:
            _print_blocks(registry, ROOT)
            return 0
        choice = _choose(args, registry, ROOT)
        if choice is None or not args.run:
            return 0
        return _execute(ROOT, registry, choice[0], choice[1], args)
    except SelectTestsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
