from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import respx

from openhire.discovery import (
    CandidateClassification,
    SearchProvider,
    candidate_board_from_url,
    classify_candidate_url,
    deduplicate_candidates,
)
from openhire.harvesting import (
    github_seed_sources_from_settings,
    harvest_all,
    harvest_common_crawl,
    harvest_github_seeds,
    harvest_search_provider,
    harvest_wayback,
    load_settings,
)
from openhire.models import CandidateBoard

UTC = timezone.utc
CC_COLLINFO = "https://cc.test/collinfo.json"
CC_INDEX = "https://cc.test/CC-TEST-index"
WAYBACK_CDX = "https://wb.test/cdx"


def cc_record(url: str, timestamp: str = "20260101000000") -> dict[str, str]:
    return {
        "url": url,
        "timestamp": timestamp,
        "status": "200",
    }


def make_candidate(
    identifier: str,
    *,
    platform: str = "lever",
    source: str = "common_crawl",
    source_timestamp: datetime | None = None,
    discovered_at: datetime | None = None,
    metadata: dict | None = None,
) -> CandidateBoard:
    return CandidateBoard(
        ats_platform=platform,
        board_identifier=identifier,
        candidate_url=f"https://jobs.lever.co/{identifier}",
        discovery_source=source,
        source_url=f"https://jobs.lever.co/{identifier}",
        source_timestamp=source_timestamp,
        discovered_at=discovered_at,
        metadata=metadata or {},
    )


# ----------------------------------------------------------------------
# URL normalization and classification
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, classification, platform, identifier, job_identifier",
    [
        (
            "https://jobs.lever.co/acme",
            CandidateClassification.COMPANY_BOARD,
            "lever",
            "acme",
            None,
        ),
        (
            "https://jobs.lever.co/acme/1234-5678",
            CandidateClassification.INDIVIDUAL_JOB,
            "lever",
            "acme",
            "1234-5678",
        ),
        (
            "https://jobs.lever.co/acme/1234/apply?utm_source=x",
            CandidateClassification.INDIVIDUAL_JOB,
            "lever",
            "acme",
            "1234",
        ),
        (
            "https://boards.greenhouse.io/acme",
            CandidateClassification.COMPANY_BOARD,
            "greenhouse",
            "acme",
            None,
        ),
        (
            "https://boards.greenhouse.io/acme/jobs/567?gh_src=abc",
            CandidateClassification.INDIVIDUAL_JOB,
            "greenhouse",
            "acme",
            "567",
        ),
        (
            "https://job-boards.greenhouse.io/acme/jobs/567",
            CandidateClassification.INDIVIDUAL_JOB,
            "greenhouse",
            "acme",
            "567",
        ),
        (
            "https://boards.greenhouse.io/embed/job_board?for=acme",
            CandidateClassification.COMPANY_BOARD,
            "greenhouse",
            "acme",
            None,
        ),
        (
            "https://boards.greenhouse.io/embed/job_app?for=acme&token=567",
            CandidateClassification.INDIVIDUAL_JOB,
            "greenhouse",
            "acme",
            "567",
        ),
        (
            "https://jobs.ashbyhq.com/acme",
            CandidateClassification.COMPANY_BOARD,
            "ashby",
            "acme",
            None,
        ),
        (
            "https://jobs.ashbyhq.com/acme/abc-123/application",
            CandidateClassification.INDIVIDUAL_JOB,
            "ashby",
            "acme",
            "abc-123",
        ),
        (
            "https://example.com/careers",
            CandidateClassification.CAREERS_LANDING,
            None,
            None,
            None,
        ),
        (
            "https://example.com/about",
            CandidateClassification.UNSUPPORTED,
            None,
            None,
            None,
        ),
        ("", CandidateClassification.INVALID, None, None, None),
        (
            "ftp://jobs.lever.co/acme",
            CandidateClassification.INVALID,
            None,
            None,
            None,
        ),
        (
            "https://user:pass@jobs.lever.co/acme",
            CandidateClassification.INVALID,
            None,
            None,
            None,
        ),
        (
            "https://jobs.lever.co/%2e%2e",
            CandidateClassification.INVALID,
            None,
            None,
            None,
        ),
    ],
)
def test_url_classification(
    url: str,
    classification: CandidateClassification,
    platform: str | None,
    identifier: str | None,
    job_identifier: str | None,
) -> None:
    info = classify_candidate_url(url)

    assert info.classification is classification
    assert info.ats_platform == platform
    assert info.board_identifier == identifier
    assert info.job_identifier == job_identifier


