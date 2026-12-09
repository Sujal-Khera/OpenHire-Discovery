from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest
import respx

from openhire.ats import (
    AshbyAdapter,
    GreenhouseAdapter,
    LeverAdapter,
    RecruiteeAdapter,
    RipplingAdapter,
    SmartRecruitersAdapter,
    StartupJobsFeedAdapter,
    WorkableAdapter,
    ZohoRecruitAdapter,
    KekaAdapter,
)
from openhire.ats.base import html_to_text
from openhire.models import (
    ApplicationLinkStatus,
    BoardStatus,
    CandidateBoard,
)

UTC = timezone.utc

BOARD_URLS = {
    "lever": "https://jobs.lever.co/{identifier}",
    "greenhouse": "https://boards.greenhouse.io/{identifier}",
    "ashby": "https://jobs.ashbyhq.com/{identifier}",
    "workable": "https://apply.workable.com/{identifier}",
    "smartrecruiters": "https://jobs.smartrecruiters.com/{identifier}",
    "rippling": "https://ats.rippling.com/{identifier}/jobs",
    "recruitee": "https://{identifier}.recruitee.com",
    "zohorecruit": "https://{identifier}.zohorecruit.in/jobs/Careers",
    "keka": "https://{identifier}.keka.com/careers",
}


def make_candidate(
    platform: str, identifier: str = "acme"
) -> CandidateBoard:
    return CandidateBoard(
        ats_platform=platform,
        board_identifier=identifier,
        candidate_url=BOARD_URLS[platform].format(identifier=identifier),
        discovery_source="unit_test",
    )


def adapter_options(**overrides):
    options = {
        "timeout": 5.0,
        "max_retries": 0,
        "backoff_base": 0.0,
        "backoff_max": 0.0,
        "jitter": 0.0,
    }
    options.update(overrides)
    return options


LEVER_PAYLOAD = [
    {
        "id": "lev-1",
        "text": "Backend Engineer",
        "categories": {
            "team": "Engineering",
            "department": "Platform",
            "location": "Bengaluru",
            "allLocations": ["Bengaluru", "Remote"],
            "commitment": "Full-time",
        },
        "description": "<div><p>Build reliable APIs.</p></div>",
        "descriptionPlain": "Build reliable APIs.",
        "additional": "<p>Visa support available.</p>",
        "additionalPlain": "Visa support available.",
        "lists": [
            {
                "text": "Requirements",
                "content": "<ul><li>Python</li><li>SQL</li></ul>",
            }
        ],
        "hostedUrl": "https://jobs.lever.co/acme/lev-1",
        "applyUrl": "https://jobs.lever.co/acme/lev-1/apply",
        "workplaceType": "hybrid",
        "createdAt": 1710000000000,
        "updatedAt": 1715000000000,
    },
    {
        "id": "lev-2",
        "text": "Product Designer",
        "categories": {"location": "Remote"},
        "descriptionPlain": "Design products.",
        "hostedUrl": "https://jobs.lever.co/acme/lev-2",
        "applyUrl": "https://jobs.lever.co/acme/lev-2/apply",
    },
]

GREENHOUSE_PAYLOAD = {
    "jobs": [
        {
            "id": 101,
            "internal_job_id": 9001,
            "title": "Data Engineer",
            "location": {"name": "Remote - India"},
            "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
            "content": (
                "&lt;p&gt;Build the data platform.&lt;/p&gt;"
                "&lt;h3&gt;Responsibilities&lt;/h3&gt;"
                "&lt;ul&gt;&lt;li&gt;Build pipelines&lt;/li&gt;"
                "&lt;li&gt;Own data quality&lt;/li&gt;&lt;/ul&gt;"
                "&lt;h3&gt;Qualifications&lt;/h3&gt;"
                "&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;"
            ),
            "departments": [{"id": 1, "name": "Data"}],
            "offices": [{"id": 2, "name": "Bengaluru"}],
            "updated_at": "2026-02-03T04:05:06Z",
        }
    ]
}

ASHBY_PAYLOAD = {
    "apiVersion": "1",
    "jobs": [
        {
            "id": "ash-1",
            "title": "Machine Learning Engineer",
            "department": "AI",
            "team": "Research",
            "employmentType": "FullTime",
            "location": "London",
            "secondaryLocations": [
                {"location": "Remote UK"},
                {"location": "Berlin"},
            ],
            "publishedAt": "2026-04-05T06:07:08.123+00:00",
            "isListed": True,
            "isRemote": True,
            "workplaceType": "Hybrid",
            "jobUrl": "https://jobs.ashbyhq.com/acme/ash-1",
            "applyUrl": "https://jobs.ashbyhq.com/acme/ash-1/application",
            "descriptionHtml": (
                "<h3>What you'll do</h3>"
                "<ul><li>Train models</li><li>Ship models</li></ul>"
            ),
            "descriptionPlain": "What you'll do\nTrain models\nShip models",
        }
    ],
}


def test_html_to_text_keeps_headings_and_lists() -> None:
    text = html_to_text(
        "&lt;h3&gt;Responsibilities&lt;/h3&gt;"
        "&lt;ul&gt;&lt;li&gt;Build APIs&lt;/li&gt;&lt;li&gt;Write tests&lt;/li&gt;&lt;/ul&gt;"
    )

    assert text is not None
    assert "Responsibilities" in text
    assert "Build APIs" in text
    assert "Write tests" in text
    assert "<h3>" not in text


