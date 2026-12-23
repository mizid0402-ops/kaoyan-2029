"""M36 public port acceptance; see contracts/daily_learning_content.md.

All sources and confirmed plans below are synthetic temporary fixtures.
"""

import copy
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import patch
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

import yaml

from ky.daily_learning_content import (
    build_daily_input, build_daily_revision_input, daily_input_data, lesson_titles,
    load_daily_content, load_learning_view, submit_daily_content,
)
from ky.initial_stage import record_stage_continuation
from ky.lesson_blocks import (
    fill_blocks, freeze_stage_lesson_layouts, load_stage_lesson_layouts, resolve_lesson_layouts,
)
from ky.models import ContractError
from ky.workspace import WORKSPACE_FILENAME, load_workspace
from tests._baseline_harness import legacy_storage_imports
from ky.daily_learning_content.module_catalog import workspace_modules
from ky.daily_learning_content.storage import json_bytes, write_once
from tests.contract.test_card_formats import CONCEPT_CARD
from tests.contract.test_lesson_blocks import block_library
from tests.test_ledger import local_material


ROOT = Path(__file__).resolve().parents[2]
DAY = date(2026, 10, 12)
POINT = "lesson.chapter.point"
LESSON_GOALS = "能解释一个基础概念。"
BODY = (f"## 学习目标\n{LESSON_GOALS}\n"
        "## 知识讲解\n合成教学资料用于测试模块。\n"
        "## 最小例子\n给出例子 A 并逐步观察。\n"
        "## 练习\n独立解释例子 B，比较与 A 的差异。\n"
        "## 完成标准\n能独立说明概念与例子之间的关系。\n")


