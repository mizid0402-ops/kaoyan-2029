"""M7 vocabulary reference adapter; see ``contracts/vocabulary.md``.

Public interface: ``remaining_pool``, ``preview_batch``, ``ordered_word_groups`` and
``import_delivery_baseline_with_dates``. Delivery state is supplied by M13 callers.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "VocabBatch",
    "VocabChannelError",
    "WordCandidate",
    "import_delivery_baseline_with_dates",
    "ordered_word_groups",
    "preview_batch",
    "remaining_pool",
]



class VocabChannelError(RuntimeError):
    """Raised when the vocabulary database is missing or lacks the expected shape."""


@dataclass(frozen=True)
class VocabBatch:
    """A day's vocabulary allocation, sized by the caller."""

    words: tuple[str, ...]
    minutes: int
    per_word_minutes: float
    lemma_families: int = 0
    note: str = ""

    @property
    def count(self) -> int:
        return len(self.words)


_GROUP_KEY_SQL = "CASE WHEN w.lemma_confidence = 'rule' THEN w.lemma ELSE w.word_form END"
_ELIGIBLE_SQL = "w.is_stopword = 0 AND w.in_directions = 0"
_CANDIDATE_PAGE = 500


@dataclass(frozen=True)
class WordCandidate:
    word: str
    rank: int | None
    family_forms: tuple[str, ...]


def ordered_word_groups(
    db: Path, *, limit: int, excluded_words: Collection[str],
) -> tuple[WordCandidate, ...]:
    """Continue the list in rank order (or corpus order), excluding delivered families."""
    if not isinstance(db, Path):
        raise VocabChannelError("db: expected a Path")
    if type(limit) is not int or limit <= 0:
        raise VocabChannelError("limit: expected a positive integer")
    if (not isinstance(excluded_words, Collection) or isinstance(excluded_words, (str, bytes))
            or any(not isinstance(word, str) for word in excluded_words)):
        raise VocabChannelError("excluded_words: expected a collection of word forms")
    if not db.is_file():
        raise VocabChannelError(f"vocabulary database not found: {db}")
    try:
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            excluded = _excluded_groups(con, excluded_words)
            return _candidate_rows(con, _select_candidates(con, limit, excluded))
    except sqlite3.Error as exc:
        raise VocabChannelError(f"vocabulary database: {exc}") from exc


def _excluded_groups(con: sqlite3.Connection, words: Collection[str]) -> set[str]:
    if not words:
        return set()
    by_form = {
        word.casefold(): lemma if confidence == "rule" else word
        for word, lemma, confidence in con.execute(
            "SELECT word_form, lemma, lemma_confidence FROM words"
        )
    }
    # A listed word never used in the corpus still has a family key: its normalized form.
    folded = {word.casefold() for word in words}
    return {by_form.get(word, word).casefold() for word in folded}


def _connect(db: Path) -> sqlite3.Connection:
    if not db.is_file():
        raise VocabChannelError(f"vocabulary database not found: {db}")
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise VocabChannelError(f"vocabulary database: {exc}") from exc
    con.row_factory = sqlite3.Row
    return con


def _select_relation(
    con: sqlite3.Connection,
    *,
    exclude_stopwords: bool,
    exclude_directions: bool,
) -> tuple[str, frozenset[str], list[str], list[Any]]:
    """Return a supported relation and its optional filters after validating its shape."""
    try:
        names = {
            row["name"]
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('view','table')"
            )
        }
    except sqlite3.Error as exc:
        raise VocabChannelError(f"v_top_words/words: {exc}") from exc
    relation = next((name for name in ("v_top_words", "words") if name in names), None)
    if relation is None:
        raise VocabChannelError("v_top_words/words: neither supported relation exists")
    try:
        columns = frozenset(
            row["name"] for row in con.execute(f"PRAGMA table_info({relation})")
        )
    except sqlite3.Error as exc:
        raise VocabChannelError(f"{relation}: {exc}") from exc
    missing = {"word_id", "word_form"} - columns
    if missing:
        raise VocabChannelError(
            f"{relation}: missing required columns {', '.join(sorted(missing))}"
        )
    filters = []
    if exclude_stopwords and "is_stopword" in columns:
        filters.append("is_stopword = 0")
    if exclude_directions and "in_directions" in columns:
        filters.append("in_directions = 0")
    return relation, columns, filters, []


