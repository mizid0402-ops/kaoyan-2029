"""M41 transactional local records; see contracts/vocabulary_review.md.

Internal interfaces: database, insert_record, read_records. SQLite transactions keep
event publication and retries atomic even when the local service is interrupted.
"""

import json
import sqlite3
from contextlib import contextmanager

from ky.models import ContractError
from ky.workspace import Workspace


@contextmanager
def database(workspace: Workspace, *, writing: bool = False):
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if workspace.vocabulary_review is None:
        if writing:
            raise ContractError("not registered", "state.vocabulary_review")
        yield None
        return
    root = workspace.write_target("state.vocabulary_review")
    path = root / "practice.sqlite"
    connection = None
    try:
        if writing:
            root.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(path)
            connection.execute(
                "CREATE TABLE IF NOT EXISTS records ("
                "sequence INTEGER PRIMARY KEY, record_id TEXT UNIQUE NOT NULL, "
                "payload TEXT NOT NULL)"
            )
        elif path.exists():
            connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        if connection is None:
            yield None
        else:
            with connection:
                yield connection
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise ContractError(f"cannot access vocabulary records: {exc}", str(path)) from exc
    finally:
        if connection is not None:
            connection.close()


def insert_record(workspace, record):
    payload = json.dumps(record, ensure_ascii=False, sort_keys=True)
    with database(workspace, writing=True) as connection:
        previous = connection.execute(
            "SELECT payload FROM records WHERE record_id = ?", (record["record_id"],),
        ).fetchone()
        if previous is not None:
            if previous[0] != payload:
                raise ContractError("record id reused with different content", "record_id")
            return False
        connection.execute(
            "INSERT INTO records (record_id, payload) VALUES (?, ?)",
            (record["record_id"], payload),
        )
    return True


def read_records(workspace):
    with database(workspace) as connection:
        if connection is None:
            return []
        return [json.loads(row[0]) for row in connection.execute(
            "SELECT payload FROM records ORDER BY sequence",
        )]
