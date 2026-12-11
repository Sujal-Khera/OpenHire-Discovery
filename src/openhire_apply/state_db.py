"""Independent SQLite state store and closed-loop applied-jobs sync for OpenHire Apply."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import (
    AnswerBankEntry,
    AttemptStatus,
    CandidateJob,
    FieldAuditEntry,
    RunMode,
)

DEFAULT_STATE_DB_PATH = Path("data/apply_state.db")
DEFAULT_APPLIED_JOBS_PATH = Path("data/applied_jobs.txt")

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_REQUIRED_SUFFIX_RE = re.compile(r"(\(\s*required\s*\)|\*+)", re.IGNORECASE)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS application_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_url TEXT,
    application_url TEXT NOT NULL,
    ats_platform TEXT,
    company_name TEXT,
    job_title TEXT,
    matched_track TEXT,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    screenshot_path TEXT,
    audit_json_path TEXT,
    confirmation_text TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    submitted_at TEXT
);

CREATE TABLE IF NOT EXISTS field_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id INTEGER NOT NULL,
    step_index INTEGER NOT NULL DEFAULT 0,
    field_label TEXT NOT NULL,
    field_type TEXT NOT NULL,
    required INTEGER NOT NULL DEFAULT 0,
    options_json TEXT,
    filled_value TEXT,
    resolution_tier TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.0,
    needs_human INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (attempt_id) REFERENCES application_attempts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS answer_bank (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_hash TEXT NOT NULL,
    normalized_question TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('global', 'company')),
    company_key TEXT NOT NULL DEFAULT '',
    answer_value TEXT NOT NULL,
    field_type TEXT NOT NULL DEFAULT 'text',
    verified_by_human INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    UNIQUE (question_hash, scope, company_key)
);
"""


def _utc_iso(dt: datetime | None = None) -> str:
    target = dt or datetime.now(timezone.utc)
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    return target.astimezone(timezone.utc).isoformat()


def normalize_url(url: str | None) -> str:
    """Normalize job/application URLs matching OpenHire Discovery's ignored-URL logic."""
    if not url:
        return ""
    cleaned = url.strip().split("#", 1)[0].rstrip("/").casefold()
    return cleaned


def normalize_text_key(value: str | None) -> str:
    """Normalize a company name or job title for case-insensitive deduplication."""
    if not value:
        return ""
    return _NON_ALNUM_RE.sub(" ", value.casefold()).strip()


def normalize_question(label: str) -> str:
    """Normalize a form question label into a stable fingerprint string."""
    cleaned = _REQUIRED_SUFFIX_RE.sub(" ", label or "")
    cleaned = _NON_ALNUM_RE.sub(" ", cleaned.casefold()).strip()
    return cleaned


def compute_question_hash(normalized_question: str) -> str:
    """Return SHA-256 hex digest of a normalized question."""
    return hashlib.sha256(normalized_question.encode("utf-8")).hexdigest()


def load_applied_urls(path: str | Path | None = None) -> set[str]:
    """Read OpenHire's ``data/applied_jobs.txt`` into a set of normalized URLs."""
    target = Path(path) if path is not None else DEFAULT_APPLIED_JOBS_PATH
    if not target.is_file():
        return set()
    urls: set[str] = set()
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        url_part = line.split(" #", 1)[0].strip()
        norm = normalize_url(url_part)
        if norm:
            urls.add(norm)
    return urls