@respx.mock
async def test_wayback_persists_resumekey_and_github_parses_csv_and_markdown(tmp_path: Path) -> None:
    from openhire.harvesting import _extract_seed_urls

    requested_resume_keys: list[str | None] = []

    def wb_handler(request: httpx.Request) -> httpx.Response:
        rk = request.url.params.get("resumeKey")
        requested_resume_keys.append(rk)
        if rk is None:
            return httpx.Response(
                200,
                json=[
                    ["timestamp", "original", "statuscode"],
                    ["20260101000000", "https://vyaparapp.keka.com/careers", "200"],
                    ["RESUME_PAGE_2"],
                ],
            )
        return httpx.Response(
            200,
            json=[
                ["timestamp", "original", "statuscode"],
                ["20260201000000", "https://wishlink.keka.com/careers", "200"],
            ],
        )

    respx.get(WAYBACK_CDX).mock(side_effect=wb_handler)

    res1 = await harvest_wayback(
        platforms=("keka",),
        cdx_url=WAYBACK_CDX,
        max_pages=1,
        max_records_per_pattern=10,
        page_size=10,
        request_delay_seconds=0.0,
        max_retries=0,
    )
    assert res1.next_resume_keys.get("*.keka.com/careers*") == "RESUME_PAGE_2"

    res2 = await harvest_wayback(
        platforms=("keka",),
        cdx_url=WAYBACK_CDX,
        max_pages=1,
        max_records_per_pattern=10,
        page_size=10,
        initial_resume_keys=res1.next_resume_keys,
        request_delay_seconds=0.0,
        max_retries=0,
    )
    assert requested_resume_keys == [None, "RESUME_PAGE_2"]
    assert {c.board_identifier for c in res2.candidates} == {"wishlink"}
    assert "*.keka.com/careers*" not in res2.next_resume_keys

    earlybird_csv = "\n".join(
        [
            "# comment header",
            "source,token,domain,company",
            "keka,20microns,20microns.com,20 Microns",
            "zoho,addwebsolution.zohorecruit.in,,AddWeb",
            "workday,adobe.wd5.external,adobe.com,Adobe",
        ]
    )
    csv_urls = _extract_seed_urls(earlybird_csv, None, source_location="seed-boards.csv")
    assert ("https://20microns.keka.com/careers", False) in csv_urls
    assert ("https://addwebsolution.zohorecruit.in/jobs/Careers", False) in csv_urls

    md_text = "| [Sarvam](https://jobs.ashbyhq.com/sarvam) | `https://startup.jobs/feeds/jobs?role=engineering` |"
    md_urls = _extract_seed_urls(md_text, None, source_location="README.md")
    assert ("https://jobs.ashbyhq.com/sarvam", False) in md_urls
    assert ("https://startup.jobs/feeds/jobs?role=engineering", False) in md_urls

    info = classify_candidate_url("https://startup.jobs/feeds/jobs?role=engineering")
    assert info.classification is CandidateClassification.COMPANY_BOARD
    assert info.ats_platform == "startup_jobs"
    assert info.board_identifier == "engineering"


def test_board_urls_are_canonicalized_without_query_parameters() -> None:
    info = classify_candidate_url(
        "https://jobs.lever.co/acme?utm_source=newsletter&team=eng"
    )

    assert info.classification is CandidateClassification.COMPANY_BOARD
    assert info.normalized_url == "https://jobs.lever.co/acme"
    assert info.board_url == "https://jobs.lever.co/acme"


def test_individual_job_urls_reveal_the_board_but_not_the_last_segment() -> None:
    info = classify_candidate_url("https://jobs.lever.co/acme/1234-5678")

    assert info.classification is CandidateClassification.INDIVIDUAL_JOB
    assert info.board_identifier == "acme"
    assert info.job_identifier == "1234-5678"
    assert info.board_url == "https://jobs.lever.co/acme"

    # "apply" is a structural suffix, not a company identifier.
    unsupported = classify_candidate_url("https://jobs.lever.co/acme/apply")
    assert unsupported.classification is CandidateClassification.UNSUPPORTED
    assert unsupported.board_identifier == "acme"
    assert unsupported.job_identifier is None


def test_candidate_board_from_url_only_returns_supported_boards() -> None:
    candidate = candidate_board_from_url(
        "https://boards.greenhouse.io/acme/jobs/567?gh_src=abc",
        discovery_source="test",
    )
    assert candidate is not None
    assert candidate.ats_platform == "greenhouse"
    assert candidate.board_identifier == "acme"
    assert candidate.candidate_url == "https://boards.greenhouse.io/acme"
    assert candidate.source_url.endswith("jobs/567?gh_src=abc")

    assert (
        candidate_board_from_url(
            "https://example.com/careers", discovery_source="test"
        )
        is None
    )
    assert (
        candidate_board_from_url(
            "https://jobs.lever.co/acme/apply", discovery_source="test"
        )
        is None
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://jobs.ashbyhq.com/$10.2K",
        "https://jobs.ashbyhq.com/*",
        "https://jobs.ashbyhq.com/...",
        "https://job-boards.greenhouse.io/.sitemap.xml",
        "https://job-boards.greenhouse.io/sitemap.xml",
        "https://jobs.lever.co/${company}",
        "https://jobs.ashbyhq.com/%2410.2K",
        "https://jobs.lever.co/%24%7Bcompany%7D",
        "https://jobs.lever.co/11%3A11Media/73a71012-899a-4efc-853a-8e2e72479b53",
        "https://jobs.lever.co/11:11Media",
        "https://job-boards.greenhouse.io/1pyra)mid_health&care/jobs/5425795008",
        "https://jobs.ashbyhq.com/%E2%80%9C-concat",
        "https://jobs.ashbyhq.com/foo..bar",
    ],
)
def test_wayback_and_common_crawl_artifacts_are_rejected_before_validation(
    url: str,
) -> None:
    info = classify_candidate_url(url)

    assert info.classification is CandidateClassification.INVALID
    assert info.board_identifier is None
    assert candidate_board_from_url(url, discovery_source="test") is None


def test_is_valid_board_identifier_rejects_noise() -> None:
    from openhire.discovery import is_valid_board_identifier

    assert is_valid_board_identifier("acme") is True
    assert is_valid_board_identifier("1840&Company") is True
    assert is_valid_board_identifier("abaka.ai") is True
    for bad in ("$10.2K", "*", "...", ".sitemap.xml", "${company}", "11:11Media", "1pyra)mid_health&care"):
        assert is_valid_board_identifier(bad) is False


