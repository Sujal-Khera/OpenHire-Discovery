from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import httpx
import pytest
import respx

from openhire.board_validator import BoardValidator
from openhire.models import BoardStatus, CandidateBoard

UTC = timezone.utc

BOARD_URLS = {
    "lever": "https://jobs.lever.co/{identifier}",
    "greenhouse": "https://boards.greenhouse.io/{identifier}",
    "ashby": "https://jobs.ashbyhq.com/{identifier}",
    "workable": "https://apply.workable.com/{identifier}",
    "smartrecruiters": "https://jobs.smartrecruiters.com/{identifier}",
    "rippling": "https://ats.rippling.com/{identifier}/jobs",
    "recruitee": "https://{identifier}.recruitee.com",
}


def make_candidate(
    platform: str = "lever",
    identifier: str = "acme",
    *,
    discovered_at: datetime | None = None,
    metadata: dict | None = None,
) -> CandidateBoard:
    return CandidateBoard(
        ats_platform=platform,
        board_identifier=identifier,
        candidate_url=BOARD_URLS[platform].format(identifier=identifier),
        discovery_source="unit_test",
        source_url=BOARD_URLS[platform].format(identifier=identifier),
        discovered_at=discovered_at,
        metadata=metadata or {},
    )


def validator(**overrides) -> BoardValidator:
    options = {
        "timeout": 5.0,
        "max_concurrency": 4,
        "per_host_concurrency": 2,
        "max_retries": 0,
        "backoff_base": 0.0,
        "backoff_max": 0.0,
        "jitter": 0.0,
    }
    options.update(overrides)
    return BoardValidator(**options)


@pytest.mark.parametrize(
    "platform, payload, expected_jobs, expected_name",
    [
        ("lever", [{"id": "job-1"}, {"id": "job-2"}], 2, None),
        (
            "greenhouse",
            {"jobs": [{"id": 1, "company_name": "Acme Greenhouse "}]},
            1,
            "Acme Greenhouse",
        ),
        (
            "ashby",
            {"jobs": [{"id": "a"}, {"id": "b"}], "name": "Acme Ashby"},
            2,
            "Acme Ashby",
        ),
    ],
)
@respx.mock
async def test_active_board_validation(
    platform: str,
    payload: object,
    expected_jobs: int,
    expected_name: str | None,
) -> None:
    candidate = make_candidate(platform)
    endpoint = BoardValidator.build_validation_url(candidate)
    respx.get(endpoint).mock(return_value=httpx.Response(200, json=payload))

    result = await validator().validate_candidate(candidate)

    assert result.board_status is BoardStatus.ACTIVE
    assert result.is_valid
    assert result.http_status == 200
    assert result.job_count == expected_jobs
    assert result.company_name == expected_name
    assert result.ats_platform == platform
    assert result.board_identifier == "acme"


@pytest.mark.parametrize(
    "platform, payload",
    [
        ("lever", []),
        ("greenhouse", {"jobs": []}),
        ("ashby", {"jobs": []}),
    ],
)
@respx.mock
async def test_empty_board_remains_valid(
    platform: str, payload: object
) -> None:
    candidate = make_candidate(platform)
    endpoint = BoardValidator.build_validation_url(candidate)
    respx.get(endpoint).mock(return_value=httpx.Response(200, json=payload))

    result = await validator().validate_candidate(candidate)

    # A valid but empty board must never become "invalid".
    assert result.board_status is BoardStatus.EMPTY
    assert result.is_valid
    assert result.job_count == 0


@pytest.mark.parametrize("http_status", [400, 404, 410])
@respx.mock
async def test_missing_boards_are_invalid(http_status: int) -> None:
    candidate = make_candidate()
    endpoint = BoardValidator.build_validation_url(candidate)
    respx.get(endpoint).mock(return_value=httpx.Response(http_status))

    result = await validator().validate_candidate(candidate)

    assert result.board_status is BoardStatus.INVALID
    assert not result.is_valid
    assert result.http_status == http_status


