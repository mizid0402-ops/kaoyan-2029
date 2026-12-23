"""M67 synthetic CLI contracts for contracts/exam_year_intake.md."""

import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from ky.__main__ import main
from ky.exam.topic_weights import aggregate_topic_weights, apply_distributions_to_index
from ky.exam.topic_weights import distributions_from_weights
from ky.knowledge import load_knowledge_points
from ky.intake_draft import open_draft
from ky.unit_landing import FileTarget
from ky.workspace import WORKSPACE_FILENAME, load_workspace

SUBJECT, OTHER = "alpha", "beta"
OLD, NEW = 2041, 2042
SOURCE = "national"
CODERS = ("first", "second")
MARKS = {1: 2, 2: 3, 3: None}
PAPER, ANSWER = "specimen-paper", "specimen-answers"
BATCHES, WEIGHTS = "ref/batches.yaml", "ref/topic_weights.json"
SHAPE = "ref/alpha-shape.yaml"
TARGET = "ref/next-index.json"
LANDINGS = "landings"
PASSED = "index: passed\ntopic_weights: passed\nold_indexes: passed\n"


def _write(root: Path, relative: str, payload: bytes) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def _dump(root: Path, relative: str, payload: dict) -> None:
    text = (json.dumps(payload, indent=2) + "\n" if relative.endswith(".json") else
            yaml.safe_dump(payload, sort_keys=False))
    _write(root, relative, text.encode("utf-8"))


def _paper(year: int) -> dict:
    return {"exam_year": year, "paper_source": SOURCE, "question_count": len(MARKS),
            "basis": "synthetic", "sections": [
                {"numbers": [n, n], "question_type": "writing",
                 **({"marks_each": mark} if mark is not None else {"marks": "unverified"})}
                for n, mark in MARKS.items()
            ]}


def _shape(subject: str, *years: int) -> dict:
    return {"schema_version": 1, "kind": "paper_shapes", "subject_id": subject,
            "papers": [_paper(year) for year in years]}


def _batch(subject: str, year: int) -> dict:
    return {"subject_id": subject, "exam_year": year, "paper_source": SOURCE,
            "coders": {coder: f"ref/coded/{subject}-{year}-{coder}.json" for coder in CODERS}}


def _nodes(subject: str) -> tuple[str, str]:
    return f"{subject}.node-a", f"{subject}.node-b"


def _coder(subject: str, year: int, coder: str) -> dict:
    a, b = _nodes(subject)
    choices = ([a, b], [a], [a]) if coder == CODERS[0] else ([b, a], [b], [])
    return {"meta": {"coder": coder, "year": year}, "entries": [
        {"number": n, "nodes": nodes, "confidence": "high"}
        for n, nodes in zip(MARKS, choices, strict=True)
    ]}


def _raw_material(root: Path, resource: str) -> dict:
    content = resource.encode("utf-8")
    relative = f"raw/{resource}.txt"
    _write(root, relative, content)
    return {"resource_id": resource, "title": resource, "material_kind": "past_exam_paper",
            "subjects": [SUBJECT, OTHER], "acquisition": "public_download",
            "rights": {"status": "official_public", "may_store": True, "may_display": False,
                       "may_redistribute": False, "may_be_structured": True},
            "storage": {"mode": "local_file", "path": relative, "byte_size": len(content),
                        "sha256": hashlib.sha256(content).hexdigest()},
            "provenance": {"source_tier": "official", "source_url": "https://example.invalid/"}}