@pytest.mark.parametrize(
    ("url", "identifier"),
    [
        ("https://jobs.ashbyhq.com/0g", "0g"),
        ("https://jobs.lever.co/100ms", "100ms"),
        ("https://jobs.ashbyhq.com/abaka.ai", "abaka.ai"),
        ("https://jobs.lever.co/1840%26Company", "1840&Company"),
        ("https://boards.greenhouse.io/my-company_1", "my-company_1"),
    ],
)
def test_realistic_company_slugs_still_classify_as_company_boards(
    url: str, identifier: str
) -> None:
    info = classify_candidate_url(url)

    assert info.classification is CandidateClassification.COMPANY_BOARD
    assert info.board_identifier == identifier


def test_deduplication_merges_provenance_and_keeps_most_recent_capture() -> None:
    older = make_candidate(
        "acme",
        source="common_crawl",
        source_timestamp=datetime(2024, 1, 1, tzinfo=UTC),
        discovered_at=datetime(2024, 1, 2, tzinfo=UTC),
        metadata={"common_crawl_collection": "CC-OLD"},
    )
    newer = make_candidate(
        "acme",
        source="wayback",
        source_timestamp=datetime(2025, 6, 1, tzinfo=UTC),
        discovered_at=datetime(2024, 6, 1, tzinfo=UTC),
        metadata={"wayback_timestamp": "20250601000000"},
    )
    duplicate = make_candidate(
        "acme",
        source="wayback",
        source_timestamp=datetime(2025, 6, 1, tzinfo=UTC),
        discovered_at=datetime(2024, 6, 1, tzinfo=UTC),
        metadata={"wayback_timestamp": "20250601000000"},
    )

    deduplicated = deduplicate_candidates([older, newer, duplicate])

    assert len(deduplicated) == 1
    board = deduplicated[0]
    assert board.ats_platform == "lever"
    assert board.board_identifier == "acme"
    # The most recent capture becomes the primary source record.
    assert board.discovery_source == "wayback"
    assert board.source_timestamp == datetime(2025, 6, 1, tzinfo=UTC)
    # The earliest discovery timestamp is preserved.
    assert board.discovered_at == datetime(2024, 1, 2, tzinfo=UTC)

    assert board.metadata["common_crawl_collection"] == "CC-OLD"
    assert board.metadata["wayback_timestamp"] == "20250601000000"

    provenance = board.metadata["provenance"]
    assert len(provenance) == 2
    assert {entry["discovery_source"] for entry in provenance} == {
        "common_crawl",
        "wayback",
    }


# ----------------------------------------------------------------------
# Common Crawl
# ----------------------------------------------------------------------


@respx.mock
async def test_common_crawl_harvests_and_deduplicates_board_urls() -> None:
    records = [
        cc_record("https://jobs.lever.co/acme", "20260101000000"),
        cc_record("https://jobs.lever.co/acme/job-1", "20260102000000"),
        cc_record("https://jobs.lever.co/other", "20260103000000"),
        cc_record("https://example.com/not-an-ats", "20260104000000"),
    ]
    respx.get(CC_COLLINFO).mock(
        return_value=httpx.Response(
            200,
            json=[{"id": "CC-TEST", "cdx-api": CC_INDEX}],
        )
    )
    index_route = respx.get(CC_INDEX).mock(
        return_value=httpx.Response(
            200, text="\n".join(json.dumps(record) for record in records)
        )
    )

    result = await harvest_common_crawl(
        platforms=("lever",),
        collinfo_url=CC_COLLINFO,
        max_collections=1,
        max_records_per_pattern=10,
        max_pages=1,
        request_delay_seconds=0,
        timeout=5,
        max_retries=0,
    )

    assert result.error is None
    assert result.pages_fetched == 1
    assert result.records_seen == 4
    identifiers = {candidate.board_identifier for candidate in result.candidates}
    assert identifiers == {"acme", "other"}

    acme = next(
        candidate
        for candidate in result.candidates
        if candidate.board_identifier == "acme"
    )
    assert acme.discovery_source == "common_crawl"
    assert acme.source_timestamp == datetime(2026, 1, 2, tzinfo=UTC)
    assert acme.metadata["common_crawl_collection"] == "CC-TEST"
    assert len(acme.metadata["provenance"]) == 2

    request = index_route.calls[0].request
    assert request.url.params["url"] == "jobs.lever.co/*"
    assert request.url.params["output"] == "json"
    assert request.url.params["collapse"] == "urlkey"
    assert request.url.params["filter"] == "status:200"


@respx.mock
async def test_common_crawl_filters_invalid_slugs_before_creating_candidates() -> None:
    records = [
        cc_record("https://jobs.lever.co/$10.2K"),
        cc_record("https://jobs.lever.co/*"),
        cc_record("https://jobs.lever.co/..."),
        cc_record("https://job-boards.greenhouse.io/.sitemap.xml"),
        cc_record("https://jobs.ashbyhq.com/${company}"),
        cc_record("https://jobs.lever.co/acme"),
    ]
    respx.get(CC_COLLINFO).mock(
        return_value=httpx.Response(
            200,
            json=[{"id": "CC-TEST", "cdx-api": CC_INDEX}],
        )
    )
    respx.get(CC_INDEX).mock(
        return_value=httpx.Response(
            200, text="\n".join(json.dumps(record) for record in records)
        )
    )

    result = await harvest_common_crawl(
        platforms=("lever",),
        collinfo_url=CC_COLLINFO,
        max_collections=1,
        max_records_per_pattern=20,
        max_pages=1,
        request_delay_seconds=0,
        timeout=5,
        max_retries=0,
    )

    assert result.error is None
    assert result.records_seen == len(records)
    identifiers = {candidate.board_identifier for candidate in result.candidates}
    assert identifiers == {"acme"}


