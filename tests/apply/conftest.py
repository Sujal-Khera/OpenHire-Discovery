"""Shared pytest fixtures for OpenHire Apply tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from openhire_apply.models import (
    CandidateProfile,
    EducationConfig,
    EmploymentPreferences,
    IdentityConfig,
    LinksConfig,
    PoliciesConfig,
)
from openhire_apply.state_db import ApplyStateDB

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES_DIR


@pytest.fixture
def sample_resume_pdf(tmp_path: Path) -> Path:
    pdf_path = tmp_path / "aarav_resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n")
    return pdf_path


@pytest.fixture
def sample_profile(sample_resume_pdf: Path) -> CandidateProfile:
    return CandidateProfile(
        identity=IdentityConfig(
            first_name="Aarav",
            last_name="Sharma",
            full_name="Aarav Sharma",
            email="aarav.sharma@example.com",
            phone="9876543210",
            country_code="+91",
            city="Bengaluru",
            state="Karnataka",
            country="India",
            postal_code="560001",
            gender="Male",
            date_of_birth="2004-05-15",
        ),
        links=LinksConfig(
            linkedin="https://linkedin.com/in/example",
            github="https://github.com/example",
            portfolio="https://example.dev",
        ),
        education=EducationConfig(
            degree="B.Tech",
            major="Computer Science and Engineering",
            university="Example Institute of Technology",
            graduation_year=2026,
            cgpa="8.6",
            cgpa_scale="10.0",
        ),
        employment_preferences=EmploymentPreferences(
            years_of_experience=0,
            experience_years=0,
            experience_months=0,
            current_company="Student / Fresher",
            salary_currency="INR",
            current_ctc_inr="0",
            expected_ctc_inr="800000",
            expected_stipend_inr="30000",
            notice_period_days=0,
            available_to_join_days=None,
            immediate_joiner=True,
            willing_to_relocate=True,
            preferred_cities=["Bengaluru", "Hyderabad", "Pune", "Chennai", "Remote"],
            india_work_authorized=True,
            requires_sponsorship_india=False,
            requires_sponsorship_us_eu=True,
        ),
        resumes={
            "default": str(sample_resume_pdf),
            "backend_intern": str(sample_resume_pdf),
            "junior_backend": str(sample_resume_pdf),
        },
        project_highlights=[
            "Built OpenHire Discovery, a local-first Python/SQLite job engine."
        ],
        policies=PoliciesConfig(
            auto_fill_eeo="decline_to_answer",
            max_applications_per_run=10,
            min_delay_between_submits_sec=20,
            llm_confidence_threshold=0.85,
        ),
    )


@pytest.fixture
def temp_state_db(tmp_path: Path) -> ApplyStateDB:
    return ApplyStateDB(
        db_path=tmp_path / "apply_state.db",
        applied_jobs_path=tmp_path / "applied_jobs.txt",
    )
