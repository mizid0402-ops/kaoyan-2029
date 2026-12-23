"""M49 offset estimate and sampling check; see contracts/textbook_toc.md ("偏移与抽样核对").

The printed page number of a contents line differs from the PDF page order by an offset. It is
either given or estimated, and in both cases a few entries are sampled: the PDF page a entry
points to must really carry its title. Only then is the index usable.

The estimate is cheap on purpose: one anchor entry is searched for in a short window of body
pages, which yields one candidate offset; only that candidate and its two neighbours are checked
by sampling, and the winner must beat the neighbours by ``VERIFY_MARGIN`` (a book whose pages
repeat headers must not let a wrong offset through). Pages come from the page fetcher, so a
page that is not recognised yet (time budget used up) makes the whole check ``incomplete``
instead of a misleading ``unverified``.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Sequence

from .model import Check, ParsedEntry
from .source import PageFetcher

# Highest candidate offset beyond the end of the contents: front matter after the contents
# (preface, list of figures) is a handful of pages.
OFFSET_SEARCH_MAX = 12
# Entries sampled per candidate offset; five keeps the number of recognised pages small while
# still letting a 60% pass ratio mean three agreeing titles.
VERIFY_SAMPLE = 5
# A title matches a page when its best window of the page text is this similar (0..1). Lower
# tolerates more OCR errors but starts to accept unrelated text.
TITLE_MATCH_RATIO = 0.8
# Titles shorter than this (after normalising) are too common in body text to prove anything.
TITLE_MIN_CHARS = 3
# Share of the sample that must match for the offset to be accepted.
VERIFY_PASS_RATIO = 0.6
# The best candidate must pass at least this many more samples than any neighbouring candidate.
VERIFY_MARGIN = 2

REASON_NO_SECTIONS = "no_sections"
REASON_NO_ANCHOR = "no_anchor"
REASON_PASS_RATIO_LOW = "pass_ratio_low"
REASON_MARGIN_TOO_SMALL = "margin_too_small"


@dataclass(frozen=True)
class VerifyOutcome:
    """``incomplete``: pages are missing, decide nothing. Else ``offset`` is the one that passed
    the sampling, or ``None`` with the reasons in ``notes``."""

    incomplete: bool
    offset: int | None
    checks: tuple[Check, ...]
    notes: tuple[str, ...]


def normalize_text(text: str) -> str:
    """Width-folded, lower-cased, without whitespace, punctuation and symbols."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(
        char for char in folded
        if not char.isspace() and unicodedata.category(char)[0] not in "PSZ"
    )


def window_similarity(title: str, page_text: str) -> float:
    """Best ``SequenceMatcher`` ratio between the title and equally long windows of the page.

    Windows are as long as the title, one shorter and one longer. A window (not "the title's
    characters appear somewhere in order") is used because on a page of a thousand characters
    the in-order test passes for almost any short title.
    """
    wanted = normalize_text(title)
    haystack = normalize_text(page_text)
    if not wanted or not haystack:
        return 0.0
    if wanted in haystack:
        return 1.0
    matcher = SequenceMatcher(autojunk=False)
    matcher.set_seq2(wanted)
    best = 0.0
    for length in sorted({max(1, len(wanted) - 1), len(wanted), len(wanted) + 1}):
        for start in range(max(1, len(haystack) - length + 1)):
            matcher.set_seq1(haystack[start:start + length])
            if matcher.quick_ratio() > best:
                best = max(best, matcher.ratio())
    return best


def _eligible(entries: Sequence[ParsedEntry]) -> list[ParsedEntry]:
    """Sections (depth >= 1) with a long enough title. Chapters never sample: running headers
    repeat the chapter title on every page of the chapter, so any page would match."""
    return [
        entry for entry in entries
        if entry.depth >= 1 and len(normalize_text(entry.title)) >= TITLE_MIN_CHARS
    ]


def pick_samples(entries: Sequence[ParsedEntry]) -> list[ParsedEntry]:
    """Evenly spaced eligible entries, at most ``VERIFY_SAMPLE``."""
    eligible = _eligible(entries)
    if len(eligible) <= VERIFY_SAMPLE:
        return eligible
    last = len(eligible) - 1
    return [eligible[round(i * last / (VERIFY_SAMPLE - 1))] for i in range(VERIFY_SAMPLE)]


@dataclass(frozen=True)
class _Anchor:
    incomplete: bool
    offset: int | None


