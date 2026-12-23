"""M85 read-only CLI (contracts/stage_ladder.md).

Public port: stage_ladder_main.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

from ky.models import ContractError
from ky.requirement_graph import load_graph
from ky.workspace import find_workspace, load_workspace

from .model import VetoRequest, load_ladder, load_month_manifest
from .revise import build_monthly_report, load_subject_tree, revise_stage, revise_subjects


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky stage-ladder")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    check.add_argument("--subject", required=True)
    check.add_argument("--graph", type=Path, required=True)
    check.add_argument("--ladder", type=Path, required=True)
    check.add_argument("--workspace")
    revise = commands.add_parser("revise")
    revise.add_argument("--subject", required=True)
    revise.add_argument("--graph", type=Path, required=True)
    revise.add_argument("--ladder", type=Path, required=True)
    revise.add_argument("--evidence", type=Path, required=True)
    revise.add_argument("--current-stage", required=True)
    revise.add_argument("--as-of", required=True)
    revise.add_argument("--veto-reason")
    revise.add_argument("--json", action="store_true")
    revise.add_argument("--workspace")
    month = commands.add_parser("month")
    month.add_argument("--manifest", type=Path, required=True)
    month.add_argument("--json", action="store_true")
    month.add_argument("--workspace")
    return parser


def _day(raw: str) -> date:
    try:
        value = date.fromisoformat(raw)
    except ValueError as exc:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", "as_of") from exc
    if len(raw) != 10 or value.isoformat() != raw:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", "as_of")
    return value


def _graph(workspace, subject: str, path: Path):
    return load_graph(path, subject_id=subject, tree=load_subject_tree(workspace, subject))


def _print_report(report) -> None:
    print(f"subject: {report.subject_id}")
    print(f"old_stage: {report.old_stage_id}")
    print(f"recommended: {report.recommended_decision} -> {report.recommended_stage_id}")
    print(f"final: {report.final_decision} -> {report.final_stage_id}")
    print(f"capable: {report.capable_count}/{report.required_count}")
    print(f"missing: {', '.join(report.missing_requirement_ids) or '-'}")
    print(f"blocking_prerequisites: {', '.join(report.blocking_prerequisite_ids) or '-'}")
    print(f"unmeasured: {', '.join(report.unmeasured_requirement_ids) or '-'}")
    print(f"remediation: {', '.join(report.remediation_requirement_ids) or '-'}")
    print(f"at_top: {str(report.at_top).lower()}")
    print(f"basis: {report.basis}")
    if report.inference_note is not None:
        print(f"inference_note: {report.inference_note}")
    if report.veto_reason is not None:
        print(f"veto_reason: {report.veto_reason}")
    for line in report.rationale:
        print(f"rationale: {line}")


def stage_ladder_main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        workspace = load_workspace(find_workspace(explicit=args.workspace))
        if args.command == "check":
            graph = _graph(workspace, args.subject, args.graph)
            ladder = load_ladder(args.ladder, graph=graph)
            print(f"ladder: {ladder.ladder_id} revision {ladder.revision}")
            print(f"stages: {len(ladder.stages)}")
            return 0
        if args.command == "revise":
            graph = _graph(workspace, args.subject, args.graph)
            ladder = load_ladder(args.ladder, graph=graph)
            from ky.step_evidence import load_log

            log = load_log(args.evidence, graph=graph)
            veto = None if args.veto_reason is None else VetoRequest(args.veto_reason)
            revision = revise_stage(ladder, graph, log, args.current_stage,
                                    as_of=_day(args.as_of), veto=veto)
            report = build_monthly_report(revision)
            if args.json:
                print(json.dumps(asdict(report), ensure_ascii=False, default=date.isoformat))
            else:
                _print_report(report)
            return 0
        manifest = load_month_manifest(args.manifest)
        month = revise_subjects(manifest.subjects, as_of=manifest.as_of, workspace=workspace)
        if args.json:
            print(json.dumps(asdict(month), ensure_ascii=False, default=date.isoformat))
        else:
            for result in month.subjects:
                if result.status == "ok":
                    _print_report(result.report)
                else:
                    print(f"subject: {result.subject_id}")
                    error_path = result.error_path or result.subject_id
                    print(f"error: {error_path}: {result.error_message}")
        return 2 if any(item.status == "error" for item in month.subjects) else 0
    except ContractError as exc:
        print(str(exc) if exc.path else f"workspace: {exc.message}", file=sys.stderr)
        return 2
