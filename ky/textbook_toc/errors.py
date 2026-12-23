"""M49 error types; see contracts/textbook_toc.md ("错误")。

Every M49 error is a :class:`ContractError` whose ``path`` is the resource id (or the argument
name when there is no resource yet). ``code`` tells callers apart what went wrong, so nobody has
to match message text (AGENTS.md defect 3). The codes shared with M48 use the same strings, but
M49 defines its own: M48 does not export its error codes. Messages carry only resource ids, page
numbers and problem types: never textbook text and never absolute paths.
"""

from __future__ import annotations

from ky.models import ContractError

CODE_BAD_ARGUMENT = "bad_argument"
CODE_NOT_FOUND = "not_found"
CODE_NOT_USABLE = "not_usable"
CODE_OUTSIDE_WORKSPACE = "outside_workspace"
CODE_FILE_MISSING = "file_missing"
CODE_NOT_PDF = "not_pdf"
CODE_LOCK_TIMEOUT = "lock_timeout"
CODE_INDEX_CORRUPT = "index_corrupt"
CODE_WRITE_FAILED = "write_failed"


class TextbookTocError(ContractError):
    """A contract violation of M49 with a stable machine-readable ``code``."""

    def __init__(self, message: str, path: str, code: str) -> None:
        super().__init__(message, path)
        self.code = code


class LockTimeoutError(TextbookTocError):
    """The index lock stayed taken for the whole wait; the CLI maps it to exit 3."""

    def __init__(self, resource_id: str) -> None:
        super().__init__(
            "another textbook index build is running", resource_id, CODE_LOCK_TIMEOUT,
        )
