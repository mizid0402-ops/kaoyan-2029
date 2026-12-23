"""M48 page reading pipeline; see contracts/textbook_text.md ("取页文字").

Public to the package: :func:`read_page_ranges` and :func:`cached_pages` (re-exported by
``port.py``). Flow of one read, under the recognition lock:

1. every requested page is taken from the cache when valid (no time check, and cached pages
   do not count towards ``MAX_PAGES_PER_CALL``);
2. of the rest, the first ``MAX_PAGES_PER_CALL`` are inspected (text layer or OCR needed);
   text-layer pages are cached at once; the others are ``over_limit``;
3. if time remains and OCR pages are queued, the engine is opened (a missing library is a
   contract error before the first page is recognised); each OCR page is cached when done.

Pages are cached one by one, so a killed run loses at most the page in progress. The time
budget ``max_seconds`` runs from the start of the call, lock wait included, and is checked
before each new page (a page already started is finished) and before the engine is opened.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Sequence

from ky.workspace import Workspace

from . import extract
from .cache import (
    CACHE_CORRUPT, CACHE_HIT, PageCache, cache_directory, lock_wait_limit, recognition_lock,
)
from .errors import CODE_OCR_UNAVAILABLE, TextbookTextError
from .model import (
    FAILURE_CACHE_WRITE, FAILURE_OCR, FAILURE_OVER_LIMIT, FAILURE_TEXT_LAYER, METHOD_OCR,
    METHOD_TEXT_LAYER, WARNING_CACHE_CORRUPT, PageFailure, PageResult, PageText,
)
from .ocr import (
    INSTALL_HINT, OcrEngine, OcrUnavailable, PageRenderer, RapidOcrEngine, pdfium_renderer,
    recognize_page,
)
from .pages import (
    Resource, check_max_seconds, check_ranges, check_resource_id, check_within_page_count,
    describe_pages, expand_pages, resolve_resource, split_over_limit,
)

Clock = Callable[[], float]


@dataclass
class _Run:
    """What one read has gathered so far."""

    resource: Resource
    cache: PageCache
    refresh: bool
    over_limit: tuple[int, ...] = ()
    done: dict[int, PageText] = field(default_factory=dict)
    failures: list[PageFailure] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    to_recognise: list[int] = field(default_factory=list)

    def result(self, requested: Sequence[int]) -> PageResult:
        failures = list(self.failures)
        failures.extend(PageFailure(page, FAILURE_OVER_LIMIT) for page in self.over_limit)
        missing = sorted(page for page in set(requested) if page not in self.done)
        return PageResult(
            pages=tuple(self.done[page] for page in sorted(self.done)),
            missing=tuple(missing),
            failures=tuple(sorted(failures, key=lambda failure: failure.page)),
            warnings=tuple(self.warnings),
        )


def read_page_ranges(
    workspace: Workspace, resource_id: str, ranges: Sequence[tuple[int, int]], *,
    engine: OcrEngine | None = None, renderer: PageRenderer | None = None,
    max_seconds: float | None = None, refresh: bool = False, clock: Clock = time.monotonic,
) -> PageResult:
    """Read the pages of several intervals (kept in the order given) of one resource."""
    started = clock()
    check_resource_id(resource_id)
    budget = check_max_seconds(max_seconds, resource_id)
    checked_ranges = check_ranges(ranges, resource_id)
    resource = resolve_resource(workspace, resource_id)
    check_within_page_count(checked_ranges, resource.page_count, resource_id)
    requested = expand_pages(checked_ranges)
    directory = cache_directory(workspace, resource_id)
    run = _Run(resource, PageCache(directory, resource_id, resource.source_key), refresh)
    timeout = lock_wait_limit(budget, clock() - started)
    with recognition_lock(directory.parent, resource_id, timeout):
        def out_of_time() -> bool:
            return budget is not None and clock() - started >= budget

        pending = [page for page in requested if not _take_from_cache(run, page)]
        work, run.over_limit = split_over_limit(pending)
        _collect_pages(run, work, out_of_time)
        _recognise_queued(run, engine, renderer, out_of_time)
    return run.result(requested)


def cached_pages(
    workspace: Workspace, resource_id: str, ranges: Sequence[tuple[int, int]],
) -> PageResult:
    """Return only what is already cached and valid; never extracts, recognises or locks."""
    check_resource_id(resource_id)
    checked_ranges = check_ranges(ranges, resource_id)
    resource = resolve_resource(workspace, resource_id)
    check_within_page_count(checked_ranges, resource.page_count, resource_id)
    requested = expand_pages(checked_ranges)
    cache = PageCache(cache_directory(workspace, resource_id), resource_id, resource.source_key)
    run = _Run(resource, cache, False)
    for page in requested:
        _take_from_cache(run, page)
    return run.result(requested)


def _take_from_cache(run: _Run, page: int) -> bool:
    if run.refresh:
        return False
    lookup = run.cache.load(page)
    if lookup.state == CACHE_HIT and lookup.entry is not None:
        run.done[page] = lookup.entry
        return True
    if lookup.state == CACHE_CORRUPT:
        # Never swallowed silently: the page is redone and the warning says it happened.
        run.warnings.append(f"{WARNING_CACHE_CORRUPT}:{page}")
    return False


def _save(run: _Run, entry: PageText) -> None:
    try:
        run.cache.store(entry)
    except (OSError, UnicodeError) as exc:
        run.failures.append(PageFailure(entry.page, FAILURE_CACHE_WRITE, type(exc).__name__))
        return
    run.done[entry.page] = entry


def _collect_pages(run: _Run, work: Sequence[int], out_of_time: Callable[[], bool]) -> None:
    """Step 2: text-layer pages are cached now; what needs OCR is queued."""
    for page in work:
        if out_of_time():
            return
        try:
            inspection = extract.inspect_page(run.resource.reader, page)
        except Exception as exc:  # one broken page must not stop the others; it is reported
            run.failures.append(PageFailure(page, FAILURE_TEXT_LAYER, type(exc).__name__))
            continue
        if inspection.method == METHOD_TEXT_LAYER:
            _save(run, PageText(run.resource.resource_id, page, METHOD_TEXT_LAYER,
                                inspection.text, None, None))
        else:
            run.to_recognise.append(page)


def _open_ocr(
    run: _Run, engine: OcrEngine | None, renderer: PageRenderer | None,
) -> tuple[OcrEngine, PageRenderer]:
    try:
        opened_engine = engine if engine is not None else RapidOcrEngine()
        opened_renderer = renderer if renderer is not None else pdfium_renderer()
    except OcrUnavailable as exc:
        raise TextbookTextError(
            f"pages {describe_pages(run.to_recognise)} need OCR but {exc}; "
            f"install with: {INSTALL_HINT}",
            run.resource.resource_id, CODE_OCR_UNAVAILABLE,
        ) from exc
    return opened_engine, opened_renderer


def _recognise_queued(
    run: _Run, engine: OcrEngine | None, renderer: PageRenderer | None,
    out_of_time: Callable[[], bool],
) -> None:
    """Step 3: OCR the queued pages one by one, caching each as it finishes."""
    # Out of time: skip even loading the engine (it takes seconds); the pages stay missing.
    if not run.to_recognise or out_of_time():
        return
    opened_engine, opened_renderer = _open_ocr(run, engine, renderer)
    resource = run.resource
    for page in run.to_recognise:
        if out_of_time():
            return
        try:
            text, confidence = recognize_page(opened_engine, opened_renderer, resource.path, page)
        except Exception as exc:  # engine and renderer failures are per page and reported
            run.failures.append(PageFailure(page, FAILURE_OCR, type(exc).__name__))
            continue
        _save(run, PageText(resource.resource_id, page, METHOD_OCR, text, confidence,
                            opened_engine.name))
