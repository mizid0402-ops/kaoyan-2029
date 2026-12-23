"""M74 command executor (contracts/ai_draft.md); internal, no public ports."""

import sys
from pathlib import Path

from ky.models import ContractError

from .models import Executor, TransportFailure
from .process import run_process


def run(executor: Executor, reply: Path) -> None:
    profile = executor.profile
    argv = [arg.replace("{task_dir}", str(reply.parent))
            .replace("{task_file}", str(reply.with_name("TASK.md")))
            .replace("{error_file}", str(reply.with_name("error.json")))
            .replace("{reply_file}", str(reply)) for arg in profile["argv"]]
    if Path(argv[0]).suffix.lower() == ".py":
        argv = [sys.executable, "-X", "utf8", *argv]
    try:
        code = run_process(argv, cwd=reply.parent, timeout_seconds=profile["timeout_seconds"])
    except OSError as exc:
        raise ContractError("无法启动执行命令", f"profiles.{executor.name}.argv") from exc
    if code:
        raise TransportFailure(f"exit_{code}")
    if not reply.is_file():
        raise TransportFailure("no_result")