@respx.mock
async def test_lever_adapter_normalizes_full_posting() -> None:
    candidate = make_candidate("lever")
    adapter = LeverAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(200, json=LEVER_PAYLOAD)
    )

    result = await adapter.fetch_jobs(candidate)

    assert result.error is None
    assert result.http_status == 200
    assert result.raw_count == 2
    assert result.skipped_count == 0
    assert len(result.jobs) == 2

    job = result.jobs[0]
    assert job.external_job_id == "lev-1"
    assert job.job_title == "Backend Engineer"
    assert job.normalized_title == "backend engineer"
    assert job.locations == ["Bengaluru", "Remote"]
    assert job.employment_type == "Full-time"
    assert job.work_mode == "hybrid"
    assert job.description is not None
    assert "Build reliable APIs." in job.description
    assert "Visa support available." in job.description
    assert "Requirements" in job.description
    assert "Python" in job.description
    assert "SQL" in job.description
    assert job.job_posting_url == "https://jobs.lever.co/acme/lev-1"
    assert job.application_url == "https://jobs.lever.co/acme/lev-1/apply"
    assert job.job_posting_url != job.application_url
    assert job.date_posted == datetime(2024, 3, 9, 16, 0, tzinfo=UTC)
    assert job.extraction_method == "lever_api"
    assert job.raw_data is not None
    assert job.raw_data["updatedAt"] == 1715000000000
    assert adapter.extract_application_url(LEVER_PAYLOAD[0]) == (
        "https://jobs.lever.co/acme/lev-1/apply"
    )


@respx.mock
async def test_lever_adapter_validates_active_board() -> None:
    candidate = make_candidate("lever")
    adapter = LeverAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(200, json=LEVER_PAYLOAD)
    )

    result = await adapter.validate_board(candidate)

    assert result.board_status is BoardStatus.ACTIVE
    assert result.job_count == 2


@respx.mock
async def test_lever_malformed_payload_is_unsupported() -> None:
    candidate = make_candidate("lever")
    adapter = LeverAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(200, json={"jobs": []})
    )

    result = await adapter.fetch_jobs(candidate)

    assert result.error is not None
    assert result.error_status is BoardStatus.UNSUPPORTED
    assert result.jobs == []


@respx.mock
async def test_greenhouse_adapter_cleans_html_and_keeps_departments() -> None:
    candidate = make_candidate("greenhouse")
    adapter = GreenhouseAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(200, json=GREENHOUSE_PAYLOAD)
    )

    result = await adapter.fetch_jobs(candidate)

    assert result.error is None
    assert result.raw_count == 1
    job = result.jobs[0]
    assert job.external_job_id == "101"
    assert job.job_title == "Data Engineer"
    assert job.locations == ["Remote - India", "Bengaluru"]
    assert job.description is not None
    assert "Build the data platform." in job.description
    assert "Responsibilities" in job.description
    assert "Build pipelines" in job.description
    assert "Own data quality" in job.description
    assert "Qualifications" in job.description
    assert "Python" in job.description
    assert "&lt;" not in job.description
    assert "<p>" not in job.description
    assert job.job_posting_url == "https://boards.greenhouse.io/acme/jobs/101"
    # Section 6.2: the hosted page is the application destination; no separate
    # URL is invented.
    assert job.application_url == job.job_posting_url
    assert job.application_status is ApplicationLinkStatus.SAME_PAGE_APPLICATION
    assert job.date_posted == datetime(2026, 2, 3, 4, 5, 6, tzinfo=UTC)
    assert job.summary is not None
    assert "Build the data platform." in job.summary
    assert "Python" in job.skills
    assert job.raw_data is not None
    assert job.raw_data["departments"][0]["name"] == "Data"
    assert job.raw_data["offices"][0]["name"] == "Bengaluru"
    assert job.raw_data["updated_at"] == "2026-02-03T04:05:06Z"


@respx.mock
async def test_greenhouse_missing_url_is_not_fabricated() -> None:
    candidate = make_candidate("greenhouse")
    adapter = GreenhouseAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 5,
                        "title": "Analyst",
                        "content": "<p>Analyse.</p>",
                    }
                ]
            },
        )
    )

    result = await adapter.fetch_jobs(candidate)

    assert result.error is None
    job = result.jobs[0]
    assert job.job_posting_url is None
    assert job.application_url is None
    assert job.application_status is ApplicationLinkStatus.UNRESOLVED
    assert job.locations == []


@respx.mock
async def test_ashby_adapter_keeps_job_and_apply_urls_distinct() -> None:
    candidate = make_candidate("ashby")
    adapter = AshbyAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(200, json=ASHBY_PAYLOAD)
    )

    result = await adapter.fetch_jobs(candidate)

    assert result.error is None
    assert result.raw_count == 1
    job = result.jobs[0]
    assert job.external_job_id == "ash-1"
    assert job.job_title == "Machine Learning Engineer"
    assert job.locations == ["London", "Remote UK", "Berlin"]
    assert job.employment_type == "FullTime"
    assert job.work_mode == "Hybrid"
    assert job.description is not None
    assert "What you'll do" in job.description
    assert "Train models" in job.description
    assert job.job_posting_url == "https://jobs.ashbyhq.com/acme/ash-1"
    assert job.application_url == (
        "https://jobs.ashbyhq.com/acme/ash-1/application"
    )
    assert job.job_posting_url != job.application_url
    assert job.date_posted == datetime(2026, 4, 5, 6, 7, 8, 123000, tzinfo=UTC)
    assert job.raw_data is not None
    assert job.raw_data["isListed"] is True
    assert adapter.extract_application_url(ASHBY_PAYLOAD["jobs"][0]) == (
        "https://jobs.ashbyhq.com/acme/ash-1/application"
    )


