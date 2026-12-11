"""Tests for apply_state.db, applied_jobs.txt closed-loop sync, and queue_loader."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from openpyxl import Workbook

from openhire_apply.models import AttemptStatus, CandidateJob, FieldAuditEntry, FieldType, ResolutionTier, RunMode
from openhire_apply.queue_loader import load_from_excel, load_from_openhire_db, load_queue
from openhire_apply.state_db import ApplyStateDB, load_applied_urls


def test_state_db_has_exact_three_tables(temp_state_db: ApplyStateDB) -> None:
    with sqlite3.connect(temp_state_db.db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
    assert tables == {"application_attempts", "field_audit_log", "answer_bank"}


def test_answer_bank_company_scope_overrides_global(temp_state_db: ApplyStateDB) -> None:
    gid = temp_state_db.upsert_answer("How did you hear about us?", "LinkedIn", scope="global")
    cid = temp_state_db.upsert_answer(
        "How did you hear about us?",
        "Acme Career Page",
        scope="company",
        company_name="Acme Labs",
    )
    assert gid != cid

    company_hit = temp_state_db.lookup_answer("How did you hear about us? *", company_name="Acme Labs")
    assert company_hit is not None
    assert company_hit.answer_value == "Acme Career Page"
    assert company_hit.scope == "company"

    global_hit = temp_state_db.lookup_answer("How did you hear about us?", company_name="Other Corp")
    assert global_hit is not None
    assert global_hit.answer_value == "LinkedIn"
    assert global_hit.scope == "global"

    assert temp_state_db.delete_answer(cid) is True
    fallback = temp_state_db.lookup_answer("How did you hear about us?", company_name="Acme Labs")
    assert fallback is not None and fallback.answer_value == "LinkedIn"


def test_sync_submitted_only_when_submitted_and_no_duplicates(temp_state_db: ApplyStateDB) -> None:
    job = CandidateJob(
        job_url="https://jobs.lever.co/acme/123",
        application_url="https://jobs.lever.co/acme/123/apply",
        ats_platform="lever",
        company_name="Acme",
        job_title="Backend Intern",
    )
    dry_id = temp_state_db.create_attempt(job, RunMode.DRY_RUN, status=AttemptStatus.DRY_RUN_PASSED)
    temp_state_db.record_field_audits(
        dry_id,
        [
            FieldAuditEntry(
                attempt_id=dry_id,
                step_index=0,
                field_label="Full Name",
                field_type=FieldType.TEXT,
                required=True,
                filled_value="Aarav Sharma",
                resolution_tier=ResolutionTier.PROFILE,
                confidence=1.0,
            )
        ],
    )
    assert len(temp_state_db.get_field_audits(dry_id)) == 1

    # Must NOT sync when status is only dry_run_passed
    assert temp_state_db.sync_submitted_to_applied_file(job.job_url) is False
    assert not temp_state_db.applied_jobs_path.exists()

    # Transition to submitted -> sync appends cleanly once
    temp_state_db.update_attempt_status(dry_id, AttemptStatus.SUBMITTED, confirmation_text="Done")
    assert temp_state_db.sync_submitted_to_applied_file(job.job_url) is True
    # Second sync call is a clean no-op (no duplicates)
    assert temp_state_db.sync_submitted_to_applied_file(job.job_url) is False

    lines = temp_state_db.applied_jobs_path.read_text(encoding="utf-8").splitlines()
    assert lines == ["https://jobs.lever.co/acme/123"]
    assert temp_state_db.is_duplicate_submission(
        "https://jobs.lever.co/acme/123/",
        "",
        "Acme",
        "Backend Intern",
    ) is True


def test_queue_loader_excel_and_dedup(tmp_path: Path, temp_state_db: ApplyStateDB) -> None:
    xlsx_path = tmp_path / "export.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Relevant Jobs"
    ws.append(
        [
            "Company Name",
            "ATS Platform",
            "Job Title",
            "Job Location",
            "Full Job Description",
            "Job Posting URL",
            "Application URL",
            "Match Score",
            "Match Category",
            "Matched Track",
        ]
    )
    ws.append(
        [
            "Alpha",
            "keka",
            "Backend Intern",
            "Bengaluru",
            "Python FastAPI",
            "https://alpha.keka.com/careers/jobdetails/1",
            "https://alpha.keka.com/careers/jobdetails/1",
            0.91,
            "strong_match",
            "backend_intern",
        ]
    )
    ws.append(
        [
            "Beta",
            "greenhouse",
            "ML Intern",
            "Remote",
            "PyTorch",
            "https://boards.greenhouse.io/beta/jobs/2",
            "https://boards.greenhouse.io/beta/jobs/2#app",
            0.78,
            "possible_match",
            "ai_ml_python",
        ]
    )
    ws.append(
        [
            "Gamma",
            "keka",
            "Already Applied Role",
            "Hyderabad",
            "SQL",
            "https://gamma.keka.com/careers/jobdetails/3",
            "https://gamma.keka.com/careers/jobdetails/3",
            0.95,
            "strong_match",
            "backend_intern",
        ]
    )
    wb.save(xlsx_path)

    temp_state_db.applied_jobs_path.write_text(
        "# Applied jobs\nhttps://gamma.keka.com/careers/jobdetails/3/  # applied earlier\n",
        encoding="utf-8",
    )
    assert "https://gamma.keka.com/careers/jobdetails/3" in load_applied_urls(
        temp_state_db.applied_jobs_path
    )

    jobs = load_from_excel(
        xlsx_path,
        ats=["keka"],
        track="backend_intern",
        min_score=0.80,
        limit=5,
        state_db=temp_state_db,
    )
    assert len(jobs) == 1
    assert jobs[0].company_name == "Alpha"
    assert jobs[0].ats_platform == "keka"


def test_queue_loader_openhire_db_readonly(tmp_path: Path, temp_state_db: ApplyStateDB) -> None:
    db_path = tmp_path / "openhire.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE company_boards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ats_platform TEXT NOT NULL,
                board_identifier TEXT NOT NULL,
                board_url TEXT NOT NULL,
                company_name TEXT
            );
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_board_id INTEGER NOT NULL,
                job_title TEXT NOT NULL,
                description TEXT,
                summary TEXT,
                locations_json TEXT,
                job_posting_url TEXT,
                application_url TEXT,
                final_application_url TEXT,
                match_score REAL,
                match_category TEXT,
                match_reason TEXT,
                job_status TEXT,
                raw_data_json TEXT
            );
            """
        )
        conn.execute(
            "INSERT INTO company_boards (ats_platform, board_identifier, board_url, company_name) VALUES (?, ?, ?, ?)",
            ("ashby", "acme", "https://jobs.ashbyhq.com/acme", "Acme AI"),
        )
        conn.execute(
            """
            INSERT INTO jobs (
                company_board_id, job_title, description, locations_json,
                job_posting_url, application_url, match_score, match_category,
                match_reason, job_status
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "Junior Backend Engineer",
                "Python + SQLite",
                '["Bengaluru", "Remote"]',
                "https://jobs.ashbyhq.com/acme/111",
                "https://jobs.ashbyhq.com/acme/111/application",
                0.88,
                "strong_match",
                "[Track: junior_backend] Strong Python fit",
                "active",
            ),
        )

    jobs = load_queue(
        str(db_path),
        ats=["ashby"],
        track="junior_backend",
        min_score=0.80,
        limit=3,
        state_db=temp_state_db,
    )
    assert len(jobs) == 1
    assert jobs[0].company_name == "Acme AI"
    assert jobs[0].matched_track == "junior_backend"
    assert jobs[0].location == "Bengaluru, Remote"
