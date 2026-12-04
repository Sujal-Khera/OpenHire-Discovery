from __future__ import annotations

import pytest

from openhire.matching import MatchingEngine
from openhire.models import MatchCategory, NormalizedJob, SearchProfile


def make_profile(**overrides) -> SearchProfile:
    values = {
        "role": "Backend Developer Intern",
        "alternative_titles": [
            "Backend Engineering Intern",
            "Python Developer Intern",
            "Junior Backend Engineer",
        ],
        "locations": ["India", "Bengaluru", "Chennai", "Remote"],
        "skills": ["Python", "FastAPI", "SQL", "REST APIs"],
        "employment_types": ["Internship", "Full-time"],
    }
    values.update(overrides)
    return SearchProfile(**values)


def make_job(**overrides) -> NormalizedJob:
    values = {
        "job_title": "Backend Developer Intern",
        "description": (
            "Build backend APIs with Python, FastAPI, SQL and REST APIs. "
            "Work with databases, microservices, and server-side systems."
        ),
        "locations": ["Bengaluru, India"],
        "employment_type": "Internship",
        "skills": ["Python", "SQL"],
        "work_mode": None,
    }
    values.update(overrides)
    return NormalizedJob(**values)


def test_exact_internship_is_a_strong_match() -> None:
    result = MatchingEngine().match(make_job(), make_profile())

    assert result.category is MatchCategory.STRONG_MATCH
    assert result.score is not None and result.score >= 0.75
    assert result.matched_skills == ["Python", "FastAPI", "SQL", "REST APIs"]
    assert result.missing_skills == []
    assert "Strong match" in result.reason
    assert "Backend Developer Intern" in result.reason


def test_alternative_title_is_supported() -> None:
    result = MatchingEngine().match(
        make_job(job_title="Python Developer Intern"), make_profile()
    )

    assert result.category is MatchCategory.STRONG_MATCH
    assert result.score is not None and result.score >= 0.75
    assert "Python Developer Intern" in result.reason


@pytest.mark.parametrize(
    ("profile_locations", "job_location"),
    [
        (["Bangalore"], "Bengaluru, India"),
        (["Bengaluru"], "Bangalore, India"),
        (["Gurgaon"], "Gurugram, India"),
        (["Gurugram"], "Gurgaon, India"),
        (["NCR"], "Noida, India"),
        (["India"], "Chennai, India"),
        (["APAC"], "Bengaluru, India"),
    ],
)
def test_indian_location_aliases_match(
    profile_locations: list[str], job_location: str
) -> None:
    result = MatchingEngine().match(
        make_job(locations=[job_location]),
        make_profile(locations=profile_locations),
    )

    assert result.category is not MatchCategory.NOT_RELEVANT
    assert result.score is not None and result.score > 0.0
    assert "location matched" in result.reason.casefold()


def test_us_only_remote_role_is_not_relevant_for_india_search() -> None:
    result = MatchingEngine().match(
        make_job(
            locations=["Remote"],
            work_mode="remote",
            description=(
                "Remote role. You must be authorized to work in the United States. "
                "This is a US-only position. Build APIs with Python."
            ),
        ),
        make_profile(locations=["India", "Remote"]),
    )

    assert result.category is MatchCategory.NOT_RELEVANT
    assert result.score == 0.0
    assert "restricted" in result.reason.casefold() or "us" in result.reason.casefold()


def test_us_residency_restriction_is_detected_from_description() -> None:
    result = MatchingEngine().match(
        make_job(
            locations=["Remote"],
            work_mode="remote",
            description=(
                "Only candidates based in the United States will be considered. "
                "Build backend APIs with Python."
            ),
        ),
        make_profile(locations=["India", "Remote"]),
    )

    assert result.category is MatchCategory.NOT_RELEVANT