@respx.mock
async def test_common_crawl_stops_at_the_configured_record_limit() -> None:
    records = [
        cc_record(f"https://jobs.lever.co/company-{index}")
        for index in range(5)
    ]
    respx.get(CC_COLLINFO).mock(
        return_value=httpx.Response(
            200,
            json=[{"id": "CC-TEST", "cdx-api": CC_INDEX}],
        )
    )
    respx.get(CC_INDEX).mock(
        return_value=httpx.Response(
            200, text="\n".join(json.dumps(record) for record in records)
        )
    )

    result = await harvest_common_crawl(
        platforms=("lever",),
        collinfo_url=CC_COLLINFO,
        max_records_per_pattern=2,
        max_pages=1,
        request_delay_seconds=0,
        timeout=5,
        max_retries=0,
    )

    assert result.records_seen == 2
    assert result.candidate_count == 2


@respx.mock
async def test_common_crawl_failure_is_isolated() -> None:
    respx.get(CC_COLLINFO).mock(return_value=httpx.Response(503))

    result = await harvest_common_crawl(
        platforms=("lever",),
        collinfo_url=CC_COLLINFO,
        max_retries=0,
        request_delay_seconds=0,
        timeout=5,
    )

    assert result.candidate_count == 0
    assert result.error is not None
    assert "collinfo fetch failed" in result.error


@respx.mock
async def test_common_crawl_query_failure_is_recorded_without_stopping() -> None:
    respx.get(CC_COLLINFO).mock(
        return_value=httpx.Response(
            200,
            json=[{"id": "CC-TEST", "cdx-api": CC_INDEX}],
        )
    )
    respx.get(CC_INDEX).mock(return_value=httpx.Response(500))

    result = await harvest_common_crawl(
        platforms=("lever",),
        collinfo_url=CC_COLLINFO,
        max_retries=0,
        request_delay_seconds=0,
        timeout=5,
    )

    assert result.candidate_count == 0
    assert result.error is not None
    assert "CC-TEST" in result.error


# ----------------------------------------------------------------------
# Wayback
# ----------------------------------------------------------------------


@respx.mock
async def test_wayback_uses_resume_key_and_retains_latest_timestamp() -> None:
    requested_resume_keys: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        resume_key = request.url.params.get("resumeKey")
        requested_resume_keys.append(resume_key)
        if resume_key:
            return httpx.Response(
                200,
                json=[
                    ["timestamp", "original", "statuscode"],
                    [
                        "20250601000000",
                        "https://jobs.lever.co/other",
                        "200",
                    ],
                ],
            )
        return httpx.Response(
            200,
            json=[
                ["timestamp", "original", "statuscode"],
                ["20240101000000", "https://jobs.lever.co/acme", "200"],
                [
                    "20250101000000",
                    "https://jobs.lever.co/acme/job-1",
                    "200",
                ],
                [],
                ["RESUME-KEY"],
            ],
        )

    respx.get(WAYBACK_CDX).mock(side_effect=handler)

    result = await harvest_wayback(
        platforms=("lever",),
        cdx_url=WAYBACK_CDX,
        max_records_per_pattern=10,
        max_pages=3,
        page_size=2,
        request_delay_seconds=0,
        timeout=5,
        max_retries=0,
    )

    assert result.error is None
    assert result.pages_fetched == 2
    assert result.records_seen == 3
    assert requested_resume_keys == [None, "RESUME-KEY"]

    identifiers = {candidate.board_identifier for candidate in result.candidates}
    assert identifiers == {"acme", "other"}

    acme = next(
        candidate
        for candidate in result.candidates
        if candidate.board_identifier == "acme"
    )
    assert acme.source_timestamp == datetime(2025, 1, 1, tzinfo=UTC)
    assert len(acme.metadata["provenance"]) == 2


@respx.mock
async def test_wayback_failure_is_isolated() -> None:
    respx.get(WAYBACK_CDX).mock(return_value=httpx.Response(503))

    result = await harvest_wayback(
        platforms=("lever",),
        cdx_url=WAYBACK_CDX,
        max_records_per_pattern=5,
        max_pages=1,
        page_size=5,
        request_delay_seconds=0,
        timeout=5,
        max_retries=0,
    )

    assert result.candidate_count == 0
    assert result.error is not None


# ----------------------------------------------------------------------
# GitHub seeds
# ----------------------------------------------------------------------


async def test_github_local_seed_import_records_license_and_provenance(
    tmp_path: Path,
) -> None:
    seed_file = tmp_path / "seeds.txt"
    seed_file.write_text(
        "\n".join(
            [
                "# public seed list",
                "https://boards.greenhouse.io/acme",
                "ashbyco",
            ]
        ),
        encoding="utf-8",
    )

    result = await harvest_github_seeds(
        [
            {
                "path": str(seed_file),
                "ats_platform": "ashby",
                "repository_url": "https://github.com/acme/seeds",
                "license": "MIT",
                "collection_date": "2026-01-02",
            }
        ],
        timeout=5,
        max_retries=0,
    )

    assert result.error is None
    assert result.records_seen == 2
    candidates = {
        (candidate.ats_platform, candidate.board_identifier): candidate
        for candidate in result.candidates
    }
    assert set(candidates) == {("greenhouse", "acme"), ("ashby", "ashbyco")}

    greenhouse = candidates[("greenhouse", "acme")]
    assert greenhouse.metadata["repository_url"] == "https://github.com/acme/seeds"
    assert greenhouse.metadata["license"] == "MIT"
    assert greenhouse.metadata["collection_date"].startswith("2026-01-02")
    # The Ashby hint only applies to the bare slug, not the explicit URL.
    assert "ats_platform_hint" not in greenhouse.metadata

    ashby = candidates[("ashby", "ashbyco")]
    assert ashby.metadata["ats_platform_hint"] == "ashby"
    assert ashby.candidate_url == "https://jobs.ashbyhq.com/ashbyco"