@respx.mock
async def test_ashby_missing_optional_fields_remain_unknown() -> None:
    candidate = make_candidate("ashby")
    adapter = AshbyAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(
            200,
            json={"jobs": [{"id": "ash-2", "title": "Generalist"}]},
        )
    )

    result = await adapter.fetch_jobs(candidate)

    assert result.error is None
    job = result.jobs[0]
    assert job.locations == []
    assert job.description is None
    assert job.employment_type is None
    assert job.work_mode is None
    assert job.job_posting_url is None
    assert job.application_url is None
    assert job.date_posted is None
    assert job.raw_data == {"id": "ash-2", "title": "Generalist"}


@pytest.mark.parametrize(
    "adapter_class, platform, payload",
    [
        (LeverAdapter, "lever", {"jobs": []}),
        (GreenhouseAdapter, "greenhouse", []),
        (AshbyAdapter, "ashby", {"unexpected": []}),
    ],
)
@respx.mock
async def test_malformed_payloads_are_unsupported(adapter_class, platform, payload):
    candidate = make_candidate(platform)
    adapter = adapter_class(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(200, json=payload)
    )

    result = await adapter.validate_board(candidate)

    assert result.board_status is BoardStatus.UNSUPPORTED
    assert result.error is not None


def test_identify_board_accepts_matching_platform_and_url() -> None:
    adapter = LeverAdapter(**adapter_options())

    candidate = make_candidate("lever")
    identified = adapter.identify_board(candidate)
    assert identified is not None
    assert identified.ats_platform == "lever"
    assert identified.board_identifier == "acme"

    from_url = adapter.identify_board("https://jobs.lever.co/acme/lev-1")
    assert from_url is not None
    assert from_url.ats_platform == "lever"
    assert from_url.board_identifier == "acme"

    assert adapter.identify_board(make_candidate("ashby")) is None
    assert adapter.identify_board("https://jobs.ashbyhq.com/acme") is None


@respx.mock
async def test_greenhouse_adapter_extracts_company_name_from_jobs_without_fabricating() -> None:
    candidate = make_candidate("greenhouse", "dataco")
    adapter = GreenhouseAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "Backend Engineer",
                        "company_name": "DataCo Labs ",
                        "absolute_url": "https://boards.greenhouse.io/dataco/jobs/1",
                    }
                ]
            },
        )
    )

    result = await adapter.fetch_jobs(candidate)
    assert result.company_name == "DataCo Labs"

    empty_candidate = make_candidate("greenhouse", "emptyco")
    respx.get(adapter.build_jobs_url(empty_candidate)).mock(
        return_value=httpx.Response(200, json={"jobs": []})
    )
    empty_result = await adapter.fetch_jobs(empty_candidate)
    assert empty_result.company_name is None


@respx.mock
async def test_greenhouse_prefers_first_published_and_adapters_extract_summary_and_skills() -> None:
    from openhire.ats.base import extract_job_skills, extract_job_summary

    candidate = make_candidate("greenhouse", "dataco")
    adapter = GreenhouseAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 77,
                        "title": "Backend Engineer",
                        "absolute_url": "https://boards.greenhouse.io/dataco/jobs/77",
                        "first_published": "2026-01-10T09:00:00Z",
                        "updated_at": "2026-02-03T04:05:06Z",
                        "content": (
                            "&lt;h3&gt;About Us&lt;/h3&gt;"
                            "&lt;p&gt;We build developer APIs with Python, FastAPI, and PostgreSQL. "
                            "You will scale REST APIs across microservices.&lt;/p&gt;"
                        ),
                    }
                ]
            },
        )
    )
    result = await adapter.fetch_jobs(candidate)
    job = result.jobs[0]
    assert job.date_posted == datetime(2026, 1, 10, 9, 0, tzinfo=UTC)
    assert job.summary is not None
    assert "About Us" not in job.summary
    assert "developer APIs" in job.summary
    assert set(job.skills) >= {"Python", "FastAPI", "PostgreSQL", "REST APIs"}

    long_summary = extract_job_summary(
        "About the company\nWe build resilient distributed systems with Python and Docker. " + ("word " * 100),
        title="Backend Engineer",
        max_chars=120,
    )
    assert long_summary is not None and len(long_summary) <= 120
    assert extract_job_skills("AI Engineer", "Work with PyTorch and Git on SQL pipelines.") >= ["PyTorch"]


