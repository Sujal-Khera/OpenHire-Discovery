"""SQLite persistence for OpenHire Discovery.

The V1 database intentionally contains exactly the three tables defined in
``masterplan.md`` Section 10:

* ``company_boards``
* ``jobs``
* ``search_runs``

No additional application tables are created. SQLite's internal
``sqlite_sequence`` table is an implementation detail of ``AUTOINCREMENT`` and
is not part of the OpenHire schema.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .discovery import is_case_sensitive_platform
from .models import (
    ApplicationLinkCheck,
    BoardStatus,
    CandidateBoard,
    CompanyBoard,
    MatchCategory,
    MatchResult,
    NormalizedJob,
    SearchRun,
    utc_now,
)

DEFAULT_DATABASE_PATH = Path("data") / "openhire.db"

# Boards that are meaningful to poll. Newly harvested boards must first pass
# validation; invalid/unsupported boards are never polled automatically.
POLLABLE_BOARD_STATUSES: tuple[BoardStatus, ...] = (
    BoardStatus.ACTIVE,
    BoardStatus.EMPTY,
    BoardStatus.TEMPORARILY_UNAVAILABLE,
    BoardStatus.RATE_LIMITED,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS company_boards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    ats_platform TEXT NOT NULL,
    board_identifier TEXT NOT NULL,
    board_url TEXT NOT NULL,

    company_name TEXT,
    company_website TEXT,

    discovery_source TEXT,
    source_url TEXT,
    source_timestamp TEXT,

    board_status TEXT DEFAULT 'pending_validation',

    first_discovered_at TEXT,
    last_validated_at TEXT,
    last_polled_at TEXT,
    next_poll_at TEXT,

    consecutive_failures INTEGER DEFAULT 0,

    metadata_json TEXT,

    UNIQUE (ats_platform, board_identifier)
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    company_board_id INTEGER NOT NULL,

    external_job_id TEXT,
    job_title TEXT NOT NULL,
    normalized_title TEXT,

    description TEXT,
    summary TEXT,

    locations_json TEXT,
    skills_json TEXT,

    employment_type TEXT,
    experience_level TEXT,
    work_mode TEXT,

    job_posting_url TEXT,
    application_url TEXT,

    application_status TEXT DEFAULT 'unresolved',
    verification_status TEXT DEFAULT 'unverified',

    http_status INTEGER,
    final_application_url TEXT,

    match_score REAL,
    match_category TEXT,
    match_reason TEXT,

    job_status TEXT DEFAULT 'unknown',

    date_posted TEXT,
    first_discovered_at TEXT,
    last_seen_at TEXT,
    last_verified_at TEXT,

    extraction_method TEXT,
    raw_data_json TEXT,

    FOREIGN KEY (company_board_id)
        REFERENCES company_boards(id),

    UNIQUE (company_board_id, external_job_id)
);

CREATE TABLE IF NOT EXISTS search_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    search_type TEXT NOT NULL,
    search_profile_json TEXT,

    discovery_source TEXT,
    ats_platform TEXT,

    started_at TEXT,
    completed_at TEXT,

    candidate_boards_found INTEGER DEFAULT 0,
    boards_validated INTEGER DEFAULT 0,
    boards_polled INTEGER DEFAULT 0,

    jobs_retrieved INTEGER DEFAULT 0,
    new_jobs_found INTEGER DEFAULT 0,
    relevant_jobs_found INTEGER DEFAULT 0,

    application_links_verified INTEGER DEFAULT 0,
    unresolved_links INTEGER DEFAULT 0,

    failed_requests INTEGER DEFAULT 0,

    status TEXT,
    summary_json TEXT,
    error_summary TEXT
);
"""


def _parse_datetime(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        return value
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text)


