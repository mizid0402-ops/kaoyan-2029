"""M52 run notice; see contracts/run_notify.md.

Public interface: :class:`Notice`, :func:`send_notice` and ``SCRIPT_TIMEOUT_SECONDS``.
``send_notice`` turns one notice into at most one call of the registered
``settings.notify_script`` per day and notice key, and returns a fixed code. It knows nothing
about M47: the caller decides which states are worth a notice and passes the function that
runs the script (so this module never imports ``ky.daily_run``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

from ky.models import ContractError
from ky.workspace import Workspace

from .store import ledger_path, load_sent, record_sent

NOT_REGISTERED = "not_registered"
DUPLICATE = "duplicate"
SENT = "sent"
FAILED_EXIT = "failed_exit"
FAILED_TIMEOUT = "failed_timeout"

# A notice script only shows a message; one that is slower must not hold up the hourly run.
SCRIPT_TIMEOUT_SECONDS = 60
MAX_TEXT_CHARS = 200

ScriptRunner = Callable[[Path, Sequence[str], float], "int | None"]


@dataclass(frozen=True)
class Notice:
    """One thing the user should look at; ``(source, status, reason)`` is the dedup key."""

    source: str
    day: date
    status: str
    reason: str
    log_file: Path | None


def send_notice(
    workspace: Workspace, notice: Notice, *, run_script: ScriptRunner,
    now: datetime | None = None,
) -> str:
    """Call the registered notice script once per day and key; see the module docstring."""
    _validate(workspace, notice, run_script, now)
    if workspace.notify_script is None:
        return NOT_REGISTERED
    path = ledger_path(workspace, notice.day)
    sent = load_sent(path, notice.day)
    key = _key(notice)
    if any((item["source"], item["status"], item["reason"]) == key for item in sent):
        return DUPLICATE
    script = workspace.require("settings.notify_script")
    code = run_script(script, _script_args(notice), SCRIPT_TIMEOUT_SECONDS)
    if code is None:
        return FAILED_TIMEOUT
    if code != 0:
        return FAILED_EXIT
    # Called first, recorded second: a kill in between means one extra notice, never a lost one.
    stamp = (now or datetime.now(timezone.utc).astimezone()).isoformat(timespec="seconds")
    record_sent(path, notice.day, sent, {
        "source": notice.source, "status": notice.status, "reason": notice.reason, "at": stamp,
    })
    return SENT


def _key(notice: Notice) -> tuple[str, str, str]:
    return (notice.source, notice.status, notice.reason)


def _script_args(notice: Notice) -> list[str]:
    args = ["--source", notice.source, "--date", notice.day.isoformat(),
            "--status", notice.status, "--reason", notice.reason]
    if notice.log_file is not None:
        args += ["--log-file", str(notice.log_file)]
    return args


def _validate(workspace: object, notice: object, run_script: object, now: object) -> None:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected a Workspace", "workspace")
    if not isinstance(notice, Notice):
        raise ContractError("expected a Notice", "notice")
    for name in ("source", "status", "reason"):
        _validate_text(getattr(notice, name), f"notice.{name}")
    if not isinstance(notice.day, date) or isinstance(notice.day, datetime):
        raise ContractError("expected a date", "notice.day")
    if notice.log_file is not None and not isinstance(notice.log_file, Path):
        raise ContractError("expected a Path or None", "notice.log_file")
    if now is not None and (not isinstance(now, datetime) or now.utcoffset() is None):
        raise ContractError("expected a timezone-aware datetime or None", "now")
    if not callable(run_script):
        raise ContractError("expected a callable", "run_script")


def _validate_text(value: object, name: str) -> None:
    if not isinstance(value, str) or len(value.splitlines()) != 1:
        raise ContractError("expected a non-empty single-line string", name)
    if len(value) > MAX_TEXT_CHARS:
        raise ContractError(f"longer than {MAX_TEXT_CHARS} characters", name)