class ApplyStateDB:
    """SQLite persistence manager for OpenHire Apply's 3-table state store."""

    def __init__(
        self,
        db_path: str | Path = DEFAULT_STATE_DB_PATH,
        applied_jobs_path: str | Path = DEFAULT_APPLIED_JOBS_PATH,
    ) -> None:
        self.db_path = Path(db_path)
        self.applied_jobs_path = Path(applied_jobs_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def create_attempt(
        self,
        job: CandidateJob,
        mode: RunMode,
        status: AttemptStatus = AttemptStatus.QUEUED,
    ) -> int:
        now_iso = _utc_iso()
        submitted_at = now_iso if status == AttemptStatus.SUBMITTED else None
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO application_attempts (
                    job_url, application_url, ats_platform, company_name,
                    job_title, matched_track, mode, status, created_at, submitted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.job_url,
                    job.application_url,
                    job.ats_platform,
                    job.company_name,
                    job.job_title,
                    job.matched_track,
                    mode.value,
                    status.value,
                    now_iso,
                    submitted_at,
                ),
            )
            return int(cursor.lastrowid)

    def update_attempt_status(
        self,
        attempt_id: int,
        status: AttemptStatus,
        *,
        screenshot_path: str | None = None,
        audit_json_path: str | None = None,
        confirmation_text: str | None = None,
        error_message: str | None = None,
        submitted_at: datetime | None = None,
    ) -> None:
        submitted_iso: str | None = None
        if status == AttemptStatus.SUBMITTED:
            submitted_iso = _utc_iso(submitted_at)

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE application_attempts
                SET status = ?,
                    screenshot_path = COALESCE(?, screenshot_path),
                    audit_json_path = COALESCE(?, audit_json_path),
                    confirmation_text = COALESCE(?, confirmation_text),
                    error_message = COALESCE(?, error_message),
                    submitted_at = COALESCE(?, submitted_at)
                WHERE id = ?
                """,
                (
                    status.value,
                    screenshot_path,
                    audit_json_path,
                    confirmation_text,
                    error_message,
                    submitted_iso,
                    attempt_id,
                ),
            )

    def get_attempt(self, attempt_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM application_attempts WHERE id = ?", (attempt_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def list_attempts(
        self,
        *,
        limit: int = 50,
        status: AttemptStatus | None = None,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status is not None:
                rows = conn.execute(
                    "SELECT * FROM application_attempts WHERE status = ? ORDER BY id DESC LIMIT ?",
                    (status.value, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM application_attempts ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def record_field_audits(
        self, attempt_id: int, entries: Iterable[FieldAuditEntry]
    ) -> None:
        rows = [
            (
                attempt_id,
                entry.step_index,
                entry.field_label,
                entry.field_type.value,
                1 if entry.required else 0,
                json.dumps(entry.options, ensure_ascii=False),
                entry.filled_value,
                entry.resolution_tier.value,
                float(entry.confidence),
                1 if entry.needs_human else 0,
            )
            for entry in entries
        ]
        if not rows:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO field_audit_log (
                    attempt_id, step_index, field_label, field_type, required,
                    options_json, filled_value, resolution_tier, confidence, needs_human
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

    def get_field_audits(self, attempt_id: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM field_audit_log WHERE attempt_id = ? ORDER BY step_index ASC, id ASC",
                (attempt_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_answer(
        self,
        question: str,
        answer_value: str,
        *,
        scope: str = "global",
        company_name: str = "",
        field_type: str = "text",
        verified_by_human: bool = True,
    ) -> int:
        if scope not in ("global", "company"):
            raise ValueError(f"Invalid answer_bank scope: {scope!r}")
        norm_q = normalize_question(question)
        if not norm_q:
            raise ValueError("Question label cannot be empty after normalization")
        q_hash = compute_question_hash(norm_q)
        company_key = normalize_text_key(company_name) if scope == "company" else ""
        if scope == "company" and not company_key:
            raise ValueError("company_name is required when scope='company'")

        now_iso = _utc_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO answer_bank (
                    question_hash, normalized_question, scope, company_key,
                    answer_value, field_type, verified_by_human, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(question_hash, scope, company_key) DO UPDATE SET
                    normalized_question = excluded.normalized_question,
                    answer_value = excluded.answer_value,
                    field_type = excluded.field_type,
                    verified_by_human = excluded.verified_by_human,
                    updated_at = excluded.updated_at
                """,
                (
                    q_hash,
                    norm_q,
                    scope,
                    company_key,
                    answer_value,
                    field_type,
                    1 if verified_by_human else 0,
                    now_iso,
                ),
            )
            row = conn.execute(
                """
                SELECT id FROM answer_bank
                WHERE question_hash = ? AND scope = ? AND company_key = ?
                """,
                (q_hash, scope, company_key),
            ).fetchone()
            return int(row["id"])

    def lookup_answer(
        self, question: str, *, company_name: str = ""
    ) -> AnswerBankEntry | None:
        """Query company-scoped answers first, then global answers."""
        norm_q = normalize_question(question)
        if not norm_q:
            return None
        q_hash = compute_question_hash(norm_q)
        company_key = normalize_text_key(company_name)

        with self._connect() as conn:
            if company_key:
                row = conn.execute(
                    """
                    SELECT * FROM answer_bank
                    WHERE question_hash = ? AND scope = 'company' AND company_key = ?
                    """,
                    (q_hash, company_key),
                ).fetchone()
                if row is not None:
                    return self._row_to_answer(row)

            row = conn.execute(
                """
                SELECT * FROM answer_bank
                WHERE question_hash = ? AND scope = 'global' AND company_key = ''
                """,
                (q_hash,),
            ).fetchone()
            return self._row_to_answer(row) if row is not None else None

    def list_answers(self, *, scope: str | None = None) -> list[AnswerBankEntry]:
        with self._connect() as conn:
            if scope is not None:
                rows = conn.execute(
                    "SELECT * FROM answer_bank WHERE scope = ? ORDER BY updated_at DESC, id DESC",
                    (scope,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM answer_bank ORDER BY updated_at DESC, id DESC"
                ).fetchall()
            return [self._row_to_answer(r) for r in rows]

    def delete_answer(self, entry_id: int) -> bool:
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM answer_bank WHERE id = ?", (entry_id,))
            return cursor.rowcount > 0

    def is_duplicate_submission(
        self,
        job_url: str,
        application_url: str = "",
        company_name: str = "",
        job_title: str = "",
        *,
        applied_jobs_path: str | Path | None = None,
    ) -> bool:
        """Return True if the job has already been submitted in applied_jobs.txt or apply_state.db."""
        target_applied = (
            Path(applied_jobs_path)
            if applied_jobs_path is not None
            else self.applied_jobs_path
        )
        applied_urls = load_applied_urls(target_applied)
        norm_job = normalize_url(job_url)
        norm_app = normalize_url(application_url)
        if (norm_job and norm_job in applied_urls) or (norm_app and norm_app in applied_urls):
            return True

        norm_company = normalize_text_key(company_name)
        norm_title = normalize_text_key(job_title)

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT job_url, application_url, company_name, job_title
                FROM application_attempts
                WHERE status = ?
                """,
                (AttemptStatus.SUBMITTED.value,),
            ).fetchall()

        for row in rows:
            row_job = normalize_url(row["job_url"])
            row_app = normalize_url(row["application_url"])
            if norm_job and (norm_job == row_job or norm_job == row_app):
                return True
            if norm_app and (norm_app == row_job or norm_app == row_app):
                return True
            if norm_company and norm_title:
                if (
                    normalize_text_key(row["company_name"]) == norm_company
                    and normalize_text_key(row["job_title"]) == norm_title
                ):
                    return True
        return False

    def has_submitted_url(self, job_url: str) -> bool:
        """Return True if ``application_attempts`` holds a ``submitted`` row for ``job_url``."""
        norm = normalize_url(job_url)
        if not norm:
            return False
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT job_url, application_url
                FROM application_attempts
                WHERE status = ?
                """,
                (AttemptStatus.SUBMITTED.value,),
            ).fetchall()
        for row in rows:
            if normalize_url(row["job_url"]) == norm or normalize_url(row["application_url"]) == norm:
                return True
        return False

    def sync_submitted_to_applied_file(
        self,
        job_url: str,
        *,
        applied_jobs_path: str | Path | None = None,
    ) -> bool:
        """Append ``job_url`` to ``applied_jobs.txt`` ONLY when a submitted attempt exists.

        Returns True if the URL was appended, False if blocked (not submitted) or duplicate.
        """
        raw_url = (job_url or "").strip()
        norm = normalize_url(raw_url)
        if not norm:
            return False
        if not self.has_submitted_url(raw_url):
            return False

        target = (
            Path(applied_jobs_path)
            if applied_jobs_path is not None
            else self.applied_jobs_path
        )
        existing = load_applied_urls(target)
        if norm in existing:
            return False

        target.parent.mkdir(parents=True, exist_ok=True)
        existing_text = target.read_text(encoding="utf-8") if target.exists() else ""
        prefix = "" if (not existing_text or existing_text.endswith("\n")) else "\n"
        with target.open("a", encoding="utf-8") as fh:
            fh.write(f"{prefix}{raw_url}\n")
        return True

    @staticmethod
    def _row_to_answer(row: sqlite3.Row) -> AnswerBankEntry:
        return AnswerBankEntry(
            id=int(row["id"]),
            question_hash=str(row["question_hash"]),
            normalized_question=str(row["normalized_question"]),
            scope=str(row["scope"]),
            company_key=str(row["company_key"]),
            answer_value=str(row["answer_value"]),
            field_type=str(row["field_type"]),
            verified_by_human=bool(row["verified_by_human"]),
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
        )