def _to_iso(value: datetime | str | None) -> str | None:
    """Serialize a datetime as a stable UTC ISO-8601 string."""

    if value is None:
        return None
    parsed = _parse_datetime(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def _datetime_or_none(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return _parse_datetime(value)
    except (TypeError, ValueError):
        return None


def _json_default(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _json_dumps(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=_json_default)


def _json_load(value: str | None, default: Any) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _json_list(value: str | None) -> list[Any]:
    parsed = _json_load(value, [])
    return parsed if isinstance(parsed, list) else []


def _fallback_external_job_id(job: NormalizedJob) -> str:
    """Build a deterministic identity for ATS records without an external ID."""

    seed = "\x1f".join(
        [
            job.job_posting_url or "",
            job.job_title,
            "\x1e".join(job.locations),
        ]
    )
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    return f"fallback:{digest[:40]}"


class Database:
    """Small SQLite repository with the V1 schema and CRUD helpers."""

    def __init__(self, path: str | Path = DEFAULT_DATABASE_PATH) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.initialize_schema()

    def initialize_schema(self) -> None:
        """Create the three V1 tables if they do not already exist."""

        with self.conn:
            self.conn.executescript(SCHEMA_SQL)
        has_dups = self.conn.execute(
            """
            SELECT 1
            FROM company_boards
            GROUP BY LOWER(ats_platform), LOWER(board_identifier)
            HAVING COUNT(*) > 1
               AND (
                   LOWER(ats_platform) != 'smartrecruiters'
                   OR SUM(CASE WHEN board_status IN ('active', 'empty') THEN 1 ELSE 0 END) >= 1
               )
            LIMIT 1
            """
        ).fetchone()
        if has_dups is not None:
            self.merge_case_duplicate_boards()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Company-board repository
    # ------------------------------------------------------------------

    def upsert_candidate_board(
        self, candidate: CandidateBoard | CompanyBoard
    ) -> int:
        """Insert a candidate board, or enrich an existing registry record.

        Repeated discovery never resets a validated/polled board to
        ``pending_validation`` and never changes its original discovery
        timestamp. A repeated candidate only refreshes the board URL and fills
        missing provenance/company fields.
        """

        now = _to_iso(utc_now())

        if isinstance(candidate, CandidateBoard):
            ats_platform = candidate.ats_platform.strip().lower()
            raw_identifier = candidate.board_identifier.strip()
            board_identifier = (
                raw_identifier
                if is_case_sensitive_platform(ats_platform)
                else raw_identifier.lower()
            )
            board_url = candidate.candidate_url
            if raw_identifier != board_identifier and raw_identifier in board_url:
                board_url = board_url.replace(raw_identifier, board_identifier, 1)
            company_name = None
            company_website = None
            discovery_source = candidate.discovery_source
            source_url = candidate.source_url
            source_timestamp = _to_iso(candidate.source_timestamp)
            board_status = BoardStatus.PENDING_VALIDATION.value
            first_discovered_at = _to_iso(candidate.discovered_at) or now
            last_validated_at = None
            last_polled_at = None
            next_poll_at = None
            consecutive_failures = 0
            metadata_json = _json_dumps(candidate.metadata)
        elif isinstance(candidate, CompanyBoard):
            ats_platform = candidate.ats_platform.strip().lower()
            raw_identifier = candidate.board_identifier.strip()
            board_identifier = (
                raw_identifier
                if is_case_sensitive_platform(ats_platform)
                else raw_identifier.lower()
            )
            board_url = candidate.board_url
            if raw_identifier != board_identifier and raw_identifier in board_url:
                board_url = board_url.replace(raw_identifier, board_identifier, 1)
            company_name = candidate.company_name
            company_website = candidate.company_website
            discovery_source = candidate.discovery_source
            source_url = candidate.source_url
            source_timestamp = _to_iso(candidate.source_timestamp)
            board_status = candidate.board_status.value
            first_discovered_at = _to_iso(candidate.first_discovered_at) or now
            last_validated_at = _to_iso(candidate.last_validated_at)
            last_polled_at = _to_iso(candidate.last_polled_at)
            next_poll_at = _to_iso(candidate.next_poll_at)
            consecutive_failures = candidate.consecutive_failures
            metadata_json = _json_dumps(candidate.metadata)
        else:
            raise TypeError("candidate must be a CandidateBoard or CompanyBoard")

        case_sensitive = is_case_sensitive_platform(ats_platform)
        with self.conn:
            if case_sensitive:
                existing = self.conn.execute(
                    """
                    SELECT id, board_identifier
                    FROM company_boards
                    WHERE LOWER(ats_platform) = ? AND board_identifier = ?
                    ORDER BY id ASC
                    LIMIT 1
                    """,
                    (ats_platform, board_identifier),
                ).fetchone()
            else:
                existing = self.conn.execute(
                    """
                    SELECT id, board_identifier
                    FROM company_boards
                    WHERE LOWER(ats_platform) = ? AND LOWER(board_identifier) = ?
                    ORDER BY CASE WHEN board_identifier = ? THEN 0 ELSE 1 END, id ASC
                    LIMIT 1
                    """,
                    (ats_platform, board_identifier, board_identifier),
                ).fetchone()

            if existing is not None:
                existing_id = int(existing["id"])
                self.conn.execute(
                    """
                    UPDATE company_boards
                    SET board_identifier = ?,
                        board_url = ?,
                        company_name = COALESCE(?, company_name),
                        company_website = COALESCE(?, company_website),
                        discovery_source = COALESCE(discovery_source, ?),
                        source_url = COALESCE(source_url, ?),
                        source_timestamp = COALESCE(source_timestamp, ?),
                        metadata_json = CASE
                            WHEN metadata_json IS NULL OR metadata_json = '{}'
                            THEN ?
                            ELSE metadata_json
                        END
                    WHERE id = ?
                    """,
                    (
                        board_identifier,
                        board_url,
                        company_name,
                        company_website,
                        discovery_source,
                        source_url,
                        source_timestamp,
                        metadata_json,
                        existing_id,
                    ),
                )
                return existing_id

            self.conn.execute(
                """
                INSERT INTO company_boards (
                    ats_platform,
                    board_identifier,
                    board_url,
                    company_name,
                    company_website,
                    discovery_source,
                    source_url,
                    source_timestamp,
                    board_status,
                    first_discovered_at,
                    last_validated_at,
                    last_polled_at,
                    next_poll_at,
                    consecutive_failures,
                    metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (ats_platform, board_identifier) DO UPDATE SET
                    board_url = excluded.board_url,
                    company_name = COALESCE(
                        excluded.company_name, company_boards.company_name
                    ),
                    company_website = COALESCE(
                        excluded.company_website, company_boards.company_website
                    ),
                    discovery_source = COALESCE(
                        company_boards.discovery_source, excluded.discovery_source
                    ),
                    source_url = COALESCE(
                        company_boards.source_url, excluded.source_url
                    ),
                    source_timestamp = COALESCE(
                        company_boards.source_timestamp, excluded.source_timestamp
                    ),
                    metadata_json = CASE
                        WHEN company_boards.metadata_json IS NULL
                             OR company_boards.metadata_json = '{}'
                        THEN excluded.metadata_json
                        ELSE company_boards.metadata_json
                    END
                """,
                (
                    ats_platform,
                    board_identifier,
                    board_url,
                    company_name,
                    company_website,
                    discovery_source,
                    source_url,
                    source_timestamp,
                    board_status,
                    first_discovered_at,
                    last_validated_at,
                    last_polled_at,
                    next_poll_at,
                    consecutive_failures,
                    metadata_json,
                ),
            )

        row = self.conn.execute(
            """
            SELECT id
            FROM company_boards
            WHERE ats_platform = ? AND board_identifier = ?
            """,
            (ats_platform, board_identifier),
        ).fetchone()
        if row is None:  # pragma: no cover - defensive, the insert cannot fail here
            raise RuntimeError("candidate board upsert did not produce a row")
        return int(row["id"])

    def merge_case_duplicate_boards(self) -> int:
        """Merge boards within an ATS whose identifiers differ only by case."""

        dup_keys = self.conn.execute(
            """
            SELECT LOWER(ats_platform) AS platform_lower,
                   LOWER(board_identifier) AS identifier_lower
            FROM company_boards
            GROUP BY LOWER(ats_platform), LOWER(board_identifier)
            HAVING COUNT(*) > 1
            """
        ).fetchall()
        if not dup_keys:
            return 0

        status_rank = {
            BoardStatus.ACTIVE.value: 0,
            BoardStatus.EMPTY.value: 1,
            BoardStatus.TEMPORARILY_UNAVAILABLE.value: 2,
            BoardStatus.RATE_LIMITED.value: 3,
            BoardStatus.INVALID.value: 4,
            BoardStatus.UNSUPPORTED.value: 5,
            BoardStatus.PENDING_VALIDATION.value: 6,
        }
        removed = 0
        with self.conn:
            for key_row in dup_keys:
                platform_lower = str(key_row["platform_lower"])
                ident_lower = str(key_row["identifier_lower"])
                rows = self.conn.execute(
                    """
                    SELECT *
                    FROM company_boards
                    WHERE LOWER(ats_platform) = ? AND LOWER(board_identifier) = ?
                    """,
                    (platform_lower, ident_lower),
                ).fetchall()
                if len(rows) <= 1:
                    continue

                canonical_ident = ident_lower
                if platform_lower == "smartrecruiters":
                    discovered_canonical: str | None = None
                    for r in rows:
                        meta = _json_load(r["metadata_json"], {})
                        if isinstance(meta, dict):
                            cand = meta.get("canonical_board_identifier")
                            if (
                                isinstance(cand, str)
                                and cand.strip().casefold() == ident_lower
                            ):
                                discovered_canonical = cand.strip()
                                break
                    if discovered_canonical is None:
                        board_ids = [int(r["id"]) for r in rows]
                        placeholders = ", ".join("?" for _ in board_ids)
                        sample_row = self.conn.execute(
                            f"""
                            SELECT json_extract(raw_data_json, '$.company.identifier') AS cid
                            FROM jobs
                            WHERE company_board_id IN ({placeholders})
                              AND raw_data_json IS NOT NULL
                              AND json_extract(raw_data_json, '$.company.identifier') IS NOT NULL
                            LIMIT 1
                            """,
                            board_ids,
                        ).fetchone()
                        if sample_row is not None and isinstance(sample_row["cid"], str):
                            cid = sample_row["cid"].strip()
                            if cid.casefold() == ident_lower:
                                discovered_canonical = cid
                    if discovered_canonical is not None:
                        canonical_ident = discovered_canonical
                    else:
                        mixed_candidates = [
                            str(r["board_identifier"])
                            for r in sorted(
                                rows,
                                key=lambda r: (
                                    status_rank.get(str(r["board_status"] or ""), 9),
                                    0 if str(r["board_identifier"]) != ident_lower else 1,
                                    int(r["id"]),
                                ),
                            )
                        ]
                        canonical_ident = mixed_candidates[0]

                    ordered = sorted(
                        rows,
                        key=lambda r: (
                            0 if str(r["board_identifier"]) == canonical_ident else 1,
                            status_rank.get(str(r["board_status"] or ""), 9),
                            int(r["id"]),
                        ),
                    )
                else:
                    ordered = sorted(
                        rows,
                        key=lambda r: (
                            status_rank.get(str(r["board_status"] or ""), 9),
                            0 if r["board_identifier"] == ident_lower else 1,
                            int(r["id"]),
                        ),
                    )
                winner = ordered[0]
                winner_id = int(winner["id"])

                company_name = winner["company_name"]
                company_website = winner["company_website"]
                discovery_source = winner["discovery_source"]
                source_url = winner["source_url"]
                source_timestamp = winner["source_timestamp"]
                first_discovered = winner["first_discovered_at"]

                for loser in ordered[1:]:
                    loser_id = int(loser["id"])
                    company_name = company_name or loser["company_name"]
                    company_website = company_website or loser["company_website"]
                    discovery_source = discovery_source or loser["discovery_source"]
                    source_url = source_url or loser["source_url"]
                    source_timestamp = source_timestamp or loser["source_timestamp"]
                    if loser["first_discovered_at"] and (
                        not first_discovered
                        or str(loser["first_discovered_at"]) < str(first_discovered)
                    ):
                        first_discovered = loser["first_discovered_at"]

                    # Reassign non-colliding jobs from loser to winner, then drop duplicates.
                    self.conn.execute(
                        """
                        UPDATE jobs
                        SET company_board_id = ?
                        WHERE company_board_id = ?
                          AND NOT EXISTS (
                              SELECT 1 FROM jobs AS existing
                              WHERE existing.company_board_id = ?
                                AND existing.external_job_id = jobs.external_job_id
                          )
                        """,
                        (winner_id, loser_id, winner_id),
                    )
                    self.conn.execute(
                        "DELETE FROM jobs WHERE company_board_id = ?",
                        (loser_id,),
                    )
                    self.conn.execute(
                        "DELETE FROM company_boards WHERE id = ?",
                        (loser_id,),
                    )
                    removed += 1

                target_ident = (
                    canonical_ident if platform_lower == "smartrecruiters" else ident_lower
                )
                winner_url = str(winner["board_url"])
                raw_winner_ident = str(winner["board_identifier"])
                if raw_winner_ident != target_ident and raw_winner_ident in winner_url:
                    winner_url = winner_url.replace(raw_winner_ident, target_ident, 1)

                self.conn.execute(
                    """
                    UPDATE company_boards
                    SET ats_platform = ?,
                        board_identifier = ?,
                        board_url = ?,
                        company_name = ?,
                        company_website = ?,
                        discovery_source = ?,
                        source_url = ?,
                        source_timestamp = ?,
                        first_discovered_at = ?
                    WHERE id = ?
                    """,
                    (
                        platform_lower,
                        target_ident,
                        winner_url,
                        company_name,
                        company_website,
                        discovery_source,
                        source_url,
                        source_timestamp,
                        first_discovered,
                        winner_id,
                    ),
                )
        return removed

    def get_board(self, board_id: int) -> CompanyBoard | None:
        row = self.conn.execute(
            "SELECT * FROM company_boards WHERE id = ?", (board_id,)
        ).fetchone()
        return self._row_to_company_board(row) if row is not None else None

    def get_board_by_identifier(
        self, ats_platform: str, board_identifier: str
    ) -> CompanyBoard | None:
        if is_case_sensitive_platform(ats_platform):
            row = self.conn.execute(
                """
                SELECT *
                FROM company_boards
                WHERE LOWER(ats_platform) = LOWER(?) AND board_identifier = ?
                LIMIT 1
                """,
                (ats_platform.strip(), board_identifier.strip()),
            ).fetchone()
        else:
            row = self.conn.execute(
                """
                SELECT *
                FROM company_boards
                WHERE LOWER(ats_platform) = LOWER(?) AND LOWER(board_identifier) = LOWER(?)
                LIMIT 1
                """,
                (ats_platform.strip(), board_identifier.strip()),
            ).fetchone()
        return self._row_to_company_board(row) if row is not None else None

    def list_boards(
        self,
        *,
        status: BoardStatus | str | Iterable[BoardStatus | str] | None = None,
        ats_platform: str | None = None,
        limit: int | None = None,
    ) -> list[CompanyBoard]:
        clauses: list[str] = []
        params: list[Any] = []

        statuses = self._normalize_statuses(status)
        if statuses is not None:
            if not statuses:
                return []
            placeholders = ", ".join("?" for _ in statuses)
            clauses.append(f"board_status IN ({placeholders})")
            params.extend(statuses)

        if ats_platform is not None:
            clauses.append("ats_platform = ?")
            params.append(ats_platform)

        sql = "SELECT * FROM company_boards"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id ASC"

        if limit is not None:
            if limit <= 0:
                return []
            sql += " LIMIT ?"
            params.append(limit)

        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_company_board(row) for row in rows]

    def list_boards_stratified(
        self,
        *,
        status: BoardStatus | str | Iterable[BoardStatus | str] | None = None,
        platforms: Iterable[str] | None = None,
        limit: int | None = None,
    ) -> list[CompanyBoard]:
        """Select boards round-robin across ATS platforms and leading characters (0-9, a-z)."""

        boards = self.list_boards(status=status)
        if platforms is not None:
            allowed = {p.strip().lower() for p in platforms if p and p.strip()}
            boards = [b for b in boards if b.ats_platform.lower() in allowed]
        if not boards:
            return []
        if limit is not None and limit <= 0:
            return []

        def _leading_char(identifier: str) -> str:
            for ch in identifier.strip().casefold():
                if ch.isalnum():
                    return ch
            return "0"

        buckets: dict[tuple[str, str], list[CompanyBoard]] = {}
        for board in boards:
            key = (board.ats_platform.lower(), _leading_char(board.board_identifier))
            buckets.setdefault(key, []).append(board)

        for items in buckets.values():
            items.sort(key=lambda b: (b.board_identifier.casefold(), b.id or 0))

        # Order keys so every pass hits all characters 0-9, a-z across platforms.
        slot_keys = sorted(buckets.keys(), key=lambda item: (item[1], item[0]))
        ordered: list[CompanyBoard] = []
        idx = 0
        while True:
            progressed = False
            for slot in slot_keys:
                items = buckets[slot]
                if idx < len(items):
                    ordered.append(items[idx])
                    progressed = True
                    if limit is not None and len(ordered) >= limit:
                        return ordered
            if not progressed:
                break
            idx += 1
        return ordered

    def count_boards(
        self,
        *,
        status: BoardStatus | str | Iterable[BoardStatus | str] | None = None,
    ) -> int:
        statuses = self._normalize_statuses(status)
        if statuses is None:
            row = self.conn.execute(
                "SELECT COUNT(*) AS count FROM company_boards"
            ).fetchone()
        else:
            if not statuses:
                return 0
            placeholders = ", ".join("?" for _ in statuses)
            row = self.conn.execute(
                f"""
                SELECT COUNT(*) AS count
                FROM company_boards
                WHERE board_status IN ({placeholders})
                """,
                statuses,
            ).fetchone()
        return int(row["count"]) if row is not None else 0

    def update_board_validation(
        self,
        board_id: int,
        status: BoardStatus | str,
        *,
        company_name: str | None = None,
        company_website: str | None = None,
        metadata: dict[str, Any] | None = None,
        validated_at: datetime | str | None = None,
    ) -> None:
        """Record a validation attempt and its resulting board status."""

        board_status = BoardStatus(status)
        timestamp = _to_iso(validated_at) or _to_iso(utc_now())

        assignments = [
            "board_status = ?",
            "last_validated_at = ?",
        ]
        params: list[Any] = [board_status.value, timestamp]

        if company_name is not None:
            assignments.append("company_name = ?")
            params.append(company_name)
        if company_website is not None:
            assignments.append("company_website = ?")
            params.append(company_website)
        if metadata is not None:
            assignments.append("metadata_json = ?")
            params.append(_json_dumps(metadata))

        if board_status in (BoardStatus.ACTIVE, BoardStatus.EMPTY):
            assignments.append("consecutive_failures = 0")
        elif board_status in (
            BoardStatus.TEMPORARILY_UNAVAILABLE,
            BoardStatus.RATE_LIMITED,
        ):
            assignments.append("consecutive_failures = consecutive_failures + 1")

        params.append(board_id)
        with self.conn:
            cursor = self.conn.execute(
                f"""
                UPDATE company_boards
                SET {", ".join(assignments)}
                WHERE id = ?
                """,
                params,
            )
        if cursor.rowcount == 0:
            raise ValueError(f"company board {board_id} does not exist")

    def update_board_polling_state(
        self,
        board_id: int,
        *,
        status: BoardStatus | str | None = None,
        company_name: str | None = None,
        last_polled_at: datetime | str | None = None,
        next_poll_at: datetime | str | None = None,
        metadata: dict[str, Any] | None = None,
        increment_failures: bool = False,
        reset_failures: bool = False,
    ) -> None:
        """Record a polling attempt, schedule the next poll, and track failures."""

        polled_at = _to_iso(last_polled_at) or _to_iso(utc_now())
        assignments = ["last_polled_at = ?"]
        params: list[Any] = [polled_at]

        board_status: BoardStatus | None = None
        if status is not None:
            board_status = BoardStatus(status)
            assignments.append("board_status = ?")
            params.append(board_status.value)

        if company_name is not None and company_name.strip():
            assignments.append("company_name = ?")
            params.append(company_name.strip())

        if next_poll_at is not None:
            assignments.append("next_poll_at = ?")
            params.append(_to_iso(next_poll_at))

        if metadata is not None:
            assignments.append("metadata_json = ?")
            params.append(_json_dumps(metadata))

        if increment_failures:
            assignments.append("consecutive_failures = consecutive_failures + 1")
        elif reset_failures or board_status in (BoardStatus.ACTIVE, BoardStatus.EMPTY):
            assignments.append("consecutive_failures = 0")

        params.append(board_id)
        with self.conn:
            cursor = self.conn.execute(
                f"""
                UPDATE company_boards
                SET {", ".join(assignments)}
                WHERE id = ?
                """,
                params,
            )
        if cursor.rowcount == 0:
            raise ValueError(f"company board {board_id} does not exist")

    def record_board_poll(
        self,
        board_id: int,
        *,
        status: BoardStatus | str | None = None,
        polled_at: datetime | str | None = None,
        next_poll_at: datetime | str | None = None,
        failed: bool = False,
    ) -> None:
        """Convenience wrapper around :meth:`update_board_polling_state`."""

        self.update_board_polling_state(
            board_id,
            status=status,
            last_polled_at=polled_at,
            next_poll_at=next_poll_at,
            increment_failures=failed,
            reset_failures=not failed,
        )

    def select_boards_due_for_polling(
        self,
        *,
        now: datetime | str | None = None,
        limit: int | None = None,
        statuses: Iterable[BoardStatus | str] | None = None,
    ) -> list[CompanyBoard]:
        """Return pollable boards whose ``next_poll_at`` is due.

        By default only validated/pollable statuses are returned. Callers may
        pass a different status set explicitly if a recovery operation needs it.
        Boards with no ``next_poll_at`` are treated as due immediately, which
        supports the initial poll of newly validated boards.
        """

        now_iso = _to_iso(now) or _to_iso(utc_now())
        selected_statuses = self._normalize_statuses(statuses)
        if selected_statuses is None:
            selected_statuses = [status.value for status in POLLABLE_BOARD_STATUSES]
        if not selected_statuses:
            return []
        if limit is not None and limit <= 0:
            return []

        placeholders = ", ".join("?" for _ in selected_statuses)
        sql = f"""
            SELECT *
            FROM company_boards
            WHERE board_status IN ({placeholders})
              AND (next_poll_at IS NULL OR next_poll_at <= ?)
            ORDER BY COALESCE(next_poll_at, first_discovered_at, '') ASC, id ASC
        """
        params: list[Any] = [*selected_statuses, now_iso]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)

        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_company_board(row) for row in rows]

    def list_boards_stratified(
        self,
        *,
        status: BoardStatus | str | Iterable[BoardStatus | str] | None = None,
        platforms: Iterable[str] | None = None,
        limit: int | None = None,
    ) -> list[CompanyBoard]:
        """Select boards round-robin across ATS platforms and leading characters (0-9, a-z)."""

        boards = self.list_boards(status=status)
        if platforms is not None:
            allowed = {p.strip().lower() for p in platforms if p and p.strip()}
            boards = [b for b in boards if b.ats_platform.lower() in allowed]
        if not boards:
            return []
        if limit is not None and limit <= 0:
            return []

        def _leading_char(identifier: str) -> str:
            for ch in identifier.strip().casefold():
                if ch.isalnum():
                    return ch
            return "0"

        buckets: dict[tuple[str, str], list[CompanyBoard]] = {}
        for board in boards:
            key = (board.ats_platform.lower(), _leading_char(board.board_identifier))
            buckets.setdefault(key, []).append(board)

        for items in buckets.values():
            items.sort(key=lambda b: (b.board_identifier.casefold(), b.id or 0))

        # Order keys so every pass hits all characters 0-9, a-z across platforms.
        slot_keys = sorted(buckets.keys(), key=lambda item: (item[1], item[0]))
        ordered: list[CompanyBoard] = []
        idx = 0
        while True:
            progressed = False
            for slot in slot_keys:
                items = buckets[slot]
                if idx < len(items):
                    ordered.append(items[idx])
                    progressed = True
                    if limit is not None and len(ordered) >= limit:
                        return ordered
            if not progressed:
                break
            idx += 1
        return ordered

    # ------------------------------------------------------------------
    # Job repository
    # ------------------------------------------------------------------

    def upsert_job(
        self,
        job: NormalizedJob,
        company_board_id: int | None = None,
        *,
        seen_at: datetime | str | None = None,
    ) -> int:
        """Insert a new job or update an existing one without duplicating it.

        The ``(company_board_id, external_job_id)`` identity is stable. On an
        update, ``first_discovered_at`` is preserved and ``last_seen_at`` moves
        to the supplied/current observation time.
        """

        if not isinstance(job, NormalizedJob):
            job = NormalizedJob.model_validate(job)

        board_id = company_board_id if company_board_id is not None else job.company_board_id
        if board_id is None:
            raise ValueError("company_board_id is required to persist a job")

        external_job_id = self.job_identity(job)

        observed_at = (
            _to_iso(seen_at)
            or _to_iso(job.last_seen_at)
            or _to_iso(utc_now())
        )
        first_discovered_at = _to_iso(job.first_discovered_at) or observed_at
        last_verified_at = _to_iso(job.last_verified_at)

        match_category = (
            job.match_category.value
            if isinstance(job.match_category, MatchCategory)
            else job.match_category
        )

        with self.conn:
            self.conn.execute(
                """
                INSERT INTO jobs (
                    company_board_id,
                    external_job_id,
                    job_title,
                    normalized_title,
                    description,
                    summary,
                    locations_json,
                    skills_json,
                    employment_type,
                    experience_level,
                    work_mode,
                    job_posting_url,
                    application_url,
                    application_status,
                    verification_status,
                    http_status,
                    final_application_url,
                    match_score,
                    match_category,
                    match_reason,
                    job_status,
                    date_posted,
                    first_discovered_at,
                    last_seen_at,
                    last_verified_at,
                    extraction_method,
                    raw_data_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (company_board_id, external_job_id) DO UPDATE SET
                    job_title = excluded.job_title,
                    normalized_title = COALESCE(
                        excluded.normalized_title, jobs.normalized_title
                    ),
                    description = COALESCE(excluded.description, jobs.description),
                    summary = COALESCE(excluded.summary, jobs.summary),
                    locations_json = excluded.locations_json,
                    skills_json = excluded.skills_json,
                    employment_type = COALESCE(
                        excluded.employment_type, jobs.employment_type
                    ),
                    experience_level = COALESCE(
                        excluded.experience_level, jobs.experience_level
                    ),
                    work_mode = COALESCE(excluded.work_mode, jobs.work_mode),
                    job_posting_url = COALESCE(
                        excluded.job_posting_url, jobs.job_posting_url
                    ),
                    application_url = COALESCE(
                        excluded.application_url, jobs.application_url
                    ),
                    application_status = CASE
                        WHEN excluded.application_status = 'unresolved'
                        THEN jobs.application_status
                        ELSE excluded.application_status
                    END,
                    verification_status = CASE
                        WHEN excluded.verification_status = 'unverified'
                        THEN jobs.verification_status
                        ELSE excluded.verification_status
                    END,
                    http_status = COALESCE(excluded.http_status, jobs.http_status),
                    final_application_url = COALESCE(
                        excluded.final_application_url, jobs.final_application_url
                    ),
                    match_score = COALESCE(excluded.match_score, jobs.match_score),
                    match_category = COALESCE(
                        excluded.match_category, jobs.match_category
                    ),
                    match_reason = COALESCE(
                        excluded.match_reason, jobs.match_reason
                    ),
                    job_status = CASE
                        WHEN excluded.job_status = 'unknown'
                        THEN jobs.job_status
                        ELSE excluded.job_status
                    END,
                    date_posted = COALESCE(excluded.date_posted, jobs.date_posted),
                    first_discovered_at = COALESCE(
                        jobs.first_discovered_at, excluded.first_discovered_at
                    ),
                    last_seen_at = excluded.last_seen_at,
                    last_verified_at = COALESCE(
                        excluded.last_verified_at, jobs.last_verified_at
                    ),
                    extraction_method = COALESCE(
                        excluded.extraction_method, jobs.extraction_method
                    ),
                    raw_data_json = COALESCE(
                        excluded.raw_data_json, jobs.raw_data_json
                    )
                """,
                (
                    board_id,
                    external_job_id,
                    job.job_title,
                    job.normalized_title,
                    job.description,
                    job.summary,
                    _json_dumps(job.locations),
                    _json_dumps(job.skills),
                    job.employment_type,
                    job.experience_level,
                    job.work_mode,
                    job.job_posting_url,
                    job.application_url,
                    job.application_status.value,
                    job.verification_status,
                    job.http_status,
                    job.final_application_url,
                    job.match_score,
                    match_category,
                    job.match_reason,
                    job.job_status,
                    _to_iso(job.date_posted),
                    first_discovered_at,
                    observed_at,
                    last_verified_at,
                    job.extraction_method,
                    _json_dumps(job.raw_data),
                ),
            )

        row = self.conn.execute(
            """
            SELECT id
            FROM jobs
            WHERE company_board_id = ? AND external_job_id = ?
            """,
            (board_id, external_job_id),
        ).fetchone()
        if row is None:  # pragma: no cover - defensive
            raise RuntimeError("job upsert did not produce a row")
        return int(row["id"])

    def upsert_jobs(
        self,
        company_board_id: int,
        jobs: Iterable[NormalizedJob],
        *,
        seen_at: datetime | str | None = None,
    ) -> list[int]:
        """Upsert a batch of jobs for one board."""

        return [
            self.upsert_job(job, company_board_id=company_board_id, seen_at=seen_at)
            for job in jobs
        ]

    def get_job(self, job_id: int) -> NormalizedJob | None:
        row = self.conn.execute(
            "SELECT * FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        return self._row_to_job(row) if row is not None else None

    def get_job_by_external_id(
        self, company_board_id: int, external_job_id: str
    ) -> NormalizedJob | None:
        row = self.conn.execute(
            """
            SELECT *
            FROM jobs
            WHERE company_board_id = ? AND external_job_id = ?
            """,
            (company_board_id, external_job_id),
        ).fetchone()
        return self._row_to_job(row) if row is not None else None

    @staticmethod
    def job_identity(job: NormalizedJob) -> str:
        """Return the stable external job identity used by the ``jobs`` table.

        ATS records normally expose an ID. When one is missing, the same
        deterministic fallback used by :meth:`upsert_job` is returned so polling
        can compare inventories without creating duplicate rows.
        """

        external_job_id = (job.external_job_id or "").strip()
        return external_job_id or _fallback_external_job_id(job)

    def record_job_unobserved(
        self,
        job_id: int,
        *,
        observed_at: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Track a job that was absent from a board inventory.

        The V1 schema has no separate observation table, so the state is kept in
        the existing ``raw_data_json`` column under a reserved
        ``_openhire_poll`` key. A single missed poll never changes
        ``job_status`` or marks the vacancy closed; it only records the miss so
        a later poll can confirm or reverse it. ``last_seen_at`` is deliberately
        left untouched because the job was not observed.
        """

        row = self.conn.execute(
            "SELECT raw_data_json, job_status FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"job {job_id} does not exist")

        raw_data = _json_load(row["raw_data_json"], {})
        if not isinstance(raw_data, dict):
            raw_data = {}

        state = raw_data.get("_openhire_poll")
        if not isinstance(state, dict):
            state = {}

        missed_polls = state.get("missed_polls")
        if not isinstance(missed_polls, int) or missed_polls < 0:
            missed_polls = 0
        missed_polls += 1

        timestamp = _to_iso(observed_at) or _to_iso(utc_now())
        state["missed_polls"] = missed_polls
        state["first_unobserved_at"] = (
            state.get("first_unobserved_at") or timestamp
        )
        state["last_unobserved_at"] = timestamp
        raw_data["_openhire_poll"] = state

        with self.conn:
            self.conn.execute(
                "UPDATE jobs SET raw_data_json = ? WHERE id = ?",
                (_json_dumps(raw_data), job_id),
            )
        return state

    def list_jobs(
        self,
        *,
        company_board_id: int | None = None,
        match_category: MatchCategory | str | None = None,
        job_status: str | None = None,
        limit: int | None = None,
        include_raw_data: bool = True,
    ) -> list[NormalizedJob]:
        clauses: list[str] = []
        params: list[Any] = []

        if company_board_id is not None:
            clauses.append("company_board_id = ?")
            params.append(company_board_id)
        if match_category is not None:
            category = (
                match_category.value
                if isinstance(match_category, MatchCategory)
                else MatchCategory(match_category).value
            )
            clauses.append("match_category = ?")
            params.append(category)
        if job_status is not None:
            clauses.append("job_status = ?")
            params.append(job_status)

        if include_raw_data:
            sql = "SELECT * FROM jobs"
        else:
            sql = (
                "SELECT id, company_board_id, external_job_id, job_title, "
                "normalized_title, description, summary, locations_json, "
                "skills_json, employment_type, experience_level, work_mode, "
                "job_posting_url, application_url, application_status, "
                "verification_status, http_status, final_application_url, "
                "match_score, match_category, match_reason, job_status, "
                "date_posted, first_discovered_at, last_seen_at, "
                "last_verified_at, extraction_method, NULL AS raw_data_json "
                "FROM jobs"
            )
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id ASC"

        if limit is not None:
            if limit <= 0:
                return []
            sql += " LIMIT ?"
            params.append(limit)

        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_job(row) for row in rows]

    def get_jobs_raw_data(
        self, job_ids: Iterable[int]
    ) -> dict[int, dict[str, Any] | None]:
        """Fetch ``raw_data_json`` for a specific subset of job IDs."""

        ids = sorted({int(job_id) for job_id in job_ids})
        if not ids:
            return {}
        result: dict[int, dict[str, Any] | None] = {}
        chunk_size = 500
        for start in range(0, len(ids), chunk_size):
            batch = ids[start : start + chunk_size]
            placeholders = ", ".join("?" for _ in batch)
            rows = self.conn.execute(
                f"SELECT id, raw_data_json FROM jobs WHERE id IN ({placeholders})",
                batch,
            ).fetchall()
            for row in rows:
                raw_data = _json_load(row["raw_data_json"], None)
                result[int(row["id"])] = raw_data if isinstance(raw_data, dict) else None
        return result

    def count_jobs(self, *, company_board_id: int | None = None) -> int:
        if company_board_id is None:
            row = self.conn.execute("SELECT COUNT(*) AS count FROM jobs").fetchone()
        else:
            row = self.conn.execute(
                "SELECT COUNT(*) AS count FROM jobs WHERE company_board_id = ?",
                (company_board_id,),
            ).fetchone()
        return int(row["count"]) if row is not None else 0

    def update_job_match(
        self,
        job_id: int,
        match: MatchResult | None = None,
        *,
        score: float | None = None,
        category: MatchCategory | str | None = None,
        reason: str | None = None,
    ) -> None:
        """Store matching results without touching the original job record."""

        if match is not None:
            if score is None:
                score = match.score
            if category is None:
                category = match.category
            if reason is None:
                reason = match.reason

        assignments: list[str] = []
        params: list[Any] = []

        if score is not None:
            assignments.append("match_score = ?")
            params.append(score)
        if category is not None:
            category_value = (
                category.value
                if isinstance(category, MatchCategory)
                else MatchCategory(category).value
            )
            assignments.append("match_category = ?")
            params.append(category_value)
        if reason is not None:
            assignments.append("match_reason = ?")
            params.append(reason)

        if not assignments:
            return

        params.append(job_id)
        with self.conn:
            cursor = self.conn.execute(
                f"UPDATE jobs SET {', '.join(assignments)} WHERE id = ?",
                params,
            )
        if cursor.rowcount == 0:
            raise ValueError(f"job {job_id} does not exist")

    def update_job_matches_batch(
        self,
        updates: Iterable[tuple[int, MatchResult]],
    ) -> int:
        """Persist changed matching results for many jobs in one transaction."""

        rows: list[tuple[Any, ...]] = []
        for job_id, match in updates:
            category_value = (
                match.category.value
                if isinstance(match.category, MatchCategory)
                else MatchCategory(match.category).value
            )
            rows.append(
                (
                    match.score,
                    category_value,
                    match.reason,
                    job_id,
                    match.score,
                    category_value,
                    match.reason,
                )
            )

        if not rows:
            return 0

        with self.conn:
            cursor = self.conn.executemany(
                """
                UPDATE jobs
                SET match_score = ?,
                    match_category = ?,
                    match_reason = ?
                WHERE id = ?
                  AND (
                      match_score IS NOT ?
                      OR match_category IS NOT ?
                      OR match_reason IS NOT ?
                  )
                """,
                rows,
            )
        return int(cursor.rowcount) if cursor.rowcount is not None else len(rows)

    def update_job_enrichments_batch(
        self,
        updates: Iterable[tuple[int, str | None, list[str] | None]],
    ) -> int:
        """Persist backfilled summary and skills for jobs in a single transaction."""

        rows: list[tuple[Any, ...]] = []
        for job_id, summary, skills in updates:
            skills_json = _json_dumps(skills) if skills is not None else None
            rows.append(
                (
                    summary,
                    skills_json,
                    job_id,
                    summary,
                    skills_json,
                )
            )

        if not rows:
            return 0

        with self.conn:
            cursor = self.conn.executemany(
                """
                UPDATE jobs
                SET summary = COALESCE(?, summary),
                    skills_json = COALESCE(?, skills_json)
                WHERE id = ?
                  AND (
                      (? IS NOT NULL AND (summary IS NULL OR summary = ''))
                      OR (? IS NOT NULL AND (skills_json IS NULL OR skills_json = '[]'))
                  )
                """,
                rows,
            )
        return int(cursor.rowcount) if cursor.rowcount is not None else len(rows)

    def update_job_raw_metadata_batch(
        self,
        metadata_key: str,
        updates: Mapping[int, dict[str, Any]],
    ) -> int:
        """Merge a top-level metadata key into ``jobs.raw_data_json`` in one transaction."""

        if not updates:
            return 0
        existing_raw = self.get_jobs_raw_data(updates.keys())
        rows: list[tuple[str, int]] = []
        for job_id, value in updates.items():
            merged = dict(existing_raw.get(int(job_id)) or {})
            merged[metadata_key] = value
            rows.append((_json_dumps(merged) or "{}", int(job_id)))

        with self.conn:
            cursor = self.conn.executemany(
                "UPDATE jobs SET raw_data_json = ? WHERE id = ?",
                rows,
            )
        return int(cursor.rowcount) if cursor.rowcount is not None else len(rows)

    def update_job_application_check(
        self,
        job_id: int,
        check: ApplicationLinkCheck,
        *,
        checked_at: datetime | str | None = None,
    ) -> None:
        """Record an HTTP application-link check.

        The original application URL is retained separately from the final URL
        reached after redirects.
        """

        verified_at = _to_iso(checked_at) or _to_iso(check.verified_at) or _to_iso(utc_now())
        assignments = [
            "application_status = ?",
            "verification_status = ?",
            "last_verified_at = ?",
        ]
        params: list[Any] = [
            check.application_status.value,
            check.verification_status,
            verified_at,
        ]

        if check.application_url is not None:
            assignments.append("application_url = ?")
            params.append(check.application_url)
        if check.http_status is not None:
            assignments.append("http_status = ?")
            params.append(check.http_status)
        if check.final_url is not None:
            assignments.append("final_application_url = ?")
            params.append(check.final_url)

        params.append(job_id)
        with self.conn:
            cursor = self.conn.execute(
                f"UPDATE jobs SET {', '.join(assignments)} WHERE id = ?",
                params,
            )
        if cursor.rowcount == 0:
            raise ValueError(f"job {job_id} does not exist")

    def update_job_matches_batch(
        self,
        updates: Iterable[tuple[int, MatchResult]],
    ) -> int:
        """Persist changed matching results for many jobs in one transaction."""

        rows: list[tuple[Any, ...]] = []
        for job_id, match in updates:
            category_value = (
                match.category.value
                if isinstance(match.category, MatchCategory)
                else MatchCategory(match.category).value
            )
            rows.append(
                (
                    match.score,
                    category_value,
                    match.reason,
                    job_id,
                    match.score,
                    category_value,
                    match.reason,
                )
            )

        if not rows:
            return 0

        with self.conn:
            cursor = self.conn.executemany(
                """
                UPDATE jobs
                SET match_score = ?,
                    match_category = ?,
                    match_reason = ?
                WHERE id = ?
                  AND (
                      match_score IS NOT ?
                      OR match_category IS NOT ?
                      OR match_reason IS NOT ?
                  )
                """,
                rows,
            )
        return int(cursor.rowcount) if cursor.rowcount is not None else len(rows)

    def update_job_enrichments_batch(
        self,
        updates: Iterable[tuple[int, str | None, list[str] | None]],
    ) -> int:
        """Persist backfilled summary and skills for jobs in a single transaction."""

        rows: list[tuple[Any, ...]] = []
        for job_id, summary, skills in updates:
            skills_json = _json_dumps(skills) if skills is not None else None
            rows.append(
                (
                    summary,
                    skills_json,
                    job_id,
                    summary,
                    skills_json,
                )
            )

        if not rows:
            return 0

        with self.conn:
            cursor = self.conn.executemany(
                """
                UPDATE jobs
                SET summary = COALESCE(?, summary),
                    skills_json = COALESCE(?, skills_json)
                WHERE id = ?
                  AND (
                      (? IS NOT NULL AND (summary IS NULL OR summary = ''))
                      OR (? IS NOT NULL AND (skills_json IS NULL OR skills_json = '[]'))
                  )
                """,
                rows,
            )
        return int(cursor.rowcount) if cursor.rowcount is not None else len(rows)

    def update_job_raw_metadata_batch(
        self,
        metadata_key: str,
        updates: Mapping[int, dict[str, Any]],
    ) -> int:
        """Merge a top-level metadata key into ``jobs.raw_data_json`` in one transaction."""

        if not updates:
            return 0
        existing_raw = self.get_jobs_raw_data(updates.keys())
        rows: list[tuple[str, int]] = []
        for job_id, value in updates.items():
            merged = dict(existing_raw.get(int(job_id)) or {})
            merged[metadata_key] = value
            rows.append((_json_dumps(merged) or "{}", int(job_id)))

        with self.conn:
            cursor = self.conn.executemany(
                "UPDATE jobs SET raw_data_json = ? WHERE id = ?",
                rows,
            )
        return int(cursor.rowcount) if cursor.rowcount is not None else len(rows)

    # ------------------------------------------------------------------
    # Search-run repository
    # ------------------------------------------------------------------

    def record_search_run(
        self,
        run: SearchRun,
        *,
        completed_at: datetime | str | None = None,
    ) -> int:
        """Persist an execution/discovery history record."""

        if not isinstance(run, SearchRun):
            run = SearchRun.model_validate(run)

        started_at = _to_iso(run.started_at) or _to_iso(utc_now())
        finished_at = _to_iso(completed_at) or _to_iso(run.completed_at)

        with self.conn:
            cursor = self.conn.execute(
                """
                INSERT INTO search_runs (
                    search_type,
                    search_profile_json,
                    discovery_source,
                    ats_platform,
                    started_at,
                    completed_at,
                    candidate_boards_found,
                    boards_validated,
                    boards_polled,
                    jobs_retrieved,
                    new_jobs_found,
                    relevant_jobs_found,
                    application_links_verified,
                    unresolved_links,
                    failed_requests,
                    status,
                    summary_json,
                    error_summary
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.search_type,
                    _json_dumps(run.search_profile),
                    run.discovery_source,
                    run.ats_platform,
                    started_at,
                    finished_at,
                    run.candidate_boards_found,
                    run.boards_validated,
                    run.boards_polled,
                    run.jobs_retrieved,
                    run.new_jobs_found,
                    run.relevant_jobs_found,
                    run.application_links_verified,
                    run.unresolved_links,
                    run.failed_requests,
                    run.status,
                    _json_dumps(run.summary),
                    run.error_summary,
                ),
            )

        if cursor.lastrowid is None:  # pragma: no cover - defensive
            raise RuntimeError("search run insert did not produce an id")
        return int(cursor.lastrowid)

    def get_search_run(self, run_id: int) -> SearchRun | None:
        row = self.conn.execute(
            "SELECT * FROM search_runs WHERE id = ?", (run_id,)
        ).fetchone()
        return self._row_to_search_run(row) if row is not None else None

    def get_latest_search_run(
        self, search_type: str | None = None
    ) -> SearchRun | None:
        if search_type is None:
            row = self.conn.execute(
                "SELECT * FROM search_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
        else:
            row = self.conn.execute(
                "SELECT * FROM search_runs WHERE search_type = ? ORDER BY id DESC LIMIT 1",
                (search_type,),
            ).fetchone()
        return self._row_to_search_run(row) if row is not None else None

    def list_search_runs(self, *, limit: int | None = None) -> list[SearchRun]:
        sql = "SELECT * FROM search_runs ORDER BY id ASC"
        params: list[Any] = []
        if limit is not None:
            if limit <= 0:
                return []
            sql += " LIMIT ?"
            params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_search_run(row) for row in rows]

    # ------------------------------------------------------------------
    # Row mapping helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_statuses(
        statuses: BoardStatus | str | Iterable[BoardStatus | str] | None,
    ) -> list[str] | None:
        if statuses is None:
            return None
        if isinstance(statuses, (BoardStatus, str)):
            values: Iterable[BoardStatus | str] = (statuses,)
        else:
            values = statuses
        return [BoardStatus(value).value for value in values]

    @staticmethod
    def _row_to_company_board(row: sqlite3.Row) -> CompanyBoard:
        metadata = _json_load(row["metadata_json"], {})
        return CompanyBoard(
            id=row["id"],
            ats_platform=row["ats_platform"],
            board_identifier=row["board_identifier"],
            board_url=row["board_url"],
            company_name=row["company_name"],
            company_website=row["company_website"],
            discovery_source=row["discovery_source"],
            source_url=row["source_url"],
            source_timestamp=_datetime_or_none(row["source_timestamp"]),
            board_status=row["board_status"] or BoardStatus.PENDING_VALIDATION.value,
            first_discovered_at=_datetime_or_none(row["first_discovered_at"]),
            last_validated_at=_datetime_or_none(row["last_validated_at"]),
            last_polled_at=_datetime_or_none(row["last_polled_at"]),
            next_poll_at=_datetime_or_none(row["next_poll_at"]),
            consecutive_failures=row["consecutive_failures"] or 0,
            metadata=metadata if isinstance(metadata, dict) else {},
        )

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> NormalizedJob:
        raw_data = _json_load(row["raw_data_json"], None)
        return NormalizedJob(
            id=row["id"],
            company_board_id=row["company_board_id"],
            external_job_id=row["external_job_id"],
            job_title=row["job_title"],
            normalized_title=row["normalized_title"],
            description=row["description"],
            summary=row["summary"],
            locations=_json_list(row["locations_json"]),
            skills=_json_list(row["skills_json"]),
            employment_type=row["employment_type"],
            experience_level=row["experience_level"],
            work_mode=row["work_mode"],
            job_posting_url=row["job_posting_url"],
            application_url=row["application_url"],
            application_status=row["application_status"]
            or "unresolved",
            verification_status=row["verification_status"] or "unverified",
            http_status=row["http_status"],
            final_application_url=row["final_application_url"],
            match_score=row["match_score"],
            match_category=row["match_category"],
            match_reason=row["match_reason"],
            job_status=row["job_status"] or "unknown",
            date_posted=_datetime_or_none(row["date_posted"]),
            first_discovered_at=_datetime_or_none(row["first_discovered_at"]),
            last_seen_at=_datetime_or_none(row["last_seen_at"]),
            last_verified_at=_datetime_or_none(row["last_verified_at"]),
            extraction_method=row["extraction_method"],
            raw_data=raw_data if isinstance(raw_data, dict) else None,
        )

    @staticmethod
    def _row_to_search_run(row: sqlite3.Row) -> SearchRun:
        search_profile = _json_load(row["search_profile_json"], None)
        summary = _json_load(row["summary_json"], None)
        return SearchRun(
            id=row["id"],
            search_type=row["search_type"],
            search_profile=search_profile,
            discovery_source=row["discovery_source"],
            ats_platform=row["ats_platform"],
            started_at=_datetime_or_none(row["started_at"]),
            completed_at=_datetime_or_none(row["completed_at"]),
            candidate_boards_found=row["candidate_boards_found"] or 0,
            boards_validated=row["boards_validated"] or 0,
            boards_polled=row["boards_polled"] or 0,
            jobs_retrieved=row["jobs_retrieved"] or 0,
            new_jobs_found=row["new_jobs_found"] or 0,
            relevant_jobs_found=row["relevant_jobs_found"] or 0,
            application_links_verified=row["application_links_verified"] or 0,
            unresolved_links=row["unresolved_links"] or 0,
            failed_requests=row["failed_requests"] or 0,
            status=row["status"],
            summary=summary if isinstance(summary, dict) else None,
            error_summary=row["error_summary"],
        )