@respx.mock
async def test_github_remote_seed_and_failed_seed_are_isolated(
    tmp_path: Path,
) -> None:
    raw_url = "https://raw.githubusercontent.com/acme/list/main/lever.txt"
    respx.get(raw_url).mock(
        return_value=httpx.Response(200, text="https://jobs.lever.co/remote\n")
    )

    result = await harvest_github_seeds(
        [
            {"raw_url": raw_url, "license": "Apache-2.0"},
            {"path": str(tmp_path / "missing.txt")},
        ],
        timeout=5,
        max_retries=0,
    )

    assert result.candidate_count == 1
    assert result.error is not None
    assert "missing.txt" in result.error

    candidate = result.candidates[0]
    assert candidate.board_identifier == "remote"
    assert candidate.metadata["repository_url"] == "https://github.com/acme/list"
    assert candidate.metadata["license"] == "Apache-2.0"


def test_github_settings_extract_seed_specs() -> None:
    settings = {
        "discovery": {
            "github": {
                "seed_repositories": ["https://example.com/raw/list.txt"],
                "seed_files": [
                    {"source": "seeds/lever.txt", "license": "MIT"}
                ],
                "seed_sources": [
                    {"source": "skipped.txt", "enabled": False}
                ],
            }
        }
    }

    sources = github_seed_sources_from_settings(settings)

    assert {"source": "https://example.com/raw/list.txt"} in sources
    assert {"source": "seeds/lever.txt", "license": "MIT"} in sources
    assert all(source.get("source") != "skipped.txt" for source in sources)


def test_load_settings_reads_yaml(tmp_path: Path) -> None:
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        "discovery:\n  github:\n    seed_files: []\n", encoding="utf-8"
    )

    loaded = load_settings(settings_path)

    assert loaded["discovery"]["github"]["seed_files"] == []


# ----------------------------------------------------------------------
# Search provider and independent source orchestration
# ----------------------------------------------------------------------


class BrokenSearchProvider(SearchProvider):
    name = "broken"

    async def search(self, query: str, *, limit: int = 10) -> list[str]:
        raise RuntimeError("provider blocked")


class FakeSearchProvider(SearchProvider):
    name = "fake"

    async def search(self, query: str, *, limit: int = 10) -> list[str]:
        return ["https://jobs.lever.co/acme/job-1", "https://example.com/x"][
            :limit
        ]


async def test_search_provider_fails_gracefully() -> None:
    result = await harvest_search_provider(
        BrokenSearchProvider(), ["site:jobs.lever.co engineer"]
    )

    assert result.candidate_count == 0
    assert result.error is not None
    assert "provider blocked" in result.error


async def test_search_provider_candidates_are_classified() -> None:
    result = await harvest_search_provider(
        FakeSearchProvider(), ["site:jobs.lever.co engineer"]
    )

    assert result.error is None
    assert result.records_seen == 2
    assert result.candidate_count == 1
    candidate = result.candidates[0]
    assert candidate.ats_platform == "lever"
    assert candidate.board_identifier == "acme"
    assert candidate.metadata["search_provider"] == "fake"


@respx.mock
async def test_harvest_all_keeps_sources_independent(tmp_path: Path) -> None:
    respx.get("https://index.commoncrawl.org/collinfo.json").mock(
        return_value=httpx.Response(503)
    )
    respx.get("https://web.archive.org/cdx/search/cdx").mock(
        return_value=httpx.Response(
            200,
            json=[
                ["timestamp", "original", "statuscode"],
                ["20260101000000", "https://jobs.lever.co/waybackco", "200"],
            ],
        )
    )
    seed_file = tmp_path / "seeds.txt"
    seed_file.write_text(
        "https://jobs.lever.co/githubco\n", encoding="utf-8"
    )

    report = await harvest_all(
        platforms=("lever",),
        sources=("common_crawl", "wayback", "github"),
        settings={},
        github_seed_sources=[str(seed_file)],
        common_crawl_max_records=5,
        common_crawl_max_pages=1,
        wayback_max_records=5,
        wayback_max_pages=1,
        wayback_page_size=5,
        request_delay_seconds=0,
        timeout=5,
        max_retries=0,
    )

    assert [result.source_name for result in report.source_results] == [
        "common_crawl",
        "github",
        "wayback",
    ]
    assert "common_crawl" in report.errors
    assert report.candidates_by_source["github"] == 1
    assert report.candidates_by_source["wayback"] == 1
    assert {
        candidate.board_identifier for candidate in report.candidates
    } == {"githubco", "waybackco"}

# ----------------------------------------------------------------------
# Default configuration & self-contained seed file verification
# ----------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_configured_settings_preserve_schema_and_seed_metadata() -> None:
    settings = load_settings(REPO_ROOT / "config" / "settings.yaml")

    assert settings["matching"]["minimum_export_category"] == "possible_match"
    assert settings["database"]["path"] == "data/openhire.db"
    assert settings["export"]["output_dir"] == "output"
    for spec in github_seed_sources_from_settings(settings):
        assert spec.get("source") or spec.get("raw_url") or spec.get("path")
        assert "license" in spec