def _where_clause(filters: list[str]) -> str:
    return " WHERE " + " AND ".join(filters) if filters else ""


def remaining_pool(
    db: Path,
    *,
    exclude_stopwords: bool = True,
    exclude_directions: bool = True,
    delivered: frozenset[str] | set[str] = frozenset(),
) -> int:
    """Count rows available in the registered vocabulary reference database.

    Delivered word forms come from the caller; the reference database stores no learning state.
    The caller decides how many words to take.
    """
    con = _connect(db)
    try:
        relation, _, filters, _ = _select_relation(
            con,
            exclude_stopwords=exclude_stopwords,
            exclude_directions=exclude_directions,
        )

        try:
            clause = _where_clause(filters)
            rows = con.execute(f"SELECT word_form FROM {relation}{clause}").fetchall()
        except sqlite3.Error as exc:
            raise VocabChannelError(f"{relation}: {exc}") from exc
        return sum(row["word_form"] not in delivered for row in rows)
    finally:
        con.close()


def import_delivery_baseline_with_dates(db: Path) -> tuple[tuple[str, str], ...]:
    """Return legacy ``(delivered_on, word_form)`` rows in delivery order, read-only.

    ``data/english_vocabulary/eng1_vocabulary.sqlite`` is frozen (round-37 §6, §8): its recorded
    SHA-256 must never change again, so nothing may write to its ``delivery_log`` table going
    forward. This function is the one-time, read-only bridge for that freeze -- it lets a caller
    seed an external completion-event log (``ky.schedule.completion_store``) with the words already
    delivered before the freeze, without ever opening the database for writing. It is a plain
    read like :func:`remaining_pool`: no transaction, no INSERT, connected ``mode=ro``.
    """
    con = _connect(db)
    try:
        try:
            tables = {r["name"] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "delivery_log" not in tables:
                return ()
            rows = con.execute(
                "SELECT d.delivered_on, w.word_form FROM delivery_log AS d "
                "JOIN words AS w ON w.word_id = d.word_id "
                "ORDER BY d.delivered_on, d.batch_index"
            ).fetchall()
        except sqlite3.Error as exc:
            raise VocabChannelError(f"delivery_log/words: {exc}") from exc
        return tuple((r["delivered_on"], r["word_form"]) for r in rows)
    finally:
        con.close()


def _preview_rows(
    con: sqlite3.Connection,
    relation: str,
    columns: frozenset[str],
    filters: list[str],
    params: list[Any],
    count: int,
    delivered: frozenset[str] | set[str],
) -> list[sqlite3.Row]:
    order_columns = []
    if "family_total_count" in columns:
        order_columns.append("family_total_count DESC")
    if "year_count" in columns:
        order_columns.append("year_count DESC")
    order_columns.append("word_form ASC")
    order = "ORDER BY " + ", ".join(order_columns)
    clause = _where_clause(filters)
    query = f"SELECT * FROM {relation}{clause} {order} LIMIT ? OFFSET ?"
    selected: list[sqlite3.Row] = []
    offset = 0
    try:
        while len(selected) < count:
            page = con.execute(query, (*params, 500, offset)).fetchall()
            if not page:
                break
            selected.extend(row for row in page if row["word_form"] not in delivered)
            offset += len(page)
            if len(page) < 500:
                break
        return selected[:count]
    except sqlite3.Error as exc:
        raise VocabChannelError(f"{relation}: {exc}") from exc


def _make_batch(
    rows: list[sqlite3.Row],
    columns: frozenset[str],
    count: int,
    minutes_per_word: float,
) -> VocabBatch:
    words = tuple(row["word_form"] for row in rows)
    families = len({
        row["lemma"] if "lemma" in columns and row["lemma"] else row["word_form"]
        for row in rows
    })
    shortfall = count - len(words)
    note = ""
    if shortfall > 0:
        note = (
            f"pool exhausted: asked for {count}, only {len(words)} rows were available "
            f"(short by {shortfall})"
        )
    return VocabBatch(
        words=words,
        minutes=int(round(len(words) * minutes_per_word)),
        per_word_minutes=minutes_per_word,
        lemma_families=families,
        note=note,
    )


def preview_batch(
    count: int,
    *,
    minutes_per_word: float = 0.5,
    db: Path,
    exclude_stopwords: bool = True,
    exclude_directions: bool = True,
    delivered: frozenset[str] | set[str] = frozenset(),
) -> VocabBatch:
    """Return the next ``count`` word families and the minutes they cost at ``minutes_per_word``.

    ``count`` is an input, not a default: this function has no opinion about how many words a day
    should contain. ``minutes_per_word`` is likewise declared by the caller, because the real cost
    depends on how the learner studies (recognition vs production) and should be calibrated from
    observed data rather than assumed.

    ``delivered`` contains the word forms already present in learning state.
    """
    if count < 0:
        raise VocabChannelError(f"count must be >= 0, got {count}")
    if minutes_per_word < 0:
        raise VocabChannelError(f"minutes_per_word must be >= 0, got {minutes_per_word}")
    if count == 0:
        return VocabBatch(words=(), minutes=0, per_word_minutes=minutes_per_word,
                          note="zero words requested")
    con = _connect(db)
    try:
        relation, cols, filters, params = _select_relation(
            con,
            exclude_stopwords=exclude_stopwords,
            exclude_directions=exclude_directions,
        )
        rows = _preview_rows(
            con,
            relation,
            cols,
            filters,
            params,
            count,
            delivered,
        )
        return _make_batch(rows, cols, count, minutes_per_word)
    finally:
        con.close()


def _select_candidates(
    connection: sqlite3.Connection, limit: int, excluded: set[str],
) -> list[sqlite3.Row]:
    query = _candidate_query(_rank_available(connection))
    selected: list[sqlite3.Row] = []
    offset = 0
    while len(selected) < limit:
        page = connection.execute(query + " LIMIT ? OFFSET ?", (_CANDIDATE_PAGE, offset)).fetchall()
        if not page:
            break
        selected.extend(row for row in page if row["group_key"].casefold() not in excluded)
        offset += len(page)
        if len(page) < _CANDIDATE_PAGE:
            break
    return selected[:limit]


def _rank_available(connection: sqlite3.Connection) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'source_entries'"
    ).fetchone()
    return row is not None


