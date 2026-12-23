"""Contract tests for M22 test blocks (spec: contracts/test_blocks.md).

Expected values come from the disk and the registry, never from literal counts (AGENTS.md 7).
"""

from __future__ import annotations

import contextlib
import datetime
import io
import os
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from tools import parallel_tests as pt
from tools import select_tests as st

ROOT = Path(__file__).resolve().parents[2]
CLASSIFIED_DIRECTORIES = ("ky", "tests", "tools", "prompts", "contracts")


def _disk_test_modules() -> set[str]:
    modules = set()
    for pattern in ("tests/test_*.py", "tests/contract/test_*.py"):
        for path in ROOT.glob(pattern):
            modules.add(path.relative_to(ROOT).with_suffix("").as_posix().replace("/", "."))
    return modules


def _disk_files() -> list[str]:
    found = []
    for directory in CLASSIFIED_DIRECTORIES:
        for current, subdirs, files in os.walk(ROOT / directory):
            subdirs[:] = [name for name in subdirs if name != "__pycache__"]
            for name in files:
                found.append((Path(current) / name).relative_to(ROOT).as_posix())
    return sorted(found)


class RealRegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.registry = st.load_registry(ROOT / "tests" / "blocks.yaml")

    def test_registry_loads(self) -> None:
        self.assertTrue(self.registry.blocks)

    def test_every_test_module_belongs_to_exactly_one_block(self) -> None:
        required = {test for block in self.registry.blocks for test in block.tests}
        registered = [
            test for block in self.registry.blocks for test in block.tests + block.pending
        ]
        on_disk = _disk_test_modules()
        self.assertEqual(sorted(on_disk - set(registered)), [], "not registered")
        self.assertEqual(sorted(required - on_disk), [], "registered but missing")
        duplicated = sorted({test for test in registered if registered.count(test) > 1})
        self.assertEqual(duplicated, [], "registered in more than one block")

    def test_every_file_is_classified_and_no_tests_does_not_overlap(self) -> None:
        test_files = {
            st.module_file_path(test)
            for block in self.registry.blocks
            for test in st.block_tests(block, ROOT)
        }
        unclassified, overlapping = [], []
        for path in _disk_files():
            runs = bool(st.matches(self.registry.full_suite, path)) or any(
                st.matches(block.sources, path) for block in self.registry.blocks
            )
            skips = bool(st.matches(self.registry.no_tests, path))
            if not (runs or skips or path in test_files):
                unclassified.append(path)
            if runs and skips:
                overlapping.append(path)
        self.assertEqual(unclassified, [], "files not classified in tests/blocks.yaml")
        self.assertEqual(overlapping, [], "files matching no_tests and a running category")

    def test_hubs_exist(self) -> None:
        for hub in self.registry.hubs:
            self.assertTrue((ROOT / hub).is_file(), hub)


class _MiniRepo:
    """A throwaway repo plus registry for the selection rules."""

    def __init__(self, files: dict[str, str]) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for relative, text in files.items():
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(textwrap.dedent(text), encoding="utf-8")

    def close(self) -> None:
        self._tmp.cleanup()

    def graph(self) -> st.ImportGraph:
        return st.build_import_graph(self.root)


def _registry(**overrides) -> st.Registry:
    blocks = overrides.pop("blocks", None) or (
        st.Block("one", "One", (), ("ky/owned.py",), ("tests.test_one",)),
        st.Block("two", "Two", (), (), ("tests.test_two",)),
    )
    return st.Registry(
        full_suite=overrides.get("full_suite", ("ky/__init__.py", "tests/_*.py")),
        no_tests=overrides.get("no_tests", ("docs/*",)),
        hubs=overrides.get("hubs", ()),
        blocks=blocks,
    )


class SelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repos: list[_MiniRepo] = []

    def tearDown(self) -> None:
        for repo in self.repos:
            repo.close()

    def repo(self, files: dict[str, str]) -> _MiniRepo:
        repo = _MiniRepo({"ky/__init__.py": "", **files})
        self.repos.append(repo)
        return repo

    def select(self, repo, registry, paths):
        return st.select_blocks(registry, paths, repo.graph())

    def test_owned_source_selects_block(self) -> None:
        repo = self.repo({"ky/owned.py": "", "tests/test_one.py": "", "tests/test_two.py": ""})
        selection = self.select(repo, _registry(), ["ky/owned.py"])
        self.assertEqual((selection.blocks, selection.full), (("one",), False))

    def test_transitive_and_function_level_imports(self) -> None:
        repo = self.repo(
            {
                "ky/a.py": "",
                "ky/b.py": "def f():\n    from ky import a\n",
                "tests/test_one.py": "import ky.b\n",
                "tests/test_two.py": "",
            }
        )
        selection = self.select(repo, _registry(), ["ky/a.py"])
        self.assertEqual(selection.blocks, ("one",))
        self.assertFalse(selection.full)

    def test_companion_is_added_but_owns_nothing(self) -> None:
        repo = self.repo({"ky/owned.py": "", "ky/loose.py": "", "tests/test_one.py": "",
                          "tests/test_two.py": ""})
        registry = st.Registry(**{**vars(_registry()), "companions": ((("ky/*",), "two"),)})
        self.assertEqual(self.select(repo, registry, ["ky/owned.py"]).blocks, ("one", "two"))
        self.assertTrue(self.select(repo, registry, ["ky/loose.py"]).full)
        self.assertEqual(self.select(repo, registry, ["docs/x.md"]).blocks, ())

    def test_hub_passes_one_level_only(self) -> None:
        repo = self.repo(
            {
                "ky/y.py": "",
                "ky/x.py": "import ky.y\n",
                "ky/hub.py": "import ky.x\n",
                "tests/test_one.py": "import ky.hub\n",
                "tests/test_two.py": "import ky.y\n",
            }
        )
        registry = _registry(hubs=("ky/hub.py",))
        self.assertEqual(self.select(repo, registry, ["ky/hub.py"]).blocks, ("one",))
        self.assertEqual(self.select(repo, registry, ["ky/x.py"]).blocks, ("one",))
        by_y = self.select(repo, registry, ["ky/y.py"])
        self.assertEqual(by_y.blocks, ("two",))
        self.assertTrue(any("one 未选" in note for note in by_y.notes), by_y.notes)

    def test_hub_cut_without_other_path_selects_nothing_extra(self) -> None:
        repo = self.repo(
            {
                "ky/y.py": "",
                "ky/x.py": "import ky.y\n",
                "ky/hub.py": "import ky.x\n",
                "tests/test_one.py": "import ky.hub\n",
                "tests/test_two.py": "",
            }
        )
        registry = _registry(hubs=("ky/hub.py",), no_tests=("docs/*", "ky/y.py"))
        selection = self.select(repo, registry, ["ky/y.py"])
        self.assertEqual((selection.blocks, selection.full), ((), False))

    def test_full_suite_unregistered_and_no_tests(self) -> None:
        repo = self.repo({"tests/test_one.py": "", "tests/test_two.py": ""})
        registry = _registry()
        self.assertTrue(self.select(repo, registry, ["tests/_helper.py"]).full)
        self.assertTrue(self.select(repo, registry, ["somewhere/else.txt"]).full)
        docs = self.select(repo, registry, ["docs/x.md"])
        self.assertEqual((docs.blocks, docs.full), ((), False))

    def test_test_module_change_selects_its_block_and_importers(self) -> None:
        repo = self.repo(
            {
                "tests/test_one.py": "",
                "tests/test_two.py": "from tests import test_one\n",
            }
        )
        registry = _registry()
        own = self.select(repo, registry, ["tests/test_two.py"])
        self.assertEqual((own.blocks, own.full), (("two",), False))
        both = self.select(repo, registry, ["tests/test_one.py"])
        self.assertEqual((both.blocks, both.full), (("one", "two"), False))

    def test_deleted_path_uses_ownership_and_syntax_error_is_full(self) -> None:
        repo = self.repo(
            {"tests/test_one.py": "", "tests/test_two.py": "", "ky/broken.py": "def (:\n"}
        )
        registry = _registry()
        deleted = self.select(repo, registry, ["ky/owned.py"])
        self.assertEqual((deleted.blocks, deleted.full), (("one",), False))
        broken = self.select(repo, registry, ["ky/broken.py"])
        self.assertTrue(broken.full)

    def test_relative_and_string_imports_make_edges(self) -> None:
        repo = self.repo(
            {
                "ky/pkg/__init__.py": "",
                "ky/pkg/x.py": "",
                "ky/pkg/y.py": "from .x import something\n",
                "ky/pkg/v.py": "from . import x\n",
                "ky/pkg/z.py": "__import__('ky.pkg.y', fromlist=['x'])\n",
                "ky/pkg/w.py": "import importlib\nimportlib.import_module('ky.pkg.z')\n",
            }
        )
        imports = repo.graph().imports
        self.assertIn("ky.pkg.x", imports["ky.pkg.y"])
        self.assertIn("ky.pkg.x", imports["ky.pkg.v"])
        self.assertIn("ky.pkg.y", imports["ky.pkg.z"])
        self.assertIn("ky.pkg.z", imports["ky.pkg.w"])
        self.assertIn("ky.pkg", imports["ky.pkg.w"])


