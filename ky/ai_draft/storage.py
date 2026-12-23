"""M74 task pack storage (contracts/ai_draft.md); public port: prepare_pack."""

import json
from dataclasses import asdict
from pathlib import Path
from typing import Mapping

from ky.file_io.atomic import replace_bytes
from ky.workspace import Workspace

from .models import Pack, Problem, TaskSpec
from .template import file_task, json_text


def reply_path(pack: Pack, number: int) -> Path:
    return pack.path / "attempts" / f"{number:02d}" / "result.json"


def write_json(path: Path, value: object) -> None:
    replace_bytes(path, (json_text(value) + "\n").encode("utf-8"))


def _write_pack_files(
    path: Path, pack: Pack, reply: Path, problems: tuple[Problem, ...] = (),
) -> None:
    path.mkdir(parents=True, exist_ok=True)
    write_json(path / "input.json", dict(pack.payload))
    write_json(path / "output.schema.json", dict(pack.spec.schema))
    write_json(path / "example.json", dict(pack.spec.example))
    if problems:
        write_json(path / "error.json", [asdict(problem) for problem in problems])
    replace_bytes(path / "TASK.md", file_task(pack, reply, problems).encode("utf-8"))


def read_status(pack: Pack) -> list[dict]:
    try:
        return json.loads((pack.path / "status.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def latest_attempt(pack: Pack, status: list[dict]) -> int:
    # A manual directory has no ledger entry; a reserved model call may not have a directory.
    dirs = [int(path.name) for path in (pack.path / "attempts").glob("[0-9][0-9]")
            if path.is_dir()]
    return max([entry["n"] for entry in status] + dirs, default=0)


def write_attempt(pack: Pack, number: int, problems: tuple[Problem, ...] = ()) -> Path:
    reply = reply_path(pack, number)
    _write_pack_files(reply.parent, pack, reply, problems)
    return reply


def prepare_pack(ws: Workspace, *, pack_id: str, spec: TaskSpec, payload: Mapping) -> Pack:
    """Write the pack inputs without changing any earlier attempt."""
    pack = Pack(ws.write_target("staging") / "ai_draft" / pack_id, pack_id, spec, payload)
    _write_pack_files(pack.path, pack, reply_path(pack, 1))
    return pack