@respx.mock
async def test_workable_adapter_normalizes_widget_payload() -> None:
    candidate = make_candidate("workable", "huggingface")
    adapter = WorkableAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    payload = {
        "name": "Hugging Face",
        "description": "<p>Democratizing AI.</p>",
        "jobs": [
            {
                "title": "Backend Engineer",
                "shortcode": "WK12345",
                "code": "",
                "employment_type": "Full-time",
                "telecommuting": True,
                "department": "Engineering",
                "url": "https://apply.workable.com/j/WK12345",
                "shortlink": "https://apply.workable.com/j/WK12345",
                "application_url": "https://apply.workable.com/j/WK12345/apply",
                "published_on": "2026-05-29",
                "created_at": "2026-05-28",
                "country": "India",
                "city": "Bengaluru",
                "state": "Karnataka",
                "locations": [
                    {
                        "country": "India",
                        "countryCode": "IN",
                        "city": "Bengaluru",
                        "region": "Karnataka",
                        "hidden": False,
                    }
                ],
                "description": "<h3>Role</h3><p>Build Python &amp; FastAPI services.</p>",
            }
        ],
    }
    respx.get(endpoint).mock(return_value=httpx.Response(200, json=payload))

    result = await adapter.fetch_jobs(candidate)

    assert result.error is None
    assert result.company_name == "Hugging Face"
    assert len(result.jobs) == 1
    job = result.jobs[0]
    assert job.external_job_id == "WK12345"
    assert job.job_title == "Backend Engineer"
    assert job.locations == ["Bengaluru, Karnataka, India"]
    assert job.work_mode == "remote"
    assert job.employment_type == "Full-time"
    assert job.job_posting_url == "https://apply.workable.com/j/WK12345"
    assert job.application_url == "https://apply.workable.com/j/WK12345/apply"
    assert job.date_posted == datetime(2026, 5, 29, 0, 0, tzinfo=UTC)
    assert job.description is not None
    assert "Build Python & FastAPI services." in job.description
    assert set(job.skills) >= {"Python", "FastAPI"}


@respx.mock
async def test_smartrecruiters_adapter_preserves_case_paginates_and_lazy_fetches() -> None:
    candidate = make_candidate("smartrecruiters", "BoschGroup")
    adapter = SmartRecruitersAdapter(
        **adapter_options(),
        priority_regions=("India", "Bengaluru"),
        lazy_detail_threshold=25,
    )

    page0_items = [
        {
            "id": f"us-{i}",
            "name": f"US Software Engineer {i}",
            "company": {"identifier": "BoschGroup", "name": "Bosch Group"},
            "releasedDate": "2026-12-01T10:00:00.000Z",
            "location": {
                "city": "Detroit",
                "region": "MI",
                "country": "us",
                "remote": False,
                "hybrid": True,
                "fullLocation": "Detroit, MI, United States",
            },
            "typeOfEmployment": {"id": "permanent", "label": "Full-time"},
        }
        for i in range(26)
    ]
    page0_items.append(
        {
            "id": "in-99",
            "name": "Python Backend Engineer",
            "company": {"identifier": "BoschGroup", "name": "Bosch Group"},
            "releasedDate": "2026-12-02T12:00:00.000Z",
            "location": {
                "city": "Bengaluru",
                "region": "KA",
                "country": "in",
                "remote": False,
                "hybrid": False,
                "fullLocation": "Bengaluru, KA, India",
            },
            "typeOfEmployment": {"id": "permanent", "label": "Full-time"},
        }
    )

    respx.get(
        "https://api.smartrecruiters.com/v1/companies/BoschGroup/postings?limit=100&offset=0"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "offset": 0,
                "limit": 100,
                "totalFound": 27,
                "content": page0_items,
            },
        )
    )

    detail_route = respx.get(
        "https://api.smartrecruiters.com/v1/companies/BoschGroup/postings/in-99"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "in-99",
                "postingUrl": "https://jobs.smartrecruiters.com/BoschGroup/in-99-python-backend",
                "applyUrl": "https://jobs.smartrecruiters.com/BoschGroup/in-99-python-backend?oga=true",
                "jobAd": {
                    "sections": {
                        "jobDescription": {
                            "title": "Job Description",
                            "text": "<p>Build backend services with Python and FastAPI.</p>",
                        },
                        "qualifications": {
                            "title": "Qualifications",
                            "text": "<ul><li>SQL</li><li>REST APIs</li></ul>",
                        },
                    }
                },
            },
        )
    )

    result = await adapter.fetch_jobs(candidate)

    assert result.error is None
    assert result.company_name == "Bosch Group"
    assert result.raw_count == 27
    assert detail_route.call_count == 1
    in_job = next(job for job in result.jobs if job.external_job_id == "in-99")
    assert in_job.job_posting_url == "https://jobs.smartrecruiters.com/BoschGroup/in-99-python-backend"
    assert in_job.application_url == "https://jobs.smartrecruiters.com/BoschGroup/in-99-python-backend?oga=true"
    assert in_job.description is not None
    assert "Build backend services with Python and FastAPI." in in_job.description
    assert "Qualifications" in in_job.description
    assert in_job.work_mode == "onsite"

    us_job = next(job for job in result.jobs if job.external_job_id == "us-0")
    assert us_job.description is None
    assert us_job.work_mode == "hybrid"