def test_eu_only_remote_role_is_not_relevant_for_india_search() -> None:
    result = MatchingEngine().match(
        make_job(
            locations=["Remote - EU"],
            work_mode="remote",
            description="EU-only remote role. Must be based in the European Union.",
        ),
        make_profile(locations=["India", "Remote"]),
    )

    assert result.category is MatchCategory.NOT_RELEVANT


@pytest.mark.parametrize(
    "job_location",
    ["Remote - Europe", "Remote (EMEA)", "Remote - U.S.", "Remote - Britain"],
)
def test_remote_region_variants_are_not_relevant_for_india_search(
    job_location: str,
) -> None:
    result = MatchingEngine().match(
        make_job(
            locations=[job_location],
            work_mode="remote",
            description="Build backend APIs with Python.",
        ),
        make_profile(locations=["India", "Remote"]),
    )

    assert result.category is MatchCategory.NOT_RELEVANT


def test_remote_india_role_is_allowed() -> None:
    result = MatchingEngine().match(
        make_job(
            locations=["Remote - India"],
            work_mode="remote",
            description=(
                "Remote within India. Build backend APIs with Python, FastAPI, "
                "SQL and REST APIs."
            ),
        ),
        make_profile(locations=["India", "Remote"]),
    )

    assert result.category is not MatchCategory.NOT_RELEVANT


@pytest.mark.parametrize(
    "title",
    [
        "Senior Backend Developer",
        "Staff Backend Engineer",
        "Principal Backend Engineer",
        "Engineering Manager",
    ],
)
def test_seniority_keywords_are_excluded_for_intern_search(title: str) -> None:
    result = MatchingEngine().match(make_job(job_title=title), make_profile())

    assert result.category is MatchCategory.NOT_RELEVANT
    assert "excluded keyword" in result.reason.casefold()


def test_explicit_excluded_keyword_is_respected() -> None:
    result = MatchingEngine().match(
        make_job(job_title="Backend Developer Contractor"),
        make_profile(excluded_keywords=["contractor"]),
    )

    assert result.category is MatchCategory.NOT_RELEVANT
    assert "contractor" in result.reason.casefold()


def test_excluded_keyword_in_description_is_respected() -> None:
    result = MatchingEngine().match(
        make_job(description="This is an unpaid internship building APIs."),
        make_profile(excluded_keywords=["unpaid internship"]),
    )

    assert result.category is MatchCategory.NOT_RELEVANT
    assert "description" in result.reason.casefold()
    assert "unpaid internship" in result.reason.casefold()


def test_single_word_exclusions_check_title_only_not_description() -> None:
    profile = make_profile(
        role="Backend Developer Intern",
        locations=["India"],
        excluded_keywords=["senior", "lead", "manager", "staff", "sales", "support"],
    )

    intern_job = make_job(
        job_title="Backend Developer Intern",
        locations=["Bengaluru, India"],
        description=(
            "You will be mentored by senior engineers, reporting to the "
            "engineering manager, supporting sales analytics and lead generation "
            "pipelines while working with staff architects using Python, FastAPI, "
            "SQL, and REST APIs."
        ),
    )
    res = MatchingEngine().match(intern_job, profile)
    assert res.category is MatchCategory.STRONG_MATCH

    # Senior/manager titles remain rejected.
    for bad_title in ("Senior Backend Engineer", "Engineering Manager", "Sales Engineer"):
        assert (
            MatchingEngine()
            .match(make_job(job_title=bad_title, locations=["Bengaluru, India"]), profile)
            .category
            is MatchCategory.NOT_RELEVANT
        )

    # Multi-word restriction phrases still match in description.
    us_restricted = make_job(
        job_title="Backend Developer Intern",
        locations=["Remote"],
        work_mode="remote",
        description="This role is US-only. Must be located in the US.",
    )
    assert (
        MatchingEngine()
        .match(
            us_restricted,
            make_profile(
                locations=["Remote"],
                excluded_keywords=["must be located in the US", "US-only"],
            ),
        )
        .category
        is MatchCategory.NOT_RELEVANT
    )


