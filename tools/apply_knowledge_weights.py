"""Write the confidence-weighted knowledge-point distribution back into the exam indexes.

Source of truth: data/review_weights/topic_weights.json's `per_question`, produced by
three independent model coders whose per-node confidence was averaged and rounded to 3
decimal places (see that file's `meta`). This script only *transcribes* that distribution
into data/exam_questions/{subj}_index_{year}.json -- it never recomputes or rebalances a
weight itself. If the source says a distribution sums to 0.998, the index says 0.998.

For each entry this sets:
  * knowledge_point_weights = the distribution, verbatim, in its original key order
  * knowledge_point_id      = the argmax of that distribution (ties broken by first
                               occurrence in the source's own key order -- the same rule
                               `max(dict, key=...)` uses, and the same rule
                               tools/verify_408_index.py's argmax check uses, so the two
                               never disagree)
  * knowledge_point_status  = assigned_multi_model if the distribution has exactly one node
                               (all three coders converged on it independently -- "reviewed"
                               by a human is a different, stronger claim this script cannot
                               make, so it never writes assigned_reviewed), else
                               assigned_unreviewed

A question missing from `per_question` is left completely untouched (still null /
not_assigned) and reported separately -- this script does not guess a mapping for it.

A distribution whose weights don't sum to 1.0 within the shared M6
WEIGHT_SUM_TOLERANCE is refused for that entry (not silently renormalised) and reported;
every other entry in the same file still gets written.

Usage:
  py -3.12 tools/apply_knowledge_weights.py --check     # dry run, no files written
  py -3.12 tools/apply_knowledge_weights.py              # writes, then prints a summary
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ky.exam.topic_weights import (  # noqa: E402
    apply_distributions_to_index,
    distributions_from_weights,
)
from ky.workspace import load_workspace  # noqa: E402

TOPIC_WEIGHTS = ROOT / "data" / "review_weights" / "topic_weights.json"

def _registered_indexes() -> list[Path]:
    workspace = load_workspace(ROOT / "kaoyan.workspace.yaml")
    paths = [
        path
        for subject in workspace.exam_indexes
        for path in workspace.require_all(f"reference.exam_indexes.{subject}")
    ]
    return sorted(paths)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="dry run: report only, write nothing")
    args = ap.parse_args()

    weights = json.loads(TOPIC_WEIGHTS.read_text(encoding="utf-8"))
    distributions = distributions_from_weights(weights)
    targets = _registered_indexes()
    if not targets:
        print("no registered exam indexes", file=sys.stderr)
        return 2

    totals = {"written": 0, "unchanged": 0, "missing": 0, "rejected": 0, "single": 0, "spread": 0}
    any_rejected = False

    for path in targets:
        index = json.loads(path.read_text(encoding="utf-8"))
        result = apply_distributions_to_index(index, distributions)
        totals["written"] += result["written"]
        totals["unchanged"] += result["unchanged"]
        totals["missing"] += len(result["missing"])
        totals["rejected"] += len(result["rejected"])
        totals["single"] += result["single"]
        totals["spread"] += result["spread"]

        print(
            f"{path.name}: write={result['written']} unchanged={result['unchanged']} "
            f"missing={len(result['missing'])} rejected={len(result['rejected'])} "
            f"single_node={result['single']} spread={result['spread']}"
        )
        for qid in result["missing"]:
            print(f"   - missing from topic_weights.json: {qid}")
        for qid, reason in result["rejected"]:
            print(f"   - REJECTED {qid}: {reason}")
            any_rejected = True

        if not args.check:
            path.write_text(
                json.dumps(result["data"], ensure_ascii=False, indent=2),
                encoding="utf-8",
                newline="\n",
            )

    print(
        f"\nTOTAL {'(dry run, nothing written) ' if args.check else ''}"
        f"write={totals['written']} unchanged={totals['unchanged']} "
        f"missing={totals['missing']} rejected={totals['rejected']} "
        f"single_node={totals['single']} spread={totals['spread']}"
    )
    return 1 if any_rejected else 0


if __name__ == "__main__":
    sys.exit(main())
