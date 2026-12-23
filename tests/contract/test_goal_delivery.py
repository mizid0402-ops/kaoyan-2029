"""goal_delivery contract tests (contracts/goal_delivery.md).

Public entry point: GoalDeliveryTests. All inputs are synthetic and temporary.
"""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import date, timedelta
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from ky.__main__ import main
from ky.goal_daily import DeadlinePacing, build_day_plan, day_plan_to_mapping
from ky.goal_delivery import (
    build_draft_payload, build_draft_spec, commit_month_decision, deliver_day, init_subject_stage,
    load_channel_candidates, load_response_file, prepare_draft_pack, read_daily_sheet,
    render_daily_markdown, render_response_template, resume_delivery, run_or_collect_draft,
    submit_response, validate_draft_reply,
)
from ky.goal_store import (
    StageDecisionEvent, load_subject_state, prepare_stage_decision, resume_goal_unit,
)
from ky.learner_profile import load_step_evidence, record_step_attempts
from ky.models import ContractError, ReviewItem, ReviewSchedule, load_yaml_text
from ky.requirement_graph import Edge, Requirement, RequirementGraph, Solution, Target, TargetSource
from ky.stage_ladder import RepresentativeQuestion, StageDefinition, StageLadder, StageStep
from ky.step_evidence import load_log
from ky.storage.review_shards import ReviewShardStore
from ky.training_selection import DiagnosticProbe
from ky.unit_landing import FileTarget, LandingConflict
from ky.vocabulary_review import confirm_batch
from ky.workspace import WORKSPACE_FILENAME, load_workspace


SUBJECT = "synthetic"
DAY = date.fromisoformat("2000-01-02")


def _graph():
    actions = {
        "block": "由地址和块大小求主存块号",
        "line": "由块号和行数求缓存行号",
        "conflict": "判断两个地址是否映射到同一行",
        "unchecked": "解释未核实目标题",
    }
    requirements = tuple(Requirement(
        f"r.{name}", f"{SUBJECT}.{name}", action, "容量和地址已给出", "none",
        "数值和依据均正确", (),
    ) for name, action in actions.items())
    targets = tuple(Target(
        f"t.{name}", TargetSource("synthetic-cache-question", index + 1), "求解", verification,
        (Solution("main", tuple(Edge(identifier, "需要此步骤") for identifier in identifiers)),),
    ) for index, (name, verification, identifiers) in enumerate((
        ("checked", "checked", ("r.block", "r.line", "r.conflict")),
        ("unchecked", "unchecked", ("r.unchecked",)),
    )))
    return RequirementGraph(1, "requirement_graph", SUBJECT, "cache-graph", 1,
                            requirements, targets)


def _ladder(graph):
    steps = tuple(StageStep(
        req.id, (RepresentativeQuestion(
            "t.unchecked" if req.id == "r.unchecked" else "t.checked", "main",
        ),),
    ) for req in graph.requirements)
    stage = StageDefinition("current", "基础台阶", "foundational", None, None, steps)
    return StageLadder(1, "stage_ladder", graph.subject_id, graph.graph_id, graph.revision,
                       "cache-ladder", 1, (stage,))


def _write_yaml(path, value):
    path.write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _reply(plan):
    rows = []
    for item in plan.training_items:
        row = {
            "requirement_id": item.requirement_id,
            "lesson_blocks": [
                {"id": "concept", "content": "缓存行是缓存中存放一个主存块的位置。"},
                {"id": "principle", "content": "先整除求块号，再对行数取模求行号。"},
                {"id": "worked_example", "content": "地址 36、块大小 4、行数 8：36 // 4 = 9，"
                 "9 % 8 = 1，因此映射到第 1 行（从 0 计数）。"},
                {"id": "transfer_and_pitfalls", "content": "改变行数会改变映射，勿将字节地址当块号。"},
            ],
            "variant_id": f"fresh-{item.requirement_id}",
            "prompt": "块大小改变后重新计算映射行号。", "pass_criterion": "行号和推导过程正确。",
        }
        if item.practice_spec.mode == "diagnostic_split":
            row["probe_prompts"] = [{"requirement_id": probe.requirement_id, "prompt": "说明依据。"}
                                    for probe in item.practice_spec.probes]
        rows.append(row)
    return {"plan_id": plan.plan_id, "items": rows}


def _cli(arguments):
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["goal-delivery", *arguments])
    return code, out.getvalue(), err.getvalue()


class GoalDeliveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = self.root / "store"
        self.graph = _graph()
        self.ladder = _ladder(self.graph)
        init = StageDecisionEvent(
            1, "stage_decision", "a-init", SUBJECT, self.graph.graph_id, self.graph.revision,
            self.ladder.ladder_id, self.ladder.revision, DAY, "init", None, "current",
            None, None, (), "合成初始状态",
        )
        repair = replace(
            init, decision_id="b-repair", decision_kind="remediate", from_stage_id="current",
            recommended_stage_id="current", recommended_decision="remediate",
            remediation_requirement_ids=("r.line",),
        )
        for event in (init, repair):
            unit = prepare_stage_decision(self.store, event, graph=self.graph, ladder=self.ladder)
            resume_goal_unit(self.store, unit)
        state = load_subject_state(self.store, subject_id=SUBJECT,
                                   graph=self.graph, ladder=self.ladder)
        self.plan = build_day_plan(
            self.graph, self.ladder, state.evidence_log, state.current_stage_id,
            as_of=DAY, available_minutes=60,
            remediation_requirement_ids=state.active_remediation_ids,
        )

    def cli_files(self):
        _write_yaml(self.root / "tree.yaml", [{
            "knowledge_point_id": req.knowledge_point_id, "title": req.action,
            "status": "raw", "source_kind": "manual", "scope": "item",
            "sources": [{"path": "fixture.txt", "sha256": "0" * 64, "locator": {"line": 1}}],
        } for req in self.graph.requirements])
        _write_yaml(self.root / "graph.yaml", asdict(self.graph))
        _write_yaml(self.root / "ladder.yaml", asdict(self.ladder))
        _write_yaml(self.root / WORKSPACE_FILENAME, {
            "schema_version": 2,
            "subjects": {SUBJECT: {"name": "Synthetic", "tree_grammar": "flat"}},
            "reference": {"knowledge_trees": {SUBJECT: "tree.yaml"}, "exam_indexes": {},
                          "topic_weights": "weights.json", "vocabulary_db": "cards.sqlite",
                          "ledger": "ledger.yaml"},
            "materials": {"raw_root": "raw"}, "state": {"review_queue": "queue", "plans": "plans"},
            "staging": "staging", "projection": "projection.sqlite",
        })
        return ["plan", "--store-root", str(self.store), "--subject", SUBJECT,
                "--graph", str(self.root / "graph.yaml"),
                "--ladder", str(self.root / "ladder.yaml"), "--as-of", DAY.isoformat(),
                "--available-minutes", "60", "--workspace", str(self.root / WORKSPACE_FILENAME)]

    def test_delivery_rendering_template_and_idempotence(self):
        result = deliver_day(self.store, self.plan)
        paths = result.paths
        self.assertEqual(json.loads(paths.plan_path.read_text(encoding="utf-8")),
                         day_plan_to_mapping(self.plan))
        sheet = read_daily_sheet(self.store, subject_id=SUBJECT, day=DAY)
        self.assertEqual(sheet, render_daily_markdown(self.plan))
        self.assertNotIn("## 截止日与进度控速", sheet)
        self.assertIn("被核实门禁排除的未核实目标", sheet)
        self.assertIn("t.unchecked", sheet)
        self.assertIn("待起草 / 手填", sheet)
        self.assertLess(sheet.index("### r.line"), sheet.index("### r.block"))
        for channel in self.plan.channels:
            self.assertIn(channel.channel, sheet)
        template = load_yaml_text(paths.template_path.read_text(encoding="utf-8"),
                                  source="template")
        self.assertEqual(template["kind"], "goal_response")
        self.assertEqual(template["response_id"], f"resp-{DAY.isoformat()}")
        self.assertEqual(template["graph_revision"], self.plan.graph_revision)
        self.assertEqual(len(template["attempts"]), len(self.plan.training_items))
        for row, item in zip(template["attempts"], self.plan.training_items, strict=True):
            self.assertEqual(row["requirement_id"], item.requirement_id)
            self.assertEqual(row["date"], DAY.isoformat())
            self.assertEqual(row["variant_relation"],
                             item.practice_spec.pass_gap.required_variant_relation)
            self.assertEqual(row["in_target_context"], item.practice_spec.target_id is not None)
            self.assertEqual(row["outcome"], "<fill: correct|incorrect|stuck>")
            self.assertFalse(row["hints_used"])
        before = {path: path.read_bytes() for path in paths.day_dir.iterdir()}
        self.assertEqual(deliver_day(self.store, self.plan), result)
        self.assertEqual(before, {path: path.read_bytes() for path in paths.day_dir.iterdir()})
        self.assertFalse((self.store / "subjects" / SUBJECT / "evidence.yaml").exists())

    def test_deadline_pacing_rendering_order_and_core_values(self):
        pacing = DeadlinePacing(
            DAY + timedelta(days=5), "hard", 6, 4, 2, 3, 45, 15, 10,
            "explicit", "tight", -5,
        )
        plan = replace(self.plan, deadline_pacing=pacing)
        sheet = render_daily_markdown(plan)
        pacing_heading = "## 截止日与进度控速"
        budget_heading = "## 四通道预算"
        self.assertLess(sheet.index(pacing_heading), sheet.index(budget_heading))
        for value in (
            "截止日 2000-01-07，模式 `hard`", "剩余天数共 6 天，推进 4 天，缓冲 2 天",
            "剩余未过关要求 3 条，共 45 分钟", "今日建议时长 15 分钟，底线时长 10 分钟",
            "预算来源 `explicit`，进度状态 `tight`，缺口/盈余 -5 分钟",
        ):
            self.assertIn(value, sheet)

    def test_deadline_cli_auto_budget_delivers_pacing_sheet(self):
        arguments = self.cli_files()
        index = arguments.index("--available-minutes")
        del arguments[index:index + 2]
        deadline = DAY + timedelta(days=5)
        arguments += ["--deadline", deadline.isoformat(), "--deadline-mode", "soft"]
        code, out, err = _cli(arguments + ["--json"])
        self.assertEqual((code, err), (0, ""))
        result = json.loads(out)
        sheet_path = Path(result["paths"]["sheet_path"])
        self.assertTrue(sheet_path.is_file())
        sheet = sheet_path.read_text(encoding="utf-8")
        self.assertIn("## 截止日与进度控速", sheet)
        self.assertLess(sheet.index("## 截止日与进度控速"), sheet.index("## 四通道预算"))
        self.assertIn(f"截止日 {deadline.isoformat()}，模式 `soft`", sheet)
        self.assertIn("推进 6 天，缓冲 3 天", sheet)
        self.assertIn("当前预算来源 `deadline_auto`", sheet)
        self.assertIn("进度状态 `on_track`", sheet)
        frozen = json.loads(Path(result["paths"]["plan_path"]).read_text(encoding="utf-8"))
        self.assertEqual(frozen["deadline_pacing"]["budget_source"], "deadline_auto")
        self.assertGreaterEqual(frozen["available_minutes"], 1)

    def test_deadline_cli_defaults_pacing_start_and_supports_buffer_override(self):
        # Stage init is on DAY; planning 2 days later with no attempts skips 2 days -> buffer 0.
        base_args = self.cli_files()
        idx = base_args.index("--available-minutes")
        del base_args[idx:idx + 2]
        as_of_idx = base_args.index("--as-of")
        base_args[as_of_idx + 1] = (DAY + timedelta(days=2)).isoformat()
        deadline = DAY + timedelta(days=5)
        code, out, err = _cli(base_args + ["--deadline", deadline.isoformat(), "--json"])
        self.assertEqual((code, err), (0, ""))
        frozen = json.loads(Path(json.loads(out)["paths"]["plan_path"]).read_text(encoding="utf-8"))
        pacing = frozen["deadline_pacing"]
        self.assertEqual((pacing["remaining_total_days"], pacing["remaining_plan_days"],
                          pacing["buffer_days"]), (4, 4, 0))
        # Explicit --buffer-days overrides the deducted buffer on the next day.
        base_args[as_of_idx + 1] = (DAY + timedelta(days=3)).isoformat()
        code2, out2, err2 = _cli(
            base_args + ["--deadline", deadline.isoformat(), "--buffer-days", "1", "--json"],
        )
        self.assertEqual((code2, err2), (0, ""))
        frozen2 = json.loads(
            Path(json.loads(out2)["paths"]["plan_path"]).read_text(encoding="utf-8"),
        )
        pacing2 = frozen2["deadline_pacing"]
        self.assertEqual((pacing2["remaining_total_days"], pacing2["remaining_plan_days"],
                          pacing2["buffer_days"]), (3, 2, 1))

    def test_month_preview_and_confirm_are_idempotent(self):
        decision_dir = self.store / "subjects" / SUBJECT / "decisions"
        before = {path.name for path in decision_dir.glob("*.yaml")}
        preview = commit_month_decision(
            self.store, subject_id=SUBJECT, graph=self.graph, ladder=self.ladder,
            as_of=DAY, decision_id="c-month",
        )
        self.assertIsNone(preview.unit)
        self.assertFalse(preview.committed)
        self.assertEqual(before, {path.name for path in decision_dir.glob("*.yaml")})

        first = commit_month_decision(
            self.store, subject_id=SUBJECT, graph=self.graph, ladder=self.ladder,
            as_of=DAY, decision_id="c-month", confirm=True,
        )
        second = commit_month_decision(
            self.store, subject_id=SUBJECT, graph=self.graph, ladder=self.ladder,
            as_of=DAY, decision_id="c-month", confirm=True,
        )
        self.assertTrue(first.committed)
        self.assertEqual(first.unit, second.unit)

    def test_draft_identity_fields_and_variant_validation(self):
        good = _reply(self.plan)
        self.assertEqual(validate_draft_reply(good, self.plan), [])
        variants = []
        missing = deepcopy(good)
        missing["items"].pop()
        variants.append((missing, "missing_item", "items"))
        extra = deepcopy(good)
        extra["items"].append({**extra["items"][0], "requirement_id": "unknown"})
        extra_path = f"items[{len(good['items'])}].requirement_id"
        variants.append((extra, "extra_item", extra_path))
        duplicate = deepcopy(good)
        duplicate["items"].append(deepcopy(duplicate["items"][0]))
        variants.append((duplicate, "duplicate_item", extra_path))
        variants.append(({**good, "plan_id": "other"}, "plan_id_mismatch", "plan_id"))
        variants.append(({**good, "items": {}}, "not_list", "items"))
        variants.append(([], "not_mapping", "reply"))
        for field in ("requirement_id", "variant_id", "prompt", "pass_criterion"):
            empty = deepcopy(good)
            empty["items"][0][field] = " "
            variants.append((empty, "empty_text", f"items[0].{field}"))
        for reply, code, field in variants:
            with self.subTest(code=code, field=field):
                problems = validate_draft_reply(reply, self.plan)
                self.assertIn((code, field), [(p.code, p.field) for p in problems])
                target = self.root / "invalid-delivery"
                with self.assertRaises(ContractError):
                    deliver_day(target, self.plan, draft=reply)
                self.assertFalse(target.exists())
        item = self.plan.training_items[0]
        spec = replace(item.practice_spec, pass_gap=replace(
            item.practice_spec.pass_gap, avoid_variant_ids=(good["items"][0]["variant_id"],),
        ))
        plan = replace(self.plan, training_items=(replace(item, practice_spec=spec),
                                                  *self.plan.training_items[1:]))
        problems = validate_draft_reply(good, plan)
        self.assertIn(("reused_avoid_variant", "items[0].variant_id"),
                      [(p.code, p.field) for p in problems])

    def test_lesson_blocks_reject_invalid_structure_and_content(self):
        good = _reply(self.plan)
        blocks = good["items"][0]["lesson_blocks"]
        path = "items[0].lesson_blocks"
        cases = (
            (None, "not_list", path),
            ({}, "not_list", path),
            (blocks[:-1], "lesson_block_order", path),
            ([*blocks, blocks[0]], "lesson_block_order", path),
            ([blocks[1], blocks[0], *blocks[2:]], "lesson_block_order", path),
            ([{**blocks[0], "id": "unknown"}, *blocks[1:]], "lesson_block_order", path),
            ([blocks[0], {**blocks[1], "content": " \n\t"}, *blocks[2:]],
             "empty_text", f"{path}[1].content"),
            ([{**blocks[0], "extra": "unknown"}, *blocks[1:]],
             "unknown_key", f"{path}[0].extra"),
            ([None, *blocks[1:]], "not_mapping", f"{path}[0]"),
            ([{"id": "concept"}, *blocks[1:]], "empty_text", f"{path}[0].content"),
            ([{"content": "text"}, *blocks[1:]], "empty_text", f"{path}[0].id"),
        )
        missing = deepcopy(good)
        del missing["items"][0]["lesson_blocks"]
        self.assertIn(("not_list", path), [(p.code, p.field)
                                          for p in validate_draft_reply(missing, self.plan)])
        for value, code, field in cases:
            with self.subTest(code=code, field=field):
                reply = deepcopy(good)
                reply["items"][0]["lesson_blocks"] = value
                self.assertIn((code, field), [(p.code, p.field)
                                             for p in validate_draft_reply(reply, self.plan)])
                with self.assertRaises(ContractError):
                    render_daily_markdown(self.plan, draft=reply)

    def test_lesson_blocks_render_in_fixed_order(self):
        plan = replace(self.plan, training_items=self.plan.training_items[:1])
        reply = _reply(plan)
        sheet = render_daily_markdown(plan, draft=reply)
        titles = ("概念与直觉", "核心原理与步骤", "示范例题", "延伸视角与易错点")
        positions = []
        for title, block in zip(titles, reply["items"][0]["lesson_blocks"], strict=True):
            section = f"#### {title}\n\n{block['content']}"
            self.assertIn(section, sheet)
            positions.append(sheet.index(section))
        positions.extend(sheet.index(f"#### {field}")
                         for field in ("variant_id", "prompt", "pass_criterion"))
        self.assertEqual(positions, sorted(positions))

    def test_diagnostic_probes_and_accepted_template(self):
        item = self.plan.training_items[0]
        probes = tuple(DiagnosticProbe(
            req.id, req.knowledge_point_id, req.action, req.condition,
            req.pass_anchor, "unlearned", "合成探针",
        ) for req in self.graph.requirements if req.id != item.requirement_id)
        spec = replace(item.practice_spec, mode="diagnostic_split", probes=probes)
        plan = replace(self.plan, training_items=(replace(item, practice_spec=spec),))
        good = _reply(plan)
        self.assertEqual(validate_draft_reply(good, plan), [])
        for probe_prompts in (None, good["items"][0]["probe_prompts"][:-1],
                              [{"requirement_id": p.requirement_id, "prompt": " "}
                               for p in probes]):
            bad = deepcopy(good)
            bad["items"][0]["probe_prompts"] = probe_prompts
            self.assertTrue(all(p.field.startswith("items[0].probe_prompts")
                                for p in validate_draft_reply(bad, plan)))
            self.assertTrue(validate_draft_reply(bad, plan))
        result = deliver_day(self.store, plan, draft=good)
        sheet = result.paths.sheet_path.read_text(encoding="utf-8")
        for probe in probes:
            self.assertIn(probe.requirement_id, sheet)
        self.assertIn("probe_prompts", sheet)
        self.assertEqual(json.loads(result.paths.draft_path.read_text(encoding="utf-8")), good)
        template = load_yaml_text(render_response_template(
            plan, draft=good, response_id="response",
        ))
        self.assertEqual(template["attempts"][0]["variant_id"], good["items"][0]["variant_id"])

    def test_manual_cli_roundtrip_and_rejected_reply(self):
        arguments = self.cli_files() + ["--manual-draft", "--json"]
        with patch("ky.goal_delivery.draft.resolve_executor",
                   side_effect=AssertionError("executor")), \
                patch("ky.goal_delivery.draft.run_pack", side_effect=AssertionError("model")):
            code, out, err = _cli(arguments)
            status = json.loads(out)
            self.assertEqual(code, 2)
            self.assertEqual(status["draft_status"], "awaiting_result")
            self.assertIn("awaiting_result", err)
            sheet = self.store / "subjects" / SUBJECT / "days" / DAY.isoformat() / "sheet.md"
            self.assertFalse(sheet.exists())
            reply_path = Path(status["reply_path"])
            reply_path.parent.mkdir(parents=True)
            reply_path.write_text(json.dumps({"plan_id": "wrong", "items": []}), encoding="utf-8")
            code, out, err = _cli(arguments)
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(out)["draft_status"], "needs_action")
            self.assertIn("plan_id_mismatch", err)
            self.assertFalse(sheet.exists())
            good = _reply(self.plan)
            reply_path.write_text(json.dumps(good, ensure_ascii=False), encoding="utf-8")
            code, out, err = _cli(arguments)
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out)["draft_status"], "accepted")
            content = sheet.read_text(encoding="utf-8")
            for block in good["items"][0]["lesson_blocks"]:
                self.assertIn(block["content"], content)
            self.assertIn(good["items"][0]["prompt"], content)

    def test_draft_payload_stable_pack_and_executor_dispatch(self):
        self.cli_files()
        workspace = load_workspace(self.root / WORKSPACE_FILENAME)
        before = deepcopy(self.plan)
        payload = build_draft_payload(self.plan)
        self.assertEqual(payload["plan_id"], self.plan.plan_id)
        self.assertEqual(payload["training_items"], [{key: row[key] for key in (
            "requirement_id", "knowledge_point_id", "channel", "kind", "estimated_minutes",
            "practice_spec",
        )} for row in day_plan_to_mapping(self.plan)["training_items"]])
        spec = build_draft_spec()
        self.assertEqual(spec.kind, "goal_daily_sheet")
        self.assertEqual(spec.schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        item_schema = spec.schema["properties"]["items"]["items"]
        self.assertEqual(set(item_schema["required"]), {
            "requirement_id", "lesson_blocks", "variant_id", "prompt", "pass_criterion",
        })
        blocks = item_schema["properties"]["lesson_blocks"]
        self.assertEqual((blocks["minItems"], blocks["maxItems"]), (4, 4))
        self.assertIs(blocks["items"], False)
        identifiers = ("concept", "principle", "worked_example", "transfer_and_pitfalls")
        self.assertEqual(len(blocks["prefixItems"]), len(identifiers))
        for index, identifier in enumerate(identifiers):
            with self.subTest(lesson_block=identifier):
                schema = blocks["prefixItems"][index]
                self.assertEqual(schema["type"], "object")
                self.assertEqual(schema["required"], ["id", "content"])
                self.assertIs(schema["additionalProperties"], False)
                self.assertEqual(schema["properties"]["id"], {"const": identifier})
                self.assertEqual(schema["properties"]["content"],
                                 {"type": "string", "minLength": 1})
        example_plan = replace(self.plan, training_items=self.plan.training_items[:1])
        example = deepcopy(spec.example)
        example["plan_id"] = example_plan.plan_id
        example["items"][0]["requirement_id"] = example_plan.training_items[0].requirement_id
        self.assertEqual(validate_draft_reply(example, example_plan), [])
        pack = prepare_draft_pack(workspace, self.plan)
        self.assertEqual(prepare_draft_pack(workspace, self.plan).path, pack.path)
        self.assertEqual(self.plan, before)
        with patch("ky.goal_delivery.draft.resolve_executor") as resolve, \
                patch("ky.goal_delivery.draft.run_pack") as run:
            run_or_collect_draft(workspace, self.plan, pack=pack, executor_override="selected")
            resolve.assert_called_once_with(workspace, "goal_daily_sheet", override="selected")
            self.assertEqual(run.call_args.args, (pack, resolve.return_value))
            self.assertEqual(run.call_args.kwargs["validate"](_reply(self.plan)), [])

    def test_interruption_resume_and_conflict_stop(self):
        original = FileTarget.apply

        def interrupt(target, item):
            if item["target"]["name"].endswith("response_template.yaml"):
                raise OSError("synthetic interruption")
            original(target, item)

        with patch.object(FileTarget, "apply", interrupt), self.assertRaises(OSError):
            deliver_day(self.store, self.plan)
        directory = self.store / "subjects" / SUBJECT / "days" / DAY.isoformat()
        self.assertTrue((directory / "sheet.md").exists())
        self.assertFalse((directory / "response_template.yaml").exists())
        results = resume_delivery(self.store, subject_id=SUBJECT, day=DAY)
        self.assertTrue(all(row.done for row in results))
        (directory / "sheet.md").write_text("external edit", encoding="utf-8")
        with self.assertRaises(LandingConflict):
            resume_delivery(self.store, subject_id=SUBJECT, day=DAY)
        with self.assertRaises(LandingConflict):
            deliver_day(self.store, self.plan)

    def test_dry_run_custom_root_and_pending_conflict(self):
        landing = self.root / "custom-landings"
        result = deliver_day(self.store, self.plan, landing_root=landing, dry_run=True)
        self.assertFalse(result.paths.day_dir.exists())
        results = resume_delivery(self.store, subject_id=SUBJECT, day=DAY,
                                   landing_root=landing, dry_run=True)
        self.assertFalse(any(row.done for row in results))
        self.assertFalse(result.paths.plan_path.exists())
        result.paths.day_dir.mkdir(parents=True)
        result.paths.sheet_path.write_text("external edit", encoding="utf-8")
        with self.assertRaises(LandingConflict):
            resume_delivery(self.store, subject_id=SUBJECT, day=DAY, landing_root=landing)
        self.assertFalse(result.paths.template_path.exists())

    def test_cli_plan_show_resume_help_and_errors(self):
        arguments = self.cli_files()
        code, out, err = _cli(arguments + ["--dry-run", "--json"])
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(json.loads(out)["dry_run"])
        for suffix in ([], ["--json"]):
            code, out, err = _cli(arguments + suffix)
            self.assertEqual((code, err), (0, ""))
            if suffix:
                self.assertEqual(json.loads(out)["draft_status"], "skipped")
            else:
                self.assertIn("任务单", out)
        common = ["--store-root", str(self.store), "--subject", SUBJECT, "--day", DAY.isoformat()]
        for command in ("show", "resume"):
            for suffix in ([], ["--json"]):
                code, out, err = _cli([command, *common, *suffix])
                self.assertEqual((code, err), (0, ""))
                if suffix:
                    json.loads(out)
                else:
                    self.assertTrue(out.strip())
        for command in ([], ["plan"], ["show", *common[:-1], "bad-date"],
                        ["plan", *arguments[1:], "--manual-draft", "--with-draft"]):
            code, _, err = _cli(command)
            self.assertIn(code, (2, 3))
            self.assertTrue(err)
        self.assertEqual(_cli(["plan"])[0], 3)
        missing = ["show", "--store-root", str(self.root / "absent"),
                   "--subject", SUBJECT, "--day", DAY.isoformat()]
        self.assertEqual(_cli(missing)[0], 2)
        for command in ([], ["plan"], ["show"], ["resume"]):
            code, out, err = _cli([*command, "--help"])
            self.assertEqual((code, err), (0, ""))
            self.assertIn("usage:", out)
        with self.assertRaises(ContractError):
            read_daily_sheet(self.root / "missing", subject_id=SUBJECT, day=DAY)

    def test_executor_requires_with_draft_and_stripped_avoid_variant(self):
        arguments = self.cli_files()
        for extra in (["--executor", "selected"], ["--manual-draft", "--executor", "selected"]):
            code, _, err = _cli(arguments + extra)
            self.assertEqual(code, 3)
            self.assertIn("--executor requires --with-draft", err)
        day_dir = self.store / "subjects" / SUBJECT / "days" / DAY.isoformat()
        self.assertFalse(day_dir.exists())
        workspace = load_workspace(self.root / WORKSPACE_FILENAME)
        pack = prepare_draft_pack(workspace, self.plan)
        with self.assertRaises(ContractError) as caught:
            run_or_collect_draft(workspace, self.plan, pack=pack,
                                 executor_override="selected", manual_only=True)
        self.assertEqual(caught.exception.path, "executor_override")
        item = self.plan.training_items[0]
        padded = _reply(self.plan)
        avoided = padded["items"][0]["variant_id"]
        spec = replace(item.practice_spec, pass_gap=replace(
            item.practice_spec.pass_gap, avoid_variant_ids=(avoided,),
        ))
        plan_with_avoid = replace(
            self.plan, training_items=(replace(item, practice_spec=spec), *self.plan.training_items[1:]),
        )
        padded["items"][0]["variant_id"] = f" {avoided} "
        codes = [problem.code for problem in validate_draft_reply(padded, plan_with_avoid)]
        self.assertIn("reused_avoid_variant", codes)

    def response_file(self, plan=None, **changes):
        plan = self.plan if plan is None else plan
        delivery = deliver_day(self.store, plan)
        raw = load_yaml_text(delivery.paths.template_path.read_text(encoding="utf-8"))
        for row in raw["attempts"]:
            row.update(outcome="correct", variant_id=f"variant-{plan.as_of}-{row['id']}")
            row.update(changes)
        path = self.root / "response.yaml"
        _write_yaml(path, raw)
        return path

    def next_plan(self, day):
        state = load_subject_state(self.store, subject_id=SUBJECT,
                                   graph=self.graph, ladder=self.ladder)
        return build_day_plan(
            self.graph, self.ladder, state.evidence_log, state.current_stage_id,
            as_of=day, available_minutes=60,
            remediation_requirement_ids=state.active_remediation_ids,
        )

    def test_response_cache_mapping_complete_loop_and_replay(self):
        # This synthetic cache-mapping graph exercises the 408-style workflow without real data.
        path = self.response_file(in_target_context=False, target_id=None)
        first = load_response_file(path, graph=self.graph)
        day_one = submit_response(self.store, first, graph=self.graph)
        self.assertTrue(day_one.done)
        self.assertTrue(all(row.counted_for_pass for row in day_one.evaluations))
        self.assertEqual(day_one.frontier_verified, ())
        second_plan = self.next_plan(DAY + timedelta(days=1))
        path = self.response_file(second_plan)
        second = load_response_file(path, graph=self.graph)
        self.assertTrue(all(row.in_target_context for row in second.attempts))
        self.assertTrue(all(row.variant_relation == "structurally_distinct"
                            for row in second.attempts))
        evidence = (self.store / "subjects" / SUBJECT / "evidence"
                    / f"{self.graph.graph_id}@r{self.graph.revision}.yaml")
        before = evidence.read_bytes()
        preview = submit_response(self.store, second, graph=self.graph, dry_run=True)
        self.assertFalse(preview.done)
        self.assertEqual(evidence.read_bytes(), before)
        response_path = (self.store / "subjects" / SUBJECT / "days" / second.day.isoformat()
                         / "responses" / f"{second.response_id}.yaml")
        self.assertFalse(response_path.exists())
        day_two = submit_response(self.store, second, graph=self.graph)
        self.assertEqual(preview.evaluations, day_two.evaluations)
        self.assertEqual(preview.frontier_verified, day_two.frontier_verified)
        expected = tuple(req.id for req in self.graph.requirements
                         if req.id in {row.requirement_id for row in first.attempts})
        self.assertEqual(day_two.frontier_verified, expected)
        third_plan = self.next_plan(DAY + timedelta(days=2))
        self.assertFalse(set(expected) & {
            row.requirement_id for row in third_plan.training_items
        })
        before = evidence.read_bytes()
        for receipt, original in ((first, day_one), (second, day_two)):
            self.assertEqual(submit_response(self.store, receipt, graph=self.graph), original)
        self.assertEqual(evidence.read_bytes(), before)
        log = load_log(evidence, graph=self.graph)
        self.assertEqual(tuple(row.id for row in log.attempts),
                         tuple(row.id for row in (*first.attempts, *second.attempts)))

    def test_response_replay_frontier_ignores_later_same_day_failures(self):
        path = self.response_file(in_target_context=False, target_id=None)
        submit_response(self.store, load_response_file(path, graph=self.graph), graph=self.graph)
        plan = self.next_plan(DAY + timedelta(days=1))
        path = self.response_file(plan)
        first = load_response_file(path, graph=self.graph)
        original = submit_response(self.store, first, graph=self.graph)
        requirement = first.attempts[0].requirement_id
        self.assertIn(requirement, original.frontier_verified)
        self.assertEqual(original.frontier_needs_retest, ())

        for outcome in ("incorrect", "stuck"):
            with self.subTest(outcome=outcome):
                failure = replace(
                    first, response_id=f"later-{outcome}",
                    attempts=(replace(
                        first.attempts[0], id=f"later-{outcome}", outcome=outcome,
                        variant_id=f"later-variant-{outcome}",
                    ),),
                )
                later = submit_response(self.store, failure, graph=self.graph)
                self.assertNotIn(requirement, later.frontier_verified)
                self.assertNotEqual(later.frontier_verified, original.frontier_verified)
                replay = submit_response(self.store, first, graph=self.graph)
                self.assertEqual(replay.evaluations, original.evaluations)
                self.assertEqual(replay.frontier_verified, original.frontier_verified)
                self.assertEqual(
                    replay.frontier_needs_retest, original.frontier_needs_retest,
                )

    def test_response_nonqualifying_evidence_and_retest(self):
        path = self.response_file()
        raw = load_yaml_text(path.read_text(encoding="utf-8"))
        seed = raw["attempts"][0]
        cases = (
            ({"hints_used": True}, "hints_used"),
            ({"evidence_source": "self_report"}, "self_report"),
            ({"evidence_source": "published"}, "published"),
            ({"evidence_source": "assumed"}, "assumed"),
            ({"evidence_source": "target_final_only"}, "target_final_only"),
            ({"variant_relation": "numeric_only"}, "numeric_only"),
        )
        raw["attempts"] = [{**seed, "id": f"ignored-{index}", **changes}
                           for index, (changes, _) in enumerate(cases)]
        _write_yaml(path, raw)
        ignored = submit_response(self.store, load_response_file(path, graph=self.graph),
                                  graph=self.graph)
        self.assertEqual(tuple(row.reason for row in ignored.evaluations),
                         tuple(reason for _, reason in cases))
        self.assertTrue(all(not row.counted_for_pass for row in ignored.evaluations))
        self.assertEqual(ignored.frontier_verified, ())
        for offset in (1, 2):
            plan = self.next_plan(DAY + timedelta(days=offset))
            path = self.response_file(plan)
            passed = submit_response(self.store, load_response_file(path, graph=self.graph),
                                     graph=self.graph)
        requirement = seed["requirement_id"]
        self.assertIn(requirement, passed.frontier_verified)
        raw = load_yaml_text(path.read_text(encoding="utf-8"))
        failure_plan = self.next_plan(DAY + timedelta(days=3))
        deliver_day(self.store, failure_plan)
        raw.update(plan_id=failure_plan.plan_id, day=failure_plan.as_of.isoformat())
        for outcome in ("incorrect", "stuck"):
            raw["response_id"] = f"failed-{outcome}"
            raw["attempts"] = [{**seed, "id": f"failure-{outcome}", "outcome": outcome,
                                "date": failure_plan.as_of.isoformat()}]
            _write_yaml(path, raw)
            result = submit_response(self.store, load_response_file(path, graph=self.graph),
                                     graph=self.graph)
            self.assertEqual(result.frontier_needs_retest, (requirement,))
            self.assertFalse(result.evaluations[0].counted_for_pass)
            self.assertEqual(result.evaluations[0].state_after, "needs_retest")
            self.assertEqual(result.evaluations[0].reason, outcome)

    def test_response_placeholder_and_contract_rejections(self):
        delivery = deliver_day(self.store, self.plan)
        with self.assertRaises(ContractError) as caught:
            load_response_file(delivery.paths.template_path, graph=self.graph)
        self.assertIn("模板占位符未填写", caught.exception.message)
        self.assertIn("attempts[0].outcome", caught.exception.path)
        path = self.response_file()
        good = load_yaml_text(path.read_text(encoding="utf-8"))
        cases = []
        for field in good:
            missing = deepcopy(good)
            del missing[field]
            cases.append((missing, field))
        cases.extend((({**good, "extra": True}, "extra"),
                      ({**good, "day": DAY}, "day"),
                      ({**good, "day": "20000102"}, "day"),
                      ({**good, "schema_version": True}, "schema_version"),
                      ({**good, "kind": "other"}, "kind"),
                      ({**good, "response_id": " "}, "response_id"),
                      ({**good, "attempts": []}, "attempts")))
        for field, value in (("subject_id", "other"), ("graph_id", "other"),
                             ("graph_revision", True), ("graph_revision", 0)):
            cases.append(({**good, field: value}, field))
        for field in good["attempts"][0]:
            missing = deepcopy(good)
            del missing["attempts"][0][field]
            cases.append((missing, f"attempts[0].{field}"))
        for changes, field in (({"extra": True}, "extra"),
                               ({"variant_id": "<fill: variant>"}, "variant_id"),
                               ({"hints_used": "false"}, "hints_used")):
            bad = deepcopy(good)
            bad["attempts"][0].update(changes)
            cases.append((bad, f"attempts[0].{field}"))
        for raw, field in cases:
            with self.subTest(field=field):
                _write_yaml(path, raw)
                with self.assertRaises(ContractError) as caught:
                    load_response_file(path, graph=self.graph)
                self.assertTrue(caught.exception.path.endswith(field), caught.exception.path)
        _write_yaml(path, good)
        text = path.read_text(encoding="utf-8")
        path.write_text(text + "kind: goal_response\n", encoding="utf-8")
        with self.assertRaises(ContractError):
            load_response_file(path, graph=self.graph)
        _write_yaml(path, good)
        with patch.object(Path, "read_text", return_value=text) as read:
            receipt = load_response_file(path, graph=self.graph)
            read.assert_called_once_with(encoding="utf-8")
        with self.assertRaises(ContractError):
            submit_response(self.store, replace(receipt, plan_id="other"), graph=self.graph)
        with self.assertRaises(ContractError):
            submit_response(self.root / "missing", receipt, graph=self.graph)

    def test_response_dry_run_cli_and_argument_validation(self):
        self.cli_files()
        path = self.response_file()
        receipt = load_response_file(path, graph=self.graph)
        common = ["respond", "--store-root", str(self.store), "--subject", SUBJECT,
                  "--graph", str(self.root / "graph.yaml"), "--response", str(path),
                  "--workspace", str(self.root / WORKSPACE_FILENAME)]
        landing_root = self.root / "response-landings"
        preview = submit_response(self.store, receipt, graph=self.graph,
                                   landing_root=landing_root, dry_run=True)
        self.assertFalse(preview.done)
        self.assertTrue(preview.dry_run)
        self.assertTrue(all(row.counted_for_pass for row in preview.evaluations))
        evidence = (self.store / "subjects" / SUBJECT / "evidence"
                    / f"{self.graph.graph_id}@r{self.graph.revision}.yaml")
        response = self.store / "subjects" / SUBJECT / "days" / DAY.isoformat() / "responses"
        code, out, err = _cli(common + ["--dry-run", "--json",
                                      "--landing-root", str(landing_root)])
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["unit"], preview.unit.as_text())
        self.assertEqual(data["day"], DAY.isoformat())
        self.assertTrue(data["dry_run"])
        self.assertFalse(data["done"])
        self.assertEqual(data["evaluations"], [asdict(row) for row in preview.evaluations])
        self.assertFalse(evidence.exists())
        self.assertFalse(response.exists())
        code, out, err = _cli(common + ["--dry-run", "--landing-root", str(landing_root)])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("预演", out)
        for suffix in ([], ["--json"]):
            code, out, err = _cli(common + ["--landing-root", str(landing_root), *suffix])
            self.assertEqual((code, err), (0, ""))
            if suffix:
                self.assertTrue(json.loads(out)["done"])
            else:
                for value in (receipt.response_id, "完成", "计入过关", "verified", "needs_retest"):
                    self.assertIn(value, out)
        result = submit_response(self.store, receipt, graph=self.graph, landing_root=landing_root)
        self.assertEqual(result.evaluations, preview.evaluations)
        self.assertEqual(result.frontier_verified, preview.frontier_verified)
        self.assertEqual(_cli(["respond", "--help"])[0], 0)
        self.assertEqual(_cli(["respond"])[0], 3)
        self.assertEqual(_cli(common + ["--unknown"])[0], 3)
        path.write_text("kind: goal_response\n", encoding="utf-8")
        code, _, err = _cli(common)
        self.assertEqual(code, 2)
        self.assertIn("schema_version", err)

    def test_response_argument_validation(self):
        path = self.response_file()
        receipt = load_response_file(path, graph=self.graph)
        for changes, field in (({"store_root": "bad"}, "store_root"),
                               ({"receipt": None}, "receipt"), ({"graph": None}, "graph"),
                               ({"landing_root": "bad"}, "landing_root"),
                               ({"profile_root": "bad"}, "profile_root"),
                               ({"dry_run": 1}, "dry_run")):
            arguments = dict(store_root=self.store, receipt=receipt, graph=self.graph)
            arguments.update(changes)
            with self.subTest(field=field), self.assertRaises(ContractError) as caught:
                submit_response(**arguments)
            self.assertEqual(caught.exception.path, field)
        for changes, field in (({"schema_version": True}, "receipt.schema_version"),
                               ({"response_id": "../bad"}, "receipt.response_id"),
                               ({"attempts": ()}, "receipt.attempts")):
            with self.subTest(field=field), self.assertRaises(ContractError) as caught:
                submit_response(self.store, replace(receipt, **changes), graph=self.graph)
            self.assertEqual(caught.exception.path, field)
        with self.assertRaises(ContractError):
            submit_response(self.store, replace(receipt, attempts=(
                receipt.attempts[0], receipt.attempts[0],
            )), graph=self.graph)
        for arguments, field in ((("bad",), "path"), ((path,), "graph")):
            with self.assertRaises(ContractError) as caught:
                load_response_file(*arguments, graph=None if field == "graph" else self.graph)
            self.assertEqual(caught.exception.path, field)

    def test_response_profile_storage_retry_conflict_and_dry_run(self):
        receipt = load_response_file(self.response_file(), graph=self.graph)
        profile_root = self.root / "profile"
        landings = self.root / "profile-landings"
        preview = submit_response(
            self.store, receipt, graph=self.graph, profile_root=profile_root,
            landing_root=landings, dry_run=True,
        )
        self.assertFalse(preview.done)
        self.assertFalse(profile_root.exists())
        self.assertFalse(landings.exists())
        self.assertEqual(load_step_evidence(profile_root, graph=self.graph).attempts, ())

        # An intervening writer must not make the preview reserve a stale manifest.
        extra = replace(receipt.attempts[0], id="separate-attempt", variant_id="separate-variant")
        record_step_attempts(profile_root, graph=self.graph, attempts=(extra,))
        first = submit_response(
            self.store, receipt, graph=self.graph, profile_root=profile_root,
            landing_root=landings,
        )
        second = submit_response(
            self.store, receipt, graph=self.graph, profile_root=profile_root,
            landing_root=landings,
        )
        self.assertTrue(first.done)
        self.assertEqual(first, second)
        evidence = (profile_root / "subjects" / SUBJECT / "evidence"
                    / f"{self.graph.graph_id}@r{self.graph.revision}.yaml")
        self.assertTrue(evidence.is_file())
        self.assertEqual(load_step_evidence(profile_root, graph=self.graph).attempts,
                         (extra, *receipt.attempts))
        self.assertFalse((self.store / "subjects" / SUBJECT / "evidence.yaml").exists())
        self.assertFalse((self.store / "subjects" / SUBJECT / "evidence").exists())
        self.assertFalse(list(self.store.rglob("responses")))
        before = evidence.read_bytes()
        with self.assertRaises(ContractError):
            submit_response(
                self.store, replace(receipt, attempts=(
                    replace(receipt.attempts[0], outcome="incorrect"), *receipt.attempts[1:],
                )), graph=self.graph, profile_root=profile_root,
            )
        self.assertEqual(evidence.read_bytes(), before)

    def test_cli_profile_root_explicit_registered_and_default(self):
        for mode in ("explicit", "registered", "default"):
            with self.subTest(mode=mode):
                self.store = self.root / mode / "store"
                init_subject_stage(
                    self.store, subject_id=SUBJECT, graph=self.graph, ladder=self.ladder,
                    effective_on=DAY,
                )
                arguments = self.cli_files()
                registered = self.root / mode / "registered-profile"
                expected = None
                options = []
                if mode != "default":
                    workspace_path = self.root / WORKSPACE_FILENAME
                    raw = load_yaml_text(workspace_path.read_text(encoding="utf-8"))
                    raw["state"]["learner_profile"] = registered.relative_to(self.root).as_posix()
                    _write_yaml(workspace_path, raw)
                    expected = registered
                if mode == "explicit":
                    expected = self.root / mode / "explicit-profile"
                    options = ["--profile-root", str(expected)]
                self.check_profile_cli(arguments, options, expected)
                if mode == "explicit":
                    self.assertFalse(registered.exists())

    def check_profile_cli(self, arguments, options, expected):
        with patch("ky.goal_delivery.cli.load_subject_state", wraps=load_subject_state) as load:
            code, out, err = _cli([*arguments, *options, "--json"])
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(load.call_args.kwargs["profile_root"], expected)
        paths = json.loads(out)["paths"]
        raw = load_yaml_text(Path(paths["template_path"]).read_text(encoding="utf-8"))
        for index, attempt in enumerate(raw["attempts"]):
            attempt.update(outcome="correct", variant_id=f"cli-variant-{index}")
        response = self.root / "cli-response.yaml"
        _write_yaml(response, raw)
        common = ["--store-root", str(self.store), "--subject", SUBJECT,
                  "--graph", str(self.root / "graph.yaml"),
                  "--workspace", str(self.root / WORKSPACE_FILENAME), *options]
        code, out, err = _cli(["respond", *common, "--response", str(response), "--json"])
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(json.loads(out)["done"])
        profile = expected if expected is not None else self.store
        log = load_step_evidence(profile, graph=self.graph)
        self.assertEqual(log.attempts, load_response_file(response, graph=self.graph).attempts)
        self.assertFalse((self.store / "subjects" / SUBJECT / "evidence.yaml").exists())
        self.assertFalse(list(self.store.rglob("responses")))
        with patch("ky.goal_delivery.month.load_subject_state", wraps=load_subject_state) as load:
            code, out, err = _cli([
                "month", *common, "--ladder", str(self.root / "ladder.yaml"),
                "--as-of", DAY.isoformat(), "--decision-id", "c-month", "--json",
            ])
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(load.call_args.kwargs["profile_root"], expected)

    def test_response_placeholders_top_level_padded_and_subject_mismatch(self):
        path = self.response_file()
        good = load_yaml_text(path.read_text(encoding="utf-8"))
        for field, mutator in (
            ("response_id", lambda row: row.__setitem__("response_id", "<fill: response_id>")),
            ("day", lambda row: row.__setitem__("day", " <fill: YYYY-MM-DD>")),
            ("attempts[0].variant_id",
             lambda row: row["attempts"][0].__setitem__("variant_id", "  <fill: variant_id>")),
        ):
            bad = deepcopy(good)
            mutator(bad)
            _write_yaml(path, bad)
            with self.subTest(field=field), self.assertRaises(ContractError) as caught:
                load_response_file(path, graph=self.graph)
            self.assertIn("模板占位符未填写", caught.exception.message)
            self.assertTrue(caught.exception.path.endswith(field), caught.exception.path)
        _write_yaml(path, good)
        receipt = load_response_file(path, graph=self.graph)
        with self.assertRaises(ContractError) as caught:
            submit_response(self.store, replace(receipt, subject_id="other"), graph=self.graph)
        self.assertEqual(caught.exception.path, "receipt.subject_id")

    def test_month_remediate_advance_veto_and_cli(self):
        self.cli_files()
        # Two-stage ladder so advance and veto can be verified cleanly.
        s1 = self.ladder.stages[0].id
        two_stage = StageLadder(
            1, "stage_ladder", SUBJECT, self.graph.graph_id, self.graph.revision,
            self.ladder.ladder_id, self.ladder.revision, (
                StageDefinition(s1, "一级", "foundational", None, None, (
                    StageStep("r.block", (RepresentativeQuestion("t.checked", "main"),)),
                )),
                StageDefinition("stage-b", "二级", "inferred", "按贡献序推断", s1, (
                    StageStep("r.block", (RepresentativeQuestion("t.checked", "main"),)),
                    StageStep("r.line", (RepresentativeQuestion("t.checked", "main"),)),
                )),
            ),
        )
        _write_yaml(self.root / "ladder.yaml", asdict(two_stage))
        # Fail r.block on two distinct days -> remediate.
        day1, day2 = DAY, DAY + timedelta(days=1)
        for idx, when in enumerate((day1, day2), 1):
            p = build_day_plan(self.graph, two_stage,
                               load_subject_state(self.store, subject_id=SUBJECT,
                                                  graph=self.graph, ladder=two_stage).evidence_log,
                               s1, as_of=when, available_minutes=40)
            deliver_day(self.store, p)
            resp_path = self.root / f"fail-{idx}.yaml"
            _write_yaml(resp_path, {
                "schema_version": 1, "kind": "goal_response", "response_id": f"r-fail-{idx}",
                "plan_id": p.plan_id, "subject_id": SUBJECT, "day": when.isoformat(),
                "graph_id": self.graph.graph_id, "graph_revision": self.graph.revision,
                "attempts": [{
                    "id": f"att-fail-{idx}", "requirement_id": "r.block", "date": when.isoformat(),
                    "evidence_source": "learner_attempt", "outcome": "stuck", "hints_used": False,
                    "variant_id": f"v-fail-{idx}", "variant_relation": "structurally_distinct",
                    "in_target_context": False, "target_id": None,
                }],
            })
            submit_response(self.store, load_response_file(resp_path, graph=self.graph),
                            graph=self.graph)
        # Preview remediate via CLI (no --confirm -> no file written).
        month_base = [
            "month", "--store-root", str(self.store), "--subject", SUBJECT,
            "--graph", str(self.root / "graph.yaml"), "--ladder", str(self.root / "ladder.yaml"),
            "--as-of", day2.isoformat(), "--decision-id", "m-remed",
            "--workspace", str(self.root / WORKSPACE_FILENAME),
        ]
        code, out, err = _cli(month_base)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("仅预览，未落盘", out)
        decisions_dir = self.store / "subjects" / SUBJECT / "stage_decisions"
        self.assertFalse((decisions_dir / "m-remed.yaml").exists())
        # Confirm remediate via CLI --json.
        code, out, err = _cli(month_base + ["--confirm", "--json"])
        self.assertEqual((code, err), (0, ""))
        payload = json.loads(out)
        self.assertTrue(payload["committed"])
        self.assertEqual(payload["event"]["decision_kind"], "remediate")
        self.assertEqual(payload["event"]["remediation_requirement_ids"], ["r.block"])
        state = load_subject_state(self.store, subject_id=SUBJECT,
                                   graph=self.graph, ladder=two_stage)
        self.assertEqual(state.active_remediation_ids, ("r.block",))
        # Different content with same decision_id must fail.
        with self.assertRaises(ContractError):
            commit_month_decision(self.store, subject_id=SUBJECT, graph=self.graph,
                                  ladder=two_stage, as_of=day2, decision_id="m-remed",
                                  veto_reason="改写内容", confirm=True)
        # Recover r.block on day3 + day4 -> advance, then veto keeps stage-a with rationale.
        day3, day4 = DAY + timedelta(days=2), DAY + timedelta(days=3)
        for idx, (when, in_ctx) in enumerate(((day3, False), (day4, True)), 1):
            p = build_day_plan(self.graph, two_stage,
                               load_subject_state(self.store, subject_id=SUBJECT,
                                                  graph=self.graph, ladder=two_stage).evidence_log,
                               s1, as_of=when, available_minutes=40,
                               remediation_requirement_ids=("r.block",))
            deliver_day(self.store, p)
            resp_path = self.root / f"pass-{idx}.yaml"
            _write_yaml(resp_path, {
                "schema_version": 1, "kind": "goal_response", "response_id": f"r-pass-{idx}",
                "plan_id": p.plan_id, "subject_id": SUBJECT, "day": when.isoformat(),
                "graph_id": self.graph.graph_id, "graph_revision": self.graph.revision,
                "attempts": [{
                    "id": f"att-pass-{idx}", "requirement_id": "r.block", "date": when.isoformat(),
                    "evidence_source": "learner_attempt", "outcome": "correct",
                    "hints_used": False, "variant_id": f"v-pass-{idx}",
                    "variant_relation": "structurally_distinct",
                    "in_target_context": in_ctx, "target_id": "t.checked" if in_ctx else None,
                }],
            })
            submit_response(self.store, load_response_file(resp_path, graph=self.graph),
                            graph=self.graph)
        veto = commit_month_decision(
            self.store, subject_id=SUBJECT, graph=self.graph, ladder=two_stage,
            as_of=day4, decision_id="m-veto", veto_reason="多巩固一周", confirm=True,
        )
        self.assertEqual(veto.event.recommended_decision, "advance")
        self.assertEqual(veto.event.recommended_stage_id, "stage-b")
        self.assertEqual(veto.event.decision_kind, "veto")
        self.assertEqual(veto.event.to_stage_id, s1)
        self.assertEqual(veto.event.reason, "多巩固一周")
        # Confirm advance on day5 moves current_stage_id to stage-b.
        adv = commit_month_decision(
            self.store, subject_id=SUBJECT, graph=self.graph, ladder=two_stage,
            as_of=day4 + timedelta(days=1), decision_id="m-adv", confirm=True,
        )
        self.assertEqual(adv.event.decision_kind, "advance")
        self.assertEqual(adv.event.to_stage_id, "stage-b")
        self.assertEqual(
            load_subject_state(self.store, subject_id=SUBJECT,
                               graph=self.graph, ladder=two_stage).current_stage_id,
            "stage-b",
        )
        self.assertEqual(_cli(["month", "--help"])[0], 0)
        self.assertEqual(_cli(["month"])[0], 3)
        code, out, err = _cli(month_base + ["--dry-run"])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("仅预览，未落盘；加 --confirm 确认写入", out)
        code, _, err = _cli([*month_base[:-2], "--as-of", "bad-date",
                             "--workspace", str(self.root / WORKSPACE_FILENAME)])
        self.assertEqual(code, 2)
        self.assertTrue(err)

    def test_channels_budget_priority_zero_pollution_and_cli(self):
        self.cli_files()
        # Add vocabulary_review to workspace and populate real FSRS queue + M41 card batch.
        ws_path = self.root / WORKSPACE_FILENAME
        ws_raw = load_yaml_text(ws_path.read_text(encoding="utf-8"))
        ws_raw["subjects"][SUBJECT]["features"] = ["vocabulary"]
        ws_raw["state"]["vocabulary_review"] = "vocab_review"
        _write_yaml(ws_path, ws_raw)
        workspace = load_workspace(ws_path)
        queue_dir = workspace.write_target("state.review_queue")
        store = ReviewShardStore(queue_dir)
        sched = ReviewSchedule("fixed_bootstrap", 1, 1, 2.5, 1, 0)
        store.write([
            ReviewItem("rev-due", 1, SUBJECT, "synthetic.item-01", "到期复习", "concept",
                       "queued", 20, DAY - timedelta(days=2), DAY, DAY - timedelta(days=1),
                       sched, 0, 4),
            ReviewItem("rev-future", 1, SUBJECT, "synthetic.item-02", "未到期", "concept",
                       "queued", 15, DAY, DAY + timedelta(days=5), None, sched, 0, None),
            ReviewItem("rev-other", 1, "other", "other.item-01", "他科", "concept",
                       "queued", 10, DAY - timedelta(days=1), DAY, None, sched, 0, None),
        ])
        confirm_batch(
            workspace, SUBJECT, DAY - timedelta(days=1), "batch-1",
            [{"word": "cache", "meaning": "高速缓存", "pronunciation": "k"}],
            evidence="synthetic-test",
        )
        queue_before = {p: p.read_bytes() for p in sorted(queue_dir.rglob("*")) if p.is_file()}
        vocab_dir = workspace.write_target("state.vocabulary_review")
        vocab_before = {p: p.read_bytes() for p in sorted(vocab_dir.rglob("*")) if p.is_file()}
        review_items, card_items = load_channel_candidates(
            workspace, subject_id=SUBJECT, as_of=DAY, card_minutes=12,
        )
        self.assertEqual([item.item_id for item in review_items], ["rev-due"])
        self.assertEqual(len(card_items), 1)
        self.assertEqual(card_items[0].estimated_minutes, 12)
        # Budget 30: review(20) fits, mainline(15) deferred, cards(12) deferred -> total <= 30.
        plan_args = [
            "plan", "--store-root", str(self.store), "--subject", SUBJECT,
            "--graph", str(self.root / "graph.yaml"), "--ladder", str(self.root / "ladder.yaml"),
            "--as-of", DAY.isoformat(), "--available-minutes", "30",
            "--include-channels", "--card-minutes", "12", "--workspace", str(ws_path), "--json",
        ]
        code, out, err = _cli(plan_args)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["draft_status"], "skipped")
        frozen = json.loads(
            (self.store / "subjects" / SUBJECT / "days" / DAY.isoformat() / "plan.json")
            .read_text(encoding="utf-8"),
        )
        by_channel = {row["channel"]: row for row in frozen["channels"]}
        self.assertEqual(by_channel["review"]["selected_ids"], ["rev-due"])
        self.assertEqual(by_channel["review"]["allocated_minutes"], 20)
        self.assertLessEqual(frozen["total_allocated_minutes"], 30)
        self.assertEqual(by_channel["cards"]["deferred_ids"], [card_items[0].item_id])
        # Zero pollution on FSRS queue and M41 card review files.
        self.assertEqual(queue_before,
                         {p: p.read_bytes() for p in sorted(queue_dir.rglob("*")) if p.is_file()})
        self.assertEqual(vocab_before,
                         {p: p.read_bytes() for p in sorted(vocab_dir.rglob("*")) if p.is_file()})
        # CLI guard: --card-subject / --card-minutes without --include-channels -> exit 3.
        base_no_ch = [arg for arg in plan_args if arg not in ("--include-channels", "--card-minutes", "12")]
        self.assertEqual(_cli(base_no_ch + ["--card-subject", SUBJECT])[0], 3)
        self.assertEqual(_cli(base_no_ch + ["--card-minutes", "10"])[0], 3)
        # Unregistered review_queue / vocabulary_review returns empty channels without error.
        empty_ws = replace(workspace, review_queue=None, vocabulary_review=None)
        self.assertEqual(load_channel_candidates(empty_ws, subject_id=SUBJECT, as_of=DAY), ((), ()))

    def test_init_subject_stage_and_cli_flows_into_plan(self):
        self.cli_files()
        fresh_store = self.root / "fresh-store"
        ws_path = self.root / WORKSPACE_FILENAME
        common = [
            "init", "--store-root", str(fresh_store), "--subject", SUBJECT,
            "--graph", str(self.root / "graph.yaml"), "--ladder", str(self.root / "ladder.yaml"),
            "--as-of", DAY.isoformat(), "--workspace", str(ws_path),
        ]
        first_stage = self.ladder.stages[0].id
        # Dry-run previews without writing decisions.yaml.
        code, out, err = _cli(common + ["--dry-run", "--json"])
        self.assertEqual((code, err), (0, ""))
        preview = json.loads(out)
        self.assertEqual((preview["stage_id"], preview["done"], preview["dry_run"]),
                         (first_stage, False, True))
        self.assertFalse((fresh_store / "subjects" / SUBJECT / "decisions.yaml").exists())
        # Real init writes initial stage decision and is idempotent on repeat.
        code, out, err = _cli(common + ["--json"])
        self.assertEqual((code, err), (0, ""))
        committed = json.loads(out)
        self.assertEqual((committed["decision_id"], committed["stage_id"], committed["done"]),
                         (f"init-{DAY.isoformat()}", first_stage, True))
        code, out, err = _cli(common)
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"起始台阶 {first_stage}", out)
        # Immediately runs plan via pure CLI without any Python setup.
        code, out, err = _cli([
            "plan", "--store-root", str(fresh_store), "--subject", SUBJECT,
            "--graph", str(self.root / "graph.yaml"), "--ladder", str(self.root / "ladder.yaml"),
            "--as-of", DAY.isoformat(), "--available-minutes", "30",
            "--workspace", str(ws_path), "--json",
        ])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["draft_status"], "skipped")
        # Port-level argument validation rejects invalid types before touching disk.
        with self.assertRaises(ContractError):
            init_subject_stage(
                fresh_store, subject_id=SUBJECT, graph=self.graph, ladder=self.ladder,
                effective_on=DAY, dry_run="yes",  # type: ignore[arg-type]
            )
        with self.assertRaises(ContractError):
            init_subject_stage(
                fresh_store, subject_id=SUBJECT, graph=self.graph, ladder=self.ladder,
                effective_on=DAY, stage_id=" ",
            )


if __name__ == "__main__":
    unittest.main()