def test_incompatible_sales_role_is_not_relevant() -> None:
    result = MatchingEngine().match(
        make_job(
            job_title="Sales Development Representative",
            description="Call prospects and manage the sales pipeline.",
        ),
        make_profile(),
    )

    assert result.category is MatchCategory.NOT_RELEVANT
    assert "unrelated" in result.reason.casefold()


@pytest.mark.parametrize(
    "title",
    [
        "Graphic Designer",
        "Customer Support Engineer",
        "Marketing Intern",
        "Accountant",
        "Registered Nurse",
    ],
)
def test_clearly_unrelated_roles_are_not_relevant(title: str) -> None:
    result = MatchingEngine().match(make_job(job_title=title), make_profile())

    assert result.category is MatchCategory.NOT_RELEVANT


def test_employment_type_mismatch_is_not_relevant() -> None:
    result = MatchingEngine().match(
        make_job(
            job_title="Backend Engineer",
            employment_type="Full-time",
            description="Build backend Python APIs.",
        ),
        make_profile(employment_types=["Internship"]),
    )

    assert result.category is MatchCategory.NOT_RELEVANT
    assert "employment type" in result.reason.casefold()


def test_intern_title_overrides_generic_full_time_employment_type() -> None:
    result = MatchingEngine().match(
        make_job(
            job_title="Backend Developer Intern",
            employment_type="Full-time",
        ),
        make_profile(employment_types=["Internship"]),
    )

    assert result.category is not MatchCategory.NOT_RELEVANT


def test_missing_skills_are_reported() -> None:
    result = MatchingEngine().match(
        make_job(description="Build backend APIs with Python and SQL."),
        make_profile(),
    )

    assert result.matched_skills == ["Python", "SQL"]
    assert result.missing_skills == ["FastAPI", "REST APIs"]
    assert "missing FastAPI" in result.reason


def test_common_skill_aliases_are_matched() -> None:
    result = MatchingEngine().match(
        make_job(
            description="Build services with JavaScript, PostgreSQL and AWS.",
        ),
        make_profile(skills=["JS", "Postgres", "Amazon Web Services"]),
    )

    assert result.matched_skills == ["JS", "Postgres", "Amazon Web Services"]
    assert result.missing_skills == []


def test_match_result_exposes_database_style_aliases() -> None:
    result = MatchingEngine().match(make_job(), make_profile())

    assert result.match_category is result.category
    assert result.match_score == result.score
    assert result.match_reason == result.reason


def test_high_experience_requirement_caps_intern_match() -> None:
    result = MatchingEngine().match(
        make_job(
            job_title="Backend Developer",
            employment_type="Full-time",
            description=(
                "We require at least 5 years of experience. Build backend APIs "
                "with Python, FastAPI, SQL and REST APIs."
            ),
        ),
        make_profile(employment_types=["Full-time"]),
    )

    assert result.category in {MatchCategory.WEAK_MATCH, MatchCategory.NOT_RELEVANT}
    assert result.score is not None and result.score < 0.55
    assert "years" in result.reason.casefold()


def test_unknown_job_location_is_not_automatically_rejected() -> None:
    result = MatchingEngine().match(
        make_job(locations=[]),
        make_profile(),
    )

    assert result.category is not MatchCategory.NOT_RELEVANT


def test_no_location_preference_does_not_filter() -> None:
    result = MatchingEngine().match(
        make_job(locations=["San Francisco, CA"]),
        make_profile(locations=[]),
    )

    assert result.category is not MatchCategory.NOT_RELEVANT


def test_different_known_location_is_not_relevant() -> None:
    result = MatchingEngine().match(
        make_job(locations=["San Francisco, CA"]),
        make_profile(locations=["India"]),
    )

    assert result.category is MatchCategory.NOT_RELEVANT
    assert "location" in result.reason.casefold()