@pytest.mark.parametrize("http_status", [401, 403])
@respx.mock
async def test_auth_failures_are_temporary_not_invalid(http_status: int) -> None:
    candidate = make_candidate()
    endpoint = BoardValidator.build_validation_url(candidate)
    respx.get(endpoint).mock(return_value=httpx.Response(http_status))

    result = await validator().validate_candidate(candidate)

    assert result.board_status is BoardStatus.TEMPORARILY_UNAVAILABLE
    assert not result.is_valid
    assert result.http_status == http_status


@respx.mock
async def test_server_error_is_temporarily_unavailable() -> None:
    candidate = make_candidate()
    endpoint = BoardValidator.build_validation_url(candidate)
    respx.get(endpoint).mock(return_value=httpx.Response(500))

    result = await validator().validate_candidate(candidate)

    assert result.board_status is BoardStatus.TEMPORARILY_UNAVAILABLE
    assert result.http_status == 500


@respx.mock
async def test_persistent_rate_limit_is_reported() -> None:
    candidate = make_candidate()
    endpoint = BoardValidator.build_validation_url(candidate)
    route = respx.get(endpoint).mock(
        return_value=httpx.Response(
            429, headers={"Retry-After": "0"}
        )
    )

    result = await validator(max_retries=2).validate_candidate(candidate)

    assert result.board_status is BoardStatus.RATE_LIMITED
    assert result.http_status == 429
    assert route.call_count == 3


@respx.mock
async def test_rate_limit_is_retried_then_succeeds() -> None:
    candidate = make_candidate()
    endpoint = BoardValidator.build_validation_url(candidate)
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json=[{"id": "job-1"}])

    respx.get(endpoint).mock(side_effect=handler)

    result = await validator(max_retries=1).validate_candidate(candidate)

    assert calls["count"] == 2
    assert result.board_status is BoardStatus.ACTIVE
    assert result.job_count == 1


@respx.mock
async def test_server_error_is_retried_then_succeeds() -> None:
    candidate = make_candidate()
    endpoint = BoardValidator.build_validation_url(candidate)
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(502)
        return httpx.Response(200, json=[{"id": "job-1"}])

    respx.get(endpoint).mock(side_effect=handler)

    result = await validator(max_retries=1).validate_candidate(candidate)

    assert calls["count"] == 2
    assert result.board_status is BoardStatus.ACTIVE


@respx.mock
async def test_non_json_success_response_is_unsupported() -> None:
    candidate = make_candidate()
    endpoint = BoardValidator.build_validation_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(200, text="<html>not json</html>")
    )

    result = await validator().validate_candidate(candidate)

    assert result.board_status is BoardStatus.UNSUPPORTED
    assert result.error is not None


@pytest.mark.parametrize(
    "platform, payload",
    [
        ("lever", {"jobs": []}),
        ("greenhouse", {"jobs": "not-a-list"}),
        ("greenhouse", {"unexpected": []}),
        ("ashby", {"jobs": None}),
    ],
)
@respx.mock
async def test_malformed_payloads_are_unsupported(
    platform: str, payload: object
) -> None:
    candidate = make_candidate(platform)
    endpoint = BoardValidator.build_validation_url(candidate)
    respx.get(endpoint).mock(return_value=httpx.Response(200, json=payload))

    result = await validator().validate_candidate(candidate)

    assert result.board_status is BoardStatus.UNSUPPORTED
    assert not result.is_valid


async def test_unsupported_platform_is_not_requested() -> None:
    candidate = CandidateBoard(
        ats_platform="workday",
        board_identifier="acme",
        candidate_url="https://acme.wd1.myworkdayjobs.com/acme",
        discovery_source="unit_test",
    )

    result = await validator().validate_candidate(candidate)

    assert result.board_status is BoardStatus.UNSUPPORTED
    assert result.http_status is None


