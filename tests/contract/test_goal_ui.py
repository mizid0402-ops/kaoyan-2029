"""goal_ui contract tests (contracts/goal_ui.md)."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest

from ky.goal_ui import asset_content_type, list_assets, read_asset, render_inline_html
from ky.models import ContractError


class GoalUiTests(unittest.TestCase):
    def test_registered_assets_exist_and_have_utf8_content_types(self) -> None:
        names = list_assets()
        self.assertIn("index.html", names)
        self.assertIn("style.css", names)
        self.assertIn("scripts/app.js", names)
        for name in names:
            ctype = asset_content_type(name)
            self.assertIn("charset=utf-8", ctype)
            raw = read_asset(name)
            self.assertGreater(len(raw), 0)
            text = raw.decode("utf-8")
            self.assertNotIn("???", text)
        with self.assertRaises(ContractError):
            read_asset("../secrets.txt")
        with self.assertRaises(ContractError):
            asset_content_type("missing.js")

    def test_style_preserves_warm_paper_tokens_and_responsive_sidebar(self) -> None:
        css = read_asset("style.css").decode("utf-8")
        for token in ("#f8f3ed", "#fffaf4", "#a46b43", "@media (prefers-color-scheme: dark)",
                      "@media (min-width: 900px)", ".study-sheet", ".inline-code"):
            self.assertIn(token, css)
        views_js = read_asset("scripts/views.js").decode("utf-8")
        app_js = read_asset("scripts/app.js").decode("utf-8")
        self.assertIn("NS.renderMarkdown", views_js)
        self.assertIn("scrollTopSmooth", app_js)

    def test_render_inline_html_is_self_contained_and_escapes_script_breaks(self) -> None:
        html_text = render_inline_html(
            context={"api_version": 1, "subject_id": "demo", "default_day": "2026-12-15",
                     "latest_day": "2026-12-15", "day_count": 1, "read_only": True},
            days_payload={"api_version": 1, "subject_id": "demo", "days": ["2026-12-15"]},
            day_payload={"api_version": 1, "subject_id": "demo", "day": "2026-12-15",
                         "plan_id": "p1", "stage_id": "s1",
                         "budget": {"available_minutes": 60, "allocated_minutes": 20,
                                    "unused_minutes": 40},
                         "pacing": None, "channels": [], "training_items": [],
                         "review_items": [], "card_items": [],
                         "excluded_unchecked_targets": [],
                         "receipt": {"available": False, "template_text": None,
                                     "structured": None},
                         "note": "</script><img src=x>"},
        )
        self.assertIn("window.__GOAL_EMBEDDED__", html_text)
        self.assertIn("#f8f3ed", html_text)
        self.assertIn("HttpDataSource", html_text)
        self.assertNotIn("</script><img src=x>", html_text)
        self.assertNotIn("http://", html_text)
        self.assertNotIn("https://", html_text)

    def test_toggling_hints_without_outcome_never_marks_correct(self) -> None:
        app_js = read_asset("scripts/app.js").decode("utf-8")
        marks_js = read_asset("scripts/marks.js").decode("utf-8")
        views_js = read_asset("scripts/views.js").decode("utf-8")
        self.assertNotIn('cur.outcome || "correct"', app_js)
        node = shutil.which("node")
        if node is None:
            return
        script = (
            "const store = new Map();"
            "global.window = global;"
            "global.localStorage = {"
            "  getItem: k => store.has(k) ? store.get(k) : null,"
            "  setItem: (k, v) => store.set(k, String(v))"
            "};"
            "const listeners = {};"
            "const root = {"
            "  innerHTML: '',"
            "  addEventListener: (name, fn) => { listeners[name] = fn; }"
            "};"
            "global.document = {"
            "  getElementById: id => id === 'app' ? root : null,"
            "  addEventListener: () => {}"
            "};"
            "global.location = { hash: '#/receipt' };"
            "global.addEventListener = () => {};"
            "global.scrollTo = () => {};"
            + marks_js + "\n" + views_js + "\n"
            + "const dayPayload = {"
            "  subject_id: 'demo', day: '2026-12-21', training_items: [{requirement_id: 'r1'}],"
            "  receipt: { available: true, structured: {"
            "    schema_version: 1, kind: 'goal_response', response_id: 'resp1', plan_id: 'p1',"
            "    subject_id: 'demo', day: '2026-12-21', graph_id: 'g1', graph_revision: 1,"
            "    attempts: [{ id: 'a1', requirement_id: 'r1', date: '2026-12-21',"
            "      evidence_source: 'learner_attempt', outcome: '<fill>', hints_used: false }]"
            "  }}"
            "};"
            "window.GoalUI.createDataSource = () => ({"
            "  mode: 'offline',"
            "  getContext: () => Promise.resolve({ subject_id: 'demo', default_day: '2026-12-21' }),"
            "  listDays: () => Promise.resolve({ days: ['2026-12-21'] }),"
            "  getDay: () => Promise.resolve(dayPayload)"
            "});\n"
            + app_js + "\n"
            + "setTimeout(() => {"
            "  listeners.change({ target: { dataset: { markHints: 'r1' }, checked: true } });"
            "  const m1 = window.GoalUI.loadMarks('demo', '2026-12-21');"
            "  const y1 = window.GoalUI.buildReceiptYaml(dayPayload, m1);"
            "  listeners.change({ target: { dataset: { markHints: 'r1' }, checked: false } });"
            "  const m2 = window.GoalUI.loadMarks('demo', '2026-12-21');"
            "  const y2 = window.GoalUI.buildReceiptYaml(dayPayload, m2);"
            "  listeners.change({ target: { dataset: { markHints: 'r1' }, checked: true } });"
            "  listeners.click({ target: { closest: () => ({ dataset: { markReq: 'r1', markOutcome: 'incorrect' } }) } });"
            "  const m3 = window.GoalUI.loadMarks('demo', '2026-12-21');"
            "  const y3 = window.GoalUI.buildReceiptYaml(dayPayload, m3);"
            "  listeners.click({ target: { closest: () => ({ dataset: { markReq: 'r1', markOutcome: '' } }) } });"
            "  const m4 = window.GoalUI.loadMarks('demo', '2026-12-21');"
            "  console.log(JSON.stringify({ m1, y1, m2, y2, m3, y3, m4 }));"
            "}, 10);"
        )
        proc = subprocess.run([node, "-"], input=script, capture_output=True, text=True,
                              encoding="utf-8", check=True)
        out = json.loads(proc.stdout)
        self.assertEqual(out["m1"], {"r1": {"outcome": "", "hints_used": True}})
        self.assertIn("outcome: '<fill>'", out["y1"])
        self.assertNotIn("outcome: correct", out["y1"])
        self.assertEqual(out["m2"], {})
        self.assertIn("outcome: '<fill>'", out["y2"])
        self.assertEqual(out["m3"], {"r1": {"outcome": "incorrect", "hints_used": True}})
        self.assertIn("outcome: incorrect", out["y3"])
        self.assertIn("hints_used: true", out["y3"])
        self.assertEqual(out["m4"], {})

    def test_render_inline_html_demo_mode_switches_multiple_days(self) -> None:
        d1 = {"api_version": 1, "subject_id": "demo", "day": "2026-10-01",
              "plan_id": "p1", "stage_id": "s1",
              "budget": {"available_minutes": 60, "allocated_minutes": 30, "unused_minutes": 30},
              "pacing": None, "channels": [], "training_items": [], "review_items": [],
              "card_items": [], "excluded_unchecked_targets": [],
              "receipt": {"available": False, "template_text": None, "structured": None}}
        d2 = dict(d1, day="2026-10-02", plan_id="p2")
        html_text = render_inline_html(
            context={"api_version": 1, "subject_id": "demo", "default_day": "2026-10-02",
                     "latest_day": "2026-10-02", "day_count": 2, "read_only": True},
            days_payload={"api_version": 1, "subject_id": "demo", "days": ["2026-10-01", "2026-10-02"]},
            day_payload=d2,
            day_payloads={"2026-10-01": d1, "2026-10-02": d2},
        )
        self.assertIn('"mode": "demo"', html_text)
        self.assertIn('"day_payloads"', html_text)
        self.assertIn("2026-10-01", html_text)
        self.assertIn("2026-10-02", html_text)
        self.assertNotIn("http://", html_text)
        self.assertNotIn("https://", html_text)
        node = shutil.which("node")
        if node is None:
            return
        ds_js = read_asset("scripts/data_source.js").decode("utf-8")
        script = (
            "global.window = global;"
            "global.__GOAL_EMBEDDED__ = "
            + json.dumps({
                "mode": "demo",
                "context": {"subject_id": "demo", "default_day": "2026-10-02"},
                "days": {"days": ["2026-10-01", "2026-10-02"]},
                "day_payload": d2,
                "day_payloads": {"2026-10-01": d1, "2026-10-02": d2},
            })
            + ";\n" + ds_js + "\n"
            + "const src = window.GoalUI.createDataSource();"
            + "Promise.all([src.getDay('2026-10-01'), src.getDay('2026-10-02')]).then(([a, b]) => {"
            + "  console.log(JSON.stringify({ mode: src.mode, p1: a.plan_id, p2: b.plan_id }));"
            + "});"
        )
        proc = subprocess.run([node, "-"], input=script, capture_output=True, text=True,
                              encoding="utf-8", check=True)
        out = json.loads(proc.stdout)
        self.assertEqual(out, {"mode": "demo", "p1": "p1", "p2": "p2"})