def test_onsite_us_role_is_not_relevant_for_india_or_remote_search() -> None:
    result = MatchingEngine().match(
        make_job(
            job_title="Backend Developer Intern",
            locations=["San Carlos, CA"],
            employment_type="Internship",
            description=(
                "Build backend APIs with Python, FastAPI, SQL and REST APIs. "
                "Work with databases, microservices, and server-side systems."
            ),
        ),
        make_profile(locations=["India", "Remote"], employment_types=["Internship"]),
    )

    assert result.category is MatchCategory.NOT_RELEVANT
    assert result.score == 0.0
    assert "location" in result.reason.casefold()


def test_onsite_foreign_role_is_not_relevant_for_remote_only_search() -> None:
    result = MatchingEngine().match(
        make_job(
            job_title="Software Engineer",
            locations=["San Carlos, CA"],
            employment_type="Full-time",
            description="Build backend APIs with Python, SQL and REST APIs.",
        ),
        make_profile(
            role="Software Engineer",
            locations=["Remote"],
            employment_types=[],
        ),
    )

    assert result.category is MatchCategory.NOT_RELEVANT
    assert "location" in result.reason.casefold()


def test_onsite_india_role_remains_eligible_for_india_search() -> None:
    result = MatchingEngine().match(
        make_job(locations=["Chennai, India"]),
        make_profile(locations=["India"]),
    )

    assert result.category is not MatchCategory.NOT_RELEVANT


def test_unrestricted_remote_role_remains_eligible_for_remote_search() -> None:
    result = MatchingEngine().match(
        make_job(
            job_title="Backend Developer Intern",
            locations=["Remote"],
            work_mode="remote",
            description="Build backend APIs with Python, FastAPI, SQL and REST APIs.",
        ),
        make_profile(locations=["Remote"], employment_types=["Internship"]),
    )

    assert result.category is not MatchCategory.NOT_RELEVANT


@pytest.mark.parametrize(
    "title",
    [
        "Finance Systems Analyst - Integrations and Automation",
        "Hr Head",
        "Senior Manufacturing Electrical Engineer, Hands",
        "Staff IT Engineer",
        "Talent Network - Recruiting Team",
    ],
)
def test_non_engineering_roles_stay_not_relevant_despite_keyword_rich_description(
    title: str,
) -> None:
    result = MatchingEngine().match(
        make_job(
            job_title=title,
            locations=["Remote"],
            employment_type="Full-time",
            description=(
                "Build backend APIs with Python, FastAPI, SQL and REST APIs, "
                "microservices, distributed systems, and databases."
            ),
            skills=[],
        ),
        make_profile(
            role="Software Engineer",
            alternative_titles=[],
            locations=["Remote"],
            employment_types=[],
        ),
    )

    assert result.category is MatchCategory.NOT_RELEVANT
    assert result.score == 0.0


def test_software_role_with_a_domain_suffix_remains_eligible() -> None:
    result = MatchingEngine().match(
        make_job(
            job_title="Software Engineer - Finance",
            locations=["Remote"],
            employment_type="Full-time",
            description=(
                "Build backend APIs with Python, FastAPI, SQL and REST APIs, "
                "microservices, distributed systems, and databases."
            ),
            skills=[],
        ),
        make_profile(
            role="Software Engineer",
            alternative_titles=[],
            locations=["Remote"],
            employment_types=[],
        ),
    )

    assert result.category is MatchCategory.STRONG_MATCH


def test_borderline_score_is_weak_under_the_tightened_possible_threshold() -> None:
    engine = MatchingEngine()
    result = engine.match(
        make_job(
            job_title="Software Engineer",
            locations=["Remote"],
            employment_type="Full-time",
            description="Build backend APIs.",
            skills=[],
        ),
        make_profile(
            role="Software Engineer",
            alternative_titles=[],
            locations=["Remote"],
            skills=["Python", "SQL", "REST APIs"],
            employment_types=[],
        ),
    )

    assert result.score is not None
    assert 0.55 <= result.score < engine.possible_threshold
    assert result.category is MatchCategory.WEAK_MATCH


