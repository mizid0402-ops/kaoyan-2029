"""M48 page cache and recognition lock; see contracts/textbook_text.md ("缓存与过期").

Public to the package: :class:`PageCache`, :func:`cache_directory`, :func:`recognition_lock`
and :func:`lock_wait_limit`. The cache lives only under ``write_target("staging")``; textbook
text is a derivative of copyrighted material and must never reach git.

One JSON file per page (``page-0050.json``). An entry is valid only for the PDF it was made
from: ``source_key`` is ``<ledger sha256>-<size>-<mtime_ns>``.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from filelock import FileLock, Timeout

from ky.file_io.atomic import replace_bytes
from ky.workspace import Workspace

from .errors import CODE_OUTSIDE_WORKSPACE, LockTimeoutError, TextbookTextError
from .model import METHOD_OCR, METHOD_TEXT_LAYER, PageText

CACHE_SCHEMA_VERSION = 1
CACHE_ROOT_NAME = "textbook_text"
LOCK_FILENAME = ".lock"

# Longest a call waits for another recognition run. A scanned page takes ~10 s, so a run of
# many pages can legitimately hold the lock for minutes; waiting forever would hang the
# unattended daily run instead of letting it continue with the pages it already has.
LOCK_WAIT_SECONDS = 300

CACHE_HIT = "hit"
CACHE_MISS = "miss"
CACHE_STALE = "stale"
CACHE_CORRUPT = "corrupt"

_METHODS = frozenset({METHOD_TEXT_LAYER, METHOD_OCR})


@dataclass(frozen=True)
class CacheLookup:
    """``state`` is one of the ``CACHE_*`` names; ``entry`` is set only for ``CACHE_HIT``."""

    state: str
    entry: PageText | None = None


def _require_inside(child: Path, parent: Path, resource_id: str) -> None:
    # Two-step containment (AGENTS.md defect 5): the sub-directory is checked against its
    # parent, then the target against the sub-directory, so a link cannot lead out.
    try:
        child.resolve().relative_to(parent.resolve())
    except (ValueError, OSError, RuntimeError) as exc:
        raise TextbookTextError(
            "cache path resolves outside the staging directory", resource_id,
            CODE_OUTSIDE_WORKSPACE,
        ) from exc


def cache_directory(workspace: Workspace, resource_id: str) -> Path:
    """``<staging>/textbook_text/<resource_id>``; nothing is created here."""
    staging = workspace.write_target("staging")
    root = staging / CACHE_ROOT_NAME
    _require_inside(root, staging, resource_id)
    directory = root / resource_id
    _require_inside(directory, root, resource_id)
    return directory


class PageCache:
    """Reads and writes the per-page JSON files of one resource."""

    def __init__(self, directory: Path, resource_id: str, source_key: str) -> None:
        self.directory = directory
        self.resource_id = resource_id
        self.source_key = source_key

    def page_path(self, page: int) -> Path:
        return self.directory / f"page-{page:04d}.json"

    def load(self, page: int) -> CacheLookup:
        try:
            raw = self.page_path(page).read_bytes()
        except FileNotFoundError:
            return CacheLookup(CACHE_MISS)
        except OSError:
            return CacheLookup(CACHE_CORRUPT)
        parsed = self._parse(raw, page)
        if parsed is None:
            return CacheLookup(CACHE_CORRUPT)
        entry, source_key = parsed
        if source_key != self.source_key:
            return CacheLookup(CACHE_STALE)
        return CacheLookup(CACHE_HIT, entry)

    def store(self, entry: PageText) -> None:
        payload = {
            "schema_version": CACHE_SCHEMA_VERSION, "resource_id": entry.resource_id,
            "page": entry.page, "method": entry.method, "text": entry.text,
            "confidence": entry.confidence, "engine": entry.engine,
            "source_key": self.source_key,
        }
        data = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        self.directory.mkdir(parents=True, exist_ok=True)
        replace_bytes(self.page_path(entry.page), data)

    def _parse(self, raw: bytes, page: int) -> tuple[PageText, str] | None:
        """The entry and its source key, or ``None`` when the file is not a valid entry."""
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        checks = (
            data.get("schema_version") == CACHE_SCHEMA_VERSION,
            data.get("resource_id") == self.resource_id,
            data.get("page") == page and type(data.get("page")) is int,
            data.get("method") in _METHODS,
            isinstance(data.get("text"), str),
            _is_optional_number(data.get("confidence")),
            data.get("engine") is None or isinstance(data.get("engine"), str),
            isinstance(data.get("source_key"), str),
        )
        if not all(checks):
            return None
        entry = PageText(
            resource_id=self.resource_id, page=page, method=data["method"], text=data["text"],
            confidence=data["confidence"], engine=data["engine"],
        )
        return entry, data["source_key"]


def _is_optional_number(value: object) -> bool:
    if value is None:
        return True
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def lock_wait_limit(max_seconds: float | None, elapsed: float) -> float:
    """Seconds this call may wait for the lock: waiting counts against ``max_seconds``."""
    limit = float(LOCK_WAIT_SECONDS)
    if max_seconds is not None:
        limit = min(limit, max_seconds - elapsed)
    return max(limit, 0.0)


@contextmanager
def recognition_lock(root: Path, resource_id: str, timeout: float) -> Iterator[None]:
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
