"""M74 reply checking (contracts/ai_draft.md); internal, no public ports."""

import json
from pathlib import Path

from .models import DraftOutcome, Problem, Validate


def _not_json(reply: Path, attempts: int, executor: str) -> DraftOutcome:
    problem = Problem("not_json", "", "只交一个 JSON 对象，不要其他文字")
    return DraftOutcome("needs_action", None, (problem,), attempts, executor, reply)


def check_result(reply: Path, validate: Validate, attempts: int, executor: str) -> DraftOutcome:
    try:
        text = reply.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return DraftOutcome("awaiting_result", None, (), attempts, executor, reply)
    except UnicodeDecodeError:
        return _not_json(reply, attempts, executor)
    if text.startswith("```") and text.endswith("```"):
        text = "\n".join(text.splitlines()[1:-1])
    try:
        obj = json.loads(text)
    except ValueError:
        return _not_json(reply, attempts, executor)
    if not isinstance(obj, dict):
        problems = (Problem("not_object", "", "最外层必须是一个 JSON 对象"),)
    elif obj.keys() == {"stop"} and isinstance(obj["stop"], str):
        problems = (Problem("stopped", "", obj["stop"][:200]),)
    else:
        problems = tuple(validate(obj))
    if problems:
        return DraftOutcome("needs_action", None, problems, attempts, executor, reply)
    return DraftOutcome("accepted", obj, (), attempts, executor, reply)
