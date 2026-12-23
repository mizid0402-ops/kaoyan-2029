"""M83 read-only CLI (contracts/training_selection.md): train_select_main."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

from ky.knowledge import LearnableTree, learnable_tree, load_knowledge_points
from ky.models import ContractError
from ky.requirement_graph import load_graph
from ky.step_evidence import load_log
from ky.workspace import Workspace, find_workspace, load_workspace

from . import BatchSelection, PracticeSpec, load_metadata, practice_spec, select_batch


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky train-select")
    commands = parser.add_subparsers(dest="command", required=True)
    batch = commands.add_parser("batch")
    spec = commands.add_parser("spec")
    for command in (batch, spec):
        command.add_argument("--subject", required=True)
        command.add_argument("--graph", type=Path, required=True)
        command.add_argument("--evidence", type=Path, required=True)
        command.add_argument("--workspace")
        command.add_argument("--as-of")
        command.add_argument("--json", action="store_true")
    batch.add_argument("--target", nargs="+", action="extend")
    batch.add_argument("--meta", type=Path)
    batch.add_argument("--max-items", type=int)
    batch.add_argument("--budget-minutes", type=int)
    spec.add_argument("--requirement", required=True)
    spec.add_argument("--target")
    return parser


def _as_of(raw: str | None) -> date | None:
    if raw is None:
        return None
    try:
        value = date.fromisoformat(raw)
        if len(raw) != 10 or value.isoformat() != raw:
            raise ValueError(raw)
        return value
    except ValueError as exc:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", "as_of") from exc


def _load_tree(workspace: Workspace, subject: str) -> LearnableTree:
    key = f"reference.knowledge_trees.{subject}"
    path = workspace.require(key)
    grammar = workspace.subject_profiles[subject].tree_grammar
    try:
        return learnable_tree(load_knowledge_points(path), grammar)
    except ValueError as exc:
        raise ContractError(str(exc), key) from exc


def _print_batch(batch: BatchSelection) -> None:
    print(f"selected_targets: {', '.join(batch.selected_targets) or '-'}")
    print(f"total_minutes: {batch.total_minutes}")
    print(f"skipped_over_budget: {', '.join(batch.skipped_over_budget) or '-'}")
    for item in batch.items:
        print(f"{item.requirement_id}: {item.kind} ({item.state})")
        print(f"  estimated_minutes: {item.estimated_minutes}")
        print(f"  why_ready: {item.why_ready}")


def _print_spec(spec: PracticeSpec) -> None:
    print(f"requirement_id: {spec.requirement_id}")
    print(f"mode: {spec.mode}")
    print(f"focus_requirement_id: {spec.focus_requirement_id}")
    print(f"focus_state: {spec.focus_state}")
    print(f"reason: {spec.reason}")
    print(f"remaining_passes: {spec.pass_gap.remaining_passes}")
    print(f"needs_target_context: {spec.pass_gap.needs_target_context}")
    for probe in spec.probes:
        print(f"probe: {probe.requirement_id} ({probe.state}) {probe.why}")


def train_select_main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        workspace = load_workspace(find_workspace(explicit=args.workspace))
        tree = _load_tree(workspace, args.subject)
        graph = load_graph(args.graph, subject_id=args.subject, tree=tree)
        log = load_log(args.evidence, graph=graph)
        as_of = _as_of(args.as_of)
        if args.command == "batch":
            metadata = None if args.meta is None else load_metadata(args.meta, graph=graph)
            result = select_batch(
                graph, log, target_ids=args.target, as_of=as_of, metadata=metadata,
                max_items=args.max_items, budget_minutes=args.budget_minutes,
            )
        else:
            result = practice_spec(graph, log, args.requirement, target_id=args.target, as_of=as_of)
        if args.json:
            print(json.dumps(asdict(result), ensure_ascii=False, default=date.isoformat))
        elif isinstance(result, BatchSelection):
            _print_batch(result)
        else:
            _print_spec(result)
    except ContractError as exc:
        print(str(exc) if exc.path else f"workspace: {exc.message}", file=sys.stderr)
        return 2
    return 0
