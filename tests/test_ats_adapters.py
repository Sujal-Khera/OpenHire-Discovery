from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest
import respx

from openhire.ats import AshbyAdapter, GreenhouseAdapter, LeverAdapter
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
    assert job.date_posted is None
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