@respx.mock
async def test_rippling_adapter_paginates_and_lazy_fetches_details() -> None:
    candidate = make_candidate("rippling", "rippling")
    adapter = RipplingAdapter(
        **adapter_options(),
        priority_regions=("India", "Bengaluru"),
        lazy_detail_threshold=25,
    )

    page0 = {
        "items": [
            {
                "id": f"us-{i}",
                "name": f"Account Executive {i}",
                "url": f"https://ats.rippling.com/rippling/jobs/us-{i}",
                "locations": [{"name": "New York, NY", "workplaceType": "ON_SITE"}],
            }
            for i in range(20)
        ],
        "page": 0,
        "pageSize": 20,
        "totalItems": 26,
        "totalPages": 2,
    }
    page1 = {
        "items": [
            *[
                {
                    "id": f"uk-{i}",
                    "name": f"Sales Ops {i}",
                    "url": f"https://ats.rippling.com/rippling/jobs/uk-{i}",
                    "locations": [{"name": "London, UK", "workplaceType": "HYBRID"}],
                }
                for i in range(5)
            ],
            {
                "id": "in-1",
                "name": "Software Engineer",
                "url": "https://ats.rippling.com/rippling/jobs/in-1",
                "locations": [{"name": "Bengaluru, India", "workplaceType": "ON_SITE"}],
            },
        ],
        "page": 1,
        "pageSize": 20,
        "totalItems": 26,
        "totalPages": 2,
    }

    respx.get("https://ats.rippling.com/api/v2/board/rippling/jobs?page=0").mock(
        return_value=httpx.Response(200, json=page0)
    )
    respx.get("https://ats.rippling.com/api/v2/board/rippling/jobs?page=1").mock(
        return_value=httpx.Response(200, json=page1)
    )
    detail_route = respx.get(
        "https://api.rippling.com/platform/api/ats/v2/board/rippling/jobs/in-1"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "uuid": "in-1",
                "name": "Software Engineer",
                "companyName": "Rippling",
                "createdOn": "2026-04-01T10:00:00+00:00",
                "employmentType": {"label": "SALARIED_FT", "id": "Salaried, full-time"},
                "description": {
                    "company": "<p>About Rippling.</p>",
                    "role": "<p>Build distributed Python APIs and SQL stores.</p>",
                },
                "url": "https://ats.rippling.com/rippling/jobs/in-1",
            },
        )
    )

    result = await adapter.fetch_jobs(candidate)

    assert result.error is None
    assert result.company_name == "Rippling"
    assert result.raw_count == 26
    assert detail_route.call_count == 1
    in_job = next(job for job in result.jobs if job.external_job_id == "in-1")
    assert in_job.employment_type == "Salaried, full-time"
    assert in_job.work_mode == "onsite"
    assert in_job.application_url == "https://ats.rippling.com/rippling/jobs/in-1"
    assert in_job.application_status is ApplicationLinkStatus.SAME_PAGE_APPLICATION
    assert in_job.date_posted == datetime(2026, 4, 1, 10, 0, tzinfo=UTC)
    assert in_job.description is not None
    assert "Build distributed Python APIs and SQL stores." in in_job.description


@respx.mock
async def test_recruitee_adapter_normalizes_offers_and_utc_timestamps() -> None:
    candidate = make_candidate("recruitee", "bunq")
    adapter = RecruiteeAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    payload = {
        "offers": [
            {
                "id": 9901,
                "slug": "backend-engineer-python",
                "company_name": "bunq",
                "title": "Backend Engineer",
                "careers_url": "https://careers.bunq.com/o/backend-engineer-python",
                "careers_apply_url": "https://careers.bunq.com/o/backend-engineer-python/c/new",
                "employment_type_code": "fulltime_permanent",
                "remote": False,
                "hybrid": True,
                "on_site": False,
                "published_at": "2026-09-18 08:47:45 UTC",
                "location": "Bengaluru, India",
                "description": "<p>Build high-throughput Python services.</p>",
                "requirements": "<ul><li>Python</li><li>SQL</li></ul>",
            }
        ]
    }
    respx.get(endpoint).mock(return_value=httpx.Response(200, json=payload))

    result = await adapter.fetch_jobs(candidate)

    assert result.error is None
    assert result.company_name == "bunq"
    assert len(result.jobs) == 1
    job = result.jobs[0]
    assert job.external_job_id == "9901"
    assert job.locations == ["Bengaluru, India"]
    assert job.work_mode == "hybrid"
    assert job.employment_type == "fulltime permanent"
    assert job.job_posting_url == "https://careers.bunq.com/o/backend-engineer-python"
    assert job.application_url == "https://careers.bunq.com/o/backend-engineer-python/c/new"
    assert job.date_posted == datetime(2026, 9, 18, 8, 47, 45, tzinfo=UTC)
    assert job.description is not None
    assert "Requirements" in job.description
    assert set(job.skills) >= {"Python", "SQL"}