def _candidate_query(with_rank: bool) -> str:
    """Select up to one candidate per word family, in NETEM list order.

    With a ``source_entries`` table the NETEM list is the universe: every listed
    word can become a candidate even when the exam corpus never used it, and
    ``words`` only supplies the family key and the stopword judgement
    (design §3.4, round-319 R1). Without that table the corpus ``words`` table is
    the only ordering available, so fall back to descending frequency.
    """
    if with_rank:
        return _listed_candidate_query()
    return _corpus_candidate_query()


def _listed_candidate_query() -> str:
    # One row per spelling: the earliest list position wins, and the candidate is
    # shown as the NETEM original form (century, not centuries), not the corpus
    # form the ``words`` table happens to store. A spelling missing from ``words``
    # is eligible and forms its own family, keyed by its normal form.
    # MATERIALIZED matters: without it SQLite inlines the CTEs and rescans
    # ``words`` once per word family (minutes on the real 5.5k-entry list);
    # materialising each step takes it back to a few seconds.
    return """
        WITH listed AS MATERIALIZED (
            SELECT word_form_norm, word_form_original, rank,
                   ROW_NUMBER() OVER (
                       PARTITION BY word_form_norm
                       ORDER BY rank ASC, entry_id ASC
                   ) AS form_rank
            FROM source_entries
        ), entries AS MATERIALIZED (
            SELECT word_form_norm, word_form_original, rank
            FROM listed
            WHERE form_rank = 1
        ), matched AS MATERIALIZED (
            SELECT entries.word_form_norm, entries.word_form_original, entries.rank,
                   words.word_form, words.lemma, words.lemma_confidence,
                   words.total_count, words.year_count, words.family_total_count,
                   words.is_stopword, words.in_directions,
                   CASE WHEN words.lemma_confidence = 'rule' THEN words.lemma
                        ELSE COALESCE(words.word_form, entries.word_form_norm)
                   END AS group_key
            FROM entries
            LEFT JOIN words ON LOWER(words.word_form) = entries.word_form_norm
        ), eligible AS MATERIALIZED (
            SELECT * FROM matched
            WHERE COALESCE(is_stopword, 0) = 0 AND COALESCE(in_directions, 0) = 0
        ), grouped AS MATERIALIZED (
            SELECT group_key, MIN(rank) AS group_rank,
                   MAX(COALESCE(family_total_count, 0)) AS family_total_count,
                   MAX(COALESCE(year_count, 0)) AS group_year_count
            FROM eligible
            GROUP BY group_key
        ), ranked AS MATERIALIZED (
            SELECT eligible.*, grouped.group_rank, grouped.family_total_count,
                   grouped.group_year_count,
                   ROW_NUMBER() OVER (
                       PARTITION BY eligible.group_key
                       ORDER BY eligible.rank ASC, eligible.word_form_original ASC
                   ) AS representative_rank
            FROM eligible JOIN grouped ON grouped.group_key = eligible.group_key
        )
        SELECT ranked.word_form_original AS word, ranked.group_key AS group_key,
               ranked.group_rank AS rank
        FROM ranked
        WHERE ranked.representative_rank = 1
        ORDER BY ranked.group_rank ASC, ranked.family_total_count DESC,
                 ranked.word_form_original ASC
    """