def test_high_scoring_title_without_role_alignment_is_not_possible() -> None:
    result = MatchingEngine().match(
        make_job(
            job_title="Staff GTM Engineer",
            locations=["Remote"],
            employment_type="Full-time",
            description=(
                "Build backend APIs with Python, FastAPI, SQL and REST APIs, "
                "microservices, distributed systems, and databases."
            ),
            skills=[],
        ),
        make_profile(
            role="Software Engineer",
            alternative_titles=[],
            locations=["Remote"],
            employment_types=[],
        ),
    )

    assert result.score is not None and result.score >= 0.75
    assert result.category is MatchCategory.WEAK_MATCH


def test_matching_never_overwrites_original_job_title() -> None:
    original = "Backend Developer Intern (Remote)"
    job = make_job(job_title=original)
    job.normalized_title = "backend developer intern remote"

    MatchingEngine().match(job, make_profile())

    assert job.job_title == original
    assert job.normalized_title == "backend developer intern remote"


def test_match_jobs_preserves_input_order_and_reasons() -> None:
    jobs = [
        make_job(job_title="Backend Developer Intern"),
        make_job(job_title="Sales Executive"),
    ]
    results = MatchingEngine().match_jobs(jobs, make_profile())

    assert len(results) == 2
    assert results[0].category is MatchCategory.STRONG_MATCH
    assert results[1].category is MatchCategory.NOT_RELEVANT
    assert all(result.reason for result in results)


def test_module_level_helpers_match_single_and_batch() -> None:
    from openhire.matching import match_job, match_jobs

    profile = make_profile()
    single = match_job(make_job(), profile)
    batch = match_jobs([make_job(), make_job(job_title="Sales Executive")], profile)

    assert single.category is MatchCategory.STRONG_MATCH
    assert len(batch) == 2
    assert batch[1].category is MatchCategory.NOT_RELEVANT


def test_engine_rejects_invalid_thresholds() -> None:
    with pytest.raises(ValueError):
        MatchingEngine(
            strong_threshold=0.5,
            possible_threshold=0.7,
            weak_threshold=0.2,
        )


def test_ramp_ios_us_canada_remote_with_global_boilerplate_is_rejected() -> None:
    job = make_job(
        job_title="Software Engineer, iOS",
        locations=[
            "New York, NY (HQ)",
            "Remote (Canada)",
            "San Francisco, CA",
            "Remote (US)",
        ],
        work_mode="Hybrid",
        employment_type="FullTime",
        description=(
            "Ramp is building the smart global infrastructure for finance worldwide. "
            "Build iOS apps and Python/SQL backend tooling with 1+ years experience."
        ),
    )
    for loc in (["India"], ["Remote India"], ["India", "Remote"]):
        result = MatchingEngine().match(
            job,
            make_profile(
                role="Backend Developer Intern",
                alternative_titles=["Software Engineer Intern"],
                locations=loc,
            ),
        )
        assert result.category is MatchCategory.NOT_RELEVANT
        assert result.score == 0.0


def test_dropbox_mexico_remote_is_rejected_for_india_and_remote_india() -> None:
    job = make_job(
        job_title="Backend Product Software Engineer",
        locations=["Remote - Mexico", "Mexico"],
        work_mode=None,
        employment_type="Full-time",
        description="Build backend services in Python, SQL, and REST APIs.",
    )
    for loc in (["India"], ["Remote India"]):
        result = MatchingEngine().match(
            job,
            make_profile(
                role="Backend Engineer",
                alternative_titles=[],
                locations=loc,
                employment_types=[],
            ),
        )
        assert result.category is MatchCategory.NOT_RELEVANT


