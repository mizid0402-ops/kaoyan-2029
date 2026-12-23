"""M44 dynamic review acceptance; all writable data is synthetic and temporary."""

import contextlib
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import io
import json
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch
from uuid import uuid4

import yaml

from ky.learning_context import planning_learning_context
from ky.models import ContractError, load_config
from ky.planner import learning as planner_learning
from ky.review_sessions import (
    default_session_policy, load_session_policy, save_session_policy,
    prepare_review_session, project_review_session, expand_session_items, review_time_weight,
)
from ky.schedule.budget import resolve_day_budget
from ky.schedule.review_clip import ReviewPolicy
from ky.freeze import assess_freeze, FreezePolicy
from ky.storage.review_shards import ReviewShardStore
from ky.today import load_today, load_queue_view, record_day
from ky.today.compute import calculate_preflight
from ky.vocabulary_review import confirm_batch, record_word_event
from ky.workspace import load_workspace
from tests.contract import test_today_port as today_fixture
from tests.contract.test_vocabulary_review import CARDS, DAY


class ReviewSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        workspace = today_fixture.TodayPortContractTests()._workspace_with_reviews(
            Path(self.temp.name),
        )
        self.originals = ReviewShardStore(workspace.review_queue).load()
        self.word_subject = next(item.subject_id for item in self.originals
                                 if item.granularity == "vocabulary_batch")
        registry = yaml.safe_load(workspace.source.read_text(encoding="utf-8"))
        registry["subjects"][self.word_subject]["features"] = ["vocabulary"]
        registry["state"]["vocabulary_review"] = "state/word-review"
        workspace.source.write_text(yaml.safe_dump(registry), encoding="utf-8")
        self.workspace = load_workspace(workspace.source)
        self.config = load_config(self.workspace.require("settings.exam_config"))
        self.policy = default_session_policy()
        self.budget = resolve_day_budget(DAY, self.config, None, None)
        confirm_batch(self.workspace, self.word_subject, DAY - timedelta(days=1), "learned",
                      CARDS, evidence="synthetic actual learning")

    def prepare(self, items=None, budget=None, day=DAY):
        return prepare_review_session(
            self.workspace, self.originals if items is None else items, day,
            self.budget if budget is None else budget, self.config, learning={"notes": []},
            policy=self.policy,
        )

    def test_combined_time_weight_and_forgotten_load(self):
        self.assertGreater(review_time_weight(1, self.policy), review_time_weight(2, self.policy))
        self.assertGreater(review_time_weight(28, self.policy), review_time_weight(7, self.policy))
        item = next(item for item in self.originals if item.subject_id != self.word_subject)
        plain = replace(item, last_reviewed_on=DAY - timedelta(days=28), last_quality=4,
                        schedule=replace(item.schedule, lapses=0))
        forgotten = replace(plain, last_quality=1, schedule=replace(plain.schedule, lapses=3))
        normal = self.prepare((plain,))[2]
        weak = self.prepare((forgotten,))[2]
        group = next(g for g in normal["groups"] if g["member_review_ids"])
        changed = next(g for g in weak["groups"] if g["member_review_ids"])
        self.assertGreater(changed["requested_minutes"], group["requested_minutes"])
        recent = replace(plain, last_reviewed_on=DAY - timedelta(days=1))
        renewed = next(g for g in self.prepare((recent,))[2]["groups"] if g["member_review_ids"])
        self.assertLess(renewed["evidence"][0]["weight"], group["evidence"][0]["weight"])

    def test_same_topic_history_does_not_multiply_time_and_all_ids_survive(self):
        item = next(item for item in self.originals if item.subject_id != self.word_subject)
        many = tuple(replace(item, review_id=f"synthetic-{index}") for index in range(30))
        before = deepcopy(many)
        units, _, session = self.prepare(many)
        alone = next(g for g in self.prepare((item,))[2]["groups"] if g["member_review_ids"])
        group = next(g for g in session["groups"] if g["member_review_ids"])
        self.assertEqual(group["requested_minutes"], alone["requested_minutes"])
        expanded = expand_session_items(session, units, many)
        self.assertEqual({x.review_id for x in expanded}, {x.review_id for x in many})
        self.assertEqual(many, before)

    def test_interpreted_note_date_is_labelled_proxy_and_unknown_does_not_reset_it(self):
        item = next(item for item in self.originals if item.subject_id != self.word_subject)
        item = replace(item, introduced_on=DAY - timedelta(days=10), last_reviewed_on=None)
        point = {"knowledge_point_id": item.knowledge_point_id, "activity": "touched",
                 "uncertainty": None}
        note = {"note_id": str(uuid4()), "recorded_on": (DAY - timedelta(days=1)).isoformat(),
                "interpretation": {"knowledge_points": [point]}}
        for activity, basis in (("touched", "note_recorded_on_proxy"),
                                ("unknown", "introduced_on")):
            point["activity"] = activity
            session = prepare_review_session(
                self.workspace, (item,), DAY, self.budget, self.config,
                learning={"notes": [note]}, policy=self.policy,
            )[2]
            evidence = next(g for g in session["groups"] if g["evidence"])["evidence"][0]
            self.assertEqual(evidence["date_basis"], basis)

    def test_new_registered_subject_is_grouped_without_fixed_subject_ids(self):
        item = next(item for item in self.originals if item.subject_id != self.word_subject)
        subject = replace(self.config.subject(item.subject_id), subject_id="synthetic-extra",
                          display_name="新增合成科目", weight=0, min_daily_minutes=0)
        config = replace(self.config, subjects=(*self.config.subjects, subject))
        profiles = {**self.workspace.subject_profiles,
                    subject.subject_id: self.workspace.subject_profiles[item.subject_id]}
        workspace = replace(self.workspace, subject_profiles=profiles)
        extra = replace(item, review_id="extra-review", subject_id=subject.subject_id)
        session = prepare_review_session(
            workspace, (*self.originals, extra), DAY, self.budget, config,
            learning={"notes": []}, policy=self.policy,
        )[2]
        self.assertEqual({g["subject_id"] for g in session["groups"]},
                         {s.subject_id for s in config.active_subjects()})

    def test_invalid_public_arguments_fail_before_calculation(self):
        args = [self.workspace, self.originals, DAY, self.budget, self.config]
        for index in range(len(args)):
            invalid = args.copy()
            invalid[index] = None
            with self.assertRaises(ContractError):
                prepare_review_session(*invalid, policy=self.policy)
        for operation in (lambda: project_review_session(None, ()),
                          lambda: expand_session_items(None, (), ())):
            with self.assertRaises(ContractError):
                operation()

    def test_small_budget_scales_unit_costs_and_zero_and_freeze_select_nothing(self):
        for total in (10, 0):
            budget = replace(self.budget, total_minutes=total, total_source="availability")
            units, allocated, session = self.prepare(budget=budget)
            freeze = assess_freeze(DAY, self.config, self.originals, FreezePolicy())
            clip, _, output = calculate_preflight(
                self.config, units, DAY, {}, ReviewPolicy(), freeze, allocated, session=session,
            )
            projected = output["review_session"]
            self.assertLessEqual(projected["minutes"], session["hard_cap_minutes"])
            self.assertEqual(projected["minutes"], clip.review_minutes)
            if total:
                self.assertTrue(clip.selected)
            else:
                self.assertFalse(clip.selected)
        units, budget, session = self.prepare()
        freeze = assess_freeze(DAY, self.config, self.originals, FreezePolicy(), latched=True)
        clip, _, output = calculate_preflight(
            self.config, units, DAY, {}, ReviewPolicy(), freeze, budget, session=session,
        )
        self.assertFalse(clip.selected)
        self.assertEqual(output["review_session"]["minutes"], 0)

    def test_word_snapshot_ignores_today_actions_but_uses_them_tomorrow(self):
        before = self.prepare()[2]
        record_word_event(self.workspace, self.word_subject, DAY, "learned", CARDS[0],
                          event_id=str(uuid4()), action="skipped", mode="review")
        after = self.prepare()[2]
        self.assertEqual(before, after)
        tomorrow = self.prepare(day=DAY + timedelta(days=1))[2]
        words = next(g for g in tomorrow["groups"] if g["vocabulary"])
        changed = next(row for row in words["candidates"] if row["card"] == CARDS[0])
        self.assertEqual(changed["base_weight"], 3)
        self.assertEqual(changed["last_reviewed_on"], DAY.isoformat())

    def test_word_quantity_grows_from_learned_load_and_never_exceeds_limit(self):
        units, _, small = self.prepare()
        small_words = next(g for g in project_review_session(small, units)["groups"]
                           if g["vocabulary"])["vocabulary_review"]
        extra = [{"word": f"synthetic-word-{index}", "meaning": "合成词义",
                  "pronunciation": "/test/"} for index in range(100)]
        confirm_batch(self.workspace, self.word_subject, DAY - timedelta(days=1), "more",
                      extra, evidence="synthetic learned load")
        units, _, grown = self.prepare()
        words = next(g for g in project_review_session(grown, units)["groups"]
                     if g["vocabulary"])["vocabulary_review"]
        self.assertGreater(len(words["cards"]), len(small_words["cards"]))
        self.assertLessEqual(len(words["cards"]), words["card_limit"])
        self.assertEqual(len({c["word"] for c in words["cards"]}), len(words["cards"]))

    def test_absent_and_disabled_policy_preserve_legacy_and_invalid_policy_rejects(self):
        self.assertIsNone(load_session_policy(self.workspace))
        old = load_today(self.workspace, DAY)["preflight"]
        save_session_policy(self.workspace, {**self.policy, "enabled": False})
        self.assertEqual(load_today(self.workspace, DAY)["preflight"], old)
        path = self.workspace.plans / "review_session_policy.json"
        path.write_text('{"schema_version":1}', encoding="utf-8")
        with self.assertRaises(ContractError):
            load_today(self.workspace, DAY)
        path.write_bytes(b"\xff")
        with self.assertRaises(ContractError):
            load_session_policy(self.workspace)
        for invalid in (-1, None, True):
            with self.assertRaises(ContractError):
                review_time_weight(invalid, self.policy)

    def test_queue_today_cli_and_generation_share_plan_and_cards(self):
        save_session_policy(self.workspace, self.policy)
        from ky import __main__ as cli
        from ky.daily_learning_content.input import _vocabulary_reviews
        with patch("ky.review_sessions.port.review_candidates", wraps=__import__(
                "ky.vocabulary_review", fromlist=["review_candidates"]).review_candidates) as read:
            queue = load_queue_view(self.workspace, DAY, include_questions=True)
        self.assertEqual(read.call_count, 1)
        today = load_today(self.workspace, DAY)
        self.assertEqual(queue["review_session"], today["preflight"]["review_session"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = cli.main(["preflight", "--workspace", str(self.workspace.source),
                               "--date", DAY.isoformat(), "--json"])
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(out.getvalue())["review_session"], queue["review_session"])
        plans = _vocabulary_reviews(self.workspace, DAY, today)
        self.assertTrue(plans)

    def test_recording_uses_original_identity_and_keeps_stored_task_cost(self):
        save_session_policy(self.workspace, self.policy)
        view = load_today(self.workspace, DAY)
        word = next(item for item in self.originals if item.subject_id == self.word_subject)
        record_day(self.workspace, DAY, {word.review_id: "correct"}, study_minutes=None,
                   expected_view_hash=view["view_hash"])
        stored = next(item for item in ReviewShardStore(self.workspace.review_queue).load()
                      if item.review_id == word.review_id)
        self.assertEqual(stored.estimated_minutes, word.estimated_minutes)
        self.assertIsNotNone(stored.last_reviewed_on)

    def vocabulary_group(self, session):
        return next(group for group in session["groups"] if group["vocabulary"])

    def store_queue(self, items):
        """Write the given word items over the registered synthetic queue."""
        store = ReviewShardStore(self.workspace.write_target("state.review_queue"))
        for item in items:
            if item.subject_id == self.word_subject:
                store.upsert(replace(item, revision=item.revision + 1))

    def later(self):
        """The same queue with every word item pushed past the tested days."""
        return tuple(replace(item, due_date=DAY + timedelta(days=30))
                     if item.subject_id == self.word_subject else item
                     for item in self.originals)

    def test_learned_words_are_reviewed_when_no_word_item_is_due(self):
        items = self.later()
        before = deepcopy(items)
        due_units, _, due_session = self.prepare()
        units, _, session = self.prepare(items)
        due = self.vocabulary_group(project_review_session(due_session, due_units))
        group = self.vocabulary_group(project_review_session(session, units))
        for key in ("requested_minutes", "minutes", "target_count", "vocabulary_review"):
            self.assertEqual(group[key], due[key])
        self.assertTrue(group["vocabulary_review"]["cards"])
        self.assertEqual(group["member_review_ids"], [])
        chosen = [unit for unit in units if unit.review_id == group["unit_id"]]
        self.assertEqual(expand_session_items(session, chosen, items), ())
        self.assertEqual(len({unit.review_id for unit in units}), len(units))
        self.assertEqual(items, before)
        without = tuple(item for item in items if item.subject_id != self.word_subject)
        alone = self.prepare(without)
        self.assertEqual(self.vocabulary_group(project_review_session(alone[2], alone[0])), group)

    def test_no_learned_word_keeps_the_empty_group(self):
        day = DAY - timedelta(days=1)  # The batch learned that day only counts from the next.
        units, _, session = self.prepare(self.later(), day=day)
        group = self.vocabulary_group(session)
        self.assertEqual((group["unit_id"], group["requested_minutes"], group["candidates"]),
                         (None, 0, []))
        self.assertEqual((group["target_count"], group["member_review_ids"]), (0, []))
        self.assertFalse([unit for unit in units
                          if unit.review_id.startswith("vocabulary-session:")])

    def test_word_session_pages_and_records_leave_the_queue_item_alone(self):
        save_session_policy(self.workspace, self.policy)
        self.store_queue(self.later())
        view = load_today(self.workspace, DAY)
        queue = load_queue_view(self.workspace, DAY, include_questions=True)
        self.assertEqual(queue["review_session"], view["preflight"]["review_session"])
        words = {item.review_id for item in self.originals
                 if item.subject_id == self.word_subject}
        self.assertFalse(words & {row["review_id"] for row in view["reviews"]})
        record_day(self.workspace, DAY, {view["reviews"][0]["review_id"]: "correct"},
                   study_minutes=None, expected_view_hash=view["view_hash"])
        stored = {item.review_id: item
                  for item in ReviewShardStore(self.workspace.review_queue).load()}
        self.assertEqual(stored[view["reviews"][0]["review_id"]].last_reviewed_on, DAY)
        for item in self.later():
            if item.review_id in words:
                self.assertEqual(stored[item.review_id],
                                 replace(item, revision=item.revision + 1))
        tomorrow = load_today(self.workspace, DAY + timedelta(days=1))
        group = self.vocabulary_group(tomorrow["preflight"]["review_session"])
        self.assertTrue(group["vocabulary_review"]["cards"])

    def test_word_session_is_not_selected_without_capacity(self):
        items = self.later()
        freeze = assess_freeze(DAY, self.config, items, FreezePolicy())
        frozen = assess_freeze(DAY, self.config, items, FreezePolicy(), latched=True)
        zero = replace(self.budget, total_minutes=0, total_source="availability")
        for budget, state in ((zero, freeze), (None, frozen)):
            units, allocated, session = self.prepare(items, budget=budget)
            output = calculate_preflight(
                self.config, units, DAY, {}, ReviewPolicy(), state, allocated, session=session,
            )[2]
            group = self.vocabulary_group(output["review_session"])
            self.assertEqual((group["minutes"], group["vocabulary_review"]["cards"]), (0, []))

    def test_word_session_squeezed_to_zero_is_deferred(self):
        items = self.later()
        budget = replace(self.budget, total_minutes=10, total_source="availability")
        demand = self.prepare(items)[2]
        shares = {group["subject_id"]: 0 if group["vocabulary"] else 1
                  for group in demand["groups"]}
        with patch("ky.review_sessions.port._integer_shares", return_value=shares):
            units, allocated, session = self.prepare(items, budget=budget)
        self.assertGreater(session["hard_cap_minutes"], 0)
        freeze = assess_freeze(DAY, self.config, items, FreezePolicy())
        clip, _, output = calculate_preflight(
            self.config, units, DAY, {}, ReviewPolicy(), freeze, allocated, session=session,
        )
        group = self.vocabulary_group(output["review_session"])
        self.assertIn(group["unit_id"], clip.deferred_ids)
        self.assertEqual((group["minutes"], group["vocabulary_review"]["cards"]), (0, []))

    def test_due_word_item_output_matches_fixed_baseline(self):
        # Fixed commit, not HEAD (AGENTS.md 12a); the assertion proves it is the old version.
        baseline = "92414d177c6b17a7e612983e37ccd04a83db3759"
        source = subprocess.run(
            ["git", "show", f"{baseline}:ky/review_sessions/port.py"],
            cwd=Path(__file__).resolve().parents[2], capture_output=True, check=True,
        ).stdout.decode("utf-8")
        self.assertNotIn("vocabulary-session:", source)
        old = types.ModuleType("baseline_review_sessions_port")
        old.__package__ = "ky.review_sessions"
        # AGENTS.md 12a: keep the old import after the 2026-12-02 move to M62 ky.learning_context.
        with patch.object(
            planner_learning, "planning_learning_context", planning_learning_context, create=True
        ):
            exec(compile(source, "baseline", "exec"), old.__dict__)
        results = []
        for module in (prepare_review_session, old.prepare_review_session):
            units, budget, session = module(
                self.workspace, self.originals, DAY, self.budget, self.config,
                learning={"notes": []}, policy=self.policy,
            )
            project = (project_review_session if module is prepare_review_session
                       else old.project_review_session)
            results.append(repr((units, budget, project(session, units))))
        self.assertEqual(*results)
