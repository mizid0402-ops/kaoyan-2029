"""M74 subprocess runner (contracts/ai_draft.md); internal, no public ports.

已知缺口：与 M47 ``ky/daily_run/runner.py`` 相同，脱离进程树的孙进程
无法通过 ``taskkill /T`` 结束；以后提升为底座端口时一起考虑 Windows Job Object。
"""

import os
import signal
import subprocess
import sys
from pathlib import Path

from .models import TransportFailure


def _kill_process_tree(process: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, check=False,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        process.kill()
    except ProcessLookupError:
        pass


def run_process(argv: list[str], *, cwd: Path, timeout_seconds: int) -> int:
    options = ({"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32"
               else {"start_new_session": True})
    with subprocess.Popen(
        argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, **options,
    ) as process:
        try:
            return process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            _kill_process_tree(process)
            process.wait()
            raise TransportFailure("timeout") from None