@respx.mock
async def test_github_json_seed_formats_parse_cleanly(tmp_path: Path) -> None:
    # 1. JSON array of bare strings with ats_platform hint
    arr_strings_url = "https://raw.githubusercontent.com/acme/seeds/main/gh.json"
    respx.get(arr_strings_url).mock(
        return_value=httpx.Response(200, json=["stripe", "airbnb", "https://jobs.lever.co/cred"])
    )

    # 2. JSON array of objects with slug/token/board_token/board_identifier/url/board_url
    arr_objects_file = tmp_path / "objects.json"
    arr_objects_file.write_text(
        json.dumps(
            [
                {"slug": "dataco", "ats_platform": "greenhouse"},
                {"token": "ashco", "platform": "ashby"},
                {"board_token": "levco", "ats": "lever"},
                {"board_identifier": "payco", "ats_platform": "lever"},
                {"url": "https://boards.greenhouse.io/urlco"},
                {"board_url": "https://jobs.ashbyhq.com/boardurlco"},
            ]
        ),
        encoding="utf-8",
    )

    # 3. JSON dict mapping ATS names to arrays of slugs/URLs
    dict_file = tmp_path / "by_ats.json"
    dict_file.write_text(
        json.dumps(
            {
                "greenhouse": ["postman", "https://boards.greenhouse.io/gitlab"],
                "lever": ["meesho"],
                "ashby": ["supabase"],
            }
        ),
        encoding="utf-8",
    )

    result = await harvest_github_seeds(
        [
            {"raw_url": arr_strings_url, "ats_platform": "greenhouse", "license": "MIT"},
            {"path": str(arr_objects_file), "license": "MIT"},
            {"path": str(dict_file), "license": "MIT"},
        ],
        timeout=5,
        max_retries=0,
    )

    assert result.error is None
    got = {(c.ats_platform, c.board_identifier) for c in result.candidates}
    expected = {
        ("greenhouse", "stripe"),
        ("greenhouse", "airbnb"),
        ("lever", "cred"),
        ("greenhouse", "dataco"),
        ("ashby", "ashco"),
        ("lever", "levco"),
        ("lever", "payco"),
        ("greenhouse", "urlco"),
        ("ashby", "boardurlco"),
        ("greenhouse", "postman"),
        ("greenhouse", "gitlab"),
        ("lever", "meesho"),
        ("ashby", "supabase"),
    }
    assert expected <= got


async def test_fixture_seed_file_parses_offline(tmp_path: Path) -> None:
    seed_file = tmp_path / "ats_seeds.txt"
    seed_lines = [
        "# comment line",
        "https://jobs.lever.co/acme-lever",
        "https://boards.greenhouse.io/acme-gh",
        "https://jobs.ashbyhq.com/acme-ashby",
    ]
    seed_file.write_text("\n".join(seed_lines) + "\n", encoding="utf-8")

    result = await harvest_github_seeds(
        [{"source": str(seed_file)}], timeout=5, max_retries=0
    )

    assert result.error is None
    assert result.records_seen == 3
    assert result.candidate_count == 3
    assert {c.ats_platform for c in result.candidates} == {
        "lever",
        "greenhouse",
        "ashby",
    }
    assert all(c.discovery_source == "github" for c in result.candidates)
    assert all(
        c.metadata.get("seed_source") == str(seed_file) for c in result.candidates
    )


def test_select_prefix_buckets_rotates_alphabet_and_skips_numeric_by_default() -> None:
    from openhire.harvesting import select_prefix_buckets

    seen: list[str] = []
    cursor = 0
    for _ in range(4):
        buckets, cursor = select_prefix_buckets(prefixes_per_run=7, cursor=cursor)
        assert not any(b.isdigit() for b in buckets)
        seen.extend(buckets)

    assert cursor == 0
    assert len(seen) == 26
    assert set(seen) == set("abcdefghijklmnopqrstuvwxyz")

    with_digits, _ = select_prefix_buckets(
        include_numeric=True, prefixes_per_run=None
    )
    assert "0" in with_digits and "9" in with_digits


@respx.mock
async def test_prefix_bucketed_harvesting_queries_multiple_letters_and_skips_lever_in_cc(
    tmp_path: Path,
) -> None:
    cc_urls: list[str] = []
    wb_urls: list[str] = []

    respx.get("https://index.commoncrawl.org/collinfo.json").mock(
        return_value=httpx.Response(
            200, json=[{"id": "CC-TEST", "cdx-api": CC_INDEX}]
        )
    )

    def cc_handler(request: httpx.Request) -> httpx.Response:
        pattern = request.url.params.get("url", "")
        cc_urls.append(pattern)
        slug = pattern.split("/", 1)[1].rstrip("*") + "corp"
        host = pattern.split("/", 1)[0]
        return httpx.Response(
            200,
            text=json.dumps(cc_record(f"https://{host}/{slug}", "20260101000000")),
        )

    def wb_handler(request: httpx.Request) -> httpx.Response:
        pattern = request.url.params.get("url", "")
        wb_urls.append(pattern)
        slug = pattern.split("/", 1)[1].rstrip("*") + "wb"
        host = pattern.split("/", 1)[0]
        return httpx.Response(
            200,
            json=[
                ["timestamp", "original", "statuscode"],
                ["20260101000000", f"https://{host}/{slug}", "200"],
            ],
        )

    respx.get(CC_INDEX).mock(side_effect=cc_handler)
    respx.get("https://web.archive.org/cdx/search/cdx").mock(side_effect=wb_handler)

    seed_file = tmp_path / "seeds.txt"
    seed_file.write_text("https://jobs.lever.co/seedlever\n", encoding="utf-8")

    settings = load_settings(REPO_ROOT / "config" / "settings.yaml")
    report = await harvest_all(
        platforms=("lever", "greenhouse", "ashby"),
        sources=("common_crawl", "wayback", "github"),
        settings=settings,
        github_seed_sources=[str(seed_file)],
        request_delay_seconds=0.0,
        timeout=5.0,
        max_retries=0,
    )

    # Lever must be skipped in Common Crawl (no wasted retries/timeouts) while
    # remaining active in Wayback and GitHub seeds.
    assert not any("jobs.lever.co" in u for u in cc_urls)
    assert any("jobs.lever.co" in u for u in wb_urls)
    assert any(
        c.ats_platform == "lever" and c.board_identifier == "seedlever"
        for c in report.candidates
    )

    # Queries span multiple letters across the alphabet and avoid 0-9 / bare *.
    cc_prefixes = {u.split("/", 1)[1].rstrip("*") for u in cc_urls}
    wb_prefixes = {u.split("/", 1)[1].rstrip("*") for u in wb_urls}
    assert cc_prefixes == {"a", "e", "i", "m", "q", "u", "y"}
    assert wb_prefixes == {"a", "e", "i", "m", "q", "u", "y"}
    assert report.prefixes_by_source["common_crawl"] == ["a", "e", "i", "m", "q", "u", "y"]
    assert report.next_prefix_cursor["common_crawl"] == 1

    # Rotating to cursor=1 advances to new letters without repeating Wave 0.
    cc_urls.clear()
    wb_urls.clear()
    report2 = await harvest_all(
        platforms=("lever", "greenhouse", "ashby"),
        sources=("common_crawl", "wayback"),
        settings=settings,
        common_crawl_prefix_cursor=report.next_prefix_cursor["common_crawl"],
        wayback_prefix_cursor=report.next_prefix_cursor["wayback"],
        request_delay_seconds=0.0,
        timeout=5.0,
        max_retries=0,
    )
    cc_prefixes_2 = {u.split("/", 1)[1].rstrip("*") for u in cc_urls}
    assert cc_prefixes_2 == {"b", "f", "j", "n", "r", "v", "z"}
    assert report2.next_prefix_cursor["common_crawl"] == 2