def daily_workspace(root: Path):
    config = yaml.safe_load((ROOT / "tests/fixtures/config/config-minimal.yaml").read_text(
        encoding="utf-8",
    ))
    config["subjects"] = [{"subject_id": "lesson", "display_name": "合成科目", "active": True,
                           "weight": 1.0, "min_daily_minutes": 0}]
    (root / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    document = {
        "schema_version": 2, "subjects": {"lesson": {"name": "合成科目", "tree_grammar": "flat"}},
        "reference": {"knowledge_trees": {"lesson": "tree.yaml"}, "exam_indexes": {},
                      "paper_shapes": {}, "topic_weights": "weights.json",
                      "vocabulary_db": "vocab.sqlite", "ledger": "ledger.yaml"},
        "materials": {"raw_root": "raw"}, "products": {},
        "settings": {"exam_config": "config.yaml"},
        "state": {"review_queue": "state/reviews", "plans": "state/plans",
                  "diagnostics": "state/diagnostics", "daily_learning_content": "state/content"},
        "staging": "staging", "projection": "projection.sqlite",
    }
    (root / "tree.yaml").write_text(yaml.safe_dump([{
        "schema_version": 1, "knowledge_point_id": POINT, "title": "合成基础概念",
        "scope": "item", "status": "raw", "source_kind": "manual",
        "sources": [{"path": "lesson.md", "sha256": "0" * 64, "locator": {"page": 1}}],
    }], allow_unicode=True), encoding="utf-8")
    material = local_material(resource_id="lesson-notes", title="合成教学资料",
                              material_kind="reference_notes", subjects=["lesson"])
    content = "合成教学资料用于测试模块。"
    (root / "lesson.md").write_text(content, encoding="utf-8")
    material["storage"].update(path="lesson.md", byte_size=len(content.encode("utf-8")),
                               sha256=hashlib.sha256(content.encode("utf-8")).hexdigest())
    ledger_data = yaml.safe_dump([material], allow_unicode=True)
    (root / "ledger.yaml").write_text(ledger_data, encoding="utf-8")
    diagnostics = root / document["state"]["diagnostics"]
    diagnostics.mkdir(parents=True)
    phase = {
        "index": 0, "start": DAY.isoformat(),
        "end_exclusive": (DAY + timedelta(days=7)).isoformat(),
        "content": [{
            "subject_id": "lesson", "activity": "学习合成基础概念", "unit": "lessons",
            "quantity": 2, "estimated_minutes": 60, "knowledge_point_ids": [POINT],
        }],
    }
    plan = {"session_id": "dgn-synthetic", "stage_plan_revision": 1, "phases": [phase]}
    (diagnostics / "plan.yaml").write_text(yaml.safe_dump(plan), encoding="utf-8")
    (diagnostics / "active_stage_plans.yaml").write_text(yaml.safe_dump({"history": [{
        "path": "plan.yaml", "effective_from": DAY.isoformat(), "revision": 1,
    }]}), encoding="utf-8")
    path = root / WORKSPACE_FILENAME
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    return load_workspace(path)


def staged_lesson(workspace, package, *, quantity=1):
    raw = {"schema_version": 1, "kind": "daily_learning_content_proposal",
           "input_id": package["input_id"], "date": package["date"], "tasks": [{
               "title": "基础概念与例子", "subject_id": "lesson", "knowledge_point_ids": [POINT],
               "stage_item_index": 0, "quantity": quantity, "minutes": 20, "body": BODY,
               "citations": [{"resource_id": "lesson-notes", "locator": {
                   "type": "quote", "quote": "合成教学资料用于测试模块。",
               }}],
           }]}
    target = workspace.staging / "daily_learning_content" / "proposal.json"
    target.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return target, raw


FROZEN_MTIME_NS = 1_700_000_000_000_000_000
M36_BASELINE_INPUT_ID = "0123456789abcdef0123456789abcdef"

# Baseline captured 2026-11-03 08:46 from the pre-change M36 implementation, before
# `reissue_of` existed. At that time `ky/daily_learning_content/` was untracked
# (git ls-files empty, `git log --all` empty), so commit 061fd17 cannot supply the old
# tree; these bytes play the role of the fixed-hash baseline required by AGENTS.md 12a.
# Capture ran on the synthetic fixture below (daily_workspace, DAY=2026-10-12, one "lesson"
# stage item quantity=2, estimated_minutes=60; one task minutes=20, quantity=1, quote
# citation), with every fixture file frozen to FROZEN_MTIME_NS because
# context.materials[].modified_ns is part of the input bytes. It built the input with
# build_daily_input(DAY), replaced the random input_id with M36_BASELINE_INPUT_ID, then
# submitted the staged task and replaced the saved input_id the same way. freeze_mtimes
# and normalized_bytes below reproduce that capture, so this test doubles as the command.
# Pre-change source sha256: input.py a25f2175, validation.py 69d1d9dd, port.py bfe7c91e,
# storage.py 193da047, common.py 20cb8e1b. Round 320 pinned this baseline to commit
# 0a4149f: restoring these five files from `git show 0a4149f:...` (2026-11-03) reproduced
# both hashes below, so the recorded bytes are the 0a4149f tree even though the capture
# predates that commit (AGENTS.md 12a). 0a4149f source sha256: input.py d6d9c03d,
# validation.py b36ab6bd.
M36_BASELINE_INPUT_SHA256 = "c31726cd5eed014bea7e86eecabc057d6f46ed3c323f597eaf0050a4fcd3babe"
M36_BASELINE_SAVED_SHA256 = "4fcfcf55a39cc85ac0c344dc46c1e70a5a110a8c196795b0c0eed0446e0835a3"
M36_BASELINE_INPUT_LENGTH = 1466
M36_BASELINE_SAVED_LENGTH = 1065


def freeze_mtimes(root: Path) -> None:
    for path in sorted(root.rglob("*")):
        if path.is_file():
            os.utime(path, ns=(FROZEN_MTIME_NS, FROZEN_MTIME_NS))


def normalized_bytes(raw: bytes) -> bytes:
    """Replace the random input_id with the fixed baseline id.

    build_daily_input derives input_id from uuid4, so that field is the only byte allowed
    to differ between two runs on the same deterministic context; package paths are not
    stored in the file. Serialization reuses the production json_bytes so the formatting
    being compared is exactly the formatting the writer produces.
    """
    value = json.loads(raw)
    value["input_id"] = M36_BASELINE_INPUT_ID
    return json_bytes(value)


def lesson_task(*, quantity=1, minutes=20):
    return {"title": "基础概念与例子", "subject_id": "lesson", "knowledge_point_ids": [POINT],
            "stage_item_index": 0, "quantity": quantity, "minutes": minutes, "body": BODY,
            "citations": [{"resource_id": "lesson-notes", "locator": {
                "type": "quote", "quote": "合成教学资料用于测试模块。",
            }}]}


def write_proposal(workspace, package, tasks):
    raw = {"schema_version": 1, "kind": "daily_learning_content_proposal",
           "input_id": package["input_id"], "date": package["date"], "tasks": tasks}
    target = workspace.staging / "daily_learning_content" / "proposal.json"
    target.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return target


def save_source_task(workspace, day):
    """Save one ordinary task for day; return its proposal shape for copying."""
    package = build_daily_input(workspace, day)
    path, raw = staged_lesson(workspace, package)
    submit_daily_content(workspace, path)
    return raw["tasks"][0]


def reissue_task(original, *, source_date, task_index=0, minutes=None):
    task = copy.deepcopy(original)
    task["minutes"] = original["minutes"] - 1 if minutes is None else minutes
    task["reissue_of"] = {"date": source_date.isoformat(), "task_index": task_index}
    return task


def saved_task(task: dict) -> dict:
    """Return the saved-record shape of a proposal task (display fields the port adds)."""
    row = copy.deepcopy(task)
    row["knowledge_point_names"] = ["合成基础概念"]
    row["citations"] = [{**citation, "source_title": "合成教学资料"}
                        for citation in row["citations"]]
    return row


def write_content(workspace, day, *, stage_key: str, task: dict) -> None:
    """Write a synthetic referenced-day record; only the reference check reads it."""
    record = {"schema_version": 1, "kind": "daily_learning_content",
              "input_id": "0" * 32, "date": day.isoformat(), "stage_key": stage_key,
              "tasks": [saved_task(task)]}
    write_once(workspace.daily_learning_content / (day.isoformat() + ".json"), record)


def supplement_task(original, *, source_date, task_index=0, minutes=10, points=None):
    """Copy a formal task into a supplement task pointing at its source (§3.5)."""
    task = copy.deepcopy(original)
    task["minutes"] = minutes
    task["quantity"] = 1
    if points is not None:
        task["knowledge_point_ids"] = list(points)
    task["supplement_of"] = {"date": source_date.isoformat(), "task_index": task_index}
    return task


def add_other_point(root: Path) -> None:
    """Append a second assessable point so a subset test has another legal point."""
    tree = yaml.safe_load((root / "tree.yaml").read_text(encoding="utf-8"))
    tree.append({"schema_version": 1, "knowledge_point_id": "lesson.chapter.other",
                 "title": "合成第二概念", "scope": "item", "status": "raw",
                 "source_kind": "manual",
                 "sources": [{"path": "lesson.md", "sha256": "0" * 64,
                              "locator": {"page": 1}}]})
    (root / "tree.yaml").write_text(yaml.safe_dump(tree, allow_unicode=True), encoding="utf-8")


BASELINE_REVISION = "692be2a69bd6a8ea67623d6088985e263158a144"


@contextmanager
def moved_names():
    """Serve names at the location an archived package imports them from (AGENTS.md 12a).

    Archived packages keep their absolute ``ky.`` imports, which reach the live code.
    2026-12-02: ``read_learning_state`` moved from ``ky.projection.learning_state``
    to M61 ``ky.learning_state``; 2026-12-13 (1982b88): ``ky.projection`` was removed.
    """
    import types
    from ky.learning_state import read_learning_state

    projection_pkg = types.ModuleType("ky.projection")
    old_home = types.ModuleType("ky.projection.learning_state")
    old_home.read_learning_state = read_learning_state
    projection_pkg.learning_state = old_home
    targets = {"ky.projection": projection_pkg, "ky.projection.learning_state": old_home}
    saved = {name: sys.modules.get(name) for name in targets}
    sys.modules.update(targets)
    try:
        yield
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


def load_baseline_package(case, package: str):
    """Import ``ky/<package>`` exactly as committed at BASELINE_REVISION (AGENTS.md 12a).

    The files go to a temporary directory and load under a private alias, so the old
    relative imports resolve among themselves while absolute ``ky.`` imports still reach
    the live code that was not changed by the work package under test. Keep archived
    storage imports available until cleanup because some submodules import them lazily.
    """
    source = f"ky/{package}"
    listing = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", BASELINE_REVISION, source + "/"],
        cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    directory = Path(tempfile.mkdtemp())
    case.addCleanup(shutil.rmtree, directory, True)
    for name in listing:
        if not name.endswith(".py"):
            continue
        data = subprocess.run(["git", "show", f"{BASELINE_REVISION}:{name}"],
                              cwd=ROOT, capture_output=True, check=True).stdout
        target = directory / Path(name).relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    alias = f"baseline_{package}_692be2a"
    spec = importlib.util.spec_from_file_location(
        alias, directory / "__init__.py", submodule_search_locations=[str(directory)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    case.addCleanup(_forget_module, alias)
    case.enterContext(legacy_storage_imports(ROOT))
    with moved_names():
        spec.loader.exec_module(module)
    return module


def _forget_module(alias: str) -> None:
    for name in [name for name in sys.modules if name == alias or name.startswith(alias + ".")]:
        del sys.modules[name]


STAGE_QUOTE = "合成教学资料用于测试模块。"


def stage_item(*, quantity=3):
    return {"subject_id": "lesson", "knowledge_point_ids": [POINT],
            "activity": "学习合成基础概念", "quantity": quantity, "unit": "lessons",
            "estimated_minutes": 60,
            "citations": [{"resource_id": "lesson-notes",
                           "locator": {"type": "quote", "quote": STAGE_QUOTE}}]}


def write_stage_plan(workspace, plan_id, revision, start, end, *, items=1):
    """Write one synthetic M37 plan and append it to active.json (adoption order)."""
    directory = workspace.initial_stage
    directory.mkdir(parents=True, exist_ok=True)
    plan = {"schema_version": 1, "kind": "initial_stage_proposal", "plan_id": plan_id,
            "note_id": "synthetic-note", "source_kind": "self_report",
            "start": start.isoformat(), "end_exclusive": end.isoformat(),
            "available_minutes": {"lesson": 60}, "overall_route": "合成路线",
            "phases": [{"index": 0, "start": start.isoformat(),
                        "end_exclusive": end.isoformat(),
                        "content": [stage_item() for _ in range(items)]}],
            "revision": revision}
    name = f"plan--{plan_id}--r{revision}.json"
    (directory / name).write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    index = directory / "active.json"
    history = json.loads(index.read_text(encoding="utf-8"))["history"] if index.exists() else []
    history.append({"plan_id": plan_id, "revision": revision, "path": name,
                    "effective_from": start.isoformat()})
    index.write_text(json.dumps({"schema_version": 1, "history": history}), encoding="utf-8")
    return directory / name


class ContinuationFixture:
    """Two adopted synthetic stages: S in [DAY, DAY+3) and T in [DAY+3, DAY+5).

    T is adopted later, like the stage whose lessons S absorbs: T wins its own days even
    after S's window is widened. Keys are ``stage_key`` (S) and ``absorbed_key`` (T).
    """

    def __init__(self, root: Path, *, outlines=False, s_items=1):
        self.root = root
        daily_workspace(root)
        registry = root / "kaoyan.workspace.yaml"
        document = yaml.safe_load(registry.read_text(encoding="utf-8"))
        document["state"].pop("diagnostics", None)
        document["state"]["initial_stage"] = "state/initial-stage"
        if outlines:
            document["state"]["stage_outlines"] = "state/outlines"
        registry.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
        self.workspace = load_workspace(registry)
        self.s_id, self.t_id = uuid4().hex, uuid4().hex
        write_stage_plan(self.workspace, self.s_id, 1, DAY, DAY + timedelta(days=3),
                         items=s_items)
        write_stage_plan(self.workspace, self.t_id, 1, DAY + timedelta(days=3),
                         DAY + timedelta(days=5))
        self.stage_key = f"self_report/{self.s_id}/1/0"
        self.absorbed_key = f"self_report/{self.t_id}/1/0"

    def record(self, *, window_days: int, absorbs=True, item_index=0, **changes) -> dict:
        """A continuation record widening S to DAY + window_days; T's lesson is aligned
        to S item item_index, anchored on the last baseline day (outside T's window)."""
        value = {"schema_version": 1, "kind": "stage_continuation",
                 "stage_key": self.stage_key,
                 "window_end_exclusive": (DAY + timedelta(days=window_days)).isoformat(),
                 "reason": "合成延续", "recorded_on": DAY.isoformat()}
        if absorbs:
            value["absorbs"] = [{"stage_key": self.absorbed_key, "lessons": [{
                "date": (DAY + timedelta(days=3)).isoformat(), "task_index": 0,
                "outline_date": (DAY + timedelta(days=2)).isoformat(),
                "stage_item_index": item_index}]}]
        return {**value, **changes}


class DailyContentContractTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.workspace = daily_workspace(self.root)

    def tearDown(self):
        self.temporary.cleanup()

    def test_lesson_titles_returns_none_without_registration(self):
        registry = self.workspace.source
        document = yaml.safe_load(registry.read_text(encoding="utf-8"))
        del document["state"]["daily_learning_content"]
        registry.write_text(yaml.safe_dump(document), encoding="utf-8")
        self.assertIsNone(lesson_titles(load_workspace(registry), DAY))

    def test_lesson_titles_excludes_today_and_future_and_preserves_order(self):
        first = DAY - timedelta(days=2)
        second = DAY - timedelta(days=1)
        for day in (DAY + timedelta(days=1), DAY, second):
            write_content(self.workspace, day, stage_key="stage", task=lesson_task())
        first_tasks = [
            saved_task({**lesson_task(), "title": "延伸"}),
            saved_task({**lesson_task(), "title": "入门"}),
        ]
        record = {"schema_version": 1, "kind": "daily_learning_content", "input_id": "0" * 32,
                  "date": first.isoformat(), "stage_key": "stage", "tasks": first_tasks}
        write_once(self.workspace.daily_learning_content / f"{first.isoformat()}.json", record)

        self.assertEqual(lesson_titles(self.workspace, DAY), [
            {"date": first.isoformat(), "title": "延伸", "knowledge_point_ids": [POINT],
             "goals": LESSON_GOALS},
            {"date": first.isoformat(), "title": "入门", "knowledge_point_ids": [POINT],
             "goals": LESSON_GOALS},
            {"date": second.isoformat(), "title": lesson_task()["title"],
             "knowledge_point_ids": [POINT], "goals": LESSON_GOALS},
        ])

    def test_lesson_titles_extracts_goals_only_from_the_goals_section(self):
        first = DAY - timedelta(days=2)
        second = DAY - timedelta(days=1)
        write_content(self.workspace, first, stage_key="stage", task=lesson_task())
        write_content(self.workspace, second, stage_key="stage", task=card_lesson_task())

        self.assertEqual(
            [lesson["goals"] for lesson in lesson_titles(self.workspace, DAY)],
            [LESSON_GOALS, None],
        )

    def test_input_contains_names_sources_and_read_only_blockers(self):
        context = daily_input_data(self.workspace, DAY)
        self.assertEqual(context["knowledge_points"][0]["title"], "合成基础概念")
        self.assertIn("合成教学资料", context["materials"][0]["excerpt"])
        self.assertFalse(context["blockers"])
        self.assertFalse(self.workspace.daily_learning_content.exists())
        (self.root / "lesson.md").unlink()
        self.assertTrue(daily_input_data(self.workspace, DAY)["blockers"])

    def test_roundtrip_retry_and_stage_quantity_not_repeated(self):
        package = build_daily_input(self.workspace, DAY)
        path, _ = staged_lesson(self.workspace, package)
        saved = submit_daily_content(self.workspace, path)
        self.assertEqual(submit_daily_content(self.workspace, path), saved)
        self.assertEqual(load_daily_content(self.workspace, DAY), saved)
        self.assertEqual(load_learning_view(self.workspace, DAY)["daily_content"], saved)
        next_day = DAY + timedelta(days=1)
        next_context = daily_input_data(self.workspace, next_day)
        remaining = next_context["stage_items"][0]["remaining_quantity"]
        self.assertEqual(remaining, 1)
        next_package = build_daily_input(self.workspace, next_day)
        path, _ = staged_lesson(self.workspace, next_package, quantity=2)
        with self.assertRaisesRegex(ContractError, "remaining stage"):
            submit_daily_content(self.workspace, path)
        self.assertIsNone(load_daily_content(self.workspace, next_day))

    def test_read_daily_submission_returns_the_original_staged_pair(self):
        from ky.daily_learning_content import read_daily_submission

        package = build_daily_input(self.workspace, DAY)
        path, proposal = staged_lesson(self.workspace, package)
        proposal_path = path.with_name(f"proposal--{package['input_id']}.json")
        input_path = Path(package["path"])
        self.assertIsNone(read_daily_submission(self.workspace, package["input_id"]))
        path.rename(proposal_path)
        before = (input_path.read_bytes(), proposal_path.read_bytes())
        self.assertEqual(read_daily_submission(self.workspace, package["input_id"]),
                         (package["context"], proposal["tasks"], proposal_path))
        self.assertEqual((input_path.read_bytes(), proposal_path.read_bytes()), before)
        input_path.unlink()
        self.assertIsNone(read_daily_submission(self.workspace, package["input_id"]))
        with self.assertRaises(ContractError):
            read_daily_submission(self.workspace, "../not-an-input")

    def test_future_allocation_reduces_stage_remaining_for_earlier_day(self):
        future = DAY + timedelta(days=1)
        package = build_daily_input(self.workspace, future)
        path, _ = staged_lesson(self.workspace, package)
        submit_daily_content(self.workspace, path)
        context = daily_input_data(self.workspace, DAY)
        self.assertEqual(context["stage_items"][0]["remaining_quantity"], 1)
        self.assertEqual(context["previous_contents"], [])

    def test_source_text_is_read_once_during_submit(self):
        package = build_daily_input(self.workspace, DAY)
        path, _ = staged_lesson(self.workspace, package)
        original = Path.read_text
        reads = []

        def count_source_read(target, *args, **kwargs):
            if target.name == "lesson.md":
                reads.append(target)
            return original(target, *args, **kwargs)

        with patch.object(Path, "read_text", count_source_read):
            submit_daily_content(self.workspace, path)
        self.assertEqual(len(reads), 1)

    def test_write_setup_errors_are_contract_errors(self):
        target = self.root / "state" / "result.json"
        with patch("ky.daily_learning_content.storage.tempfile.mkstemp",
                   side_effect=PermissionError("denied")):
            with self.assertRaises(ContractError):
                write_once(target, {"value": 1})

    def test_invalid_content_never_writes(self):
        package = build_daily_input(self.workspace, DAY)
        path, original = staged_lesson(self.workspace, package)
        cases = [
            ("knowledge_point_ids", ["unknown"]), ("body", "## 知识讲解\n只有提纲"),
            ("minutes", package["context"]["budget"]["lesson"] + 1),
            ("citations", [{"resource_id": "lesson-notes", "locator": {
                "type": "quote", "quote": "并不存在的原文",
            }}]),
            ("citations", [{"resource_id": "unknown", "locator": {
                "type": "pages", "start": 1, "end": 1,
            }}]),
        ]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                raw = copy.deepcopy(original)
                raw["tasks"][0][field] = value
                path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
                with self.assertRaises(ContractError):
                    submit_daily_content(self.workspace, path)
                self.assertIsNone(load_daily_content(self.workspace, DAY))

    def test_changed_input_and_conflicting_retry_are_rejected(self):
        package = build_daily_input(self.workspace, DAY)
        path, _ = staged_lesson(self.workspace, package)
        (self.root / "lesson.md").write_text("教学资料已经修改。", encoding="utf-8")
        with self.assertRaisesRegex(ContractError, "input changed"):
            submit_daily_content(self.workspace, path)
        package = build_daily_input(self.workspace, DAY)
        path, raw = staged_lesson(self.workspace, package)
        raw["tasks"][0]["citations"][0]["locator"]["quote"] = "教学资料已经修改。"
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        saved = submit_daily_content(self.workspace, path)
        raw["tasks"][0]["title"] = "另一个任务"
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        with self.assertRaisesRegex(ContractError, "already exists"):
            submit_daily_content(self.workspace, path)
        self.assertEqual(load_daily_content(self.workspace, DAY), saved)

    def test_module_catalog_and_optional_registration(self):
        actual = load_workspace(ROOT / WORKSPACE_FILENAME)
        entry = workspace_modules(actual, "M36")[0]
        self.assertIn("ky.daily_learning_content.submit_daily_content(workspace, proposal)",
                      entry["interfaces"])
        document = yaml.safe_load(self.workspace.source.read_text(encoding="utf-8"))
        del document["state"]["daily_learning_content"]
        self.workspace.source.write_text(yaml.safe_dump(document), encoding="utf-8")
        optional = load_workspace(self.workspace.source)
        self.assertIsNone(load_daily_content(optional, DAY))
        self.assertNotIn("daily_content", load_learning_view(optional, DAY))


class ReissueContractTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.workspace = daily_workspace(self.root)

    def test_reissue_accepts_copied_task_with_lower_minutes(self):
        original = save_source_task(self.workspace, DAY)
        next_day = DAY + timedelta(days=1)
        package = build_daily_input(self.workspace, next_day)
        path = write_proposal(self.workspace, package, [
            reissue_task(original, source_date=DAY, minutes=original["minutes"] - 1),
        ])
        saved = submit_daily_content(self.workspace, path)
        reference = {"date": DAY.isoformat(), "task_index": 0}
        self.assertEqual(saved["tasks"][0]["reissue_of"], reference)
        self.assertEqual(saved["tasks"][0]["minutes"], original["minutes"] - 1)
        saved_path = self.workspace.daily_learning_content / (next_day.isoformat() + ".json")
        self.assertIn("reissue_of", saved_path.read_text(encoding="utf-8"))
        self.assertEqual(load_daily_content(self.workspace, next_day)["tasks"][0]["reissue_of"],
                         reference)

    def test_reissue_keeps_stage_remaining_for_later_days(self):
        original = save_source_task(self.workspace, DAY)
        next_day = DAY + timedelta(days=1)
        before = daily_input_data(self.workspace, next_day)["stage_items"][0]
        self.assertEqual(before["remaining_quantity"],
                         before["quantity"] - original["quantity"])
        package = build_daily_input(self.workspace, next_day)
        path = write_proposal(self.workspace, package,
                              [reissue_task(original, source_date=DAY)])
        submit_daily_content(self.workspace, path)
        later = daily_input_data(self.workspace, next_day + timedelta(days=1))
        self.assertEqual(later["stage_items"][0]["remaining_quantity"],
                         before["remaining_quantity"])

    def test_reissue_rejects_minutes_above_source(self):
        original = save_source_task(self.workspace, DAY)
        next_day = DAY + timedelta(days=1)
        package = build_daily_input(self.workspace, next_day)
        path = write_proposal(self.workspace, package, [
            reissue_task(original, source_date=DAY, minutes=original["minutes"] + 1),
        ])
        with self.assertRaisesRegex(ContractError, "reissue minutes"):
            submit_daily_content(self.workspace, path)
        self.assertIsNone(load_daily_content(self.workspace, next_day))

    def test_reissue_rejects_body_difference(self):
        original = save_source_task(self.workspace, DAY)
        next_day = DAY + timedelta(days=1)
        task = reissue_task(original, source_date=DAY)
        task["body"] = BODY.replace("合成教学资料用于测试模块。", "另一段不同的讲解内容。")
        package = build_daily_input(self.workspace, next_day)
        path = write_proposal(self.workspace, package, [task])
        with self.assertRaisesRegex(ContractError, "reissue task differs"):
            submit_daily_content(self.workspace, path)
        self.assertIsNone(load_daily_content(self.workspace, next_day))

    def test_reissue_rejects_subject_difference(self):
        next_day = DAY + timedelta(days=1)
        context = daily_input_data(self.workspace, next_day)
        other = lesson_task()
        other["subject_id"] = "another-subject"
        write_content(self.workspace, DAY, stage_key=context["stage_key"], task=other)
        package = build_daily_input(self.workspace, next_day)
        path = write_proposal(self.workspace, package,
                              [reissue_task(lesson_task(), source_date=DAY)])
        with self.assertRaisesRegex(ContractError, "reissue task subject"):
            submit_daily_content(self.workspace, path)
        self.assertIsNone(load_daily_content(self.workspace, next_day))

    def test_reissue_rejects_stage_difference(self):
        next_day = DAY + timedelta(days=1)
        write_content(self.workspace, DAY, stage_key="another-stage", task=lesson_task())
        package = build_daily_input(self.workspace, next_day)
        path = write_proposal(self.workspace, package,
                              [reissue_task(lesson_task(), source_date=DAY)])
        with self.assertRaisesRegex(ContractError, "reissue task stage"):
            submit_daily_content(self.workspace, path)
        self.assertIsNone(load_daily_content(self.workspace, next_day))

    def test_reissue_reference_object_is_exact(self):
        original = save_source_task(self.workspace, DAY)
        next_day = DAY + timedelta(days=1)
        package = build_daily_input(self.workspace, next_day)
        for change in ("extra", "missing"):
            with self.subTest(change=change):
                task = reissue_task(original, source_date=DAY)
                if change == "extra":
                    task["reissue_of"]["unexpected"] = 1
                else:
                    del task["reissue_of"]["task_index"]
                path = write_proposal(self.workspace, package, [task])
                with self.assertRaisesRegex(ContractError, "invalid object fields"):
                    submit_daily_content(self.workspace, path)
        self.assertIsNone(load_daily_content(self.workspace, next_day))

    def test_reissue_requires_saved_source_day(self):
        next_day = DAY + timedelta(days=1)
        package = build_daily_input(self.workspace, next_day)
        path = write_proposal(self.workspace, package, [
            reissue_task(lesson_task(), source_date=DAY - timedelta(days=1)),
        ])
        with self.assertRaisesRegex(ContractError, "no formal content"):
            submit_daily_content(self.workspace, path)

    def test_reissue_requires_existing_source_task(self):
        original = save_source_task(self.workspace, DAY)
        next_day = DAY + timedelta(days=1)
        package = build_daily_input(self.workspace, next_day)
        path = write_proposal(self.workspace, package, [
            reissue_task(original, source_date=DAY, task_index=1),
        ])
        with self.assertRaisesRegex(ContractError, "does not exist"):
            submit_daily_content(self.workspace, path)

    def test_without_reissue_output_matches_fixed_baseline(self):
        freeze_mtimes(self.root)
        package = build_daily_input(self.workspace, DAY)
        input_bytes = normalized_bytes(Path(package["path"]).read_bytes())
        self.assertEqual(len(input_bytes), M36_BASELINE_INPUT_LENGTH)
        self.assertEqual(hashlib.sha256(input_bytes).hexdigest(), M36_BASELINE_INPUT_SHA256)
        self.assertNotIn(b"reissue_of", input_bytes)
        self.assertNotIn(b"supplement_of", input_bytes)
        context = json.loads(input_bytes)["context"]
        self.assertEqual([item["remaining_quantity"] for item in context["stage_items"]],
                         [item["quantity"] for item in context["stage_items"]])
        path, _ = staged_lesson(self.workspace, package)
        submit_daily_content(self.workspace, path)
        saved_path = self.workspace.daily_learning_content / (DAY.isoformat() + ".json")
        saved_bytes = normalized_bytes(saved_path.read_bytes())
        self.assertEqual(len(saved_bytes), M36_BASELINE_SAVED_LENGTH)
        self.assertEqual(hashlib.sha256(saved_bytes).hexdigest(), M36_BASELINE_SAVED_SHA256)
        self.assertNotIn(b"reissue_of", saved_bytes)
        self.assertNotIn(b"supplement_of", saved_bytes)
        self.assertEqual(set(json.loads(saved_bytes)["tasks"][0]), {
            "title", "subject_id", "knowledge_point_ids", "stage_item_index", "quantity",
            "minutes", "body", "citations", "knowledge_point_names",
        })


class SupplementContractTests(unittest.TestCase):
    """§3.5：补缺任务指向来源正式任务，不重复扣阶段投放量。"""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.workspace = daily_workspace(self.root)

    def _proposal(self, day, tasks):
        return write_proposal(self.workspace, build_daily_input(self.workspace, day), tasks)

    def test_supplement_task_is_saved_with_its_source(self):
        original = save_source_task(self.workspace, DAY)
        day = DAY + timedelta(days=1)
        submit_daily_content(self.workspace, self._proposal(day, [
            supplement_task(original, source_date=DAY),
        ]))
        saved = load_daily_content(self.workspace, day)["tasks"][0]
        self.assertEqual(saved["supplement_of"],
                         {"date": DAY.isoformat(), "task_index": 0})
        self.assertEqual(saved["minutes"], 10)

    def test_supplement_does_not_consume_remaining_quantity(self):
        original = save_source_task(self.workspace, DAY)
        later = DAY + timedelta(days=2)
        before = daily_input_data(self.workspace, later)["stage_items"][0]["remaining_quantity"]
        submit_daily_content(self.workspace, self._proposal(DAY + timedelta(days=1), [
            supplement_task(original, source_date=DAY),
        ]))
        after = daily_input_data(self.workspace, later)["stage_items"][0]["remaining_quantity"]
        self.assertEqual(after, before)

    def test_supplement_source_must_have_content(self):
        day = DAY
        with self.assertRaisesRegex(ContractError, "no formal content"):
            submit_daily_content(self.workspace, self._proposal(day, [
                supplement_task(lesson_task(), source_date=day - timedelta(days=1)),
            ]))

    def test_supplement_source_must_not_be_after_the_proposal_date(self):
        with self.assertRaisesRegex(ContractError, "after the proposal date"):
            submit_daily_content(self.workspace, self._proposal(DAY, [
                supplement_task(lesson_task(), source_date=DAY + timedelta(days=1)),
            ]))

    def test_supplement_and_reissue_are_mutually_exclusive(self):
        task = supplement_task(lesson_task(), source_date=DAY)
        task["reissue_of"] = {"date": DAY.isoformat(), "task_index": 0}
        with self.assertRaisesRegex(ContractError, "mutually exclusive"):
            submit_daily_content(self.workspace, self._proposal(DAY, [task]))

    def test_supplement_may_reference_an_ended_stage(self):
        source_day = DAY - timedelta(days=1)
        write_content(self.workspace, source_day, stage_key="old-stage", task=lesson_task())
        submit_daily_content(self.workspace, self._proposal(DAY, [
            supplement_task(lesson_task(), source_date=source_day),
        ]))
        saved = load_daily_content(self.workspace, DAY)["tasks"][0]
        self.assertEqual(saved["supplement_of"]["date"], source_day.isoformat())

    def test_supplement_points_must_be_a_subset_of_the_source(self):
        add_other_point(self.root)
        self.workspace = load_workspace(self.workspace.source)
        source_day = DAY - timedelta(days=1)
        write_content(self.workspace, source_day, stage_key="old-stage", task=lesson_task())
        with self.assertRaisesRegex(ContractError, "not a subset of the source"):
            submit_daily_content(self.workspace, self._proposal(DAY, [
                supplement_task(lesson_task(), source_date=source_day,
                                points=["lesson.chapter.other"]),
            ]))


def outcome(check, *args, **kwargs):
    """None when the check passes, else the (message, path) of its ContractError."""
    try:
        check(*args, **kwargs)
    except ContractError as error:
        return error.message, error.path
    return None


class ContinuationReissueTests(unittest.TestCase):
    """WP1 M36: a reissue may copy a lesson of a stage the current stage continues."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.fixture = ContinuationFixture(Path(self.directory.name), s_items=2)
        self.workspace = self.fixture.workspace
        self.source_day = DAY + timedelta(days=3)
        self.today = DAY + timedelta(days=5)
        write_content(self.workspace, self.source_day,
                      stage_key=self.fixture.absorbed_key, task=lesson_task())
        record_stage_continuation(self.workspace,
                                  self.fixture.record(window_days=9, item_index=1))

    def _submit(self, task, day=None):
        day = day or self.today
        package = build_daily_input(self.workspace, day)
        return submit_daily_content(self.workspace, write_proposal(
            self.workspace, package, [task]))

    def _reissue(self, **changes):
        task = reissue_task(lesson_task(), source_date=self.source_day)
        task["stage_item_index"] = 1
        return {**task, **changes}

    def test_absorbed_source_reissues_with_index_from_alignment_table(self):
        context = daily_input_data(self.workspace, self.today)
        self.assertEqual(context["stage_key"], self.fixture.stage_key)
        self.assertEqual(context["stage_continuation"]["root_key"], self.fixture.stage_key)
        saved = self._submit(self._reissue())
        self.assertEqual(saved["stage_key"], self.fixture.stage_key)
        self.assertEqual(saved["tasks"][0]["stage_item_index"], 1)
        self.assertEqual(saved["tasks"][0]["reissue_of"],
                         {"date": self.source_day.isoformat(), "task_index": 0})

    def test_index_other_than_the_alignment_table_is_rejected(self):
        with self.assertRaisesRegex(ContractError, "reissue task differs") as caught:
            self._submit(self._reissue(stage_item_index=0))
        self.assertTrue(caught.exception.path.endswith("stage_item_index"))
        self.assertIsNone(load_daily_content(self.workspace, self.today))

    def test_absorbed_source_without_alignment_entry_is_rejected(self):
        unlisted = self.source_day + timedelta(days=1)
        write_content(self.workspace, unlisted, stage_key=self.fixture.absorbed_key,
                      task=lesson_task())
        task = reissue_task(lesson_task(), source_date=unlisted)
        task["stage_item_index"] = 1
        with self.assertRaisesRegex(ContractError, "no alignment entry"):
            self._submit(task)
        task = self._reissue(reissue_of={"date": self.source_day.isoformat(),
                                         "task_index": 1})
        with self.assertRaisesRegex(ContractError, "does not exist"):
            self._submit(task)

    def test_unrelated_stage_is_still_rejected(self):
        other = DAY - timedelta(days=1)
        write_content(self.workspace, other, stage_key="another-stage", task=lesson_task())
        task = reissue_task(lesson_task(), source_date=other)
        task["stage_item_index"] = 1
        with self.assertRaisesRegex(ContractError, "reissue task stage"):
            self._submit(task)

    def test_other_source_fields_must_still_match_literally(self):
        task = self._reissue(body=BODY.replace("合成教学资料用于测试模块。", "另一段讲解。"))
        with self.assertRaisesRegex(ContractError, "reissue task differs") as caught:
            self._submit(task)
        self.assertTrue(caught.exception.path.endswith("body"))

    def test_reissue_does_not_deduct_stage_quantity_again(self):
        before = daily_input_data(self.workspace, self.today + timedelta(days=1))
        self._submit(self._reissue())
        after = daily_input_data(self.workspace, self.today + timedelta(days=1))
        self.assertEqual(after["stage_items"][1]["remaining_quantity"],
                         before["stage_items"][1]["remaining_quantity"])
        self.assertEqual(after["stage_items"][1]["remaining_quantity"],
                         after["stage_items"][1]["quantity"])

    def test_blocker_codes_exist_only_when_continuation_is_registered(self):
        context = daily_input_data(self.workspace, self.today)
        self.assertEqual(context["blocker_codes"], [])
        with tempfile.TemporaryDirectory() as plain:
            plain_context = daily_input_data(daily_workspace(Path(plain)), DAY)
        self.assertNotIn("blocker_codes", plain_context)
        self.assertNotIn("stage_continuation", plain_context)

    def test_missing_outline_day_has_a_structured_code(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = ContinuationFixture(Path(directory), outlines=True)
            record_stage_continuation(fixture.workspace, fixture.record(window_days=9))
            context = daily_input_data(fixture.workspace, DAY + timedelta(days=5))
        self.assertEqual(len(context["blocker_codes"]), len(context["blockers"]))
        self.assertIn("stage_outline_day_missing", context["blocker_codes"])
        index = context["blocker_codes"].index("stage_outline_day_missing")
        self.assertIn("大纲", context["blockers"][index])


class ContinuationBaselineTests(unittest.TestCase):
    """Without continuation records M36 behaves exactly like commit 692be2a (AGENTS.md 12a)."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.workspace = daily_workspace(self.root)
        self.baseline = load_baseline_package(self, "daily_learning_content")
        self.old_input = sys.modules[self.baseline.__name__ + ".input"]
        self.old_validation = sys.modules[self.baseline.__name__ + ".validation"]

    def test_baseline_is_the_old_implementation(self):
        self.assertFalse(hasattr(self.old_validation, "_continuation_index"))
        self.assertFalse(hasattr(self.old_input, "_continuation_snapshot"))

    def test_input_snapshot_is_byte_identical(self):
        from ky.daily_learning_content import input as new_input

        original = save_source_task(self.workspace, DAY)
        self.assertEqual(original["stage_item_index"], 0)
        for day in (DAY, DAY + timedelta(days=1)):
            old_context, _texts, _view = self._old_snapshot(day)
            new_context, _texts, _view = new_input._daily_input_snapshot(self.workspace, day)
            self.assertEqual(json_bytes(new_context), json_bytes(old_context))

    def _old_snapshot(self, day):
        # The archived M36 input imports the old combined view from the live M33 package.
        with patch("ky.today.load_today", load_learning_view):
            return self.old_input._daily_input_snapshot(self.workspace, day)

    def test_reissue_validation_matches_the_baseline(self):
        from ky.daily_learning_content import input as new_input
        from ky.daily_learning_content import validation as new_validation

        original = save_source_task(self.workspace, DAY)
        other_day = DAY + timedelta(days=2)
        write_content(self.workspace, other_day, stage_key="another-stage", task=lesson_task())
        day = DAY + timedelta(days=1)
        different = reissue_task(original, source_date=DAY)
        different["body"] = BODY.replace("合成教学资料用于测试模块。", "另一段讲解。")
        cases = [reissue_task(original, source_date=DAY),
                 reissue_task(original, source_date=other_day), different,
                 reissue_task(original, source_date=DAY, task_index=3)]
        old_context, old_texts, _view = self._old_snapshot(day)
        new_context, new_texts, _view = new_input._daily_input_snapshot(self.workspace, day)
        for task in cases:
            with self.subTest(reissue_of=task["reissue_of"], body=task["body"][:20]):
                old = outcome(self.old_validation.validate_tasks, self.workspace, [task],
                              old_context, old_texts, day=day)
                new = outcome(new_validation.validate_tasks, self.workspace, [task],
                              new_context, new_texts, day=day)
                self.assertEqual(new, old)
        self.assertIsNone(outcome(new_validation.validate_tasks, self.workspace, [cases[0]],
                                  new_context, new_texts, day=day))
        self.assertIsNotNone(outcome(new_validation.validate_tasks, self.workspace,
                                     [cases[1]], new_context, new_texts, day=day))


# ---- P3：slider_seq（细则 §2.5、§11.3 第 23 条）-------------------------------------------
import itertools  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from uuid import UUID  # noqa: E402

from ky.slider_stage import save_slider_plan  # noqa: E402
from tests.contract.test_slider_stage import build_plan  # noqa: E402

# 提交 c9b3021：slider_seq 加入之前的 ky/daily_learning_content（P3 对照）。不得用 HEAD。
SLIDER_SEQ_BASELINE = "c9b30211dd382f847163aed77fd9d834958f92c6"
SLIDER_STAGE_ITEMS = [{"subject_id": "lesson", "activity": "learn"},
                      {"subject_id": "lesson", "activity": "review"}]


def lesson_slider_plan(stage_key: str) -> dict:
    """A valid one-subject plan for the synthetic ``lesson`` stage (items 0 learn, 1 review).

    build_plan is the M54 fixture with subjects alpha and beta; keeping alpha only and
    renaming it keeps the plan valid without a second copy of the plan arithmetic.
    """
    plan = build_plan(10)
    plan["stage_key"] = stage_key
    kept = plan["subjects"][0]
    kept["subject_id"] = "lesson"
    plan["subjects"] = [kept]
    for day in plan["daily_minutes"]:
        day["new_minutes_by_subject"] = {"lesson": day["new_minutes_by_subject"]["alpha"]}
    plan["review_item_indexes"] = [1]
    return plan


class SliderFixture(ContinuationFixture):
    """The two-item M37 stage S with ``state.slider_plans`` registered; plan saved on demand."""

    def __init__(self, root: Path, *, registered=True, save_plan=True):
        super().__init__(root, s_items=2)
        if registered:
            document = yaml.safe_load(self.workspace.source.read_text(encoding="utf-8"))
            document["state"]["slider_plans"] = "state/slider"
            self.workspace.source.write_text(yaml.safe_dump(document, allow_unicode=True),
                                             encoding="utf-8")
            self.workspace = load_workspace(self.workspace.source)
            if save_plan:
                self.plan = save_slider_plan(
                    self.workspace, lesson_slider_plan(self.stage_key),
                    stage_items=SLIDER_STAGE_ITEMS)


def submit_one(workspace, day, task):
    package = build_daily_input(workspace, day)
    return submit_daily_content(workspace, write_proposal(workspace, package, [task]))


def vocabulary_lesson_workspace(root: Path):
    workspace = daily_workspace(root)
    profile = replace(workspace.subject_profiles["lesson"], features=("vocabulary",))
    return replace(workspace, subject_profiles={"lesson": profile})


def card_lesson_task(*, with_body=False):
    task = lesson_task()
    if not with_body:
        del task["body"]
    task["vocabulary_words"] = ["example"]
    task["vocabulary_cards"] = [
        {"word": "example", "meaning": "例子", "pronunciation": "/ɪɡˈzɑːmpəl/"},
    ]
    return task


class CardContentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = vocabulary_lesson_workspace(Path(temporary.name))

    def test_save_and_load_cards_without_body_in_lesson_mode(self):
        task = card_lesson_task()
        submit_one(self.workspace, DAY, task)
        (saved,) = load_daily_content(self.workspace, DAY)["tasks"]
        self.assertNotIn("body", saved)
        self.assertEqual(saved["vocabulary_cards"], task["vocabulary_cards"])

    def test_no_body_requires_cards_not_just_a_word_list(self):
        task = card_lesson_task()
        del task["vocabulary_cards"]
        with self.assertRaisesRegex(ContractError, "expected body, cards or lesson_blocks"):
            submit_one(self.workspace, DAY, task)
        del task["vocabulary_words"]
        with self.assertRaisesRegex(ContractError, "expected body, cards or lesson_blocks"):
            submit_one(self.workspace, DAY, task)

    def test_a_supplied_body_still_needs_five_nonempty_sections(self):
        task = card_lesson_task(with_body=True)
        for body, message in (("", "expected non-empty text"),
                              (None, "expected non-empty text"),
                              ("## 学习目标\n有内容。", "expected ordered teaching sections")):
            with self.subTest(body=body), self.assertRaisesRegex(ContractError, message):
                submit_one(self.workspace, DAY, {**task, "body": body})
        result = submit_one(self.workspace, DAY, task)
        self.assertEqual(result["tasks"][0]["body"], task["body"])

    def test_reissue_can_copy_only_cards_but_cannot_add_body(self):
        source = card_lesson_task()
        submit_one(self.workspace, DAY, source)
        later = DAY + timedelta(days=1)
        reissue = reissue_task(source, source_date=DAY)
        with self.assertRaisesRegex(ContractError, "reissue task differs from source") as caught:
            submit_one(self.workspace, later, {**reissue, "body": BODY})
        self.assertEqual(caught.exception.path, "tasks[0].body")
        result = submit_one(self.workspace, later, reissue)
        self.assertNotIn("body", result["tasks"][0])

    def test_reissue_cannot_drop_saved_body(self):
        source = card_lesson_task(with_body=True)
        submit_one(self.workspace, DAY, source)
        reissue = reissue_task(source, source_date=DAY)
        del reissue["body"]
        with self.assertRaisesRegex(ContractError, "reissue task differs from source") as caught:
            submit_one(self.workspace, DAY + timedelta(days=1), reissue)
        self.assertEqual(caught.exception.path, "tasks[0].body")


class SliderSeqContractTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.fixture = SliderFixture(self.root)
        self.workspace = self.fixture.workspace

    def _slider_task(self, seq=0, item=0):
        return {**lesson_task(), "stage_item_index": item, "slider_seq": seq}

    def test_legal_seq_is_saved_and_read_back_unchanged(self):
        saved = submit_one(self.workspace, DAY, self._slider_task())
        self.assertEqual(saved["tasks"][0]["slider_seq"], 0)
        self.assertEqual(load_daily_content(self.workspace, DAY)["tasks"][0]["slider_seq"], 0)
        review = submit_one(self.workspace, DAY + timedelta(days=1),
                            self._slider_task(seq=self.fixture.plan["learning_days"], item=1))
        self.assertEqual(review["tasks"][0]["stage_item_index"], 1)

    def test_legacy_cards_review_position_teaches_learning_item_but_deducts_review_item(self):
        profile = replace(self.workspace.subject_profiles["lesson"], features=("vocabulary",),
                          study_mode="cards", cards="vocabulary")
        workspace = replace(self.workspace, subject_profiles={"lesson": profile})
        stage_file = next(workspace.initial_stage.glob(f"plan--{self.fixture.s_id}--*.json"))
        stage = json.loads(stage_file.read_text(encoding="utf-8"))
        add_other_point(self.root)
        other = "lesson.chapter.other"
        stage["phases"][0]["content"][1]["knowledge_point_ids"] = [other]
        stage_file.write_text(json.dumps(stage, ensure_ascii=False), encoding="utf-8")
        before = daily_input_data(workspace, DAY)["stage_items"]
        seq = self.fixture.plan["learning_days"]
        task = {**card_lesson_task(), "slider_seq": seq, "stage_item_index": 1}
        with self.assertRaisesRegex(ContractError, "differs from the slider block"):
            submit_one(workspace, DAY, {**task, "stage_item_index": 0})
        with self.assertRaisesRegex(ContractError, "knowledge point outside stage scope"):
            submit_one(workspace, DAY, {**task, "knowledge_point_ids": [other]})
        submit_one(workspace, DAY, task)
        after = daily_input_data(workspace, DAY + timedelta(days=1))["stage_items"]
        self.assertEqual(after[0]["remaining_quantity"], before[0]["remaining_quantity"])
        self.assertEqual(after[1]["remaining_quantity"], before[1]["remaining_quantity"] - 1)

    def test_plan_is_read_once_for_several_tasks_of_one_proposal(self):
        import ky.daily_learning_content.validation as validation

        package = build_daily_input(self.workspace, DAY)
        tasks = [self._slider_task(seq=0), self._slider_task(seq=1)]
        path = write_proposal(self.workspace, package, tasks)
        with patch.object(validation, "load_slider_plan",
                          wraps=validation.load_slider_plan) as reads:
            submit_daily_content(self.workspace, path)
        self.assertEqual(reads.call_count, 1)

    def test_seq_outside_the_subject_blocks_is_rejected(self):
        blocks = self.fixture.plan["subjects"][0]["blocks"]
        with self.assertRaises(ContractError) as caught:
            submit_one(self.workspace, DAY, self._slider_task(seq=len(blocks)))
        self.assertEqual(caught.exception.path, "tasks[0].slider_seq")
        self.assertIsNone(load_daily_content(self.workspace, DAY))

    def test_seq_must_be_a_non_negative_integer(self):
        for value in (-1, True, "0", 1.0):
            with self.subTest(value=value):
                with self.assertRaises(ContractError) as caught:
                    submit_one(self.workspace, DAY, self._slider_task(seq=value))
                self.assertEqual(caught.exception.path, "tasks[0].slider_seq")

    def test_stage_item_index_must_match_the_block(self):
        learning_days = self.fixture.plan["learning_days"]
        with self.assertRaises(ContractError) as caught:
            submit_one(self.workspace, DAY, self._slider_task(seq=learning_days, item=0))
        self.assertEqual(caught.exception.path, "tasks[0].stage_item_index")
        self.assertIsNone(load_daily_content(self.workspace, DAY))

    def test_stage_without_a_plan_rejects_the_key(self):
        for registered, save_plan in ((False, False), (True, False)):
            with self.subTest(registered=registered):
                with tempfile.TemporaryDirectory() as directory:
                    fixture = SliderFixture(Path(directory), registered=registered,
                                            save_plan=save_plan)
                    with self.assertRaisesRegex(ContractError, "no slider plan") as caught:
                        submit_one(fixture.workspace, DAY, self._slider_task())
                    self.assertEqual(caught.exception.path, "tasks[0].slider_seq")
                    self.assertIsNone(load_daily_content(fixture.workspace, DAY))

    def test_reissue_must_copy_the_source_seq(self):
        submit_one(self.workspace, DAY, self._slider_task())
        source = self._slider_task()
        same = reissue_task(source, source_date=DAY)
        saved = submit_one(self.workspace, DAY + timedelta(days=1), same)
        self.assertEqual(saved["tasks"][0]["slider_seq"], 0)
        for label, value in (("other value", 1), ("missing", None)):
            with self.subTest(label=label):
                task = reissue_task(source, source_date=DAY)
                if value is None:
                    del task["slider_seq"]
                else:
                    task["slider_seq"] = value
                with self.assertRaisesRegex(ContractError, "reissue task differs") as caught:
                    submit_one(self.workspace, DAY + timedelta(days=2), task)
                self.assertTrue(caught.exception.path.endswith("slider_seq"))

    def test_reissue_of_a_source_without_seq_must_not_add_one(self):
        write_content(self.workspace, DAY, stage_key=self.fixture.stage_key,
                      task=lesson_task())
        task = reissue_task(lesson_task(), source_date=DAY)
        task["slider_seq"] = 0
        with self.assertRaisesRegex(ContractError, "reissue task differs") as caught:
            submit_one(self.workspace, DAY + timedelta(days=1), task)
        self.assertTrue(caught.exception.path.endswith("slider_seq"))

    def test_supplement_must_not_carry_seq(self):
        submit_one(self.workspace, DAY, self._slider_task())
        task = supplement_task(lesson_task(), source_date=DAY)
        task["slider_seq"] = 0
        with self.assertRaisesRegex(ContractError, "must not carry slider_seq") as caught:
            submit_one(self.workspace, DAY + timedelta(days=1), task)
        self.assertEqual(caught.exception.path, "tasks[0].slider_seq")


def load_m36_at(case, revision: str):
    """Import ``ky/daily_learning_content`` as committed at ``revision`` (AGENTS.md 12a)."""
    source = "ky/daily_learning_content"
    listing = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", revision, source + "/"],
        cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    directory = Path(tempfile.mkdtemp())
    case.addCleanup(shutil.rmtree, directory, True)
    for name in listing:
        if name.endswith(".py"):
            target = directory / Path(name).relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(subprocess.run(
                ["git", "show", f"{revision}:{name}"],
                cwd=ROOT, capture_output=True, check=True).stdout)
    alias = f"baseline_m36_{revision[:7]}"
    spec = importlib.util.spec_from_file_location(
        alias, directory / "__init__.py", submodule_search_locations=[str(directory)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    case.addCleanup(_forget_module, alias)
    case.enterContext(legacy_storage_imports(ROOT))
    with moved_names():
        spec.loader.exec_module(module)
    return module


def tree_bytes(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*")) if path.is_file()}


class SliderSeqBaselineTests(unittest.TestCase):
    """Tasks without slider_seq behave exactly like commit c9b3021 (AGENTS.md 12a)."""

    def setUp(self):
        self.baseline = load_m36_at(self, SLIDER_SEQ_BASELINE)

    def _ports(self, package_name: str):
        package = sys.modules[package_name]
        return SimpleNamespace(
            build=package.build_daily_input, submit=package.submit_daily_content,
            build_revision=package.build_daily_revision_input,
            submit_revision=package.submit_daily_revision,
            load=package.load_daily_content,
            input_module=sys.modules[package_name + ".input"],
            revision_module=sys.modules[package_name + ".revision"])

    def _run(self, ports, workspace, root, act):
        ids = itertools.count(1)
        with patch.object(ports.input_module, "uuid4", lambda: UUID(int=next(ids))), \
                patch.object(ports.revision_module, "uuid4", lambda: UUID(int=next(ids))):
            try:
                value = act(ports, workspace)
            except ContractError as error:
                value = ("ContractError", error.message, error.path)
        return value, tree_bytes(root)

    def _restore(self, root: Path, backup: Path) -> None:
        for child in root.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        shutil.copytree(backup, root, dirs_exist_ok=True)

    def _compare(self, root: Path, workspace, act) -> None:
        freeze_mtimes(root)
        backup = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, backup, True)
        shutil.copytree(root, backup / "tree")
        before = tree_bytes(root)
        # Keep the archived input on the combined view it originally consumed.
        with patch("ky.today.load_today", load_learning_view):
            old = self._run(self._ports(self.baseline.__name__), workspace, root, act)
        self._restore(root, backup / "tree")
        self.assertEqual(tree_bytes(root), before, "the restore must be exact")
        new = self._run(self._ports("ky.daily_learning_content"), workspace, root, act)
        self.assertEqual(repr(new[0]), repr(old[0]), "return value differs")
        self.assertEqual(sorted(new[1]), sorted(old[1]), "the set of files differs")
        for name in sorted(old[1]):
            self.assertEqual(new[1][name], old[1][name], f"bytes differ: {name}")
        self.assertGreater(len(old[1]), len(before), "the scenario must write files")

    def _write(self, workspace, package, tasks, **extra):
        kind = extra.pop("kind", "daily_learning_content_proposal")
        raw = {"schema_version": 1, "kind": kind, "input_id": package["input_id"],
               "date": package["date"], **extra, "tasks": tasks}
        name = ("revision-proposal--" + package["input_id"] + ".json"
                if "base_revision" in extra else "proposal.json")
        target = workspace.staging / "daily_learning_content" / name
        target.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        return target

    def _scenario(self, ports, workspace):
        """Submit, reissue, a rejected task, supplement, revise, then read every day back."""
        results = []
        first = ports.build(workspace, DAY)
        results.append(ports.submit(workspace, self._write(workspace, first, [lesson_task()])))
        second = ports.build(workspace, DAY + timedelta(days=1))
        results.append(ports.submit(workspace, self._write(
            workspace, second, [reissue_task(lesson_task(), source_date=DAY)])))
        third = ports.build(workspace, DAY + timedelta(days=2))
        bad = {**lesson_task(), "knowledge_point_ids": ["unknown"]}
        try:
            ports.submit(workspace, self._write(workspace, third, [bad]))
        except ContractError as error:
            results.append((error.message, error.path))
        results.append(ports.submit(workspace, self._write(
            workspace, third, [supplement_task(lesson_task(), source_date=DAY)])))
        revision = ports.build_revision(workspace, DAY)
        results.append(ports.submit_revision(workspace, self._write(
            workspace, revision, [{**lesson_task(), "title": "修订后"}],
            kind="daily_learning_revision_proposal", base_revision=0), confirmed=True))
        results.extend(ports.load(workspace, DAY + timedelta(days=offset))
                       for offset in range(3))
        return results

    def test_baseline_is_the_old_implementation(self):
        self.assertEqual(len(SLIDER_SEQ_BASELINE), 40)
        source = Path(sys.modules[self.baseline.__name__ + ".validation"].__file__)
        text_of_old = source.read_text(encoding="utf-8")
        self.assertNotIn("slider_seq", text_of_old)
        self.assertNotIn("slider_stage", text_of_old)

    def test_without_the_key_a_stage_without_plans_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = daily_workspace(root)
            self._compare(root, workspace, self._scenario)

    def test_without_the_key_a_slider_stage_is_byte_identical_and_never_reads_m54(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = SliderFixture(Path(directory))
            with patch("ky.daily_learning_content.validation.load_slider_plan",
                       side_effect=AssertionError("M54 must not be read")):
                self._compare(fixture.root, fixture.workspace, self._scenario)


LESSON_BLOCKS_BASELINE = "8fa0d9b95457bc472d84dd82fd50f8a5e0c9b365"


class LessonBlocksBaselineTests(unittest.TestCase):
    def test_unregistered_library_matches_p1_bytes(self):
        old = load_m36_at(self, P2_BASELINE)
        source = Path(sys.modules[old.__name__ + ".input"].__file__).read_text(encoding="utf-8")
        self.assertIn("load_stage_lesson_layouts(workspace, key)", source)
        self.assertNotIn("needs_freeze", source)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = daily_workspace(root)
            before = tree_bytes(root)
            with patch("ky.today.load_today", load_learning_view):
                expected = self._publish_bytes(old, workspace)
            self.assertEqual(tree_bytes(root), before)
            self.assertEqual(self._publish_bytes(sys.modules["ky.daily_learning_content"],
                                                 workspace), expected)

    def test_without_a_snapshot_legacy_input_and_record_bytes_match_8fa0d9b(self):
        old = load_m36_at(self, LESSON_BLOCKS_BASELINE)
        old_validation = sys.modules[old.__name__ + ".validation"]
        self.assertNotIn("lesson_blocks", Path(old_validation.__file__).read_text(encoding="utf-8"))
        self.assertIn("slider_seq", old_validation.OPTIONAL_TASK_FIELDS)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = daily_workspace(root)
            fixture = tree_bytes(root)
            for register in (False, True):
                with self.subTest(register=register):
                    candidate = replace(workspace, stage_lesson_layouts=root / "layouts"
                                        if register else None)
                    with patch("ky.today.load_today", load_learning_view):
                        old_bytes = self._publish_bytes(old, candidate)
                    self.assertEqual(tree_bytes(root), fixture)
                    new_bytes = self._publish_bytes(sys.modules["ky.daily_learning_content"],
                                                    candidate)
                    self.assertEqual(new_bytes, old_bytes)

    def _publish_bytes(self, module, workspace):
        with patch.object(sys.modules[module.__name__ + ".input"], "uuid4",
                          return_value=UUID(hex=M36_BASELINE_INPUT_ID)):
            package = module.build_daily_input(workspace, DAY)
        proposal = write_proposal(workspace, package, [lesson_task()])
        module.submit_daily_content(workspace, proposal)
        staged = Path(package["path"])
        saved = workspace.daily_learning_content / f"{DAY.isoformat()}.json"
        outputs = staged.read_bytes(), saved.read_bytes()
        for path in (proposal, staged, saved):
            path.unlink()
        return outputs


P2_BASELINE = "269091b27db5547df5f23cc8f631e2d299e95a76"


def register_lesson_selection(workspace, selection, *, subject=None):
    subject = workspace.subjects[0] if subject is None else subject
    library_path = workspace.root / "blocks.yaml"
    library_path.write_text(yaml.safe_dump(block_library(), allow_unicode=True), encoding="utf-8")
    return replace(
        workspace, lesson_block_library=library_path,
        stage_lesson_layouts=workspace.root / "layouts",
        subject_profiles={**workspace.subject_profiles,
                          subject: replace(workspace.subject_profiles[subject],
                                           lesson_blocks=tuple(selection))},
    )


def freeze_lesson_selection(workspace, selection, *, day=DAY):
    workspace = register_lesson_selection(workspace, selection)
    key = daily_input_data(workspace, day)["stage_key"]
    return workspace, freeze_stage_lesson_layouts(workspace, key, resolve_lesson_layouts(workspace))


def block_lesson_task(selection):
    task = lesson_task()
    del task["body"]
    payloads = {"observe": {"markdown": "观察一个新例子。"},
                "practice": {"markdown": "先独立作答\n### 答案与解析\n这是解析。"}}
    if "words" in selection:
        cards = card_lesson_task()
        task["vocabulary_words"] = cards["vocabulary_words"]
        payloads["words"] = {"cards": cards["vocabulary_cards"]}
    if "concepts" in selection:
        payloads["concepts"] = {"cards": [CONCEPT_CARD.copy()]}
    task["lesson_blocks"] = {
        "schema_version": 1,
        "entries": [{"id": name, "payload": payloads[name]} for name in selection],
    }
    return task


class ModularLessonTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = vocabulary_lesson_workspace(Path(temporary.name))

    def test_save_concept_block_without_top_level_word_list(self):
        selection = ["observe", "concepts"]
        workspace, _ = freeze_lesson_selection(self.workspace, selection)
        saved = submit_one(workspace, DAY, block_lesson_task(selection))
        self.assertEqual(load_daily_content(workspace, DAY), saved)
        (task,) = saved["tasks"]
        self.assertNotIn("vocabulary_words", task)
        entry = task["lesson_blocks"]["entries"][-1]
        self.assertEqual(entry["card_format"], "concept_v1")
        self.assertEqual(entry["payload"]["cards"], [CONCEPT_CARD])

    def test_concept_block_rejects_top_level_word_list(self):
        selection = ["concepts"]
        workspace, _ = freeze_lesson_selection(self.workspace, selection)
        task = {**block_lesson_task(selection), "vocabulary_words": ["example"]}
        with self.assertRaises(ContractError) as ctx:
            submit_one(workspace, DAY, task)
        self.assertTrue(ctx.exception.path.endswith(".vocabulary_words"), str(ctx.exception))

    def test_submit_and_read_back_each_layout(self):
        for selection in (["observe"], ["words"], ["observe", "words", "practice"]):
            with self.subTest(selection=selection), tempfile.TemporaryDirectory() as directory:
                workspace = vocabulary_lesson_workspace(Path(directory))
                workspace, snapshot = freeze_lesson_selection(workspace, selection)
                package = build_daily_input(workspace, DAY)
                self.assertEqual(package["context"]["lesson_layouts"], snapshot["subjects"])
                task = block_lesson_task(selection)
                path = write_proposal(workspace, package, [task])
                result = submit_daily_content(workspace, path)
                self.assertEqual(submit_daily_content(workspace, path), result)
                self.assertEqual(load_daily_content(workspace, DAY), result)
                (saved,) = result["tasks"]
                self.assertNotIn("body", saved)
                self.assertNotIn("vocabulary_cards", saved)
                entries = saved["lesson_blocks"]["entries"]
                self.assertEqual([entry["id"] for entry in entries], selection)
                for entry, definition, proposal_row in zip(
                    entries, snapshot["subjects"][task["subject_id"]],
                    task["lesson_blocks"]["entries"], strict=True,
                ):
                    keys = {"id", "title", "kind", "display"}
                    keys.update({"checks"} if entry["kind"] == "markdown"
                                else {"card_type", "card_format"})
                    self.assertEqual(entry, {**{key: definition[key] for key in keys},
                                             "payload": proposal_row["payload"]})

    def test_reject_proposals_that_do_not_match_the_snapshot(self):
        selection = ["observe", "words", "practice"]
        workspace, _ = freeze_lesson_selection(self.workspace, selection)
        package = build_daily_input(workspace, DAY)
        mutations = (
            ("missing block", lambda task, rows: rows.pop(), ".entries[2]"),
            ("extra block", lambda task, rows: rows.append(rows[0]), ".entries[3]"),
            ("reordered", lambda task, rows: rows.reverse(), ".entries[0]"),
            ("title override", lambda task, rows: rows[0].update(title="自定"), ".entries[0]"),
            ("rule override", lambda task, rows: rows[-1].update(checks=[]), ".entries[2]"),
            ("missing heading", lambda task, rows: rows[-1]["payload"].update(
                markdown="先独立作答，然后读解析。"), ".entries[2].payload.markdown"),
            ("wrong words", lambda task, rows: task.update(vocabulary_words=["different"]), ""),
            ("with body", lambda task, rows: task.update(body=BODY), ""),
        )
        for name, mutate, suffix in mutations:
            with self.subTest(name=name):
                task = block_lesson_task(selection)
                mutate(task, task["lesson_blocks"]["entries"])
                path = write_proposal(workspace, package, [task])
                with self.assertRaises(ContractError) as caught:
                    submit_daily_content(workspace, path)
                self.assertTrue(caught.exception.path.startswith("tasks[0].lesson_blocks" + suffix))

    def test_new_blocks_require_a_frozen_layout(self):
        package = build_daily_input(self.workspace, DAY)
        self.assertNotIn("lesson_layouts", package["context"])
        path = write_proposal(self.workspace, package, [block_lesson_task(["observe"])])
        with self.assertRaisesRegex(ContractError, "no frozen lesson block layout"):
            submit_daily_content(self.workspace, path)

    def test_saved_content_does_not_read_current_library_or_snapshot(self):
        workspace, _ = freeze_lesson_selection(self.workspace, ["observe"])
        saved = submit_one(workspace, DAY, block_lesson_task(["observe"]))
        library = block_library()
        del library["blocks"]["observe"]
        library["default_layout"] = ["practice"]
        workspace.lesson_block_library.write_text(yaml.safe_dump(library), encoding="utf-8")
        self.assertEqual(load_daily_content(workspace, DAY), saved)
        for snapshot in workspace.stage_lesson_layouts.glob("*.json"):
            snapshot.unlink()
        self.assertEqual(load_daily_content(workspace, DAY), saved)

    def test_reissue_copies_saved_blocks_without_a_snapshot(self):
        workspace, _ = freeze_lesson_selection(self.workspace, ["observe"])
        task = block_lesson_task(["observe"])
        (source,) = submit_one(workspace, DAY, task)["tasks"]
        task["lesson_blocks"] = source["lesson_blocks"]
        workspace = replace(workspace, stage_lesson_layouts=None)
        day = DAY + timedelta(days=1)
        changed = reissue_task(task, source_date=DAY)
        changed["lesson_blocks"]["entries"][0]["payload"]["markdown"] += "异"
        with self.assertRaisesRegex(ContractError, "reissue task differs from source"):
            submit_one(workspace, day, changed)
        (saved,) = submit_one(workspace, day, reissue_task(task, source_date=DAY))["tasks"]
        self.assertEqual(saved["lesson_blocks"], source["lesson_blocks"])

    def test_legacy_cannot_switch_format_on_reissue_but_supplement_uses_snapshot(self):
        submit_one(self.workspace, DAY, lesson_task())
        day = DAY + timedelta(days=1)
        workspace, snapshot = freeze_lesson_selection(self.workspace, ["practice"], day=day)
        task = block_lesson_task(["practice"])
        subject = task["subject_id"]
        # Make the reissue proposal structurally valid so it reaches the source-equality check.
        reissue = reissue_task(task, source_date=DAY)
        reissue["lesson_blocks"] = fill_blocks(task["lesson_blocks"]["entries"],
                                               snapshot["subjects"][subject], "lesson_blocks")
        with self.assertRaisesRegex(ContractError, "reissue task differs from source"):
            submit_one(workspace, day, reissue)
        (saved,) = submit_one(workspace, day, supplement_task(task, source_date=DAY))["tasks"]
        (entry,) = saved["lesson_blocks"]["entries"]
        self.assertEqual(entry["checks"], snapshot["subjects"][subject][0]["checks"])


class ProductionLayoutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = vocabulary_lesson_workspace(Path(temporary.name))
        self.day_two = DAY + timedelta(days=1)

    def _plan(self):
        return self.workspace.diagnostics / "plan.yaml"

    def _put_plan(self, path, plan):
        path.write_text(yaml.safe_dump(plan, allow_unicode=True), encoding="utf-8")

    def _edit_library(self, workspace):
        library = block_library()
        library["blocks"]["observe"]["writing_instructions"] = "观察另一个例子。"
        self._put_plan(workspace.lesson_block_library, library)

    def test_first_input_freezes_but_read_only_does_not_and_new_phase_reselects(self):
        plan = yaml.safe_load(self._plan().read_text(encoding="utf-8"))
        first, = plan["phases"]
        second = {**first, "index": 1, "start": self.day_two.isoformat()}
        first["end_exclusive"] = self.day_two.isoformat()
        plan["phases"].append(second)
        self._put_plan(self._plan(), plan)
        workspace = register_lesson_selection(self.workspace, ["observe"])
        context = daily_input_data(workspace, DAY)
        self.assertIsNone(load_stage_lesson_layouts(workspace, context["stage_key"]))
        package = build_daily_input(workspace, DAY)
        self.assertEqual(package["context"], context)
        self.assertEqual(load_stage_lesson_layouts(workspace, context["stage_key"])["subjects"],
                         context["lesson_layouts"])
        self._edit_library(workspace)
        proposal = write_proposal(workspace, package, [block_lesson_task(["observe"])])
        submit_daily_content(workspace, proposal)
        self.assertEqual(daily_input_data(workspace, DAY)["lesson_layouts"],
                         context["lesson_layouts"])
        next_context = build_daily_input(workspace, self.day_two)["context"]
        self.assertNotEqual(next_context["stage_key"], context["stage_key"])
        self.assertEqual(next_context["lesson_layouts"], resolve_lesson_layouts(workspace))
        self.assertNotEqual(next_context["lesson_layouts"], context["lesson_layouts"])

    def test_existing_legacy_lesson_prevents_freeze_even_for_same_day_revision_input(self):
        saved = submit_one(self.workspace, DAY, lesson_task())
        workspace = register_lesson_selection(self.workspace, ["observe"])
        self.assertNotIn("lesson_layouts", build_daily_revision_input(workspace, DAY)["context"])
        self.assertNotIn("lesson_layouts", build_daily_input(workspace, self.day_two)["context"])
        self.assertIsNone(load_stage_lesson_layouts(workspace, saved["stage_key"]))

    def _move_to_revision_two(self):
        plan = yaml.safe_load(self._plan().read_text(encoding="utf-8"))
        self._put_plan(self._plan().with_name("second.yaml"), {**plan, "stage_plan_revision": 2})
        path = self._plan().with_name("active_stage_plans.yaml")
        active = yaml.safe_load(path.read_text(encoding="utf-8"))
        active["history"].append({"path": "second.yaml", "revision": 2,
                                  "effective_from": DAY.isoformat()})
        self._put_plan(path, active)

    def test_revision_input_inherits_previous_stage_format(self):
        for frozen in (False, True):
            with self.subTest(frozen=frozen), tempfile.TemporaryDirectory() as directory:
                self.workspace = vocabulary_lesson_workspace(Path(directory))
                workspace = register_lesson_selection(self.workspace, ["observe"])
                producer = workspace if frozen else self.workspace
                task = block_lesson_task(["observe"]) if frozen else lesson_task()
                saved = submit_one(producer, DAY, task)
                previous = load_stage_lesson_layouts(workspace, saved["stage_key"])
                self._edit_library(workspace)
                self._move_to_revision_two()
                context = build_daily_revision_input(workspace, DAY)["context"]
                self.assertNotEqual(context["stage_key"], saved["stage_key"])
                current = load_stage_lesson_layouts(workspace, context["stage_key"])
                if frozen:
                    self.assertEqual(context["lesson_layouts"], previous["subjects"])
                    self.assertEqual(current["subjects"], previous["subjects"])
                else:
                    self.assertNotIn("lesson_layouts", context)
                    self.assertIsNone(current)

    def test_block_cards_and_legacy_cards_have_identical_history_summaries(self):
        saved = []
        for modular in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                workspace = vocabulary_lesson_workspace(Path(directory))
                task = card_lesson_task()
                if modular:
                    workspace = register_lesson_selection(workspace, ["words"])
                    task = block_lesson_task(["words"])
                submit_one(workspace, DAY, task)
                saved.append(daily_input_data(workspace, self.day_two)["previous_contents"])
        self.assertEqual(saved[0], saved[1])
        (entry,) = saved[1]
        (task,) = entry["tasks"]
        self.assertEqual(task["vocabulary_cards"], card_lesson_task()["vocabulary_cards"])

    def test_concept_cards_are_not_in_vocabulary_history_summary(self):
        selection = ["observe", "concepts"]
        workspace = register_lesson_selection(self.workspace, selection)
        submit_one(workspace, DAY, block_lesson_task(selection))
        package = build_daily_input(workspace, self.day_two)
        (entry,) = package["context"]["previous_contents"]
        (task,) = entry["tasks"]
        self.assertNotIn("vocabulary_cards", task)
