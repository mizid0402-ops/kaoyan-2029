"""M74 draft execution (contracts/ai_draft.md); public ports: run_pack, collect_result."""

from pathlib import Path

from ky.file_io.atomic import replace_bytes
from ky.models import ContractError

from . import anthropic_messages, command, manual, openai_chat
from .http import api_key
from .models import DraftOutcome, Executor, Pack, Problem, TransportFailure, Validate
from .result import check_result
from .storage import latest_attempt, read_status, reply_path, write_attempt, write_json

_LIMIT = 2
_HTTP_RUNNERS = {"openai_chat": openai_chat.run, "anthropic_messages": anthropic_messages.run}
_TRANSPORT_HINT = "未收到完整回件；请检查执行档与服务，不会自动重发"
_EXHAUSTED_HINT = "本包已用完两次调用；请人工修正回件或另开任务包"
_EXHAUSTED_CLOSED_HINT = (
    "本包已用完两次调用；此路径不再收件，请改为手填（另开新路径）或另开任务包"
)


def _transport_failed(status: list[dict], number: int) -> bool:
    # The ledger marks a call that returned no reply as "failed", apart from a rejected
    # reply, so a caller's problem code never closes an attempt (Astra J4-3a round 3).
    return bool(status) and status[-1]["n"] == number and status[-1]["outcome"] == "failed"


def _current_result(
    pack: Pack, status: list[dict], number: int, validate: Validate,
) -> DraftOutcome:
    name = status[-1]["executor"] if status and status[-1]["n"] == number else "manual"
    reply = reply_path(pack, number or 1)
    # A failed attempt is closed: a file a leftover worker writes later is not its reply
    # (Astra J4-3a round 2).
    if _transport_failed(status, number):
        return _needs_action(reply, name, len(status), status[-1]["code"], _TRANSPORT_HINT)
    return check_result(reply, validate, len(status), name)


def collect_result(pack: Pack, *, validate: Validate) -> DraftOutcome:
    """Check only the latest reply, without writing files or invoking an executor."""
    status = read_status(pack)
    return _current_result(pack, status, latest_attempt(pack, status), validate)


def _needs_action(reply: Path, name: str, attempts: int, code: str, hint: str) -> DraftOutcome:
    return DraftOutcome("needs_action", None, (Problem(code, "", hint),), attempts, name, reply)


def _stopped(outcome: DraftOutcome) -> bool:
    return bool(outcome.problems and outcome.problems[0].code == "stopped")


def _invoke(
    pack: Pack, executor: Executor, reply: Path, problems: tuple[Problem, ...], key: str | None,
) -> None:
    if executor.kind == "command":
        command.run(executor, reply)
    else:
        text = _HTTP_RUNNERS[executor.kind](executor, pack, problems, key)
        replace_bytes(reply, text.encode("utf-8"))


def _finish_attempt(
    pack: Pack, status: list[dict], outcome: DraftOutcome, *, failed: bool = False,
) -> None:
    status[-1].update(outcome="failed" if failed else outcome.status,
                      code=outcome.problems[0].code if outcome.problems else None)
    write_json(pack.path / "status.json", status)


def _execute_attempt(
    pack: Pack, executor: Executor, number: int, status: list[dict], validate: Validate,
    problems: tuple[Problem, ...], key: str | None,
) -> tuple[DraftOutcome, bool]:
    ledger = pack.path / "status.json"
    entry = {"n": number, "executor": executor.name, "outcome": "running", "code": None}
    status.append(entry)
    # Reserve the call before making it: a crash or timeout may still incur a charge (D13).
    write_json(ledger, status)
    reply = write_attempt(pack, number, problems)
    try:
        _invoke(pack, executor, reply, problems, key)
    except TransportFailure as exc:
        if reply.is_file():
            reply.rename(reply.with_name("result.failed.json"))
        outcome = _needs_action(reply, executor.name, len(status), exc.code, _TRANSPORT_HINT)
        retry, failed = False, True
    except ContractError:
        entry.update(outcome="failed", code="contract_error")
        write_json(ledger, status)
        raise
    else:
        outcome = check_result(reply, validate, len(status), executor.name)
        retry = outcome.status == "needs_action" and not _stopped(outcome)
        failed = False
    _finish_attempt(pack, status, outcome, failed=failed)
    return outcome, retry


def run_pack(pack: Pack, executor: Executor, *, validate: Validate) -> DraftOutcome:
    """Use an existing reply or execute, with one retry only for a rejected reply."""
    status = read_status(pack)
    latest = latest_attempt(pack, status)
    current = _current_result(pack, status, latest, validate)
    if current.status == "accepted" or _stopped(current):
        if status and status[-1]["n"] == latest and status[-1]["outcome"] == "running":
            _finish_attempt(pack, status, current)
        return current
    closed = _transport_failed(status, latest)
    if executor.kind == "manual":
        # Switching to manual after a failed call opens a fresh directory for the reply.
        return manual.await_result(pack, latest + 1 if closed else latest or 1, len(status))
    if len(status) >= _LIMIT:
        hint = _EXHAUSTED_CLOSED_HINT if closed else _EXHAUSTED_HINT
        return _needs_action(current.reply_path, executor.name, len(status), "attempts_exhausted",
                             hint)
    key = api_key(executor) if executor.kind in _HTTP_RUNNERS else None
    problems = current.problems if status and not closed else ()
    outcome, retry = _execute_attempt(pack, executor, latest + 1, status, validate, problems, key)
    if retry and len(status) < _LIMIT:
        outcome, _ = _execute_attempt(pack, executor, latest + 2, status, validate,
                                      outcome.problems, key)
    return outcome
