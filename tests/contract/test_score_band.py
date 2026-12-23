"""M84 contract tests (contracts/score_band.md) using synthetic references only."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import FrozenInstanceError, asdict, replace
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from ky.__main__ import main
from ky.models import ContractError
from ky.score_band import (
    ScoreBandContext, ScoreBandQuery, eligible_band, load_reference, validate_reference,
)


def _raw(**changes: object) -> dict:
    value = {
        "schema_version": 1,
        "kind": "score_band_reference",
        "reference_id": "synthetic-ref",
        "context": {
            "region": "region-a", "institution": "inst-a", "program": "prog-a",
            "exam_year": 2026, "exam_combination": "combo-a", "population": "admitted",
        },
        "granularity": "banded_individual",
        "provenance": {
            "sources": [
                {"id": "primary", "role": "primary", "authority": "official",
                 "publisher": "pub-a", "title": "Primary",
                 "locator": {"kind": "url", "value": "https://example.invalid/a", "detail": "1"}},
                {"id": "independent", "role": "independent", "authority": "institutional",
                 "publisher": "pub-b", "title": "Independent",
                 "locator": {"kind": "publication", "value": "ref-b", "detail": "2"}},
            ],
            "independent_verification": {"status": "confirmed", "scope": "full_table",
                                          "source_ids": ["independent"]},
        },
        "quality": {"review": {"rating": "high", "reviewer": "reviewer",
                                  "reviewed_on": "2026-12-10", "note": None}},
        "bands": [{"id": "low", "total_score_band": {"min": 100, "max": 199},
                   "sample_size": 20,
                   "subjects": {"subj-a": {"n": 20, "statistics": {
                       "min": 10, "p25": 20, "median": 30, "p75": 40, "max": 50,
                       "mean": 30}}}},
                  {"id": "high", "total_score_band": {"min": 300, "max": 399},
                   "sample_size": 12,
                   "subjects": {"subj-a": {"n": 8, "statistics": {"median": 35}}}}],
    }
    for key, replacement in changes.items():
        value[key] = replacement
    return value


def _query(**changes: object) -> ScoreBandQuery:
    context = ScoreBandContext("region-a", "inst-a", "prog-a", 2026, "combo-a", "admitted")
    values = {"context": context, "required_subjects": ("subj-a",),
              "required_statistics": ("median",), "minimum_sample_size": 10,
              "target_total_score": None}
    values.update(changes)
    return ScoreBandQuery(**values)


class ScoreBandTests(unittest.TestCase):
    def test_validate_and_immutable_records(self) -> None:
        reference = validate_reference(_raw())
        self.assertEqual(reference.bands[0].total_score_band.minimum, 100.0)
        band = reference.bands[0]
        for entries in (reference.bands, band.subjects, band.subjects[0].statistics,
                        reference.provenance.sources,
                        reference.provenance.independent_verification.source_ids):
            self.assertIsInstance(entries, tuple)
        with self.assertRaises(FrozenInstanceError):
            reference.reference_id = "changed"  # type: ignore[misc]

    def test_strict_validation_and_load_path(self) -> None:
        with self.assertRaisesRegex(ContractError, "bands"):
            validate_reference(_raw(bands=[]))
        with self.assertRaisesRegex(ContractError, "schema_version"):
            validate_reference(_raw(schema_version=True))
        with self.assertRaisesRegex(ContractError, "score intervals"):
            validate_reference(_raw(bands=[_raw()["bands"][0], {
                "id": "overlap", "total_score_band": {"min": 150, "max": 250},
                "sample_size": 1, "subjects": {"x": {"n": 1, "statistics": {"mean": 1}}},
            }]))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.yaml"
            with self.assertRaises(ContractError) as error:
                load_reference(path)
            self.assertEqual(error.exception.path, str(path))

    def test_context_and_all_reasons_in_fixed_order(self) -> None:
        raw = _raw(
            granularity="whole_cohort_aggregate",
            quality={"review": {"rating": "low", "reviewer": "r",
                                  "reviewed_on": "2026-12-10", "note": None}},
        )
        raw["bands"] = [{**raw["bands"][0], "total_score_band": None}]
        raw["provenance"]["sources"][0]["authority"] = "institutional"
        raw["provenance"]["independent_verification"]["status"] = "not_confirmed"
        reference = validate_reference(raw)
        report = eligible_band(reference, _query(target_total_score=999, minimum_sample_size=30,
                                                  required_subjects=("missing", "subj-a"),
                                                  required_statistics=("mean", "p75")))
        codes = [reason.code for reason in report.decisions[0].reasons]
        self.assertEqual(codes[:5], ["not_band_level_individual",
                                     "primary_source_not_official",
                                     "independent_verification_missing", "review_not_high",
                                     "sample_size_below_minimum"])
        mismatch = eligible_band(reference, _query(context=ScoreBandContext(
            "other", "inst-a", "prog-a", 2026, "combo-a", "admitted")))
        self.assertFalse(mismatch.context_matches)
        self.assertEqual(mismatch.decisions[0].reasons[0].code, "context_mismatch")
        outside = eligible_band(validate_reference(_raw()), _query(target_total_score=250))
        self.assertEqual(outside.decisions[0].reasons[0].code, "target_score_outside_band")

    def test_eligible_and_cli(self) -> None:
        reference = validate_reference(_raw())
        report = eligible_band(reference, _query(target_total_score=100))
        self.assertTrue(report.decisions[0].eligible)
        self.assertFalse(report.decisions[1].eligible)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reference.yaml"
            path.write_text("schema_version: 1\n", encoding="utf-8")
            output, errors = StringIO(), StringIO()
            with redirect_stdout(output), redirect_stderr(errors):
                code = main(["score-band", "check", "--reference", str(path), "--json"])
            self.assertEqual(code, 2)
            self.assertIn("kind", errors.getvalue())
        with redirect_stdout(StringIO()) as help_text:
            self.assertEqual(main(["score-band", "check", "-h"]), 0)
        self.assertIn("ky score-band check", help_text.getvalue())
        with redirect_stderr(StringIO()) as usage_error:
            self.assertEqual(main(["score-band", "check"]), 3)
        self.assertIn("--reference", usage_error.getvalue())

    def test_invalid_edges_and_low_trust_gates(self) -> None:
        invalid_values = [True, float("nan"), float("inf"), -1]
        for invalid in invalid_values:
            raw = _raw()
            raw["bands"][0]["subjects"]["subj-a"]["statistics"]["mean"] = invalid
            with self.subTest(value=invalid), self.assertRaises(ContractError):
                validate_reference(raw)
        raw = _raw()
        raw["quality"]["review"]["reviewed_on"] = "2026-02-30"
        with self.assertRaisesRegex(ContractError, "reviewed_on"):
            validate_reference(raw)
        raw = _raw()
        raw["bands"][0]["subjects"]["subj-a"]["n"] = 21
        with self.assertRaisesRegex(ContractError, "n"):
            validate_reference(raw)
        raw = _raw()
        raw["bands"][0]["subjects"]["subj-a"]["statistics"]["median"] = 19
        with self.assertRaisesRegex(ContractError, "statistics"):
            validate_reference(raw)
        raw = _raw()
        raw["provenance"]["independent_verification"] = {
            "status": "conflict", "scope": "full_table", "source_ids": ["independent"]}
        report = eligible_band(validate_reference(raw), _query())
        self.assertEqual(report.decisions[0].reasons[0].code,
                         "independent_verification_conflict")

    def test_reference_validation_cases(self) -> None:
        mutations = []
        raw = _raw()
        del raw["kind"]
        mutations.append((raw, "kind"))
        mutations.append((_raw(extra="unexpected"), "extra"))
        raw = _raw()
        raw["bands"][0]["total_score_band"] = {"min": 3, "max": 2}
        mutations.append((raw, "bands[0].total_score_band"))
        raw = _raw(granularity="whole_cohort_aggregate")
        mutations.append((raw, "bands"))
        raw = _raw(granularity="whole_cohort_aggregate")
        raw["bands"] = raw["bands"][:1]
        mutations.append((raw, "bands[0].total_score_band"))
        raw = _raw()
        raw["provenance"]["independent_verification"]["source_ids"] = ["primary"]
        mutations.append((raw, "provenance.independent_verification.source_ids[0]"))
        for raw, expected_path in mutations:
            with self.subTest(path=expected_path):
                with self.assertRaises(ContractError) as error:
                    validate_reference(raw)
                self.assertEqual(error.exception.path, expected_path)
        raw = _raw(reference_id="  retained  ")
        self.assertEqual(validate_reference(raw).reference_id, "  retained  ")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.yaml"
            path.write_text("kind: a\nkind: b\n", encoding="utf-8")
            with self.assertRaises(ContractError) as error:
                load_reference(path)
            self.assertEqual(error.exception.path, str(path))

    def test_unknown_nested_fields_and_statistic(self) -> None:
        raw = _raw()
        mappings = (
            (raw["context"], "context"),
            (raw["provenance"], "provenance"),
            (raw["provenance"]["sources"][0], "provenance.sources[0]"),
            (raw["provenance"]["sources"][0]["locator"], "provenance.sources[0].locator"),
            (raw["provenance"]["independent_verification"],
             "provenance.independent_verification"),
            (raw["quality"], "quality"),
            (raw["quality"]["review"], "quality.review"),
            (raw["bands"][0], "bands[0]"),
            (raw["bands"][0]["total_score_band"], "bands[0].total_score_band"),
            (raw["bands"][0]["subjects"]["subj-a"], "bands[0].subjects.subj-a"),
            (raw["bands"][0]["subjects"]["subj-a"]["statistics"],
             "bands[0].subjects.subj-a.statistics"),
        )
        for mapping, path in mappings:
            key = "p90" if path.endswith("statistics") else "unexpected"
            with self.subTest(path=path):
                mapping[key] = 1
                try:
                    with self.assertRaises(ContractError) as error:
                        validate_reference(raw)
                    self.assertEqual(error.exception.path, f"{path}.{key}")
                finally:
                    del mapping[key]

    def test_high_review_does_not_override_objective_gaps(self) -> None:
        for gap in ("granularity", "sample_size", "statistic", "authority"):
            with self.subTest(gap=gap):
                raw = _raw()
                raw["bands"] = raw["bands"][:1]
                if gap == "granularity":
                    raw["granularity"] = "whole_cohort_aggregate"
                    raw["bands"][0]["total_score_band"] = None
                elif gap == "sample_size":
                    raw["bands"][0]["sample_size"] = 9
                    raw["bands"][0]["subjects"]["subj-a"]["n"] = 9
                elif gap == "statistic":
                    del raw["bands"][0]["subjects"]["subj-a"]["statistics"]["median"]
                else:
                    raw["provenance"]["sources"][0]["authority"] = "third_party"
                self.assertEqual(raw["quality"]["review"]["rating"], "high")
                reference = validate_reference(raw)
                decision = eligible_band(reference, _query()).decisions[0]
                self.assertFalse(decision.eligible)
                codes = [reason.code for reason in decision.reasons]
                if gap == "granularity":
                    self.assertEqual(codes, ["not_band_level_individual"])
                elif gap == "sample_size":
                    self.assertIn("sample_size_below_minimum", codes)
                elif gap == "statistic":
                    self.assertIn("missing_statistic", codes)
                else:
                    self.assertEqual(codes, ["primary_source_not_official"])

    def test_unrated_review_is_valid_but_ineligible(self) -> None:
        raw = _raw()
        raw["quality"]["review"].update(rating="unrated", reviewer=None, reviewed_on=None)
        reference = validate_reference(raw)
        decision = eligible_band(reference, _query()).decisions[0]
        self.assertFalse(decision.eligible)
        self.assertIn("review_not_high", [reason.code for reason in decision.reasons])

    def test_extra_subject_and_statistics_preserve_eligibility(self) -> None:
        raw = _raw()
        subjects = raw["bands"][0]["subjects"]
        subjects["extra-subj"] = {"n": 10, "statistics": {"mean": 25}}
        subjects["subj-a"]["statistics"]["stddev"] = 5
        self.assertTrue({"stddev", "min", "max"}.issubset(subjects["subj-a"]["statistics"]))
        decision = eligible_band(validate_reference(raw), _query()).decisions[0]
        self.assertTrue(decision.eligible)
        self.assertEqual(decision.reasons, ())

    def test_context_fields_and_query_validation(self) -> None:
        raw = _raw()
        raw["bands"].reverse()
        raw["bands"][1]["subjects"]["extra"] = {"n": 1, "statistics": {"mean": 0}}
        reference = validate_reference(raw)
        query = _query()
        for name in ("region", "institution", "program", "exam_year", "exam_combination",
                     "population"):
            value = 2027 if name == "exam_year" else "different"
            with self.subTest(field=name):
                context = replace(query.context, **{name: value})
                report = eligible_band(reference, replace(query, context=context))
                self.assertFalse(report.context_matches)
                for decision in report.decisions:
                    self.assertFalse(decision.eligible)
                    self.assertEqual([reason.code for reason in decision.reasons],
                                     ["context_mismatch"])
                    self.assertIn(name, decision.reasons[0].message)
        for invalid in (replace(query, minimum_sample_size=True),
                        replace(query, required_subjects=()),
                        replace(query, required_statistics=("median", "median")),
                        replace(query, target_total_score=float("nan"))):
            with self.assertRaises(ContractError):
                eligible_band(reference, invalid)
        before = asdict(reference), asdict(query)
        report = eligible_band(reference, query)
        self.assertEqual(report, eligible_band(reference, query))
        self.assertEqual((asdict(reference), asdict(query)), before)
        self.assertEqual([decision.band_id for decision in report.decisions], ["high", "low"])
        self.assertTrue(report.decisions[1].eligible)

    def test_verification_and_subject_reasons(self) -> None:
        for status, scope, same_publisher in (("not_confirmed", "full_table", False),
                                              ("confirmed", "partial", False),
                                              ("confirmed", "full_table", True)):
            raw = _raw()
            verification = raw["provenance"]["independent_verification"]
            verification.update(status=status, scope=scope)
            if same_publisher:
                raw["provenance"]["sources"][1]["publisher"] = "pub-a"
            report = eligible_band(validate_reference(raw), _query())
            self.assertIn("independent_verification_missing",
                          [reason.code for reason in report.decisions[0].reasons])
        raw = _raw()
        raw["provenance"]["sources"] = raw["provenance"]["sources"][:1]
        raw["provenance"]["independent_verification"] = {
            "status": "not_confirmed", "scope": "none", "source_ids": []}
        report = eligible_band(validate_reference(raw), _query(
            required_subjects=("missing", "subj-a"), required_statistics=("p75", "stddev", "mean"),
            minimum_sample_size=25))
        reasons = report.decisions[1].reasons
        self.assertEqual([reason.code for reason in reasons], [
            "independent_verification_missing", "sample_size_below_minimum", "missing_subject",
            "missing_statistic", "missing_statistic", "missing_statistic",
            "subject_sample_size_below_minimum"])
        for reason, name in zip(reasons[3:6], ("p75", "stddev", "mean")):
            self.assertIn("subj-a", reason.message)
            self.assertIn(name, reason.message)

    def test_cli_success_and_zero_eligible(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reference.yaml"
            original = json.dumps(_raw()).encode("utf-8")
            path.write_bytes(original)
            base = ["score-band", "eligible", "--reference", str(path), "--region", "region-a",
                    "--institution", "inst-a", "--program", "prog-a", "--exam-year", "2026",
                    "--exam-combination", "combo-a", "--population", "admitted", "--subject",
                    "subj-a", "--statistic", "median", "--total-score", "250"]
            for args in (["score-band", "check", "--reference", str(path)],
                         ["score-band", "check", "--reference", str(path), "--json"],
                         base, base + ["--json"]):
                with redirect_stdout(StringIO()) as output:
                    self.assertEqual(main(args), 0)
                text = output.getvalue()
                if "--json" not in args:
                    self.assertIn("synthetic-ref", text)
                    self.assertIn("bands" if args[1] == "check" else "rejected", text)
                elif args[1] == "check":
                    self.assertEqual(json.loads(text), {"reference_id": "synthetic-ref",
                                                       "bands": len(_raw()["bands"])})
                else:
                    decisions = json.loads(text)["decisions"]
                    self.assertEqual(len(decisions), len(_raw()["bands"]))
                    self.assertFalse(any(item["eligible"] for item in decisions))
            self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