def _index(subject: str, year: int, ledger: list[dict]) -> dict:
    provenance = {label: {"resource_id": row["resource_id"], "sha256": row["storage"]["sha256"]}
                  for label, row in zip(("paper", "answer"), ledger, strict=True)}
    entries = [{"question_id": f"{subject}-{year}-{n:02}", "subject_id": subject,
                "exam_year": year, "number": n, "question_type": "writing", "marks": mark,
                "answer": None, "answer_kind": None, "answer_confidence": "unverified",
                "answer_sources": [], "locator": {"paper_sha256": provenance["paper"]["sha256"],
                                                  "page": 1, "line": n}}
               for n, mark in MARKS.items()]
    return {"schema_version": 1, "kind": "exam_question_index", "subject_id": subject,
            "exam_year": year, "paper_source": SOURCE, "question_count": len(entries),
            "marks_total": None, "answer_source_coverage": {"choice_total": 0},
            "calibration": "calibrated", "provenance": provenance, "entries": entries}


class ExamYearIntakeTests(unittest.TestCase):
    def setUp(self):
        parent = tempfile.gettempdir()
        if os.name == "nt":
            parent = "\\\\?\\" + parent
        temporary = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.registry = self.root / WORKSPACE_FILENAME
        self.intake_id = f"exam-{SUBJECT}-{SOURCE}-{NEW}"
        self.intake = self.root / "scratch" / "intake" / self.intake_id
        self.draft = self.intake / "draft"
        self.unit = f"intake/{self.intake_id}"
        self.unit_dir = self.root / LANDINGS / self.unit
        self.ledger = [_raw_material(self.root, resource) for resource in (PAPER, ANSWER)]
        _dump(self.root, "ref/ledger.yaml", {"items": self.ledger})
        self.batches = {"coders": list(CODERS), "confidence_weights": {"high": 1},
                        "topic_rollup": {subject: "none" for subject in (SUBJECT, OTHER)},
                        "meta": {"policy": "synthetic", "caveat": "synthetic"},
                        "batches": [_batch(subject, OLD) for subject in (SUBJECT, OTHER)]}
        self.shapes = {subject: f"ref/{subject}-shape.yaml" for subject in (SUBJECT, OTHER)}
        self.indexes = {subject: [f"ref/{subject}-old.json"] for subject in self.shapes}
        self.trees = {subject: f"ref/{subject}-tree.yaml" for subject in self.shapes}
        self._formal_files()
        self._write_registry()

    def _formal_files(self):
        documents, trees = {}, {}
        for subject, tree in self.trees.items():
            points = [{"knowledge_point_id": node, "title": node, "status": "raw",
                       "source_kind": "manual", "sources": [
                           {"path": "raw/specimen.txt", "sha256": "a" * 64, "locator": {"page": 1}}
                       ], "transition_history": []} for node in _nodes(subject)]
            _dump(self.root, tree, {"items": points})
            trees[subject] = {p.knowledge_point_id: p
                              for p in load_knowledge_points(self.root / tree)}
            _dump(self.root, self.shapes[subject], _shape(subject, OLD))
            for coder, path in _batch(subject, OLD)["coders"].items():
                documents[path] = _coder(subject, OLD, coder)
                _dump(self.root, path, documents[path])
        weights = aggregate_topic_weights(self.batches, documents, trees)
        _dump(self.root, BATCHES, self.batches)
        _dump(self.root, WEIGHTS, weights)
        distributions = distributions_from_weights(weights)
        for subject, paths in self.indexes.items():
            index = _index(subject, OLD, self.ledger)
            apply_distributions_to_index(index, distributions)
            _dump(self.root, paths[0], index)

    def _write_registry(self, *, mode="full_exam", shape=True):
        shapes = self.shapes if shape else {OTHER: self.shapes[OTHER]}
        _dump(self.root, WORKSPACE_FILENAME, {
            "schema_version": 2, "subjects": {
                SUBJECT: {"name": SUBJECT, "tree_grammar": "flat", "question_source": mode},
                OTHER: {"name": OTHER, "tree_grammar": "flat"},
            }, "reference": {"knowledge_trees": self.trees, "exam_indexes": self.indexes,
                             "paper_shapes": shapes, "ledger": "ref/ledger.yaml",
                             "weight_batches": BATCHES, "topic_weights": WEIGHTS},
            "materials": {"raw_root": "raw"}, "products": {}, "settings": {},
            "state": {"review_queue": "queue", "plans": "plan", "unit_landings": LANDINGS},
            "staging": "scratch",
            "projection": "projection.sqlite",
        })

    def _cli(self, *args, code=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            actual = main(["intake", *args, "--workspace", str(self.registry)])
        text = stdout.getvalue() + stderr.getvalue()
        self.assertEqual(actual, code, text)
        return text

    def _open(self, *, confirm=False, source=SOURCE, paper=PAPER, code=0):
        flags = ("--confirm-sources",) if confirm else ()
        return self._cli("open", "exam-year", "--subject", SUBJECT, "--year", str(NEW),
                         "--paper-source", source, "--paper", paper, "--answers", ANSWER,
                         *flags, code=code)

    def _fill(self, *, first_shape=False):
        self._open(confirm=True)
        years = (NEW,) if first_shape else (OLD, NEW)
        _dump(self.draft, "shape.yaml", _shape(SUBJECT, *years))
        new_batch = _batch(SUBJECT, NEW)
        _dump(self.draft, "batches.yaml", {**self.batches,
                                         "batches": [*self.batches["batches"], new_batch]})
        _dump(self.draft, "index.json", _index(SUBJECT, NEW, self.ledger))
        targets = {"index": TARGET, **({"paper_shape": SHAPE} if first_shape else {})}
        _dump(self.draft, "targets.json", targets)
        for coder in new_batch["coders"]:
            _dump(self.draft, f"coders/{coder}.json", _coder(SUBJECT, NEW, coder))

    def _snapshot(self, *, include_scratch=False):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*")
                if p.is_file() and (include_scratch or not p.is_relative_to(self.root / "scratch"))}

    def _preview(self):
        text = self._cli("preview", self.intake_id)
        number = json.loads((self.intake / "record.json").read_bytes())["current_preview"]
        directory = self.intake / "previews" / str(number)
        self.assertEqual(text, (directory / "preview.md").read_bytes().decode("utf-8"))
        return json.loads((directory / "checklist.json").read_bytes())

    def _approve(self, checklist):
        self._cli("approve", self.intake_id, "--preview", str(checklist["preview_id"]))

    def _approved_preview(self):
        self._fill()
        checklist = self._preview()
        self._approve(checklist)
        return checklist

    def _interrupt_landing(self, row):
        apply = FileTarget.apply

        def write_then_interrupt(target, item):
            apply(target, item)
            if item["target"]["name"] == row["target"]:
                raise OSError("synthetic interruption after write")

        with patch.object(FileTarget, "apply", write_then_interrupt):
            self.assertIn("synthetic interruption", self._cli("land", self.intake_id, code=2))
        self.assertTrue((self.unit_dir / "plan.json").is_file())
        self.assertFalse((self.unit_dir / "done.json").exists())
        self._assert_after(row)

    def _assert_after(self, row):
        self.assertEqual((self.root / row["target"]).read_bytes(),
                         (self.intake / row["source"]).read_bytes())

    def _assert_landed(self, checklist):
        self.assertTrue((self.unit_dir / "done.json").is_file())
        for row in checklist["items"]:
            self._assert_after(row)
        for name, snapshot in checklist["old_indexes"].items():
            self.assertEqual((self.root / name).read_bytes(), (self.intake / snapshot).read_bytes())
        record = json.loads((self.intake / "record.json").read_bytes())
        verification = record["verification"]
        self.assertEqual(verification["unit"], self.unit)
        self.assertEqual(verification["preview_id"], checklist["preview_id"])
        self.assertEqual({name: check["status"] for name, check in verification["checks"].items()},
                         dict.fromkeys(("index", "topic_weights", "old_indexes"), "passed"))

    def test_open_no_writes_missing_ledger_and_wrong_question_source(self):
        files = self._snapshot()
        report = self._open()
        for token in (PAPER, ANSWER, "source_tier", "rights_status", "may_be_structured"):
            self.assertIn(token, report)
        self.assertFalse((self.root / "scratch").exists())
        self.assertEqual(files, self._snapshot())
        self.assertIn("先登记台账", self._open(confirm=True, paper="unknown-paper", code=1))
        self._write_registry(mode="partial_recall")
        self.assertIn("年度整卷入口只接整卷真题", self._open(confirm=True, code=1))
        self.assertFalse(self.intake.exists())

    def test_duplicate_by_each_formal_source_but_not_another_paper_source(self):
        cases = (
            (SHAPE, _shape(SUBJECT, OLD, NEW), "papers"),
            (self.indexes[SUBJECT][0], _index(SUBJECT, NEW, self.ledger), "索引"),
            (BATCHES, {**self.batches, "batches": [*self.batches["batches"], _batch(SUBJECT, NEW)]},
             "batches"),
        )
        for n, (path, new, field) in enumerate(cases, start=1):
            with self.subTest(path=path):
                old = (self.root / path).read_bytes()
                _dump(self.root, path, new)
                report = self._open(confirm=True, code=1)
                self.assertIn(Path(path).name, report)
                self.assertIn(field, report)
                self.assertFalse(self.intake.exists())
                self.assertIn("已开单", self._open(confirm=True, source=f"other{n}"))
                _write(self.root, path, old)

    def test_preview_uses_draft_coders_and_preserves_all_formal_files(self):
        original = self._snapshot()
        self._fill()
        checklist = self._preview()
        items = checklist["items"]
        self.assertEqual(self._snapshot(), original)
        new_batch = _batch(SUBJECT, NEW)
        targets = [*new_batch["coders"].values(), SHAPE, TARGET, BATCHES, WEIGHTS,
                   WORKSPACE_FILENAME]
        self.assertEqual([row["target"] for row in items], targets)
        self.assertEqual([row["step"] for row in items], list(range(1, len(targets) + 1)))
        self.assertEqual([row["operation"] for row in items],
                         [*["create"] * len(CODERS), "replace", "create", "replace", "replace",
                          "register"])
        names = [*(f"coders/{coder}.json" for coder in CODERS), "shape.yaml", "index.json",
                 "batches.yaml", "topic_weights.json"]
        prefix = f"previews/{checklist['preview_id']}"
        self.assertEqual([row["source"] for row in items],
                         [*(f"{prefix}/files/{n}" for n in names), f"{prefix}/registry.after"])
        for row in items:
            if row["before"]:
                self.assertEqual((self.intake / row["before"]).read_bytes(),
                                 original[Path(row["target"])])
            else:
                self.assertFalse((self.root / row["target"]).exists())
        self.assertIn(TARGET, "".join(items[-1]["inserted_lines"]))
        self.assertEqual(items[-1]["changed_keys"], [f"reference.exam_indexes.{SUBJECT}"])
        # A multi-node result can be agreement; reversed node order must not count as disagreement.
        self.assertEqual(checklist["summary"]["coder_disagreement"],
                         {"same": [1], "different": [2], "abstained": [3]})
        preview = self.intake / prefix
        final_index = (preview / "files/index.json").read_bytes()
        final_weights = (preview / "files/topic_weights.json").read_bytes()
        self.assertFalse(final_index.endswith(b"\n"))
        self.assertTrue(final_weights.endswith(b"\n"))
        weights = json.loads(final_weights)
        self.assertEqual(weights["topic_weight"][OTHER],
                         json.loads(original[Path(WEIGHTS)])["topic_weight"][OTHER])
        for draft_file in self.draft.rglob("*"):
            if draft_file.is_file():
                snapshot = preview / "inputs" / draft_file.relative_to(self.draft)
                self.assertEqual(snapshot.read_bytes(), draft_file.read_bytes())
        index = json.loads(final_index)
        distributions = distributions_from_weights(weights)
        for entry in index["entries"]:
            key = (SUBJECT, str(NEW), SOURCE, entry["number"])
            self.assertEqual(entry["knowledge_point_weights"], distributions[key])

    def test_first_shape_is_new_and_registered_with_index(self):
        self._write_registry(shape=False)
        (self.root / SHAPE).unlink()
        self._fill(first_shape=True)
        checklist = self._preview()
        row = next(row for row in checklist["items"] if row["target"] == SHAPE)
        self.assertEqual(row["operation"], "create")
        self.assertIsNone(row["before"])
        self.assertEqual(checklist["items"][-1]["changed_keys"],
                         [f"reference.exam_indexes.{SUBJECT}", f"reference.paper_shapes.{SUBJECT}"])

    def test_draft_checks_point_to_files_fields_and_questions(self):
        self._fill()
        tail = max(MARKS)
        coders = [f"coders/{coder}.json" for coder in CODERS]
        cases = [
            (["index.json"], lambda doc: doc.update(exam_year=OLD), "index.json:$.exam_year"),
            (["batches.yaml"], lambda doc: doc["batches"][0].update(exam_year=NEW),
             "batches.yaml:batches[0]"),
            (["shape.yaml"], lambda doc: doc["papers"][0].update(basis="changed"),
             "shape.yaml:papers"),
            (coders[:1], lambda doc: doc["entries"].pop(), f"{coders[0]}:entries — 缺题号 [{tail}]"),
            (coders, lambda doc: doc["entries"].pop(), f"{coders[-1]}:entries — 缺题号 [{tail}]"),
            (["index.json"], lambda doc: doc["provenance"]["paper"].update(resource_id=ANSWER),
             "index.json:$.provenance.paper.resource_id"),
            ([coders[0]], lambda doc: doc.pop("entries"), f"{coders[0]}:entries"),
            # Astra J2b r1 #3: a coder's missing vote field points at the coder file.
            ([coders[0]], lambda doc: doc["entries"][0].pop("nodes"),
             f"{coders[0]}:entries[0].nodes"),
        ]
        # Astra J2b r1 #1: a backslash path M6 would refuse is caught at the manifest field.
        new = len(self.batches["batches"])
        cases.append((["batches.yaml"], lambda doc: doc["batches"][-1]["coders"].update(
            {CODERS[0]: doc["batches"][-1]["coders"][CODERS[0]].replace("/", "\\")}),
            f"batches.yaml:batches[{new}].coders.{CODERS[0]}"))
        for names, edit, expected in cases:
            with self.subTest(expected=expected):
                originals = {name: (self.draft / name).read_bytes() for name in names}
                for name, raw in originals.items():
                    document = yaml.safe_load(raw)
                    edit(document)
                    _dump(self.draft, name, document)
                self.assertIn(expected, self._cli("preview", self.intake_id, code=1))
                self.assertFalse(list((self.intake / "previews").iterdir()))
                for name, raw in originals.items():
                    _write(self.draft, name, raw)
        (self.draft / coders[0]).unlink()
        self.assertIn(f"{coders[0]}:$ — 缺文件", self._cli("preview", self.intake_id, code=1))

    def test_dotted_coder_name_sharing_a_prefix_points_at_its_own_file(self):
        # Sol reviews of 6d9d397 / d823d96: a missing vote of "model.4" is not question 4 of
        # "model", and one of "coders.model" is not a whole-file error.
        for coders, broken in ((("model", "model.4"), "model.4"),
                               (("model", "coders.model"), "coders.model")):
            with self.subTest(coder=broken), patch(f"{__name__}.CODERS", coders):
                self.setUp()
                self._fill()
                name = f"coders/{broken}.json"
                document = yaml.safe_load((self.draft / name).read_bytes())
                document["entries"][0].pop("nodes")
                _dump(self.draft, name, document)
                report = self._cli("preview", self.intake_id, code=1)
                self.assertIn(f"draft/{name}:entries[0].nodes", report)

    def test_register_rejects_stale_and_partial_then_registers_and_verifies(self):
        self._fill()
        checklist = self._preview()
        self.assertIn("已批准", self._cli("approve", self.intake_id, "--preview",
                                       str(checklist["preview_id"])))
        items = checklist["items"]
        original = (self.draft / "index.json").read_bytes()
        _write(self.draft, "index.json", original + b" ")
        self.assertIn("draft/index.json", self._cli("register", self.intake_id, code=1))
        _write(self.draft, "index.json", original)
        self.assertIn(TARGET, self._cli("register", self.intake_id, code=1))
        _write(self.root, TARGET, b"some other bytes")
        self.assertIn(TARGET, self._cli("register", self.intake_id, code=1))
        shape_before = (self.root / SHAPE).read_bytes()
        _write(self.root, SHAPE, shape_before + b"\n")
        self.assertIn(SHAPE, self._cli("register", self.intake_id, code=1))
        _write(self.root, SHAPE, shape_before)
        for row in items[:-1]:
            _write(self.root, row["target"], (self.intake / row["source"]).read_bytes())
        old_registry = self.registry.read_bytes()
        self.registry.write_bytes(old_registry + b"# competing edit\n")
        self.assertIn("注册表与预览前态及后态均不同", self._cli("register", self.intake_id, code=2))
        self.registry.write_bytes(old_registry)
        self.assertEqual(self._cli("register", self.intake_id), "written\n")
        self.assertEqual(self._cli("register", self.intake_id), "already\n")
        self.assertEqual(self._cli("verify", self.intake_id),
                         "index: passed\ntopic_weights: passed\nold_indexes: passed\n")
        show = json.loads(self._cli("show", self.intake_id))
        self.assertFalse(show["stale"])
        self.assertTrue(show["approved"])
        self.assertTrue(all(check["status"] == "passed"
                            for check in show["verification"]["checks"].values()))
        path = next(iter(checklist["old_indexes"]))
        _write(self.root, path, (self.root / path).read_bytes() + b" ")
        self.assertIn(f"{path}: 旧索引原字节已改变", self._cli("verify", self.intake_id, code=1))

    def test_land_requires_approval_then_writes_in_order_and_reports_completion(self):
        self._fill()
        checklist = self._preview()
        initial = self._snapshot(include_scratch=True)
        self.assertIn("当前预览未获批准", self._cli("land", self.intake_id, code=1))
        self.assertEqual(self._snapshot(include_scratch=True), initial)
        self.assertFalse((self.root / LANDINGS).exists())
        self._approve(checklist)

        items = checklist["items"]
        first = items[0]
        _write(self.root, first["target"], (self.intake / first["source"]).read_bytes())
        apply = FileTarget.apply
        applied = []

        def track(target, item):
            applied.append(item["target"]["name"])
            apply(target, item)

        with patch.object(FileTarget, "apply", track):
            self.assertEqual(self._cli("land", self.intake_id), PASSED)
        self.assertEqual(applied, [row["target"] for row in items[1:]])
        self.assertEqual(applied[-1], self.registry.relative_to(self.root).as_posix())
        self._assert_landed(checklist)

        finished = self._snapshot(include_scratch=True)
        with (patch.object(FileTarget, "apply", side_effect=AssertionError("unexpected write")),
              patch("ky.exam_year_intake.port._verify_exam_year",
                    side_effect=AssertionError("unexpected verification"))):
            self.assertEqual(self._cli("land", self.intake_id), f"已完成：{self.intake_id}\n")
        self.assertEqual(self._snapshot(include_scratch=True), finished)

    def test_land_resumes_frozen_plan_after_third_write_and_draft_edit(self):
        checklist = self._approved_preview()
        rows = checklist["items"]
        self._interrupt_landing(rows[2])
        _write(self.draft, "index.json", b"not the approved draft")
        plan = self.unit_dir / "plan.json"
        frozen = plan.read_bytes()
        apply = FileTarget.apply
        applied = []

        def track(target, item):
            applied.append(item["target"]["name"])
            apply(target, item)

        with (patch.object(FileTarget, "apply", track),
              patch("ky.exam_year_intake.landing.preview_state",
                    side_effect=AssertionError("unexpected preview check"))):
            self.assertEqual(self._cli("land", self.intake_id), PASSED)
        self.assertEqual(applied, [row["target"] for row in rows[3:]])
        self.assertEqual(plan.read_bytes(), frozen)
        self._assert_landed(checklist)

    def test_land_stops_at_third_state_without_overwriting_or_rolling_back(self):
        checklist = self._approved_preview()
        rows = checklist["items"]
        self._interrupt_landing(rows[2])
        pending = rows[3]
        _write(self.root, pending["target"], b"unexpected contents")
        before = self._snapshot(include_scratch=True)
        report = self._cli("land", self.intake_id, code=2)
        self.assertIn(f"plan.json.items[{pending['step'] - 1}]", report)
        self.assertIn(pending["target"], report)
        self.assertFalse((self.unit_dir / "done.json").exists())
        self.assertEqual(self._snapshot(include_scratch=True), before)

    def test_published_plan_freezes_preview_approval_and_manual_register(self):
        checklist = self._approved_preview()
        self._interrupt_landing(checklist["items"][0])
        before = self._snapshot(include_scratch=True)
        approval = ("--preview", str(checklist["preview_id"]))
        for action, flags in (("preview", ()), ("approve", approval), ("register", ())):
            with self.subTest(action=action):
                self.assertIn(f"已开始落地，请用 `ky intake land {self.intake_id}` 续做",
                              self._cli(action, self.intake_id, *flags, code=1))
        self.assertEqual(self._snapshot(include_scratch=True), before)

    def test_land_with_done_and_missing_verification_repairs_only_the_record(self):
        checklist = self._approved_preview()
        self.assertEqual(self._cli("land", self.intake_id), PASSED)
        record_path = self.intake / "record.json"
        record = json.loads(record_path.read_bytes())
        del record["verification"]
        _dump(self.intake, "record.json", record)
        before = self._snapshot(include_scratch=True)
        with patch.object(FileTarget, "apply", side_effect=AssertionError("unexpected write")):
            self.assertEqual(self._cli("land", self.intake_id), PASSED)
        after = self._snapshot(include_scratch=True)
        relative = record_path.relative_to(self.root)
        self.assertNotEqual(after.pop(relative), before.pop(relative))
        self.assertEqual(after, before)
        self._assert_landed(checklist)

    def test_generic_landing_resume_redirects_without_writing(self):
        checklist = self._approved_preview()
        self._interrupt_landing(checklist["items"][0])
        before = self._snapshot(include_scratch=True)
        stdout, stderr = io.StringIO(), io.StringIO()
        with (contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr),
              patch("ky.__main__.resume_unit", side_effect=AssertionError("unexpected replay"))):
            code = main(["landing", "resume", self.unit, "--workspace", str(self.registry)])
        self.assertEqual(code, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn(f"ky intake land {self.intake_id} --workspace <同一注册表>", stderr.getvalue())
        self.assertEqual(self._snapshot(include_scratch=True), before)

    def test_land_refuses_a_non_annual_draft_as_a_business_problem(self):
        # Astra J3 r1: another intake kind is refused with exit 1 and no write.
        open_draft(load_workspace(self.registry), "other-kind", kind="textbook", identity={},
                   sources={}, initial_files={})
        before = self._snapshot(include_scratch=True)
        report = self._cli("land", "other-kind", code=1)
        self.assertIn("不是年度真题接入单", report)
        self.assertEqual(self._snapshot(include_scratch=True), before)