@respx.mock
async def test_common_crawl_lever_only_makes_zero_requests_with_default_config() -> None:
    collinfo_route = respx.get("https://index.commoncrawl.org/collinfo.json").mock(
        return_value=httpx.Response(503)
    )
    settings = load_settings(REPO_ROOT / "config" / "settings.yaml")

    report = await harvest_all(
        platforms=("lever",),
        sources=("common_crawl",),
        settings=settings,
        request_delay_seconds=0.0,
    )

    assert collinfo_route.call_count == 0
    assert report.errors == {}
    assert report.candidate_count == 0


def test_deduplicate_candidates_merges_case_variants() -> None:
    upper = make_candidate("ElevenLabs", platform="ashby", source="github")
    lower = make_candidate("elevenlabs", platform="ashby", source="common_crawl")

    deduped = deduplicate_candidates([upper, lower])
    assert len(deduped) == 1
    assert deduped[0].board_identifier == "elevenlabs"


@pytest.mark.parametrize(
    "url, classification, platform, identifier, job_identifier",
    [
        (
            "https://apply.workable.com/huggingface/",
            CandidateClassification.COMPANY_BOARD,
            "workable",
            "huggingface",
            None,
        ),
        (
            "https://apply.workable.com/1000heads/j/060E78B054",
            CandidateClassification.INDIVIDUAL_JOB,
            "workable",
            "1000heads",
            "060E78B054",
        ),
        (
            "https://apply.workable.com/j/81B46579FE",
            CandidateClassification.UNSUPPORTED,
            "workable",
            None,
            None,
        ),
        (
            "https://jobs.smartrecruiters.com/BoschGroup",
            CandidateClassification.COMPANY_BOARD,
            "smartrecruiters",
            "BoschGroup",
            None,
        ),
        (
            "https://jobs.smartrecruiters.com/BayWaAG/743999922058228-head-of-planning",
            CandidateClassification.INDIVIDUAL_JOB,
            "smartrecruiters",
            "BayWaAG",
            "743999922058228-head-of-planning",
        ),
        (
            "https://ats.rippling.com/raptor-maps-inc/jobs",
            CandidateClassification.COMPANY_BOARD,
            "rippling",
            "raptor-maps-inc",
            None,
        ),
        (
            "https://ats.rippling.com/rippling/jobs/84d388b6-7656-434c-8862-0312eb6b97ac",
            CandidateClassification.INDIVIDUAL_JOB,
            "rippling",
            "rippling",
            "84d388b6-7656-434c-8862-0312eb6b97ac",
        ),
        (
            "https://bunq.recruitee.com/",
            CandidateClassification.COMPANY_BOARD,
            "recruitee",
            "bunq",
            None,
        ),
        (
            "https://channelengine.recruitee.com/o/backend-engineer",
            CandidateClassification.INDIVIDUAL_JOB,
            "recruitee",
            "channelengine",
            "backend-engineer",
        ),
        (
            "https://www.recruitee.com/",
            CandidateClassification.UNSUPPORTED,
            "recruitee",
            None,
            None,
        ),
    ],
)
def test_phase3_ats_url_classification(
    url: str,
    classification: CandidateClassification,
    platform: str | None,
    identifier: str | None,
    job_identifier: str | None,
) -> None:
    info = classify_candidate_url(url)

    assert info.classification is classification
    assert info.ats_platform == platform
    assert info.board_identifier == identifier
    assert info.job_identifier == job_identifier