async def test_network_timeout_is_temporarily_unavailable() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("connection timed out", request=request)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        candidate = make_candidate()
        result = await validator(max_retries=1).validate_candidate(
            candidate, client=client
        )

    assert result.board_status is BoardStatus.TEMPORARILY_UNAVAILABLE
    assert result.error is not None
    assert "ConnectTimeout" in result.error


async def test_per_host_concurrency_is_bounded() -> None:
    active = 0
    peak = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return httpx.Response(200, json=[{"id": "job-1"}])

    transport = httpx.MockTransport(handler)
    candidates = [
        make_candidate("lever", f"board-{index}") for index in range(6)
    ]
    async with httpx.AsyncClient(transport=transport) as client:
        results = await validator(
            max_concurrency=8, per_host_concurrency=2
        ).validate_candidates(candidates, client=client)

    assert all(result.board_status is BoardStatus.ACTIVE for result in results)
    assert peak <= 2


async def test_global_concurrency_is_bounded() -> None:
    active = 0
    peak = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return httpx.Response(200, json=[{"id": "job-1"}])

    transport = httpx.MockTransport(handler)
    candidates = [
        make_candidate("lever", f"board-{index}") for index in range(6)
    ]
    async with httpx.AsyncClient(transport=transport) as client:
        results = await validator(
            max_concurrency=2, per_host_concurrency=4
        ).validate_candidates(candidates, client=client)

    assert all(result.board_status is BoardStatus.ACTIVE for result in results)
    assert peak <= 2


@respx.mock
async def test_result_converts_to_company_board_without_losing_provenance() -> None:
    discovered_at = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)
    candidate = make_candidate(
        "greenhouse",
        discovered_at=discovered_at,
        metadata={"provenance": [{"discovery_source": "wayback"}]},
    )
    endpoint = BoardValidator.build_validation_url(candidate)
    respx.get(endpoint).mock(
        return_value=httpx.Response(
            200, json={"jobs": [{"id": 1}], "name": "Acme"}
        )
    )

    result = await validator().validate_candidate(candidate)
    board = result.as_company_board()

    assert board.ats_platform == "greenhouse"
    assert board.board_identifier == "acme"
    assert board.board_url == candidate.candidate_url
    assert board.board_status is BoardStatus.ACTIVE
    assert board.company_name == "Acme"
    assert board.first_discovered_at == discovered_at
    assert board.last_validated_at == result.validated_at
    assert board.consecutive_failures == 0
    assert board.metadata["provenance"] == [{"discovery_source": "wayback"}]
    assert board.metadata["job_count"] == 1
    assert board.metadata["validation_endpoint"] == endpoint


@respx.mock
async def test_temporary_failure_conversion_tracks_failure_counter() -> None:
    candidate = make_candidate()
    endpoint = BoardValidator.build_validation_url(candidate)
    respx.get(endpoint).mock(return_value=httpx.Response(503))

    result = await validator().validate_candidate(candidate)
    board = result.as_company_board()

    assert board.board_status is BoardStatus.TEMPORARILY_UNAVAILABLE
    assert board.consecutive_failures == 1


def test_validation_url_quotes_identifiers() -> None:
    candidate = CandidateBoard(
        ats_platform="lever",
        board_identifier="a b/c",
        candidate_url="https://jobs.lever.co/a%20b%2Fc",
        discovery_source="unit_test",
    )

    assert (
        BoardValidator.build_validation_url(candidate)
        == "https://api.lever.co/v0/postings/a%20b%2Fc?mode=json"
    )


