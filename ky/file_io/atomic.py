"""M13 atomic writes and file helpers; see ``contracts/day_plan_store.md``.

Public interface: ``replace_bytes``, ``replace_checked``, ``write_once_checked`` and
``PublishError``.
Replacing the directory entry from a sibling temporary avoids writing through a hard link.
"""

from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path
from typing import Callable

__all__ = ["PublishError", "replace_bytes", "replace_checked", "write_once_checked"]


class PublishError(OSError):
    """``os.link`` could not publish a verified temporary; the link error is ``__cause__``.

    Separate from errors writing or checking the temporary, so a caller can translate only the
    publish step (M27 freeze events keep their old messages this way).
    """


def replace_bytes(
    path: str | Path,
    data: bytes,
    *,
    check_temporary: Callable[[Path], object] | None = None,
) -> None:
    """Atomically replace ``path`` with ``data`` using a temporary sibling file.

    The parent directory must already exist. ``os.replace`` swaps the target directory entry
    instead of opening the old inode, so other hard links keep their original bytes.
    ``check_temporary`` (optional) sees the temporary path after it is created and before any
    data is written; if it raises, the temporary is removed and nothing is replaced. M29 uses it
    so its personal-data isolation check covers this temporary too (sol round 236 R1).
    """
    target = Path(path)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent,
    )
    temporary = Path(temporary_name)
    try:
        if check_temporary is not None:
            try:
                check_temporary(temporary)
            except BaseException:
                os.close(descriptor)
                raise
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def replace_checked(final_path: Path, data: bytes, *, reread_check) -> None:
    """Write ``data`` to a temp file next to ``final_path``, verify it via ``reread_check``,
    then ``os.replace`` it into place. Cleans up the temp file on any failure; never touches an
    existing file at ``final_path``."""
    final_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = final_path.with_name(f".{final_path.name}.{uuid.uuid4().hex}.tmp")
    committed = False
    try:
        temp_path.write_bytes(data)
        reread_check(temp_path)
        os.replace(temp_path, final_path)
        committed = True
    finally:
        if not committed:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass


def write_once_checked(final_path: Path, data: bytes, *, reread_check) -> None:
    """Verify a temporary record, then publish it without replacing an existing path.

    ``os.link`` fails atomically when the target exists, so two writers that picked the same
    sequence cannot overwrite each other; a failed link raises :class:`PublishError`.
    No cross-process lock is kept for that single-user
    race (AGENTS.md threat model; round 124 review).
    """
    final_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = final_path.with_name(f".{final_path.name}.{uuid.uuid4().hex}.tmp")
    published = False
    try:
        temp_path.write_bytes(data)
        reread_check(temp_path)
        try:
            os.link(temp_path, final_path)
        except OSError as exc:
            raise PublishError(str(exc)) from exc
        published = True
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            # sol 283 M2: after link, a temp-file cleanup error cannot undo publication.
            if not published:
                raise
