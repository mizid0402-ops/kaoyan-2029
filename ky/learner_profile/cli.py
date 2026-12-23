"""learner_profile CLI (contracts/learner_profile.md).

Public entry point: learner_profile_main.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

from ky.knowledge import learnable_tree, load_knowledge_points
from ky.models import ContractError
from ky.requirement_graph import load_graph
from ky.workspace import find_workspace, load_workspace

from . import ProfileContextFact, append_profile_context, load_profile_facts, load_profile_view


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky learner-profile")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate")
    validate.add_argument("--subject", required=True)
    validate.add_argument("--graph", type=Path, required=True)
    show = commands.add_parser("show")
    show.add_argument("--subject", required=True)
    show.add_argument("--graph", type=Path)
    show.add_argument("--as-of")
    show.add_argument("--json", action="store_true")
    show.add_argument("--with-sources", action="store_true")
    context = commands.add_parser("context")
    add = context.add_subparsers(dest="context_command", required=True).add_parser("add")
    add.add_argument("--subject", required=True)
    add.add_argument("--fact-id", required=True)
    add.add_argument("--kind", required=True, choices=("background", "preference"))
    add.add_argument("--recorded-on", required=True)
    add.add_argument("--source", required=True)
    add.add_argument("--text", required=True)
    add.add_argument("--dry-run", action="store_true")
    add.add_argument("--json", action="store_true")
    for command in (validate, show, add):
        command.add_argument("--profile-root", type=Path)
        command.add_argument("--workspace")
    return parser


def _date(raw: str, path: str) -> date:
    try:
        value = date.fromisoformat(raw)
        if value.isoformat() != raw:
            raise ValueError(raw)
        return value
    except ValueError as exc:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", path) from exc


def _workspace(args):
    workspace = load_workspace(find_workspace(explicit=args.workspace))
    return workspace


def _graph(args, workspace):
    if args.graph is None:
        return None
    profile = workspace.subject_profiles[args.subject]
    tree_path = workspace.require(f"reference.knowledge_trees.{args.subject}")
    tree = learnable_tree(load_knowledge_points(tree_path), profile.tree_grammar)
    return load_graph(args.graph, subject_id=args.subject, tree=tree)


def _show(args, facts) -> None:
    if args.json:
        print(json.dumps(asdict(facts), ensure_ascii=False, default=date.isoformat))
        return
    print(f"subject: {facts.subject_id}")
    print(f"as_of: {facts.as_of.isoformat()}")
    print(f"evidence logs: {len(facts.evidence_logs)}")
    print(f"attempts: {sum(len(log.attempts) for log in facts.evidence_logs)}")
    print("contexts:")
    for fact in facts.contexts:
        print(f"- {fact.fact_id} [{fact.context_kind}] {fact.recorded_on}: {fact.text}")


def _show_view(args, view) -> None:
    if args.json:
        print(json.dumps(asdict(view), ensure_ascii=False, default=date.isoformat))
        return
    _show(args, view.facts)
    for source in view.sources:
        counts = [f"{key}={value}" for key, value in source.summary.items()
                  if key.endswith("_count") or key == "level_counts"]
        suffix = f" {', '.join(counts)}" if counts else ""
        print(f"{source.source_id} [{source.kind}] {source.status}{suffix}")


def _show_command(args, workspace, root, graph) -> None:
    as_of = _date(args.as_of, "as_of") if args.as_of else date.today()
    if args.with_sources:
        view = load_profile_view(workspace, subject_id=args.subject, as_of=as_of,
                                 graph=graph, profile_root=root)
        _show_view(args, view)
    else:
        facts = load_profile_facts(root, subject_id=args.subject, as_of=as_of, graph=graph)
        _show(args, facts)


def learner_profile_main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        workspace = None
        with_sources = args.command == "show" and args.with_sources
        if (args.profile_root is None or args.command == "validate"
                or (args.command == "show" and args.graph is not None) or with_sources):
            workspace = _workspace(args)
        root = (args.profile_root if args.profile_root is not None or with_sources else
                workspace.write_target("state.learner_profile"))
        graph = _graph(args, workspace) if args.command != "context" else None
        if args.command == "validate":
            if graph is None:
                raise ContractError("graph is required", "graph")
            facts = load_profile_facts(root, subject_id=args.subject, as_of=date.max, graph=graph)
            print(f"valid: {len(facts.evidence_logs[0].attempts)} attempts")
        elif args.command == "show":
            _show_command(args, workspace, root, graph)
        else:
            fact = ProfileContextFact(1, "profile_context", args.fact_id, args.subject,
                                      args.kind, _date(args.recorded_on, "recorded_on"),
                                      args.source, args.text)
            result = append_profile_context(root, fact, dry_run=args.dry_run)
            if args.json:
                payload = {
                    "unit": {"namespace": result.unit.namespace, "parts": result.unit.parts},
                    "outcomes": result.outcomes,
                    "done": result.done,
                }
                print(json.dumps(payload, ensure_ascii=False))
            else:
                print(f"{result.unit.as_text()} {'done' if result.done else 'pending'}")
    except (ContractError, KeyError, OSError, ValueError) as exc:
        print(f"contract violation: {exc}", file=sys.stderr)
        return 2
    return 0