@respx.mock
async def test_zohorecruit_adapter_parses_embedded_json_in_and_com() -> None:
    import json as _json

    jobs_payload = [
        {
            "id": "zr-101",
            "Posting_Title": "Backend Engineer Intern",
            "Job_Description": "<p>Build Python &amp; FastAPI services.</p>",
            "City": "Bengaluru",
            "State": "Karnataka",
            "Country": "India",
            "Remote_Job": False,
            "Job_Type": "Internship",
            "Work_Experience": "0-1 years",
        }
    ]
    meta_payload = {
        "org_info": {"company_name": "CheQ Digital", "website": "https://cheq.one"}
    }
    html = (
        "<html><body>"
        f"<input id='jobs' type='hidden' value='{_json.dumps(jobs_payload)}' />"
        f"<input id='meta' type='hidden' value='{_json.dumps(meta_payload)}' />"
        "</body></html>"
    )
    candidate = CandidateBoard(
        ats_platform="zohorecruit",
        board_identifier="cheq",
        candidate_url="https://cheq.zohorecruit.com/jobs/Careers",
        discovery_source="unit_test",
    )
    adapter = ZohoRecruitAdapter(**adapter_options())
    endpoint = adapter.build_jobs_url(candidate)
    assert endpoint == "https://cheq.zohorecruit.com/jobs/Careers"
    respx.get(endpoint).mock(return_value=httpx.Response(200, text=html))

    val = await adapter.validate_board(candidate)
    assert val.board_status is BoardStatus.ACTIVE
    assert val.company_name == "CheQ Digital"
    assert val.job_count == 1

    fetched = await adapter.fetch_jobs(candidate)
    assert fetched.error is None
    assert len(fetched.jobs) == 1
    job = fetched.jobs[0]
    assert job.external_job_id == "zr-101"
    assert job.job_title == "Backend Engineer Intern"
    assert job.locations == ["Bengaluru, Karnataka, India"]
    assert job.job_posting_url == "https://cheq.zohorecruit.com/jobs/Careers/zr-101"
    assert job.application_status is ApplicationLinkStatus.SAME_PAGE_APPLICATION
    assert set(job.skills) >= {"Python", "FastAPI"}


@respx.mock
async def test_keka_adapter_discovers_uuid_and_normalizes_compensation() -> None:
    candidate = make_candidate("keka", "vyaparapp")
    adapter = KekaAdapter(**adapter_options())
    careers_html = (
        '<script>var url="/careers/api/embedjobs/default/active/'
        '641c96f0-d54d-4e5c-a4ef-8a4a10fe2d2c";</script>'
    )
    jobs_json = [
        {
            "id": "kk-55",
            "title": "Junior Backend Developer",
            "description": "<p>Develop APIs with Python and SQL.</p>",
            "jobLocations": [{"city": "Bengaluru", "countryName": "India"}],
            "experience": "0 - 2 Years",
            "salaryRangeFormat": "INR 8 - 12 LPA",
            "publishedDate": "2026-10-01T10:00:00Z",
        }
    ]
    respx.get("https://vyaparapp.keka.com/careers").mock(
        return_value=httpx.Response(200, text=careers_html)
    )
    respx.get(
        "https://vyaparapp.keka.com/careers/api/embedjobs/default/active/641c96f0-d54d-4e5c-a4ef-8a4a10fe2d2c"
    ).mock(return_value=httpx.Response(200, json=jobs_json))

    val = await adapter.validate_board(candidate)
    assert val.board_status is BoardStatus.ACTIVE
    assert val.metadata["company_uuid"] == "641c96f0-d54d-4e5c-a4ef-8a4a10fe2d2c"

    fetched = await adapter.fetch_jobs(candidate)
    assert fetched.error is None
    assert len(fetched.jobs) == 1
    job = fetched.jobs[0]
    assert job.job_title == "Junior Backend Developer"
    assert job.locations == ["Bengaluru, India"]
    assert job.application_url == "https://vyaparapp.keka.com/careers/applyjob/kk-55"
    assert job.raw_data["salaryRangeFormat"] == "INR 8 - 12 LPA"


@respx.mock
async def test_smartrecruiters_cleans_locations_and_marks_lazy_list_only() -> None:
    candidate = make_candidate("smartrecruiters", "AcmeCase")
    adapter = SmartRecruitersAdapter(
        **adapter_options(),
        priority_regions=["India"],
        lazy_detail_threshold=1,
    )
    list_payload = {
        "content": [
            {
                "id": "sr-in",
                "name": "Backend Intern",
                "location": {"fullLocation": "Mumbai, , India", "city": "Mumbai", "country": "in"},
                "typeOfEmployment": {"label": "Intern"},
                "releasedDate": "2026-10-01T00:00:00.000Z",
            },
            {
                "id": "sr-us",
                "name": "US Role",
                "location": {"fullLocation": "Austin, TX, United States"},
            },
        ]
    }
    respx.get(adapter.build_jobs_url(candidate)).mock(
        return_value=httpx.Response(200, json=list_payload)
    )
    respx.get("https://api.smartrecruiters.com/v1/companies/AcmeCase/postings/sr-in").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "sr-in",
                "name": "Backend Intern",
                "location": {"fullLocation": "Mumbai, , India"},
                "applyUrl": "https://jobs.smartrecruiters.com/AcmeCase/sr-in/apply",
                "jobAd": {"sections": {"jobDescription": {"text": "<p>Python SQL</p>"}}},
            },
        )
    )

    fetched = await adapter.fetch_jobs(candidate)
    in_job = next(j for j in fetched.jobs if j.external_job_id == "sr-in")
    us_job = next(j for j in fetched.jobs if j.external_job_id == "sr-us")
    assert in_job.locations == ["Mumbai, India"]
    assert in_job.extraction_method == "smartrecruiters_api"
    assert us_job.extraction_method == "lazy_list_only"
    assert us_job.job_posting_url == "https://jobs.smartrecruiters.com/AcmeCase/sr-us"


