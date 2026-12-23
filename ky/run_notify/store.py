"""M52 per-day notice ledger; see contracts/run_notify.md.

Public interface: :func:`ledger_path`, :func:`load_sent` and :func:`record_sent`.
``staging/run_notify/<D>.json`` remembers which notices were already delivered that day. It is
a plain replaced file (not write-once), so ``replace_bytes`` is enough; the directory is only
created when something is recorded.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from ky.models import ContractError
from ky.file_io.atomic import replace_bytes
from ky.workspace import Workspace

LEDGER_DIRNAME = "run_notify"
LEDGER_SCHEMA_VERSION = 1
_ENTRY_KEYS = ("source", "status", "reason", "at")


def ledger_path(workspace: Workspace, day: date) -> Path:
    """``staging/run_notify/<D>.json`` under the registered write root (not created here)."""
    return workspace.write_target("staging") / LEDGER_DIRNAME / f"{day.isoformat()}.json"


def load_sent(path: Path, day: date) -> list[dict[str, str]]:
    """The notices delivered that day; a missing file means none (nothing is created)."""
    if not path.exists():
        return []
    try:
        document = json.loads(path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ContractError("notice ledger is not valid JSON", path.as_posix()) from exc
    if not _has_ledger_shape(document, day):
        raise ContractError("notice ledger has an unexpected shape", path.as_posix())
    return document["sent"]


def record_sent(path: Path, day: date, sent: list[dict[str, str]], entry: dict[str, str]) -> None:
    """Write the ledger again with ``entry`` appended to the ``sent`` list read earlier."""
    document: dict[str, Any] = {
        "schema_version": LEDGER_SCHEMA_VERSION, "date": day.isoformat(),
        "sent": [*sent, entry],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    replace_bytes(path, payload.encode("utf-8"))


def _has_ledger_shape(document: object, day: date) -> bool:
    if not isinstance(document, dict):
        return False
    if document.get("schema_version") != LEDGER_SCHEMA_VERSION:
        return False
    if document.get("date") != day.isoformat():
        return False
    sent = document.get("sent")
    return isinstance(sent, list) and all(_is_entry(item) for item in sent)


def _is_entry(item: object) -> bool:
    return isinstance(item, dict) and all(isinstance(item.get(key), str) for key in _ENTRY_KEYS)