def test_gitlab_canada_poland_uk_remote_is_rejected_for_remote_india() -> None:
    job = make_job(
        job_title="Backend Engineer (Python), AI Engineering: Agent Foundations",
        locations=[
            "Remote, Canada; Remote, Poland; Remote, United Kingdom",
            "Poland",
        ],
        work_mode=None,
        employment_type="Full-time",
        description="Build Python and REST APIs on a global distributed team.",
    )
    for loc in (["Remote India"], ["India"]):
        result = MatchingEngine().match(
            job,
            make_profile(
                role="Backend Engineer",
                alternative_titles=[],
                locations=loc,
                employment_types=[],
            ),
        )
        assert result.category is MatchCategory.NOT_RELEVANT


def test_cloudflare_lisboa_in_office_is_rejected_for_india_and_remote_india() -> None:
    job = make_job(
        job_title="Software Engineer Intern (2027)",
        locations=["In-Office, Lisboa, Lisboa, Portugal"],
        work_mode=None,
        employment_type="Internship",
        description="Build backend APIs with Python, FastAPI, SQL, and REST APIs.",
    )
    for loc in (["India"], ["Remote India"], ["Remote"]):
        result = MatchingEngine().match(
            job,
            make_profile(
                role="Backend Developer Intern",
                alternative_titles=["Software Engineer Intern"],
                locations=loc,
            ),
        )
        assert result.category is MatchCategory.NOT_RELEVANT


@pytest.mark.parametrize(
    "locations",
    [
        ["Hybrid, Singapore"],
        ["Sydney, Sydney, New South Wales, Australia"],
        ["In-Office, Timbuktu, Atlantis"],
    ],
)
def test_non_india_and_unrecognized_locations_do_not_fail_open(
    locations: list[str],
) -> None:
    job = make_job(
        job_title="Backend Engineer",
        locations=locations,
        employment_type="Full-time",
    )
    for profile_loc in (["India"], ["Remote India"], ["Bengaluru"]):
        result = MatchingEngine().match(
            job,
            make_profile(
                role="Backend Engineer",
                alternative_titles=[],
                locations=profile_loc,
                employment_types=[],
            ),
        )
        assert result.category is MatchCategory.NOT_RELEVANT


def test_work_mode_onsite_rejected_for_remote_unless_remote_option_listed() -> None:
    onsite_only = make_job(
        job_title="Backend Developer Intern",
        locations=["Bengaluru, India"],
        work_mode="In-Office",
    )
    assert (
        MatchingEngine()
        .match(onsite_only, make_profile(locations=["Remote India"]))
        .category
        is MatchCategory.NOT_RELEVANT
    )

    with_remote_option = make_job(
        job_title="Backend Developer Intern",
        locations=["In-Office, San Francisco, CA", "Remote - India"],
        work_mode=None,
    )
    assert (
        MatchingEngine()
        .match(with_remote_option, make_profile(locations=["Remote India"]))
        .category
        is MatchCategory.STRONG_MATCH
    )


def test_legitimate_india_hybrid_and_global_remote_backend_roles_pass() -> None:
    india_hybrid = make_job(
        job_title="Backend Developer Intern",
        locations=["Hybrid, Remote India"],
        employment_type="Internship",
    )
    global_remote = make_job(
        job_title="Backend Developer Intern",
        locations=["Remote, Global"],
        work_mode="Remote",
        employment_type="Internship",
    )
    india_onsite = make_job(
        job_title="Backend Developer Intern",
        locations=["Bengaluru, India"],
        work_mode="Hybrid",
        employment_type="Internship",
    )

    assert (
        MatchingEngine()
        .match(india_hybrid, make_profile(locations=["Remote India"]))
        .category
        is MatchCategory.STRONG_MATCH
    )
    assert (
        MatchingEngine()
        .match(global_remote, make_profile(locations=["Remote India"]))
        .category
        is MatchCategory.STRONG_MATCH
    )
    assert (
        MatchingEngine()
        .match(india_onsite, make_profile(locations=["India"]))
        .category
        is MatchCategory.STRONG_MATCH
    )


