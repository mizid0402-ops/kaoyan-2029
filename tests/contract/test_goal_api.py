"""goal_api contract tests (contracts/goal_api.md).

Uses synthetic temporary frozen stores only.
"""

from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from ky.goal_api import (
    DayNotFound, DayView, GoalApiError, InvalidFrozenData, list_subject_days, load_day_view,
    project_context, project_day, project_days,
)
from ky.goal_web import DayView as WebDayView
from ky.models import ContractError

DAY = date(2026, 12, 15)
SUBJECT = "synthetic"


def _training(requirement_id: str) -> dict:
    return {
        "requirement_id": requirement_id, "knowledge_point_id": f"kp.{requirement_id}",
        "channel": "mainline", "kind": "new", "estimated_minutes": 10, "reason": "ready",
        "practice_spec": {
            "mode": "diagnostic_split", "focus_action": "explain", "focus_condition": "alone",
            "focus_pass_anchor": "correct", "focus_state": "unseen", "target_id": "t.demo",
            "probes": [{
                "requirement_id": "r.probe", "knowledge_point_id": "kp.probe",
                "action": "identify", "condition": "alone", "pass_anchor": "correct",
                "state": "unseen", "why": "diagnose", "internal": "omit",
            }],
            "internal": "omit",
        },
    }


def write_day(store: Path, subject: str, day: date) -> tuple[Path, dict, dict]:
    """Write a synthetic complete frozen day and return its source dictionaries."""
    root = store / "subjects" / subject / "days" / day.isoformat()
    root.mkdir(parents=True)
    items = [_training(identifier) for identifier in ("r.alpha", "r.beta")]
    plan = {
        "plan_id": f"{subject}:{day.isoformat()}", "subject_id": subject,
        "as_of": day.isoformat(), "current_stage_id": "s.demo", "available_minutes": 60,
        "total_allocated_minutes": sum(row["estimated_minutes"] for row in items),
        "unused_minutes": 40, "training_items": items,
        "channels": [{
            "channel": "mainline", "allocated_minutes": 20,
            "selected_ids": [row["requirement_id"] for row in items], "deferred_ids": [],
        }],
        "review_selected": [{"item_id": "review.demo", "source_module": "review",
                             "estimated_minutes": 5}],
        "card_selected": [{"item_id": "card.demo", "source_module": "cards",
                           "estimated_minutes": 5}],
        "excluded_unchecked_targets": ["t.unchecked"],
        "deadline_pacing": {
            "deadline": (day + timedelta(days=5)).isoformat(), "mode": "hard",
            "remaining_total_days": 6, "remaining_plan_days": 4, "buffer_days": 2,
            "remaining_requirement_count": len(items), "remaining_requirement_minutes": 20,
            "recommended_daily_minutes": 60, "min_daily_minutes": 30,
            "budget_source": "deadline_auto", "pace_status": "on_track", "gap_minutes": 0,
        },
        "internal": "omit",
    }
    draft = {"plan_id": plan["plan_id"], "items": [{
        "requirement_id": row["requirement_id"], "variant_id": f"v.{row['requirement_id']}",
        "lesson_blocks": [{"id": name, "content": f"{name} for {row['requirement_id']}"}
                          for name in (
                              "concept", "principle", "worked_example", "transfer_and_pitfalls",
                          )],
        "prompt": f"question for {row['requirement_id']}", "pass_criterion": "correct",
        "probe_prompts": [{"requirement_id": "r.probe", "prompt": "identify"}],
        "internal": "omit",
    } for row in reversed(items)]}
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (root / "draft_accepted.json").write_text(json.dumps(draft), encoding="utf-8")
    (root / "response_template.yaml").write_text(
        "schema_version: 1\nkind: goal_response\nresponse_id: resp-demo\n"
        f"plan_id: '{plan['plan_id']}'\nsubject_id: {subject}\nday: {day.isoformat()}\n"
        "graph_id: g.demo\ngraph_revision: 1\nattempts:\n"
        "- id: resp-demo-1\n  requirement_id: r.alpha\n"
        "  outcome: '<fill: correct|incorrect|stuck>'\n  hints_used: false\n",
        encoding="utf-8",
    )
    return root, plan, draft


class GoalApiTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Path(temporary.name) / "store"
        self.root, self.plan, self.draft = write_day(self.store, SUBJECT, DAY)

    def load(self) -> DayView:
        return load_day_view(self.store, subject_id=SUBJECT, day=DAY)

    def assert_error(self, code: str, status: int) -> GoalApiError:
        with self.assertRaises(GoalApiError) as caught:
            self.load()
        error = caught.exception
        self.assertIsInstance(error, ContractError)
        self.assertEqual((error.code, error.http_status), (code, status))
        return error

    def test_context_dates_empty_and_explicit_default(self) -> None:
        days = list_subject_days(self.store, subject_id=SUBJECT)
        self.assertEqual(days, (DAY,))
        self.assertEqual(project_days(subject_id=SUBJECT, days=days), {
            "api_version": 1, "subject_id": SUBJECT, "days": [DAY.isoformat()],
        })
        self.assertEqual(project_context(subject_id=SUBJECT, days=days), {
            "api_version": 1, "subject_id": SUBJECT, "default_day": DAY.isoformat(),
            "latest_day": DAY.isoformat(), "day_count": len(days), "read_only": True,
        })
        empty = list_subject_days(self.store, subject_id="empty")
        context = project_context(subject_id="empty", days=empty)
        self.assertIsNone(context["default_day"])
        self.assertIsNone(context["latest_day"])
        explicit = DAY + timedelta(days=1)
        for dates in (days, empty):
            self.assertEqual(project_context(
                subject_id=SUBJECT, days=dates, default_day=explicit,
            )["default_day"], explicit.isoformat())
        earlier = DAY - timedelta(days=1)
        write_day(self.store, SUBJECT, earlier)
        self.assertEqual(list_subject_days(self.store, subject_id=SUBJECT), (earlier, DAY))

    def test_projection_explicit_fields_and_requirement_join(self) -> None:
        view = self.load()
        self.assertIs(DayView, WebDayView)
        before = deepcopy(view)
        payload = project_day(view)
        self.assertEqual(payload["api_version"], 1)
        self.assertEqual(payload["subject_id"], SUBJECT)
        self.assertEqual(payload["day"], DAY.isoformat())
        self.assertEqual(payload["stage_id"], self.plan["current_stage_id"])
        self.assertEqual(payload["budget"], {
            "available_minutes": self.plan["available_minutes"],
            "allocated_minutes": self.plan["total_allocated_minutes"],
            "unused_minutes": self.plan["unused_minutes"],
        })
        self.assertEqual(payload["pacing"], self.plan["deadline_pacing"])
        self.assertEqual(payload["channels"], [{
            "id": row["channel"], "allocated_minutes": row["allocated_minutes"],
            "selected_ids": row["selected_ids"], "deferred_ids": row["deferred_ids"],
        } for row in self.plan["channels"]])
        expected = {row["requirement_id"]: row for row in self.draft["items"]}
        self.assertEqual([row["requirement_id"] for row in payload["training_items"]],
                         [row["requirement_id"] for row in self.plan["training_items"]])
        for item, source in zip(payload["training_items"], self.plan["training_items"]):
            lesson = item["lesson"]
            self.assertEqual(lesson, {key: value for key, value in
                                     expected[item["requirement_id"]].items()
                                     if key not in ("requirement_id", "internal")})
            self.assertEqual(item["practice"], {
                **{key: value for key, value in source["practice_spec"].items()
                   if key not in ("internal", "probes")},
                "probes": [{key: value for key, value in probe.items() if key != "internal"}
                           for probe in source["practice_spec"]["probes"]],
            })
        self.assertEqual(payload["review_items"], self.plan["review_selected"])
        self.assertEqual(payload["card_items"], self.plan["card_selected"])
        self.assertEqual(payload["excluded_unchecked_targets"],
                         self.plan["excluded_unchecked_targets"])
        self.assertNotIn("internal", payload)
        self.assertEqual(view, before)
        payload["channels"][0]["selected_ids"].append("changed")
        self.assertEqual(view, before)

    def test_receipt_structured_metadata_and_attempts(self) -> None:
        view = self.load()
        receipt = project_day(view)["receipt"]
        self.assertTrue(receipt["available"])
        self.assertEqual(receipt["template_text"], view.template_text)
        structured = receipt["structured"]
        self.assertEqual(structured["plan_id"], self.plan["plan_id"])
        self.assertEqual(structured["day"], DAY.isoformat())
        self.assertEqual(structured["kind"], "goal_response")
        self.assertEqual(structured["attempts"][0]["requirement_id"], "r.alpha")
        self.assertFalse(structured["attempts"][0]["hints_used"])
        json.dumps(project_day(view), allow_nan=False)

    def test_no_draft_no_pacing_no_template_and_optional_lists(self) -> None:
        (self.root / "draft_accepted.json").unlink()
        (self.root / "response_template.yaml").unlink()
        for key in ("deadline_pacing", "review_selected", "card_selected",
                    "excluded_unchecked_targets"):
            del self.plan[key]
        (self.root / "plan.json").write_text(json.dumps(self.plan), encoding="utf-8")
        payload = project_day(self.load())
        self.assertIsNone(payload["pacing"])
        self.assertTrue(all(row["lesson"] is None for row in payload["training_items"]))
        self.assertEqual(payload["receipt"], {
            "available": False, "template_text": None, "structured": None,
        })
        for key in ("review_items", "card_items", "excluded_unchecked_targets"):
            self.assertEqual(payload[key], [])

    def test_fallback_only_when_accepted_draft_is_absent(self) -> None:
        (self.root / "draft.json").write_text(json.dumps(self.draft), encoding="utf-8")
        accepted = self.root / "draft_accepted.json"
        accepted.write_text("{broken", encoding="utf-8")
        self.assert_error("invalid_frozen_data", 422)
        accepted.unlink()
        self.assertEqual(self.load().draft, self.draft)

    def test_mismatched_plan_id(self) -> None:
        self.draft["plan_id"] = "another-plan"
        (self.root / "draft_accepted.json").write_text(json.dumps(self.draft), encoding="utf-8")
        error = self.assert_error("invalid_frozen_data", 422)
        self.assertTrue(error.field.endswith(".plan_id"))

    def test_legacy_explanation_loads_but_cannot_be_projected(self) -> None:
        for row in self.draft["items"]:
            del row["lesson_blocks"]
            row["explanation"] = "Historical single-paragraph explanation."
        (self.root / "draft_accepted.json").write_text(json.dumps(self.draft), encoding="utf-8")
        view = self.load()
        self.assertEqual(view.draft, self.draft)
        with self.assertRaises(InvalidFrozenData) as caught:
            project_day(view)
        self.assertEqual((caught.exception.code, caught.exception.http_status),
                         ("invalid_frozen_data", 422))

    def test_present_lesson_blocks_stay_strict_in_loader_and_projection(self) -> None:
        view = self.load()
        blocks = self.draft["items"][0]["lesson_blocks"]
        cases = (None, [], list(reversed(blocks)),
                 [{**block, "content": None} for block in blocks])
        for invalid in cases:
            with self.subTest(blocks=invalid):
                self.draft["items"][0]["lesson_blocks"] = invalid
                (self.root / "draft_accepted.json").write_text(
                    json.dumps(self.draft), encoding="utf-8",
                )
                self.assert_error("invalid_frozen_data", 422)
                view.draft["items"][0]["lesson_blocks"] = invalid
                with self.assertRaises(InvalidFrozenData):
                    project_day(view)

    def test_invalid_json_and_yaml_structure(self) -> None:
        cases = (
            ("plan.json", "{"), ("plan.json", "[]"),
            ("plan.json", json.dumps({**self.plan, "training_items": [None]})),
            ("draft_accepted.json", json.dumps({**self.draft, "items": {}})),
            ("response_template.yaml", "attempts: ["),
            ("response_template.yaml", "[]"),
            ("response_template.yaml", "attempts: {}"),
            ("response_template.yaml", "attempts: []\nattempts: []"),
            ("response_template.yaml", "day: 2026-99-99\nattempts: []"),
        )
        for filename, content in cases:
            path = self.root / filename
            original = path.read_bytes()
            with self.subTest(filename=filename, content=content):
                try:
                    path.write_text(content, encoding="utf-8")
                    self.assert_error("invalid_frozen_data", 422)
                finally:
                    path.write_bytes(original)

    def test_missing_day_and_read_failures(self) -> None:
        plan_path = self.root / "plan.json"
        plan_path.unlink()
        error = self.assert_error("day_not_found", 404)
        self.assertIsInstance(error, DayNotFound)
        self.assertEqual(error.field, "day")
        self.assertEqual(error.path, plan_path.as_posix())
        self.assertEqual(error.message, "frozen day plan not found")
        self.assertEqual(str(error), f"{plan_path.as_posix()}: frozen day plan not found")
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("cannot read")):
            self.assert_error("store_read_failed", 500)
        with mock.patch.object(Path, "iterdir", side_effect=OSError("cannot list")):
            with self.assertRaises(GoalApiError) as caught:
                list_subject_days(self.store, subject_id=SUBJECT)
            self.assertEqual((caught.exception.code, caught.exception.http_status),
                             ("store_read_failed", 500))


if __name__ == "__main__":
    unittest.main()