@respx.mock
async def test_wayback_persists_resumekey_and_github_parses_csv_and_markdown(tmp_path: Path) -> None:
    from openhire.harvesting import _extract_seed_urls

    requested_resume_keys: list[str | None] = []

    def wb_handler(request: httpx.Request) -> httpx.Response:
        rk = request.url.params.get("resumeKey")
        requested_resume_keys.append(rk)
        if rk is None:
            return httpx.Response(
                200,
                json=[
                    ["timestamp", "original", "statuscode"],
                    ["20260101000000", "https://vyaparapp.keka.com/careers", "200"],
                    ["RESUME_PAGE_2"],
                ],
            )
        return httpx.Response(
            200,
            json=[
                ["timestamp", "original", "statuscode"],
                ["20260201000000", "https://wishlink.keka.com/careers", "200"],
            ],
        )

    respx.get(WAYBACK_CDX).mock(side_effect=wb_handler)

    res1 = await harvest_wayback(
        platforms=("keka",),
        cdx_url=WAYBACK_CDX,
        max_pages=1,
        max_records_per_pattern=10,
        page_size=10,
        request_delay_seconds=0.0,
        max_retries=0,
    )
    assert res1.next_resume_keys.get("*.keka.com/careers*") == "RESUME_PAGE_2"

    res2 = await harvest_wayback(
        platforms=("keka",),
        cdx_url=WAYBACK_CDX,
        max_pages=1,
        max_records_per_pattern=10,
        page_size=10,
        initial_resume_keys=res1.next_resume_keys,
        request_delay_seconds=0.0,
        max_retries=0,
    )
    assert requested_resume_keys == [None, "RESUME_PAGE_2"]
    assert {c.board_identifier for c in res2.candidates} == {"wishlink"}
    assert "*.keka.com/careers*" not in res2.next_resume_keys

    earlybird_csv = "\n".join(
        [
            "# comment header",
            "source,token,domain,company",
            "keka,20microns,20microns.com,20 Microns",
            "zoho,addwebsolution.zohorecruit.in,,AddWeb",
            "workday,adobe.wd5.external,adobe.com,Adobe",
        ]
    )
    csv_urls = _extract_seed_urls(earlybird_csv, None, source_location="seed-boards.csv")
    assert ("https://20microns.keka.com/careers", False) in csv_urls
    assert ("https://addwebsolution.zohorecruit.in/jobs/Careers", False) in csv_urls

    md_text = "| [Sarvam](https://jobs.ashbyhq.com/sarvam) | `https://startup.jobs/feeds/jobs?role=engineering` |"
    md_urls = _extract_seed_urls(md_text, None, source_location="README.md")
    assert ("https://jobs.ashbyhq.com/sarvam", False) in md_urls
    assert ("https://startup.jobs/feeds/jobs?role=engineering", False) in md_urls

    info = classify_candidate_url("https://startup.jobs/feeds/jobs?role=engineering")
    assert info.classification is CandidateClassification.COMPANY_BOARD
    assert info.ats_platform == "startup_jobs"
    assert info.board_identifier == "engineering"


def test_smartrecruiters_preserves_case_in_dedup_and_database() -> None:
    from openhire.database import Database

    sr_mixed = candidate_board_from_url(
        "https://jobs.smartrecruiters.com/BoschGroup/744000165292569-role",
        discovery_source="common_crawl",
    )
    sr_lower = candidate_board_from_url(
        "https://jobs.smartrecruiters.com/boschgroup",
        discovery_source="wayback",
    )
    assert sr_mixed is not None and sr_lower is not None

    deduped = deduplicate_candidates([sr_mixed, sr_lower])
    identifiers = {item.board_identifier for item in deduped}
    assert identifiers == {"BoschGroup", "boschgroup"}

    db = Database(":memory:")
    try:
        id_mixed = db.upsert_candidate_board(sr_mixed)
        id_lower = db.upsert_candidate_board(sr_lower)
        assert id_mixed != id_lower
        fetched = db.get_board_by_identifier("smartrecruiters", "BoschGroup")
        assert fetched is not None
        assert fetched.board_identifier == "BoschGroup"
        assert fetched.board_url == "https://jobs.smartrecruiters.com/BoschGroup"
    finally:
        db.close()


def test_expand_prefix_pattern_handles_recruitee_subdomains() -> None:
    from openhire.harvesting import _expand_prefix_pattern

    assert _expand_prefix_pattern("*.recruitee.com/*", "b") == "*.recruitee.com/*"
    assert _expand_prefix_pattern("apply.workable.com/*", "h") == "apply.workable.com/h*"


@pytest.mark.parametrize(
    ("url", "classification", "platform", "identifier", "board_url"),
    [
        (
            "https://cheq.zohorecruit.in/jobs/Careers",
            CandidateClassification.COMPANY_BOARD,
            "zohorecruit",
            "cheq",
            "https://cheq.zohorecruit.in/jobs/Careers",
        ),
        (
            "https://1ddn.zohorecruit.com/jobs/Careers/991000",
            CandidateClassification.INDIVIDUAL_JOB,
            "zohorecruit",
            "1ddn",
            "https://1ddn.zohorecruit.com/jobs/Careers",
        ),
        (
            "https://vyaparapp.keka.com/careers",
            CandidateClassification.COMPANY_BOARD,
            "keka",
            "vyaparapp",
            "https://vyaparapp.keka.com/careers",
        ),
        (
            "https://wishlink.keka.com/careers/jobdetails/1234",
            CandidateClassification.INDIVIDUAL_JOB,
            "keka",
            "wishlink",
            "https://wishlink.keka.com/careers",
        ),
        (
            "https://csdemo.keka.com/careers",
            CandidateClassification.UNSUPPORTED,
            "keka",
            None,
            None,
        ),
    ],
)
def test_indian_ats_url_classification(
    url: str,
    classification: CandidateClassification,
    platform: str,
    identifier: str | None,
    board_url: str | None,
) -> None:
    info = classify_candidate_url(url)
    assert info.classification is classification
    assert info.ats_platform == platform
    assert info.board_identifier == identifier
    assert info.board_url == board_url