@pytest.mark.parametrize(
    "title",
    [
        "Software Engineer, iOS",
        "Software Engineer, Android",
        "Mobile Software Engineer",
        "Frontend Engineer",
        "Embedded Systems Engineer",
        "Firmware Engineer",
        "Hardware Engineer",
        "QA Automation Engineer",
        "Network Security Engineer",
    ],
)
def test_mismatched_engineering_tracks_rejected_for_backend_profile(title: str) -> None:
    result = MatchingEngine().match(
        make_job(
            job_title=title,
            locations=["Bengaluru, India"],
            employment_type="Internship",
        ),
        make_profile(
            role="Backend Developer Intern",
            alternative_titles=["Software Engineer Intern"],
            locations=["India"],
        ),
    )
    assert result.category is MatchCategory.NOT_RELEVANT


def test_requested_track_and_backend_security_team_remain_eligible() -> None:
    ios_profile = make_profile(
        role="iOS Developer",
        alternative_titles=["Software Engineer, iOS"],
        locations=["India"],
        skills=["Swift", "iOS"],
        employment_types=[],
    )
    ios_job = make_job(
        job_title="Software Engineer, iOS",
        locations=["Bengaluru, India"],
        employment_type="Full-time",
        description="Build iOS apps using Swift.",
    )
    assert MatchingEngine().match(ios_job, ios_profile).category is MatchCategory.STRONG_MATCH

    backend_security_team = make_job(
        job_title="Backend Engineer, Security Factory",
        locations=["Bengaluru, India"],
        employment_type="Full-time",
    )
    assert (
        MatchingEngine()
        .match(
            backend_security_team,
            make_profile(
                role="Backend Engineer",
                alternative_titles=[],
                locations=["India"],
                employment_types=[],
            ),
        )
        .category
        is MatchCategory.STRONG_MATCH
    )


@pytest.mark.parametrize("target_role", ["Backend Developer Intern", "Junior Backend Developer"])
def test_three_plus_years_experience_cannot_be_strong_or_possible_for_intern_or_junior(
    target_role: str,
) -> None:
    mid_job = make_job(
        job_title="Backend Developer",
        employment_type="Full-time",
        description=(
            "We require 3+ years of experience building scalable Python, FastAPI, "
            "SQL, and REST APIs backend microservices."
        ),
    )
    result = MatchingEngine().match(
        mid_job,
        make_profile(
            role=target_role,
            alternative_titles=[],
            employment_types=["Internship", "Full-time"],
        ),
    )
    assert result.category in {MatchCategory.WEAK_MATCH, MatchCategory.NOT_RELEVANT}
    assert result.score is not None and result.score < 0.60


def test_ashby_fulltime_employment_type_is_filtered_for_internship_search() -> None:
    job = make_job(
        job_title="Backend Engineer",
        employment_type="FullTime",
        locations=["Bengaluru, India"],
    )
    result = MatchingEngine().match(
        job, make_profile(employment_types=["Internship"])
    )
    assert result.category is MatchCategory.NOT_RELEVANT
    assert "employment type" in result.reason.casefold()


