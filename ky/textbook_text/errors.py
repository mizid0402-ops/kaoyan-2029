"""M48 error types; see contracts/textbook_text.md ("错误与退出码").

Every M48 error is a :class:`ContractError` whose ``path`` is the resource id (or the argument
name when there is no resource yet). ``code`` tells callers apart what went wrong, so nobody
has to match message text (AGENTS.md defect 3). Messages carry only resource ids, page numbers
and problem types: never textbook text and never absolute paths.
"""

from __future__ import annotations

from ky.models import ContractError

CODE_BAD_ARGUMENT = "bad_argument"
CODE_NOT_FOUND = "not_found"
CODE_NOT_USABLE = "not_usable"
CODE_OUTSIDE_WORKSPACE = "outside_workspace"
CODE_FILE_MISSING = "file_missing"
CODE_NOT_PDF = "not_pdf"
CODE_OCR_UNAVAILABLE = "ocr_unavailable"
CODE_LOCK_TIMEOUT = "lock_timeout"
CODE_BAD_INPUT = "bad_input"


class TextbookTextError(ContractError):
    """A contract violation of M48 with a stable machine-readable ``code``."""

    def __init__(self, message: str, path: str, code: str) -> None:
        super().__init__(message, path)
        self.code = code


class LockTimeoutError(TextbookTextError):
    """The recognition lock stayed taken for the whole wait; the CLI maps it to exit 3."""

    def __init__(self, resource_id: str) -> None:
        super().__init__(
            "another textbook recognition is running", resource_id, CODE_LOCK_TIMEOUT,
        )
