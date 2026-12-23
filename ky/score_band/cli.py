"""M84 read-only CLI (contracts/score_band.md), exposing score_band_main."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from ky.models import ContractError
from . import ScoreBandContext, ScoreBandQuery, eligible_band, load_reference


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky score-band")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    eligible = commands.add_parser("eligible")
    for command in (check, eligible):
        command.add_argument("--reference", type=Path, required=True)
        command.add_argument("--json", action="store_true")
    for name in ("region", "institution", "program", "exam-combination", "population"):
        eligible.add_argument(f"--{name}", required=True)
    eligible.add_argument("--exam-year", type=int, required=True)
    eligible.add_argument("--subject", action="append", required=True)
    eligible.add_argument("--statistic", action="append", required=True)
    eligible.add_argument("--min-sample-size", type=int, default=10)
    eligible.add_argument("--total-score", type=float)
    return parser


def score_band_main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        reference = load_reference(args.reference)
        if args.command == "check":
            result = {"reference_id": reference.reference_id, "bands": len(reference.bands)}
        else:
            context = ScoreBandContext(args.region, args.institution, args.program, args.exam_year,
                                       args.exam_combination, args.population)
            query = ScoreBandQuery(context, tuple(args.subject), tuple(args.statistic),
                                   args.min_sample_size, args.total_score)
            result = asdict(eligible_band(reference, query))
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        elif args.command == "check":
            print(f"reference: {result['reference_id']}, bands: {result['bands']}")
        else:
            print(f"reference: {result['reference_id']}, context_matches: "
                  f"{result['context_matches']}")
            for decision in result["decisions"]:
                status = "eligible" if decision["eligible"] else "rejected"
                print(f"{decision['band_id']}: {status}")
                for reason in decision["reasons"]:
                    print(f"  {reason['code']}: {reason['message']}")
    except ContractError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0