class PendingTests(unittest.TestCase):
    BLOCK = textwrap.dedent("""\
        - name: one
          title: One
          modules: []
          sources: [ky/owned.py]
          tests: []
          pending: [tests.test_later]
    """)

    def repo(self, blocks: str, files: dict[str, str] | None = None) -> _MiniRepo:
        header = "version: 1\nfull_suite: []\nno_tests: []\nhubs: []\ncompanions: []\nblocks:\n"
        repo = _MiniRepo({"blocks.yaml": header + blocks, **(files or {})})
        self.addCleanup(repo.close)
        return repo

    def test_missing_pending_is_not_selected_by_imports_or_run(self) -> None:
        repo = self.repo(self.BLOCK, {"ky/owned.py": ""})
        registry = st.load_registry(repo.root / "blocks.yaml")
        graph = repo.graph()
        missing = st.select_blocks(registry, ["tests/test_later.py"], graph)
        self.assertEqual((missing.blocks, missing.full), ((), True))
        selection = st.select_blocks(registry, ["ky/owned.py"], graph)
        self.assertEqual((selection.blocks, selection.full), (("one",), False))
        for jobs in (1, 2):
            with self.subTest(jobs=jobs), contextlib.redirect_stdout(io.StringIO()) as out, \
                    mock.patch.object(st, "run_unittest") as serial, \
                    mock.patch.object(st, "run_parallel") as parallel:
                outcomes, summary = st.run_selection(repo.root, registry, selection.blocks,
                                                     selection.full, jobs)
                serial.assert_not_called()
                parallel.assert_not_called()
                self.assertEqual(outcomes, [])
                self.assertIn("Ran 0 tests in", summary)
                self.assertTrue(summary.endswith(", OK"))
                self.assertEqual(out.getvalue(),
                                 "one 没有可运行的测试（待到：tests.test_later）\n")

    def test_arrived_pending_selects_its_block_and_runs(self) -> None:
        repo = self.repo(self.BLOCK.replace("tests: []", "tests: [tests.test_now]"), {
            "ky/__init__.py": "",
            "ky/dependency.py": "",
            "tests/__init__.py": "",
            "tests/test_now.py": _TEST_SOURCE.format(body="pass"),
            "tests/test_later.py": "import ky.dependency\n" + _TEST_SOURCE.format(body="pass"),
        })
        registry = st.load_registry(repo.root / "blocks.yaml")
        graph = repo.graph()
        selection = st.select_blocks(registry, ["tests/test_later.py"], graph)
        self.assertEqual((selection.blocks, selection.full), (("one",), False))
        imported = st.select_blocks(registry, ["ky/dependency.py"], graph)
        self.assertEqual((imported.blocks, imported.full), (("one",), False))
        self.assertEqual(st.block_tests(registry.blocks[0], repo.root),
                         ("tests.test_now", "tests.test_later"))
        for jobs in (1, 2):
            with self.subTest(jobs=jobs), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                (outcome,), summary = st.run_selection(repo.root, registry, selection.blocks,
                                                       selection.full, jobs)
                self.assertTrue(outcome.passed)
                self.assertIn("Ran 2 tests in", summary)

    def test_duplicate_with_tests_reports_pending_entry(self) -> None:
        regular = self.BLOCK.replace("name: one", "name: two").replace(
            "tests: []", "tests: [tests.test_later]"
        ).replace("pending: [tests.test_later]", "pending: []")
        for index, blocks in enumerate((self.BLOCK + regular, regular + self.BLOCK)):
            with self.subTest(pending_block=index):
                path = self.repo(blocks).root / "blocks.yaml"
                with self.assertRaises(st.SelectTestsError) as error:
                    st.load_registry(path)
                self.assertEqual(str(error.exception), f"{path}: blocks[{index}].pending[0]: "
                                 "duplicate test module tests.test_later")

    def test_tests_and_pending_cannot_both_be_empty(self) -> None:
        path = self.repo(self.BLOCK).root / "blocks.yaml"
        (block,) = st.load_registry(path).blocks
        self.assertEqual((block.tests, block.pending), ((), ("tests.test_later",)))
        empty = self.repo(self.BLOCK.replace("[tests.test_later]", "[]")).root / "blocks.yaml"
        message = "tests and pending must not both be empty"
        with self.assertRaisesRegex(st.SelectTestsError, message):
            st.load_registry(empty)

    def test_list_shows_waiting_count_and_arrived_hint(self) -> None:
        blocks = self.BLOCK.replace("[tests.test_later]", "[tests.test_later, tests.test_waiting]")
        repo = self.repo(blocks, {"tests/test_later.py": ""})
        with mock.patch.object(st, "ROOT", repo.root), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = st.main(["--registry", str(repo.root / "blocks.yaml"), "--list"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().splitlines(), [
            "one\tOne\t\t1 个测试模块，待到 1",
            "one：待到已到 tests.test_later，可移入 tests",
        ])


class SummaryParseTests(unittest.TestCase):
    def test_five_fixed_texts(self) -> None:
        ok = st.parse_unittest_summary("....\nRan 12 tests in 1.500s\n\nOK\n")
        self.assertEqual((ok.tests, ok.seconds, ok.ok, ok.skipped), (12, 1.5, True, 0))
        skipped = st.parse_unittest_summary("Ran 20 tests in 3.0s\n\nOK (skipped=8)\n")
        self.assertEqual((skipped.ok, skipped.skipped), (True, 8))
        failed = st.parse_unittest_summary(
            "Ran 5 tests in 0.1s\n\nFAILED (failures=1, skipped=8)\n"
        )
        self.assertEqual((failed.ok, failed.failures, failed.skipped), (False, 1, 8))
        errors = st.parse_unittest_summary("Ran 5 tests in 0.1s\n\nFAILED (errors=2)\n")
        self.assertEqual((errors.ok, errors.errors, errors.failures), (False, 2, 0))
        self.assertIsNone(st.parse_unittest_summary("Traceback (most recent call last):\n"))


class CliTests(unittest.TestCase):
    def run_main(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = st.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_bad_registry_exits_2_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "blocks.yaml"
            bad.write_text("version: 2\n", encoding="utf-8")
            code, _out, err = self.run_main(["--registry", str(bad), "--list"])
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err)
        self.assertIn(str(bad), err)

    def test_companion_block_of_the_wrong_type_is_a_registry_error(self) -> None:
        text = (ROOT / "tests" / "blocks.yaml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "blocks.yaml"
            bad.write_text(text.replace("    block: rules", "    block: [rules]"),
                           encoding="utf-8")
            code, _out, err = self.run_main(["--registry", str(bad), "--list"])
        self.assertEqual(code, 2)
        self.assertIn("companions[0].block", err)

    def test_docs_only_change_needs_no_tests(self) -> None:
        code, out, _err = self.run_main(["--files", "docs/x.md"])
        self.assertEqual(code, 0)
        self.assertIn("不需要跑测试", out)


class RunTests(unittest.TestCase):
    def test_passing_and_failing_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "t_pass.py").write_text(_TEST_SOURCE.format(body="pass"), encoding="utf-8")
            (root / "t_fail.py").write_text(
                _TEST_SOURCE.format(body="self.fail('x')"), encoding="utf-8"
            )
            with contextlib.redirect_stderr(io.StringIO()):
                passed = st.run_unittest(root, "good", ["t_pass"])
                failed = st.run_unittest(root, "bad", ["t_fail"])
        self.assertTrue(passed.passed)
        self.assertFalse(failed.passed)
        self.assertRegex(
            st.format_summary([passed], full=False),
            r"^Test blocks: good - Ran 1 tests in \d+\.\d{3}s, OK$",
        )
        self.assertRegex(
            st.format_summary([passed, failed], full=False),
            r"^Test blocks: good, bad - Ran 2 tests in \d+\.\d{3}s, "
            r"FAILED \(failures=1, errors=0, skipped=0\) in bad$",
        )
        self.assertTrue(st.format_summary([passed], full=True).startswith("Full suite: Ran 1"))


class ParallelRunTests(unittest.TestCase):
    """W6: processes by test class give the same outcome as the serial run."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "tests").mkdir()
        (self.root / "tests" / "__init__.py").write_text("", encoding="utf-8")

    def write(self, name: str, source: str) -> str:
        (self.root / "tests" / f"{name}.py").write_text(source, encoding="utf-8")
        return f"tests.{name}"

    def run_groups(self, groups):
        with contextlib.redirect_stderr(io.StringIO()) as err, \
                contextlib.redirect_stdout(io.StringIO()):
            outcomes = st.run_parallel(self.root, groups, 3)
        return outcomes, err.getvalue()

    def test_large_module_is_split_and_counts_add_up(self) -> None:
        big = self.write("test_big", _many_classes(classes=3, tests=9))
        small = self.write("test_small", _TEST_SOURCE.format(body="pass"))
        names = [unit.name for unit in pt.list_units(self.root, [big, small])]
        self.assertEqual(names, [f"{big}.C0", f"{big}.C1", f"{big}.C2", small])
        (first, second), _ = self.run_groups({"one": [big], "two": [small]})
        self.assertEqual((first.label, first.summary.tests, first.passed), ("one", 27, True))
        self.assertEqual((second.summary.tests, second.passed), (1, True))

    def test_failure_import_error_and_lost_tests_fail_their_group(self) -> None:
        bad = self.write("test_bad", _TEST_SOURCE.format(body="self.fail('marker-x')"))
        broken = self.write("test_broken", "import no_such_module_here\n")
        good = self.write("test_good", _TEST_SOURCE.format(body="pass"))
        outcomes, text = self.run_groups({"a": [bad], "b": [broken], "c": [good]})
        self.assertEqual([outcome.passed for outcome in outcomes], [False, False, True])
        self.assertIn("marker-x", text)

    def test_lost_tests_fail_even_next_to_a_skip(self) -> None:
        source = ("import unittest\n\nclass T(unittest.TestCase):\n"
                  "    def test_a(self): self.skipTest('x')\n"
                  "    def test_b(self): pass\n")
        name = self.write("test_lost", source)
        (listed,) = pt.list_units(self.root, [name])
        (ok,) = pt.run_units(self.root, [listed], 1)
        self.assertTrue(st._unit_passed(ok))
        first = listed.ids[0]
        for ids in (listed.ids + ("gone",), (first,), (first, f"{name}.T.test_other")):
            (changed,) = pt.run_units(self.root, [pt.Unit(name, name, ids)], 1)
            self.assertEqual(changed.returncode, pt.LOST_TESTS_EXIT)
            self.assertFalse(st._unit_passed(changed))

    def test_class_fixture_skip_counts_for_its_tests(self) -> None:
        source = ("import unittest\n\nclass S(unittest.TestCase):\n"
                  "    @classmethod\n    def setUpClass(cls):\n"
                  "        raise unittest.SkipTest('no data')\n"
                  "    def test_a(self): pass\n    def test_b(self): pass\n\n"
                  "class T(unittest.TestCase):\n    def test_c(self): pass\n")
        name = self.write("test_fixture", source)
        (outcome,), _ = self.run_groups({"a": [name]})
        self.assertEqual((outcome.passed, outcome.summary.skipped), (True, 1))

    def test_module_without_tests_is_an_error(self) -> None:
        with self.assertRaises(st.SelectTestsError):
            self.run_groups({"a": [self.write("test_empty", "x = 1\n")]})

    def test_module_with_load_tests_is_not_split(self) -> None:
        source = _many_classes(classes=3, tests=9) + (
            "\ndef load_tests(loader, tests, pattern):\n    return tests\n")
        name = self.write("test_protocol", source)
        self.assertEqual([unit.name for unit in pt.list_units(self.root, [name])], [name])

    def test_full_modules_are_what_discover_finds(self) -> None:
        self.write("test_one", _TEST_SOURCE.format(body="pass"))
        self.write("helper", "x = 1\n")
        loose = self.root / "tests" / "fixtures"
        loose.mkdir()
        (loose / "test_not_a_package.py").write_text("x = 1\n", encoding="utf-8")
        self.assertEqual(st.discovered_modules(self.root), ("tests.test_one",))


class LastFullRecordTests(unittest.TestCase):
    def test_a_failed_full_run_does_not_silence_the_reminder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / "cache" / "last_full.json"
            self.assertTrue(st.full_is_due(record))
            st._write_last_full(ROOT, record, "Full suite: FAILED", False)
            self.assertTrue(st.full_is_due(record))
            st._write_last_full(ROOT, record, "Full suite: OK", True)
            today = datetime.date.today()
            self.assertFalse(st.full_is_due(record, today))
            st._write_last_full(ROOT, record, "Full suite: FAILED", False)
            self.assertFalse(st.full_is_due(record, today))
            lines = st.last_full_lines(record, today)
            self.assertIn("Full suite: OK", lines[0])
            self.assertIn("没有通过", lines[1])
            later = today + datetime.timedelta(days=st.STALE_FULL_DAYS)
            self.assertTrue(st.full_is_due(record, later))
            self.assertIn("建议本次加 --full（周期兜底）", st.last_full_lines(record, later))

    def test_full_if_due_replaces_the_blocks_only_when_due(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / "last_full.json"
            argv = ["--files", "ky/requirement_graph/model.py", "--full-if-due",
                    "--full-record", str(record)]
            with contextlib.redirect_stdout(io.StringIO()) as due:
                st.main(argv)
            st._write_last_full(ROOT, record, "Full suite: OK", True)
            with contextlib.redirect_stdout(io.StringIO()) as fresh:
                st.main(argv)
        self.assertIn("周期全量到期", due.getvalue())
        self.assertNotIn("周期全量到期", fresh.getvalue())


def _many_classes(*, classes: int, tests: int) -> str:
    lines = ["import unittest", ""]
    for number in range(classes):
        lines.append(f"class C{number}(unittest.TestCase):")
        lines += [f"    def test_{index}(self): pass" for index in range(tests)]
    return "\n".join(lines) + "\n"


_TEST_SOURCE = """import unittest


class T(unittest.TestCase):
    def test_it(self):
        {body}
"""


if __name__ == "__main__":
    unittest.main()
