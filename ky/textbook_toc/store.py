"""M49 index file and build lock; see contracts/textbook_toc.md ("索引文件").

The index of one resource is ``<staging>/textbook_toc/<resource_id>.json``. Contents text comes
from a copyrighted book, so it lives only under ``write_target("staging")``, never in git. An
index is valid only for the PDF it was built from (``source_key``, the same
``<ledger sha256>-<size>-<mtime_ns>`` as M48's cache): a different key means stale, which reads
as "no index". A damaged file is never swallowed: it is a contract error naming the resource,
because silently rebuilding would hide that the file went bad.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from filelock import FileLock, Timeout

from ky.file_io.atomic import replace_bytes
from ky.textbook_text import OutlineEntry
from ky.workspace import Workspace

from .errors import (
    CODE_INDEX_CORRUPT, CODE_OUTSIDE_WORKSPACE, CODE_WRITE_FAILED, LockTimeoutError,
    TextbookTocError,
)
from .model import Check, ParseIssue, TocIndex

INDEX_SCHEMA_VERSION = 1
INDEX_ROOT_NAME = "textbook_toc"
LOCK_FILENAME = ".lock"

# Longest a build waits for another build. A build may recognise scanned pages for minutes, and
# waiting forever would hang whoever started the second one instead of telling them.
LOCK_WAIT_SECONDS = 300


def _require_inside(child: Path, parent: Path, resource_id: str) -> None:
    # Two-step containment (AGENTS.md defect 5): the sub-directory is checked against staging,
    # then the file against the sub-directory, so a link cannot lead out.
    try:
        child.resolve().relative_to(parent.resolve())
    except (ValueError, OSError, RuntimeError) as exc:
        raise TextbookTocError(
            "index path resolves outside the staging directory", resource_id,
            CODE_OUTSIDE_WORKSPACE,
        ) from exc


def index_root(workspace: Workspace, resource_id: str) -> Path:
    """``<staging>/textbook_toc``; nothing is created here."""
    staging = workspace.write_target("staging")
    root = staging / INDEX_ROOT_NAME
    _require_inside(root, staging, resource_id)
    return root


def index_path(workspace: Workspace, resource_id: str) -> Path:
    root = index_root(workspace, resource_id)
    path = root / f"{resource_id}.json"
    _require_inside(path, root, resource_id)
    return path


def lock_wait_limit(max_seconds: float | None, elapsed: float) -> float:
    """Seconds this call may wait for the lock: waiting counts against ``max_seconds``."""
    limit = float(LOCK_WAIT_SECONDS)
    if max_seconds is not None:
        limit = min(limit, max_seconds - elapsed)
    return max(limit, 0.0)


@contextmanager
def build_lock(root: Path, resource_id: str, timeout: float) -> Iterator[None]:
    """Hold ``<root>/.lock`` (the hard ``FileLock``) or raise :class:`LockTimeoutError`."""
    root.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(root / LOCK_FILENAME))
    try:
        lock.acquire(timeout=timeout)
    except Timeout as exc:
        raise LockTimeoutError(resource_id) from exc
    try:
        yield
    finally:
        lock.release()


# ---------------------------------------------------------------- serialisation

def now_text() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _issue_to_json(issue: ParseIssue) -> dict[str, object]:
    return {"number": issue.number, "title": issue.title,
            "printed_page": issue.printed_page, "reason": issue.reason}


def _index_to_json(index: TocIndex) -> dict[str, object]:
    return {
        "schema_version": INDEX_SCHEMA_VERSION,
        "resource_id": index.resource_id,
        "source_key": index.source_key,
        "toc_pages": list(index.toc_pages),
        "offset": index.offset,
        "entries": [{"title": e.title, "page": e.page, "depth": e.depth} for e in index.entries],
        "printed_pages": list(index.printed_pages),
        "verified": index.verified,
        "checks": [{"title": c.title, "page": c.page, "similarity": c.similarity,
                    "passed": c.passed} for c in index.checks],
        "unresolved": [_issue_to_json(issue) for issue in index.unresolved],
        "dropped": [_issue_to_json(issue) for issue in index.dropped],
        "built_at": index.built_at,
    }


def write_index(path: Path, index: TocIndex) -> None:
    """Atomically replace the index file; a failed write leaves the old file untouched."""
    data = json.dumps(_index_to_json(index), ensure_ascii=False, sort_keys=True,
                      indent=1).encode("utf-8")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        replace_bytes(path, data)
    except OSError as exc:
        raise TextbookTocError(
            f"index cannot be written ({type(exc).__name__})", index.resource_id,
            CODE_WRITE_FAILED,
        ) from exc


# ---------------------------------------------------------------- parsing a stored file

class _Corrupt(Exception):
    """Internal: the file is not a valid index; ``read_index`` turns it into the contract error."""


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require(condition: bool, problem: str) -> None:
    if not condition:
        raise _Corrupt(problem)


def _list_of_dicts(data: dict, key: str) -> list[dict]:
    value = data.get(key)
    _require(isinstance(value, list) and all(isinstance(row, dict) for row in value), key)
    return value


def _optional_text(row: dict, key: str) -> str | None:
    value = row.get(key)
    _require(value is None or isinstance(value, str), key)
    return value


def _issues_from_json(data: dict, key: str) -> tuple[ParseIssue, ...]:
    issues = []
    for row in _list_of_dicts(data, key):
        page = row.get("printed_page")
        _require(page is None or _is_int(page), f"{key}.printed_page")
        _require(isinstance(row.get("reason"), str), f"{key}.reason")
        issues.append(ParseIssue(
            _optional_text(row, "number"), _optional_text(row, "title"), page, row["reason"]))
    return tuple(issues)


def _entries_from_json(data: dict) -> tuple[OutlineEntry, ...]:
    entries = []
    for row in _list_of_dicts(data, "entries"):
        _require(isinstance(row.get("title"), str), "entries.title")
        _require(_is_int(row.get("page")) and _is_int(row.get("depth")), "entries.page")
        entries.append(OutlineEntry(row["title"], row["page"], row["depth"]))
    return tuple(entries)


def _checks_from_json(data: dict) -> tuple[Check, ...]:
    checks = []
    for row in _list_of_dicts(data, "checks"):
        similarity = row.get("similarity")
        _require(isinstance(row.get("title"), str) and _is_int(row.get("page")), "checks")
        _require(isinstance(similarity, (int, float)) and not isinstance(similarity, bool),
                 "checks.similarity")
        _require(isinstance(row.get("passed"), bool), "checks.passed")
        checks.append(Check(row["title"], row["page"], float(similarity), row["passed"]))
    return tuple(checks)


def _index_from_json(data: object, resource_id: str) -> TocIndex:
    _require(isinstance(data, dict), "not an object")
    _require(data.get("schema_version") == INDEX_SCHEMA_VERSION, "schema_version")
    _require(data.get("resource_id") == resource_id, "resource_id")
    _require(isinstance(data.get("source_key"), str), "source_key")
    pages = data.get("toc_pages")
    _require(isinstance(pages, list) and len(pages) == 2 and all(_is_int(p) for p in pages),
             "toc_pages")
    offset = data.get("offset")
    _require(offset is None or _is_int(offset), "offset")
    printed = data.get("printed_pages")
    _require(isinstance(printed, list) and all(_is_int(p) for p in printed), "printed_pages")
    entries = _entries_from_json(data)
    _require(len(entries) == len(printed), "printed_pages length")
    _require(isinstance(data.get("verified"), bool), "verified")
    _require(not data["verified"] or offset is not None, "verified without offset")
    _require(isinstance(data.get("built_at"), str), "built_at")
    return TocIndex(
        resource_id=resource_id, source_key=data["source_key"], toc_pages=(pages[0], pages[1]),
        offset=offset, entries=entries, printed_pages=tuple(printed), verified=data["verified"],
        checks=_checks_from_json(data), unresolved=_issues_from_json(data, "unresolved"),
        dropped=_issues_from_json(data, "dropped"), built_at=data["built_at"],
    )


def read_index(path: Path, resource_id: str) -> TocIndex | None:
    """The stored index, ``None`` when there is no file; a damaged file is a contract error."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise TextbookTocError(
            f"index cannot be read ({type(exc).__name__}); rebuild it", resource_id,
            CODE_INDEX_CORRUPT,
        ) from exc
    try:
        return _index_from_json(json.loads(raw.decode("utf-8")), resource_id)
    except (ValueError, _Corrupt) as exc:
        problem = str(exc) if isinstance(exc, _Corrupt) else "not valid UTF-8 JSON"
        raise TextbookTocError(
            f"index file is damaged ({problem}); rebuild it", resource_id, CODE_INDEX_CORRUPT,
        ) from exc