@respx.mock
async def test_eu_fallback_and_ashby_compensation_url() -> None:
    ashby = AshbyAdapter(**adapter_options())
    assert "includeCompensation=true" in ashby.build_jobs_url(make_candidate("ashby", "cloud"))

    gh = GreenhouseAdapter(**adapter_options())
    gh_cand = make_candidate("greenhouse", "euco")
    respx.get("https://boards-api.greenhouse.io/v1/boards/euco/jobs?content=true").mock(
        return_value=httpx.Response(404)
    )
    respx.get("https://boards-api.eu.greenhouse.io/v1/boards/euco/jobs?content=true").mock(
        return_value=httpx.Response(200, json={"jobs": [{"id": 1, "title": "Backend Engineer"}]})
    )
    gh_res = await gh.fetch_jobs(gh_cand)
    assert gh_res.error is None
    assert gh_res.metadata["api_base_url"] == "https://boards-api.eu.greenhouse.io"

    lever = LeverAdapter(**adapter_options())
    lv_cand = make_candidate("lever", "eulever")
    respx.get("https://api.lever.co/v0/postings/eulever?mode=json").mock(
        return_value=httpx.Response(404)
    )
    respx.get("https://api.eu.lever.co/v0/postings/eulever?mode=json").mock(
        return_value=httpx.Response(200, json=[{"id": "1", "text": "Backend Engineer"}])
    )
    lv_res = await lever.fetch_jobs(lv_cand)
    assert lv_res.error is None
    assert lv_res.metadata["api_base_url"] == "https://api.eu.lever.co"


@respx.mock
async def test_keka_secondary_fallback_zoho_detail_and_startup_jobs_feed() -> None:
    # 1. Keka falls back cleanly to /careers/api/jobs/default/active when /careers lacks UUID.
    keka_cand = make_candidate("keka", "wingify")
    keka = KekaAdapter(**adapter_options())
    respx.get("https://wingify.keka.com/careers").mock(
        return_value=httpx.Response(200, text="<html><body>No UUID here</body></html>")
    )
    respx.get("https://wingify.keka.com/careers/api/jobs/default/active").mock(
        return_value=httpx.Response(
            200,
            json=[{"id": 148852, "title": "Python Engineer", "description": "<p>FastAPI</p>"}],
        )
    )
    k_val = await keka.validate_board(keka_cand)
    assert k_val.board_status is BoardStatus.ACTIVE
    assert "wingify.keka.com/careers/api/jobs/default/active" in k_val.metadata["fallback_endpoint"]
    k_res = await keka.fetch_jobs(keka_cand)
    assert k_res.error is None and len(k_res.jobs) == 1

    # 2. Zoho Recruit lazily fetches detail HTML and decodes \x22 JSON.parse description.
    import json as _json

    zoho_cand = CandidateBoard(
        ats_platform="zohorecruit",
        board_identifier="be-consultancy",
        candidate_url="https://be-consultancy.zohorecruit.in/jobs/Careers",
        discovery_source="unit_test",
    )
    zoho = ZohoRecruitAdapter(**adapter_options(), lazy_detail_threshold=10)
    list_jobs = [
        {"id": "101", "Posting_Title": "Junior Python Engineer", "City": "Bengaluru", "Country": "India", "Job_Description": ""}
    ]
    respx.get("https://be-consultancy.zohorecruit.in/jobs/Careers").mock(
        return_value=httpx.Response(
            200,
            text=f"<input id='jobs' value='{_json.dumps(list_jobs)}' />",
        )
    )
    detail_js = (
        r"""<script>var jobs = JSON.parse('[{\x22Posting_Title\x22:\x22Junior Python Engineer\x22,"""
        r"""\x22Job_Description\x22:\x22<span id=\\\x22spandesc\\\x22><p>Build Python &amp; SQL APIs.</p></span>\x22}]');</script>"""
    )
    respx.get("https://be-consultancy.zohorecruit.in/jobs/Careers/101").mock(
        return_value=httpx.Response(200, text=detail_js)
    )
    z_res = await zoho.fetch_jobs(zoho_cand)
    assert z_res.error is None
    assert z_res.jobs[0].description is not None
    assert "Build Python & SQL APIs." in z_res.jobs[0].description

    # 3. StartupJobsFeedAdapter parses RSS items and keeps only India/Remote-Global roles.
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Startup Jobs</title>
<item>
  <title>Backend Engineer at CloudCo</title>
  <link>https://startup.jobs/backend-engineer-cloudco-101?utm_source=rss</link>
  <guid>https://startup.jobs/backend-engineer-cloudco-101</guid>
  <pubDate>Sun, 06 Dec 2026 02:58:44 +0000</pubDate>
  <description>Build Python FastAPI APIs.\n\nRemote, Global</description>
</item>
<item>
  <title>Staff Engineer at USCo</title>
  <link>https://startup.jobs/staff-usco-202?utm_source=rss</link>
  <guid>https://startup.jobs/staff-usco-202</guid>
  <pubDate>Sun, 06 Dec 2026 02:58:44 +0000</pubDate>
  <description>US work required.\n\nU.S. · $160,000 – $200,000 USD</description>
