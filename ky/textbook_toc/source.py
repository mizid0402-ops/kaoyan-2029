"""M49 page-text seam; see contracts/textbook_toc.md ("与 M48 的接口").

``PageSource`` is the one place M49 gets page text: ``source(first, last, max_seconds)`` returns
an M48 ``PageResult`` for the PDF pages ``first..last`` (one contiguous interval, as M48's
``read_pages`` takes). The default wraps M48's public ``read_pages``; tests inject a fake that
returns synthetic text. :class:`PageFetcher` adds the time budget and sorts the pages M48 could
not deliver into "try again later" (``missing``) and "will keep failing" (``unreadable``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping

from ky.textbook_text import PageResult, read_pages
from ky.workspace import Workspace

PageSource = Callable[[int, int, "float | None"], PageResult]
Clock = Callable[[], float]

# M48 reports this when one call asked for more pages than it may start; the pages are fine and
# the next call continues, so it is "missing", never "unreadable".
_REASON_OVER_LIMIT = "over_limit"

# What a used-up budget is passed to ``source`` as. M48 refuses ``max_seconds=0``, and a tiny
# positive value does what is wanted: M48 reads its cache without looking at the clock, so pages
# already recognised still come back, while it starts no new page once this has run out. A rerun
# therefore gets through the cached part of the work at once.
EXHAUSTED_BUDGET_SECONDS = 0.001


def default_source(workspace: Workspace, resource_id: str) -> PageSource:
    """The M48-backed source; scanned pages are recognised and cached by M48."""

    def read(first: int, last: int, max_seconds: float | None) -> PageResult:
        return read_pages(workspace, resource_id, first, last, max_seconds=max_seconds)

    return read


@dataclass(frozen=True)
class FetchedPages:
    """What one fetch got: texts by page, pages that keep failing, pages not done yet."""

    texts: Mapping[int, str]
    unreadable: tuple[int, ...]
    missing: tuple[int, ...]


class PageFetcher:
    """Reads pages through ``source`` inside one build's time budget.

    The budget runs from ``started`` (the build's start, lock wait included). When it is used
    up, ``source`` is still asked, with ``EXHAUSTED_BUDGET_SECONDS``: cached pages are returned,
    every other asked page is ``missing``, and the pages recognised so far stay in M48's cache
    for the next run.
    """

    def __init__(
        self, source: PageSource, clock: Clock, started: float, budget: float | None,
    ) -> None:
        self._source = source
        self._clock = clock
        self._started = started
        self._budget = budget
        self._unreadable: dict[int, str] = {}

    def remaining(self) -> float | None:
        """Seconds left, ``None`` without a budget; zero once it is used up."""
        if self._budget is None:
            return None
        return max(self._budget - (self._clock() - self._started), 0.0)

    def fetch(self, first: int, last: int) -> FetchedPages:
        wanted = tuple(range(first, last + 1))
        remaining = self.remaining()
        if remaining is not None and remaining <= 0:
            remaining = EXHAUSTED_BUDGET_SECONDS
        result = self._source(first, last, remaining)
        texts = {page.page: page.text for page in result.pages}
        reasons = {failure.page: failure.reason for failure in result.failures}
        unreadable = tuple(
            page for page in wanted
            if page not in texts and reasons.get(page, _REASON_OVER_LIMIT) != _REASON_OVER_LIMIT
        )
        for page in unreadable:
            self._unreadable[page] = reasons[page]
        missing = tuple(page for page in wanted if page not in texts and page not in unreadable)
        return FetchedPages(texts, unreadable, missing)

    def notes(self) -> tuple[str, ...]:
        """One ``page_unreadable:<page>:<reason>`` note per page that keeps failing."""
        return tuple(
            f"page_unreadable:{page}:{reason}" for page, reason in sorted(self._unreadable.items())
        )