def _find_anchor_offset(
    fetcher: PageFetcher, anchor: ParsedEntry, toc_last: int, page_count: int,
) -> _Anchor:
    """The first body page that carries the anchor title, as a candidate offset.

    The window ends where the largest candidate offset would put the entry, so the scan never
    runs on through the book. It starts no earlier than the printed page itself: offsets below
    zero are not candidates.
    """
    first = max(toc_last + 1, anchor.printed_page)
    last = min(page_count, anchor.printed_page + toc_last + OFFSET_SEARCH_MAX)
    for page in range(first, last + 1):
        fetched = fetcher.fetch(page, page)
        if fetched.missing:
            return _Anchor(True, None)
        text = fetched.texts.get(page)
        if text is not None and window_similarity(anchor.title, text) >= TITLE_MATCH_RATIO:
            return _Anchor(False, page - anchor.printed_page)
    return _Anchor(False, None)


def _fetch_pages(fetcher: PageFetcher, pages: Sequence[int]) -> dict[int, str] | None:
    """Texts of the readable pages; ``None`` when some page is not available yet."""
    texts: dict[int, str] = {}
    for page in sorted(set(pages)):
        fetched = fetcher.fetch(page, page)
        if fetched.missing:
            return None
        texts.update(fetched.texts)
    return texts


def _check_candidate(
    samples: Sequence[ParsedEntry], offset: int, texts: dict[int, str], page_count: int,
) -> tuple[Check, ...]:
    checks = []
    for entry in samples:
        page = entry.printed_page + offset
        text = texts.get(page) if 1 <= page <= page_count else None
        similarity = window_similarity(entry.title, text) if text is not None else 0.0
        checks.append(Check(entry.title, page, round(similarity, 3),
                            similarity >= TITLE_MATCH_RATIO))
    return tuple(checks)


def _passes(checks: Sequence[Check]) -> int:
    return sum(1 for check in checks if check.passed)


def _verdict(
    results: dict[int, tuple[Check, ...]], best: int, sample_count: int, need_margin: bool,
) -> str | None:
    """The reason the best candidate is refused, or ``None`` when it is accepted."""
    best_passes = _passes(results[best])
    if best_passes < VERIFY_PASS_RATIO * sample_count:
        return REASON_PASS_RATIO_LOW
    others = [_passes(checks) for offset, checks in results.items() if offset != best]
    if need_margin and best_passes - max(others, default=0) < VERIFY_MARGIN:
        return REASON_MARGIN_TOO_SMALL
    return None


def _candidates(anchor_offset: int) -> list[int]:
    return [offset for offset in (anchor_offset - 1, anchor_offset, anchor_offset + 1)
            if offset >= 0]


def _sample_candidates(
    fetcher: PageFetcher, samples: Sequence[ParsedEntry], candidates: Sequence[int],
    preferred: int, page_count: int, need_margin: bool,
) -> VerifyOutcome:
    wanted = [entry.printed_page + offset for offset in candidates for entry in samples]
    texts = _fetch_pages(fetcher, [page for page in wanted if 1 <= page <= page_count])
    if texts is None:
        return VerifyOutcome(True, None, (), ())
    results = {offset: _check_candidate(samples, offset, texts, page_count)
               for offset in candidates}
    # Ties go to the anchor candidate; the margin rule then refuses them anyway.
    best = max(candidates, key=lambda offset: (_passes(results[offset]), offset == preferred))
    reason = _verdict(results, best, len(samples), need_margin)
    summary = "candidate_passes:" + ",".join(
        f"{offset}={_passes(results[offset])}/{len(samples)}" for offset in candidates)
    notes = (summary,) if reason is None else (summary, reason)
    return VerifyOutcome(False, best if reason is None else None, results[best], notes)


def verify_offset(
    fetcher: PageFetcher, entries: Sequence[ParsedEntry], toc_last: int, page_count: int,
    given_offset: int | None,
) -> VerifyOutcome:
    """Estimate (or take) the offset and sample-check it; see the module docstring."""
    samples = pick_samples(entries)
    if not samples:
        return VerifyOutcome(False, None, (), (REASON_NO_SECTIONS,))
    if given_offset is not None:
        return _sample_candidates(
            fetcher, samples, [given_offset], given_offset, page_count, need_margin=False,
        )
    # The first eligible section anchors the estimate; every parsed entry is complete, so it
    # always has a title and a page (an entry whose page was lost cannot anchor).
    anchor = _find_anchor_offset(fetcher, _eligible(entries)[0], toc_last, page_count)
    if anchor.incomplete:
        return VerifyOutcome(True, None, (), ())
    if anchor.offset is None:
        return VerifyOutcome(False, None, (), (REASON_NO_ANCHOR,))
    return _sample_candidates(
        fetcher, samples, _candidates(anchor.offset), anchor.offset, page_count,
        need_margin=True,
    )