def _corpus_candidate_query() -> str:
    """Fallback for a vocabulary database without a NETEM ``source_entries``."""
    return f"""
        WITH eligible AS (
            SELECT w.word_id, w.word_form, w.lemma, w.lemma_confidence,
                   w.total_count, w.year_count, w.family_total_count,
                   {_GROUP_KEY_SQL} AS group_key
            FROM words AS w
            WHERE {_ELIGIBLE_SQL}
        ), grouped AS (
            SELECT group_key, MAX(family_total_count) AS family_total_count,
                   MAX(year_count) AS group_year_count
            FROM eligible
            GROUP BY group_key
        ), ranked AS (
            SELECT e.*, g.family_total_count, g.group_year_count,
                   ROW_NUMBER() OVER (
                       PARTITION BY e.group_key
                       ORDER BY e.total_count DESC, e.word_form ASC
                   ) AS representative_rank
            FROM eligible AS e JOIN grouped AS g ON g.group_key = e.group_key
        )
        SELECT selected.word_form AS word, selected.group_key AS group_key,
               NULL AS rank
        FROM ranked AS selected
        WHERE selected.representative_rank = 1
        ORDER BY selected.family_total_count DESC, selected.group_year_count DESC,
                 selected.word_form ASC
    """


def _candidate_rows(
    connection: sqlite3.Connection, rows: Sequence[sqlite3.Row],
) -> tuple[WordCandidate, ...]:
    if not rows:
        return ()
    groups = [row["group_key"] for row in rows]
    families = _family_forms(connection, groups)
    return tuple(
        WordCandidate(row["word"], row["rank"],
                      tuple(families.get(row["group_key"], [row["word"]])))
        for row in rows
    )


def _family_forms(
    connection: sqlite3.Connection, groups: Sequence[str],
) -> dict[str, list[str]]:
    placeholders = ",".join("?" for _ in groups)
    rows = connection.execute(
        f"""
        SELECT {_GROUP_KEY_SQL} AS group_key, w.word_form
        FROM words AS w
        WHERE {_ELIGIBLE_SQL} AND {_GROUP_KEY_SQL} IN ({placeholders})
        ORDER BY group_key, w.total_count DESC, w.word_form ASC
        """,
        tuple(groups),
    ).fetchall()
    families: dict[str, list[str]] = {}
    for row in rows:
        families.setdefault(row["group_key"], []).append(row["word_form"])
    return families
