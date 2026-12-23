"""Package dependency rules of ``ky/`` (M22; spec: contracts/dependency_rules.md).

The two lists hold what existed on 2026-11-24. They only shrink: a new cycle edge or a new private
import fails here, and so does an entry that no longer exists.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

CYCLE_EDGES = {
    "ky.schedule": {"ky.freeze"},
    "ky.freeze": {"ky.schedule"},
    "ky.stage_outline": {"ky.initial_stage"},
    "ky.daily_learning_content": {"ky.initial_stage", "ky.stage_outline"},
    "ky.pacing": {"ky.planner"},
    "ky.planner": {"ky.pacing"},
    "ky.initial_stage": {"ky.daily_learning_content"},
}
PRIVATE_IMPORTS = {
    ("ky.workspace", "ky.models", "_reject_unknown_keys"),
    ("ky.workspace", "ky.models", "_require_mapping"),
    ("ky.workspace", "ky.models", "_StrictSafeLoader"),
}


def _module_name(path: Path) -> str:
    parts = path.relative_to(ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _unit(module: str) -> str:
    """The top-level package or module that owns ``module``."""
    return ".".join(module.split(".")[:2])


def _import_base(node: ast.ImportFrom, path: Path) -> str:
    if not node.level:
        return node.module or ""
    package = list(path.relative_to(ROOT).parent.parts)
    base = package[:len(package) - (node.level - 1)]
    return ".".join([*base, *([node.module] if node.module else [])])


def _scan() -> tuple[dict[str, set[str]], set[tuple[str, str, str]]]:
    edges: dict[str, set[str]] = {}
    private: set[tuple[str, str, str]] = set()
    for path in sorted((ROOT / "ky").rglob("*.py")):
        owner = _unit(_module_name(path))
        targets = edges.setdefault(owner, set())
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            for base, name in _imported(node, path):
                target = _unit(f"{base}.{name}" if name else base)
                targets.add(target)
                hidden = [part for part in f"{base}.{name}".split(".")
                          if part.startswith("_") and not part.startswith("__")]
                if hidden and target != owner:
                    private.add((owner, target, hidden[-1]))
        targets.discard(owner)
    return edges, private


def _imported(node: ast.AST, path: Path) -> list[tuple[str, str]]:
    """``(module, name)`` of every ``ky`` import a node makes; name is "" for a whole module.

    Literal ``__import__`` / ``import_module`` calls count too: the repository defers imports
    that way. A module name built at run time cannot be seen here.
    """
    found: list[tuple[str, str]] = []
    if isinstance(node, ast.Import):
        found = [(item.name, "") for item in node.names]
    elif isinstance(node, ast.ImportFrom):
        base = _import_base(node, path)
        found = [(base, item.name) for item in node.names]
    elif isinstance(node, ast.Call):
        found = [(name, "") for name in _literal_call(node)]
    return [row for row in found if row[0].split(".")[0] == "ky" and row != ("ky", "")]


def _reachable(edges: dict[str, set[str]], start: str) -> set[str]:
    seen: set[str] = set()
    waiting = [start]
    while waiting:
        for target in edges.get(waiting.pop(), ()):
            if target not in seen:
                seen.add(target)
                waiting.append(target)
    return seen


def _literal_call(node: ast.Call) -> list[str]:
    """Module names of a literal ``__import__`` / ``import_module`` call, package applied."""
    called = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
    if called not in ("__import__", "import_module"):
        return []
    values = dict(zip(("name", "package"), node.args))
    values.update({item.arg: item.value for item in node.keywords if item.arg})
    texts = {key: value.value for key, value in values.items()
             if isinstance(value, ast.Constant) and isinstance(value.value, str)}
    name = texts.get("name", "")
    if not name.startswith("."):
        return [name] if name else []
    package = texts.get("package", "").split(".")
    up = len(name) - len(name.lstrip(".")) - 1
    return [".".join([*package[:len(package) - up], name.lstrip(".")]).rstrip(".")]


class ScanTests(unittest.TestCase):
    def imported(self, source: str) -> list[tuple[str, str]]:
        path = ROOT / "ky" / "planner" / "port.py"
        return [row for node in ast.walk(ast.parse(source)) for row in _imported(node, path)]

    def test_every_import_form_is_seen(self) -> None:
        for source, expected in (
            ("import ky.today.port, json", ("ky.today.port", "")),
            ("from ky import today", ("ky", "today")),
            ("from ..today import port", ("ky.today", "port")),
            ("from .learning import x", ("ky.planner.learning", "x")),
            ("def f(): __import__('ky.today.port', fromlist=['x'])", ("ky.today.port", "")),
            ("importlib.import_module('ky.today')", ("ky.today", "")),
            ("import_module(name='.port', package='ky.today')", ("ky.today.port", "")),
            ("import_module('..today', 'ky.planner.x')", ("ky.planner.today", "")),
            ("from ky.timetable._common import parse", ("ky.timetable._common", "parse")),
        ):
            with self.subTest(source):
                self.assertEqual(self.imported(source), [expected])


class DependencyRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.edges, cls.private = _scan()

    def test_the_scan_sees_the_packages(self) -> None:
        self.assertIn("ky.storage", self.edges["ky.planner"])
        self.assertGreater(len(self.edges), len(CYCLE_EDGES))

    def test_no_new_cycle_edge(self) -> None:
        reach = {unit: _reachable(self.edges, unit) for unit in self.edges}
        found = {}
        for unit, targets in self.edges.items():
            inside = {target for target in targets if unit in reach.get(target, ())}
            if inside:
                found[unit] = inside
        self.assertEqual(found, CYCLE_EDGES)

    def test_no_new_private_import(self) -> None:
        self.assertEqual(self.private, PRIVATE_IMPORTS)


if __name__ == "__main__":
    unittest.main()