def test_employment_type_none_passes_internship_fulltime_when_compatible() -> None:
    profile = make_profile(
        role="Backend Developer Intern",
        alternative_titles=["Junior Backend Engineer", "Backend Engineer"],
        locations=["India"],
        employment_types=["Internship", "Full-time"],
    )

    # Greenhouse-style job with employment_type=None and explicit Intern title.
    gh_intern = make_job(
        job_title="Backend Developer Intern",
        employment_type=None,
        locations=["Bengaluru, India"],
    )
    assert MatchingEngine().match(gh_intern, profile).category is MatchCategory.STRONG_MATCH

    # Greenhouse-style job with employment_type=None and no explicit type in description.
    gh_unspecified = make_job(
        job_title="Junior Backend Engineer",
        employment_type=None,
        locations=["Bengaluru, India"],
        description="Build backend APIs with Python, FastAPI, SQL, and REST APIs.",
    )
    res_unspecified = MatchingEngine().match(gh_unspecified, profile)
    assert res_unspecified.category is MatchCategory.STRONG_MATCH

    # Greenhouse-style job with employment_type=None and full-time phrase in description.
    gh_fulltime_desc = make_job(
        job_title="Junior Backend Engineer",
        employment_type=None,
        locations=["Bengaluru, India"],
        description=(
            "This is a full-time permanent position building backend APIs with "
            "Python, FastAPI, SQL, and REST APIs."
        ),
    )
    res_ft = MatchingEngine().match(gh_fulltime_desc, profile)
    assert res_ft.category is MatchCategory.STRONG_MATCH
    assert res_ft.score is not None and res_unspecified.score is not None
    assert res_ft.score > res_unspecified.score

    # Explicitly contracted role (via title or description) is rejected.
    gh_contract_title = make_job(
        job_title="Backend Engineer (Contract)",
        employment_type=None,
        locations=["Bengaluru, India"],
    )
    assert (
        MatchingEngine().match(gh_contract_title, profile).category
        is MatchCategory.NOT_RELEVANT
    )

    gh_contract_desc = make_job(
        job_title="Junior Backend Engineer",
        employment_type=None,
        locations=["Bengaluru, India"],
        description="This is a 6-month contract position building Python APIs.",
    )
    assert (
        MatchingEngine().match(gh_contract_desc, profile).category
        is MatchCategory.NOT_RELEVANT
    )


@pytest.mark.parametrize(
    "job_location",
    [
        "Anywhere in France",
        "Anywhere in the US",
        "Anywhere in Europe",
        "Anywhere in Canada",
        "Anywhere in Québec",
        "Anywhere in France, Belgium, Spain",
    ],
)
def test_anywhere_in_non_india_country_is_not_relevant_for_india_search(
    job_location: str,
) -> None:
    alan_style_job = make_job(
        job_title="Fullstack Software Engineer (x/f/m) - Medical Software",
        locations=[job_location],
        work_mode="Hybrid",
        employment_type="Full-time",
        description="Build Python and SQL APIs.",
    )
    for profile_locations in (["India"], ["Remote India"]):
        result = MatchingEngine().match(
            alan_style_job,
            make_profile(
                role="Junior Backend Engineer",
                alternative_titles=["Software Engineer"],
                locations=profile_locations,
                employment_types=["Full-time"],
            ),
        )
        assert result.category is MatchCategory.NOT_RELEVANT
        assert result.score == 0.0


@pytest.mark.parametrize(
    "global_location",
    [
        "Remote, Global",
        "Anywhere",
        "Work from anywhere",
        "Anywhere in the world",
    ],
)
def test_unqualified_anywhere_and_global_remote_still_pass_for_india_search(
    global_location: str,
) -> None:
    job = make_job(
        job_title="Backend Developer Intern",
        locations=[global_location],
        work_mode="Remote",
        employment_type="Internship",
        description="Build backend APIs with Python, FastAPI, SQL and REST APIs.",
    )
    for profile_locations in (["India"], ["Remote India"]):
        result = MatchingEngine().match(
            job,
            make_profile(locations=profile_locations),
        )
        assert result.category is MatchCategory.STRONG_MATCH


def test_anywhere_in_france_still_matches_france_or_europe_search() -> None:
    job = make_job(
        job_title="Software Engineer",
        locations=["Anywhere in France"],
        work_mode="Hybrid",
        employment_type="Full-time",
        description="Build backend APIs with Python, FastAPI, SQL and REST APIs.",
    )
    for target in (["France"], ["Europe"]):
        result = MatchingEngine().match(
            job,
            make_profile(
                role="Software Engineer",
                alternative_titles=[],
                locations=target,
                employment_types=["Full-time"],
            ),
        )
        assert result.category is MatchCategory.STRONG_MATCH
