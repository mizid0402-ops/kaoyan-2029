"""M49 textbook table of contents; see contracts/textbook_toc.md.

Turns the printed contents pages of a scanned textbook into an index from section titles to PDF
pages: the contents text comes from M48, the lines are parsed by a program (no AI), and the
offset between printed and PDF page numbers is sample-checked before the index counts as usable.
Public ports: ``build_toc``, ``read_toc``, ``toc_entries``, ``entry_range``. The CLI entry is
``ky.textbook_toc.cli``. Only public ports of M0 / M2 / M13 / M48 are used.
"""

from .errors import LockTimeoutError, TextbookTocError
from .model import (
    Check, ParsedEntry, ParseIssue, ParseResult, TocBuildResult, TocIndex,
)
from .parse import parse_toc
from .port import build_toc, entry_range, read_toc, toc_entries
from .source import PageSource

__all__ = [
    "Check", "LockTimeoutError", "PageSource", "ParseIssue", "ParseResult", "ParsedEntry",
    "TextbookTocError", "TocBuildResult", "TocIndex", "build_toc", "entry_range", "parse_toc",
    "read_toc", "toc_entries",
]