@pytest.mark.parametrize(
    "platform, identifier, active_payload, empty_payload, expected_jobs, expected_name",
    [
        (
            "workable",
            "huggingface",
            {"name": "Hugging Face", "jobs": [{"id": 1}, {"id": 2}]},
            {"name": "Hugging Face", "jobs": []},
            2,
            "Hugging Face",
        ),
        (
            "smartrecruiters",
            "BoschGroup",
            {
                "totalFound": 5122,
                "content": [
                    {"id": "1", "company": {"identifier": "BoschGroup", "name": "Bosch Group"}}
                ],
            },
            {"totalFound": 0, "content": []},
            5122,
            "Bosch Group",
        ),
        (
            "rippling",
            "rippling",
            {"items": [{"id": "1"}], "totalItems": 42, "totalPages": 3},
            {"items": [], "totalItems": 0, "totalPages": 0},
            42,
            None,
        ),
        (
            "recruitee",
            "bunq",
            {"offers": [{"id": 1, "company_name": "bunq"}]},
            {"offers": []},
            1,
            "bunq",
        ),
    ],
)
@respx.mock
async def test_phase3_platforms_validate_active_empty_and_preserve_case(
    platform: str,
    identifier: str,
    active_payload: object,
    empty_payload: object,
    expected_jobs: int,
    expected_name: str | None,
) -> None:
    candidate = make_candidate(platform, identifier)
    endpoint = BoardValidator.build_validation_url(candidate)
    if platform == "smartrecruiters":
        assert "/companies/BoschGroup/postings" in endpoint

    respx.get(endpoint).mock(return_value=httpx.Response(200, json=active_payload))
    active_result = await validator().validate_candidate(candidate)
    assert active_result.board_status is BoardStatus.ACTIVE
    assert active_result.job_count == expected_jobs
    assert active_result.company_name == expected_name
    assert active_result.board_identifier == identifier

    respx.get(endpoint).mock(return_value=httpx.Response(200, json=empty_payload))
    empty_result = await validator().validate_candidate(candidate)
    assert empty_result.board_status is BoardStatus.EMPTY
    assert empty_result.job_count == 0


@respx.mock
async def test_eu_fallback_and_indian_ats_validation() -> None:
    gh_cand = make_candidate("greenhouse", "alan-eu")
    respx.get("https://boards-api.greenhouse.io/v1/boards/alan-eu/jobs?content=true").mock(
        return_value=httpx.Response(404)
    )
    respx.get("https://boards-api.eu.greenhouse.io/v1/boards/alan-eu/jobs?content=true").mock(
        return_value=httpx.Response(200, json={"jobs": [{"id": 1}]})
    )
    gh_res = await validator().validate_candidate(gh_cand)
    assert gh_res.board_status is BoardStatus.ACTIVE
    assert gh_res.metadata["region"] == "eu"
    assert gh_res.metadata["api_base_url"] == "https://boards-api.eu.greenhouse.io"

    zr_cand = CandidateBoard(
        ats_platform="zohorecruit",
        board_identifier="cheq",
        candidate_url="https://cheq.zohorecruit.in/jobs/Careers",
        discovery_source="unit_test",
    )
    respx.get("https://cheq.zohorecruit.in/jobs/Careers").mock(
        return_value=httpx.Response(
            200,
            text='<input id="jobs" value=\'[{"id":"1","Posting_Title":"SDE"}]\' />',
        )
    )
    zr_res = await validator().validate_candidate(zr_cand)
    assert zr_res.board_status is BoardStatus.ACTIVE
    assert zr_res.job_count == 1

    kk_cand = CandidateBoard(
        ats_platform="keka",
        board_identifier="wishlink",
        candidate_url="https://wishlink.keka.com/careers",
        discovery_source="unit_test",
    )
    respx.get("https://wishlink.keka.com/careers").mock(
        return_value=httpx.Response(
            200,
            text="embedjobs/default/active/11111111-2222-3333-4444-555555555555",
        )
    )
    respx.get(
        "https://wishlink.keka.com/careers/api/embedjobs/default/active/11111111-2222-3333-4444-555555555555"
    ).mock(return_value=httpx.Response(200, json=[]))
    kk_res = await validator().validate_candidate(kk_cand)
    assert kk_res.board_status is BoardStatus.EMPTY
    assert kk_res.metadata["company_uuid"] == "11111111-2222-3333-4444-555555555555"