</item>
</channel></rss>"""
    sj_cand = CandidateBoard(
        ats_platform="startup_jobs",
        board_identifier="engineering",
        candidate_url="https://startup.jobs/roles/engineering",
        discovery_source="unit_test",
    )
    sj = StartupJobsFeedAdapter(**adapter_options())
    respx.get("https://startup.jobs/feeds/jobs?role=engineering").mock(
        return_value=httpx.Response(200, text=rss_xml)
    )
    sj_res = await sj.fetch_jobs(sj_cand)
    assert sj_res.error is None
    assert len(sj_res.jobs) == 1
    assert sj_res.jobs[0].job_title == "Backend Engineer"
    assert sj_res.jobs[0].job_posting_url == "https://startup.jobs/backend-engineer-cloudco-101"


@respx.mock
async def test_v36_lever_lists_fallback_zoho_teaser_and_keka_locations() -> None:
    from openhire.board_validator import BoardValidator

    # 1. Lever builds description from lists[] + additionalPlain when descriptionPlain/description are empty.
    lever = LeverAdapter(**adapter_options())
    lev_job = lever.normalize_job(
        {
            "id": "lev-empty-primary",
            "text": "Junior Backend Engineer",
            "description": "",
            "descriptionPlain": "",
            "lists": [{"text": "Requirements", "content": "<ul><li>Python and FastAPI</li></ul>"}],
            "additionalPlain": "Bengaluru office hybrid policy.",
            "categories": {"location": "Bengaluru"},
            "hostedUrl": "https://jobs.lever.co/acme/lev-empty-primary",
            "applyUrl": "https://jobs.lever.co/acme/lev-empty-primary/apply",
        }
    )
    assert lev_job.description is not None
    assert "Requirements" in lev_job.description
    assert "Python and FastAPI" in lev_job.description
    assert "Bengaluru office hybrid policy." in lev_job.description

    # 2. Zoho Recruit: priority-region <300-char truncated teaser triggers detail fetch;
    #    non-priority empty description gets extraction_method="lazy_list_only".
    import json as _json

    zoho_cand = CandidateBoard(
        ats_platform="zohorecruit",
        board_identifier="rubiscape",
        candidate_url="https://rubiscape.zohorecruit.in/jobs/Careers",
        discovery_source="unit_test",
    )
    zoho = ZohoRecruitAdapter(
        **adapter_options(),
        lazy_detail_threshold=1,
        priority_regions=("India", "Bengaluru"),
    )
    zoho_list = [
        {
            "id": "101",
            "Posting_Title": "Backend Engineer",
            "City": "Pune",
            "Country": "India",
            "Job_Description": "Looking for a Backend Engineer skilled in Python and SQL who can work...",
        },
        {
            "id": "102",
            "Posting_Title": "US Account Exec",
            "City": "Austin",
            "Country": "United States",
            "Job_Description": "",
        },
    ]
    respx.get("https://rubiscape.zohorecruit.in/jobs/Careers").mock(
        return_value=httpx.Response(
            200,
            text=f"<input id='jobs' value='{_json.dumps(zoho_list)}' />",
        )
    )
    full_detail_html = (
        r"""<script>var jobs = JSON.parse('[{\x22Posting_Title\x22:\x22Backend Engineer\x22,"""
        r"""\x22Job_Description\x22:\x22<p>Full backend description covering Python, FastAPI, PostgreSQL, Docker, Kubernetes, and distributed systems architecture for our Pune engineering hub.</p>\x22}]');</script>"""
    )
    respx.get("https://rubiscape.zohorecruit.in/jobs/Careers/101").mock(
        return_value=httpx.Response(200, text=full_detail_html)
    )
    z_res = await zoho.fetch_jobs(zoho_cand)
    assert z_res.error is None
    by_id = {j.external_job_id: j for j in z_res.jobs}
    assert "Pune engineering hub" in (by_id["101"].description or "")
    assert len(by_id["101"].description or "") > 100
    assert by_id["102"].extraction_method == "lazy_list_only"

    # 3. Keka extracts top-level and explicit description Location lines when jobLocations is empty.
    keka = KekaAdapter(**adapter_options())
    k1 = keka.normalize_job(
        {
            "id": 201,
            "title": "SDE-1",
            "jobLocations": [],
            "city": "Bengaluru",
            "state": "KA",
            "country": "India",
            "description": "<p>Backend role</p>",
        }
    )
    assert k1.locations == ["Bengaluru, KA, India"]
    k2 = keka.normalize_job(
        {
            "id": 202,
            "title": "AI/ML Intern",
            "jobLocations": [],
            "excerpt": "Location: Mumbai\nEmployment Type: Full-Time",
            "description": "<p>Build ML models</p>",
        }
    )
    assert k2.locations == ["Mumbai"]

    # 4. SmartRecruiters BoardValidator canonicalizes board_identifier using company.identifier.
    sr_cand = make_candidate("smartrecruiters", "canva")
    respx.get("https://api.smartrecruiters.com/v1/companies/canva/postings?limit=100&offset=0").mock(
        return_value=httpx.Response(
            200,
            json={
                "totalFound": 1,
                "content": [
                    {
                        "id": "sr-1",
                        "name": "Backend Engineer",
                        "company": {"identifier": "Canva", "name": "Canva"},
                    }
                ],
            },
        )
    )
    val = await BoardValidator(max_retries=0).validate_candidate(sr_cand)
    assert val.board_status is BoardStatus.ACTIVE
    assert val.board_identifier == "Canva"
    assert val.metadata["canonical_board_identifier"] == "Canva"
