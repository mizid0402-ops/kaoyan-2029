"""M66 synthetic draft tests for contracts/intake_draft.md."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ky.intake_draft import (
    ApprovalError, approve_preview, draft_inputs, open_draft, prepare_preview, preview_state,
    read_draft, save_preview,
)
from ky.workspace import WORKSPACE_FILENAME, load_workspace


class IntakeDraftTests(unittest.TestCase):
    def setUp(self):
        parent = tempfile.gettempdir()
        if os.name == "nt":
            parent = "\\\\?\\" + parent
        temporary = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        source = self.root / WORKSPACE_FILENAME
        source.write_bytes(b"""schema_version: 2
subjects: {alpha: {name: Alpha}}
reference: {knowledge_trees: {}, exam_indexes: {}, ledger: ledger.yaml}
materials: {raw_root: raw}
products: {}
settings: {}
state: {review_queue: queue, plans: plans}
staging: work-in-progress
projection: projection.sqlite
""")
        self.ws = load_workspace(source)
        self.draft = open_draft(self.ws, "fixture", kind="synthetic", identity={"item": "a"},
                                sources={"input": "sample"}, initial_files={"a.txt": b"first"})

    def save(self):
        with prepare_preview(self.draft) as prepared:
            (prepared.path / "files" / "a.txt").write_bytes(b"approved bytes")
            return save_preview(self.draft, prepared, inputs=draft_inputs(self.draft), before={},
                                registry_after=b"unused", checklist={"items": []}, summary="# A\n")

    def read(self):
        return read_draft(self.ws, "fixture")

    def test_open_and_staleness_compare_draft_not_hints(self):
        self.assertEqual(self.draft.path.parent, self.ws.staging / "intake")
        self.assertEqual({p.name for p in self.draft.path.iterdir()},
                         {"record.json", "draft", "hints", "previews"})
        record = self.read().record
        self.assertEqual(record["identity"], {"item": "a"})
        self.assertEqual(record["sources"]["input"], "sample")
        self.assertTrue(record["sources"]["confirmed_at"])
        self.assertIsNone(record["current_preview"])
        self.assertIsNone(record["verification"])
        self.assertEqual(record["approvals"], [])
        self.save()
        (self.draft.hints / "hint.txt").write_bytes(b"irrelevant")
        self.assertEqual(preview_state(self.read()).reasons, ())
        (self.draft.path / "draft" / "a.txt").write_bytes(b"changed")
        self.assertIn("draft/a.txt", preview_state(self.read()).reasons[0])

    def test_only_current_preview_and_no_publish_after_partial_write(self):
        first = self.save()
        self.draft = self.read()
        with self.assertRaisesRegex(ApprovalError, "当前预览"):
            approve_preview(self.draft, first + 1)
        approve_preview(self.draft, first)
        self.draft = self.read()
        with patch("ky.intake_draft.port.write_record", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.save()
        self.assertEqual(self.read().record["current_preview"], first)
        self.assertTrue(preview_state(self.read()).approved)

        with patch("ky.intake_draft.port.write_new_files", side_effect=OSError("partial snapshot")):
            with self.assertRaisesRegex(OSError, "partial snapshot"):
                self.save()
        self.assertEqual(self.read().record["current_preview"], first)
        self.assertFalse(any(p.name.startswith(".preparing")
                             for p in (self.draft.path / "previews").iterdir()))
        newest = self.save()
        self.assertGreater(newest, first)
        with self.assertRaises(ApprovalError):
            approve_preview(self.read(), first)
