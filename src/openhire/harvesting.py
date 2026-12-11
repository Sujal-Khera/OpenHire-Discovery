"""Candidate board harvesting from Common Crawl, Wayback, and GitHub seeds.

Each source is deliberately independent: a timeout, malformed payload, rate
limit, or provider outage is recorded on that source's result and never stops
the other discovery sources. Every request is bounded by timeouts, record/page
limits, and polite inter-request delays.

Search engines are supported only through the optional ``SearchProvider``
interface in :mod:`openhire.discovery`. V1 remains fully usable without one.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import math
import os
import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import quote

import httpx
import yaml

from .discovery import (
    SUPPORTED_PLATFORMS,
    SearchProvider,
    candidate_board_from_url,
    deduplicate_candidates,
    is_valid_board_identifier,
)
from .models import CandidateBoard

UTC = timezone.utc

DEFAULT_COLLINFO_URL = "https://index.commoncrawl.org/collinfo.json"
DEFAULT_WAYBACK_CDX_URL = "https://web.archive.org/cdx/search/cdx"
DEFAULT_SETTINGS_PATH = Path("config") / "settings.yaml"

DEFAULT_LETTER_PREFIXES: tuple[str, ...] = tuple(
    "abcdefghijklmnopqrstuvwxyz"
)
NUMERIC_PREFIXES: tuple[str, ...] = tuple("0123456789")
DEFAULT_COMMON_CRAWL_SKIP_PLATFORMS: tuple[str, ...] = ("lever",)

COMMON_CRAWL_PATTERNS_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    "lever": ("jobs.lever.co/*",),
    "greenhouse": ("boards.greenhouse.io/*", "job-boards.greenhouse.io/*"),
    "ashby": ("jobs.ashbyhq.com/*",),
    "workable": ("apply.workable.com/*",),
    "smartrecruiters": ("jobs.smartrecruiters.com/*",),
    "rippling": ("ats.rippling.com/*",),
    "recruitee": ("*.recruitee.com/*",),
    "zohorecruit": ("*.zohorecruit.in/*", "*.zohorecruit.com/*"),
    "keka": ("*.keka.com/careers*",),
}

WAYBACK_PATTERNS_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    "lever": ("jobs.lever.co/*",),
    "greenhouse": ("boards.greenhouse.io/*", "job-boards.greenhouse.io/*"),
    "ashby": ("jobs.ashbyhq.com/*",),
    "workable": ("apply.workable.com/*",),
    "smartrecruiters": ("jobs.smartrecruiters.com/*",),
    "rippling": ("ats.rippling.com/*",),
    "recruitee": ("*.recruitee.com/*",),
    "zohorecruit": ("*.zohorecruit.in/jobs/*", "*.zohorecruit.com/jobs/*"),
    "keka": ("*.keka.com/careers*",),
}

_WAYBACK_EXTRA_FILTERS_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    "keka": (
        r"!original:^https?://(?:www\.)?keka\.com(?::\d+)?/.*",
        r"original:.*/careers/?$",
    ),
}

_BOARD_URL_TEMPLATES = {
    "lever": "https://jobs.lever.co/{slug}",
    "greenhouse": "https://boards.greenhouse.io/{slug}",
    "ashby": "https://jobs.ashbyhq.com/{slug}",
    "workable": "https://apply.workable.com/{slug}",
    "smartrecruiters": "https://jobs.smartrecruiters.com/{slug}",
    "rippling": "https://ats.rippling.com/{slug}/jobs",
    "recruitee": "https://{slug}.recruitee.com",
    "zohorecruit": "https://{slug}.zohorecruit.in/jobs/Careers",
    "keka": "https://{slug}.keka.com/careers",
}

_URL_RE = re.compile(r"https?://[^\s\"'<>\\]+", re.IGNORECASE)
_BARE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._%-]{0,199}$")


@dataclass
class HarvestSourceResult:
    """Result and diagnostics for one independent discovery source."""

    source_name: str
    candidates: list[CandidateBoard] = field(default_factory=list)
    records_seen: int = 0
    pages_fetched: int = 0
    error: str | None = None
    prefixes_used: list[str] = field(default_factory=list)
    next_prefix_cursor: int | None = None
    next_resume_keys: dict[str, str] = field(default_factory=dict)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None

    @property
    def candidate_count(self) -> int:
        return len(self.candidates)


@dataclass
class HarvestReport:
    """Combined harvest report with deduplicated candidates and source stats."""

    source_results: list[HarvestSourceResult]
    candidates: list[CandidateBoard]
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None

    @property
    def candidate_count(self) -> int:
        return len(self.candidates)

    @property
    def candidates_by_source(self) -> dict[str, int]:
        return {
            result.source_name: result.candidate_count
            for result in self.source_results
        }

    @property
    def records_by_source(self) -> dict[str, int]:
        return {
            result.source_name: result.records_seen
            for result in self.source_results
        }

    @property
    def errors(self) -> dict[str, str]:
        return {
            result.source_name: result.error
            for result in self.source_results
            if result.error
        }

    @property
    def prefixes_by_source(self) -> dict[str, list[str]]:
        return {
            result.source_name: list(result.prefixes_used)
            for result in self.source_results
            if result.prefixes_used
        }

    @property
    def next_prefix_cursor(self) -> dict[str, int]:
        return {
            result.source_name: result.next_prefix_cursor
            for result in self.source_results
            if result.next_prefix_cursor is not None
        }

    @property
    def wayback_resume_keys(self) -> dict[str, str]:
        merged: dict[str, str] = {}
        for result in self.source_results:
            if result.next_resume_keys:
                merged.update(result.next_resume_keys)
        return merged

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_count": self.candidate_count,
            "candidates_by_source": self.candidates_by_source,
            "records_by_source": self.records_by_source,
            "prefixes_by_source": self.prefixes_by_source,
            "next_prefix_cursor": self.next_prefix_cursor,
            "wayback_resume_keys": self.wayback_resume_keys,
            "errors": self.errors,
            "sources": [
                {
                    "source": result.source_name,
                    "candidates": result.candidate_count,
                    "records_seen": result.records_seen,
                    "pages_fetched": result.pages_fetched,
                    "prefixes_used": list(result.prefixes_used),
                    "next_prefix_cursor": result.next_prefix_cursor,
                    "error": result.error,
                    "started_at": result.started_at.isoformat(),
                    "completed_at": result.completed_at.isoformat()
                    if result.completed_at
                    else None,
                }
                for result in self.source_results
            ],
        }


def select_prefix_buckets(
    prefixes: Iterable[str] | None = None,
    *,
    include_numeric: bool = False,
    prefixes_per_run: int | None = 7,
    cursor: int = 0,
) -> tuple[list[str], int]:
    """Select an evenly spaced wave of prefix buckets across the alphabet.

    Returns ``(selected_prefixes, next_cursor)``. Using strided selection across
    waves ensures a single harvest pulls companies from across the entire
    alphabet (``a`` through ``z``) while subsequent runs advance cleanly to new
    letters without repeating previous buckets.
    """

    source = DEFAULT_LETTER_PREFIXES if prefixes is None else prefixes
    buckets: list[str] = []
    seen: set[str] = set()
    for item in source:
        token = str(item).strip()
        if not token or token in seen:
            continue
        seen.add(token)
        buckets.append(token)

    if include_numeric:
        for digit in NUMERIC_PREFIXES:
            if digit not in seen:
                seen.add(digit)
                buckets.append(digit)

    if not buckets:
        return [], 0

    if prefixes_per_run is None or prefixes_per_run <= 0 or prefixes_per_run >= len(buckets):
        return buckets, 0

    waves = math.ceil(len(buckets) / prefixes_per_run)
    wave_index = cursor % waves
    selected = [buckets[index] for index in range(wave_index, len(buckets), waves)]
    next_cursor = (wave_index + 1) % waves
    return selected, next_cursor


def _expand_prefix_pattern(base_pattern: str, prefix: str | None) -> str:
    if not prefix or base_pattern.startswith("*."):
        return base_pattern
    if base_pattern.endswith("/*"):
        return f"{base_pattern[:-1]}{prefix}*"
    if base_pattern.endswith("*"):
        return f"{base_pattern[:-1]}{prefix}*"
    return f"{base_pattern.rstrip('/')}/{prefix}*"


def _now() -> datetime:
    return datetime.now(UTC)


def _to_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_common_crawl_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value) < 14:
        return None
    try:
        return datetime.strptime(value[:14], "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def _parse_wayback_timestamp(value: Any) -> datetime | None:
    return _parse_common_crawl_timestamp(value)


def _parse_collection_date(value: Any) -> datetime:
    if isinstance(value, datetime):
        return _to_aware(value) or _now()
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            parsed = datetime.strptime(text[:10], "%Y-%m-%d")
        return _to_aware(parsed) or _now()
    return _now()


def load_settings(path: str | Path | None = None) -> dict[str, Any]:
    """Load ``config/settings.yaml`` (or a caller-supplied path), falling back to ``settings.example.yaml``."""

    if path is None:
        config_dir = Path(os.environ.get("OPENHIRE_CONFIG_DIR", "config"))
        settings_path = config_dir / "settings.yaml"
        if not settings_path.exists():
            example_path = config_dir / "settings.example.yaml"
            if example_path.exists():
                settings_path = example_path
            else:
                raise FileNotFoundError(
                    f"Settings file not found at {settings_path}. "
                    f"Copy {example_path} to {settings_path} before running OpenHire."
                )
    else:
        settings_path = Path(path)
    with settings_path.open("r", encoding="utf-8") as handle:
        loaded = yaml.safe_load(handle) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"Settings file {settings_path} does not contain a mapping")
    return loaded


def github_seed_sources_from_settings(
    settings: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Extract configured GitHub seed specs without fetching anything."""

    discovery = settings.get("discovery", {})
    github = discovery.get("github", {}) if isinstance(discovery, Mapping) else {}
    sources: list[dict[str, Any]] = []

    if isinstance(github, Mapping):
        for key in ("seed_repositories", "seed_files", "seed_sources"):
            entries = github.get(key, []) or []
            if isinstance(entries, (str, Mapping)):
                entries = [entries]
            for entry in entries:
                if isinstance(entry, str):
                    sources.append({"source": entry})
                elif isinstance(entry, Mapping):
                    if entry.get("enabled", True) is False:
                        continue
                    sources.append(dict(entry))
    return sources


async def _retry_after_seconds(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


def _backoff_delay(
    attempt: int,
    *,
    base: float,
    maximum: float,
    jitter: float,
    retry_after: float | None = None,
) -> float:
    delay = min(maximum, base * (2**attempt))
    if retry_after is not None:
        delay = max(delay, retry_after)
    delay = min(maximum, delay)
    if jitter > 0:
        delay += random.uniform(0, jitter)
    return max(0.0, delay)


async def _get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
    timeout: float,
    max_retries: int,
    backoff_base: float,
    backoff_max: float,
    jitter: float,
) -> httpx.Response:
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            response = await client.get(url, params=params, timeout=timeout)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = exc
            if attempt >= max_retries:
                raise
            await asyncio.sleep(
                _backoff_delay(
                    attempt,
                    base=backoff_base,
                    maximum=backoff_max,
                    jitter=jitter,
                )
            )
            continue

        if response.status_code == 429 or response.status_code >= 500:
            if attempt >= max_retries:
                return response
            retry_after = await _retry_after_seconds(response)
            await asyncio.sleep(
                _backoff_delay(
                    attempt,
                    base=backoff_base,
                    maximum=backoff_max,
                    jitter=jitter,
                    retry_after=retry_after,
                )
            )
            continue

        return response

    if last_error is not None:  # pragma: no cover - loop always returns/raises
        raise last_error
    raise RuntimeError("HTTP retry loop exhausted without a response")


async def _stream_common_crawl(
    client: httpx.AsyncClient,
    endpoint: str,
    *,
    params: Mapping[str, Any],
    max_records: int,
    timeout: float,
    max_retries: int,
    backoff_base: float,
    backoff_max: float,
    jitter: float,
) -> list[dict[str, Any]]:
    """Stream a Common Crawl response and stop after ``max_records`` records."""

    for attempt in range(max_retries + 1):
        try:
            async with client.stream(
                "GET", endpoint, params=params, timeout=timeout
            ) as response:
                if response.status_code == 404:
                    return []
                if response.status_code == 429 or response.status_code >= 500:
                    if attempt >= max_retries:
                        response.raise_for_status()
                    await response.aread()
                    retry_after = await _retry_after_seconds(response)
                    await asyncio.sleep(
                        _backoff_delay(
                            attempt,
                            base=backoff_base,
                            maximum=backoff_max,
                            jitter=jitter,
                            retry_after=retry_after,
                        )
                    )
                    continue
                response.raise_for_status()

                records: list[dict[str, Any]] = []
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        record = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(record, dict):
                        continue
                    records.append(record)
                    if len(records) >= max_records:
                        break
                return records
        except (httpx.TimeoutException, httpx.TransportError):
            if attempt >= max_retries:
                raise
            await asyncio.sleep(
                _backoff_delay(
                    attempt,
                    base=backoff_base,
                    maximum=backoff_max,
                    jitter=jitter,
                )
            )

    return []


async def harvest_common_crawl(
    *,
    platforms: Iterable[str] = SUPPORTED_PLATFORMS,
    skip_platforms: Iterable[str] = (),
    collinfo_url: str = DEFAULT_COLLINFO_URL,
    max_collections: int = 1,
    max_records_per_pattern: int = 100,
    max_pages: int = 1,
    page_size: int | None = None,
    prefixes: Iterable[str] | None = None,
    include_numeric_prefixes: bool = False,
    prefixes_per_run: int | None = None,
    prefix_cursor: int = 0,
    request_delay_seconds: float = 1.0,
    timeout: float = 30.0,
    max_retries: int = 1,
    backoff_base: float = 1.0,
    backoff_max: float = 30.0,
    jitter: float = 0.25,
    user_agent: str = "OpenHireDiscovery/0.1",
    client: httpx.AsyncClient | None = None,
) -> HarvestSourceResult:
    """Harvest candidate boards from the latest Common Crawl CDX collections."""

    if client is not None:
        return await _harvest_common_crawl_with_client(
            client,
            platforms=platforms,
            skip_platforms=skip_platforms,
            collinfo_url=collinfo_url,
            max_collections=max_collections,
            max_records_per_pattern=max_records_per_pattern,
            max_pages=max_pages,
            page_size=page_size,
            prefixes=prefixes,
            include_numeric_prefixes=include_numeric_prefixes,
            prefixes_per_run=prefixes_per_run,
            prefix_cursor=prefix_cursor,
            request_delay_seconds=request_delay_seconds,
            timeout=timeout,
            max_retries=max_retries,
            backoff_base=backoff_base,
            backoff_max=backoff_max,
            jitter=jitter,
        )

    async with httpx.AsyncClient(
        follow_redirects=True,
        headers={"User-Agent": user_agent},
    ) as owned_client:
        return await _harvest_common_crawl_with_client(
            owned_client,
            platforms=platforms,
            skip_platforms=skip_platforms,
            collinfo_url=collinfo_url,
            max_collections=max_collections,
            max_records_per_pattern=max_records_per_pattern,
            max_pages=max_pages,
            page_size=page_size,
            prefixes=prefixes,
            include_numeric_prefixes=include_numeric_prefixes,
            prefixes_per_run=prefixes_per_run,
            prefix_cursor=prefix_cursor,
            request_delay_seconds=request_delay_seconds,
            timeout=timeout,
            max_retries=max_retries,
            backoff_base=backoff_base,
            backoff_max=backoff_max,
            jitter=jitter,
        )


async def _harvest_common_crawl_with_client(
    client: httpx.AsyncClient,
    *,
    platforms: Iterable[str],
    skip_platforms: Iterable[str],
    collinfo_url: str,
    max_collections: int,
    max_records_per_pattern: int,
    max_pages: int,
    page_size: int | None,
    prefixes: Iterable[str] | None,
    include_numeric_prefixes: bool,
    prefixes_per_run: int | None,
    prefix_cursor: int,
    request_delay_seconds: float,
    timeout: float,
    max_retries: int,
    backoff_base: float,
    backoff_max: float,
    jitter: float,
) -> HarvestSourceResult:
    result = HarvestSourceResult(source_name="common_crawl")
    skip_set = {item.strip().lower() for item in skip_platforms if item and item.strip()}
    selected = tuple(
        platform for platform in _validate_platforms(platforms) if platform not in skip_set
    )
    if not selected:
        result.completed_at = _now()
        return result

    if prefixes is not None:
        chosen_prefixes, next_cursor = select_prefix_buckets(
            prefixes,
            include_numeric=include_numeric_prefixes,
            prefixes_per_run=prefixes_per_run,
            cursor=prefix_cursor,
        )
        prefix_list: list[str | None] = list(chosen_prefixes) if chosen_prefixes else [None]
        result.prefixes_used = chosen_prefixes
        result.next_prefix_cursor = next_cursor if chosen_prefixes else None
    else:
        prefix_list = [None]

    errors: list[str] = []
    now = _now()

    try:
        response = await _get_with_retry(
            client,
            collinfo_url,
            timeout=timeout,
            max_retries=max_retries,
            backoff_base=backoff_base,
            backoff_max=backoff_max,
            jitter=jitter,
        )
        response.raise_for_status()
        collections = response.json()
        if not isinstance(collections, list):
            raise ValueError("Common Crawl collinfo response is not a list")
    except Exception as exc:  # noqa: BLE001 - independent source failure
        result.error = f"collinfo fetch failed: {type(exc).__name__}: {exc}"
        result.completed_at = _now()
        return result

    usable_collections = [
        collection
        for collection in collections[: max(0, max_collections)]
        if isinstance(collection, dict) and collection.get("cdx-api")
    ]

    candidates: list[CandidateBoard] = []
    for collection in usable_collections:
        endpoint = str(collection["cdx-api"])
        seen_patterns: set[str] = set()
        for prefix in prefix_list:
            for platform in selected:
                for base_pattern in COMMON_CRAWL_PATTERNS_BY_PLATFORM.get(platform, ()):
                    pattern = _expand_prefix_pattern(base_pattern, prefix)
                    if pattern in seen_patterns:
                        continue
                    seen_patterns.add(pattern)
                    pattern_records = 0
                    for page in range(max(1, max_pages)):
                        if pattern_records >= max_records_per_pattern:
                            break
                        params: dict[str, Any] = {
                            "url": pattern,
                            "output": "json",
                            "fl": "url,timestamp,status",
                            "filter": "status:200",
                            "collapse": "urlkey",
                            "page": str(page),
                        }
                        if page_size is not None:
                            params["pageSize"] = str(page_size)

                        try:
                            records = await _stream_common_crawl(
                                client,
                                endpoint,
                                params=params,
                                max_records=max_records_per_pattern - pattern_records,
                                timeout=timeout,
                                max_retries=max_retries,
                                backoff_base=backoff_base,
                                backoff_max=backoff_max,
                                jitter=jitter,
                            )
                            result.pages_fetched += 1
                        except Exception as exc:  # noqa: BLE001 - query failure isolated
                            errors.append(
                                f"{collection.get('id', endpoint)} {pattern} page {page}: "
                                f"{type(exc).__name__}: {exc}"
                            )
                            records = []

                        for record in records:
                            if pattern_records >= max_records_per_pattern:
                                break
                            pattern_records += 1
                            result.records_seen += 1
                            url = record.get("url")
                            if not isinstance(url, str):
                                continue
                            candidate = candidate_board_from_url(
                                url,
                                discovery_source="common_crawl",
                                source_url=url,
                                source_timestamp=_parse_common_crawl_timestamp(
                                    record.get("timestamp")
                                ),
                                discovered_at=now,
                                metadata={
                                    "common_crawl_collection": collection.get("id"),
                                    "common_crawl_cdx_api": endpoint,
                                },
                            )
                            if candidate is not None:
                                candidates.append(candidate)

                        if not records or pattern_records >= max_records_per_pattern:
                            break
                        if request_delay_seconds > 0:
                            await asyncio.sleep(request_delay_seconds)

                    if request_delay_seconds > 0:
                        await asyncio.sleep(request_delay_seconds)

    result.candidates = deduplicate_candidates(candidates)
    result.error = "; ".join(errors) if errors else None
    result.completed_at = _now()
    return result


def _parse_wayback_rows(
    payload: Any,
) -> tuple[list[dict[str, str]], str | None]:
    if not isinstance(payload, list):
        return [], None

    rows: list[dict[str, str]] = []
    resume_key: str | None = None

    for item in payload:
        if not isinstance(item, list) or not item:
            continue
        if len(item) == 1 and isinstance(item[0], str):
            resume_key = item[0]
            continue
        if item[0] == "timestamp":
            continue
        if len(item) < 2:
            continue
        rows.append(
            {
                "timestamp": str(item[0]),
                "original": str(item[1]),
                "statuscode": str(item[2]) if len(item) > 2 else "",
            }
        )
    return rows, resume_key


async def harvest_wayback(
    *,
    platforms: Iterable[str] = SUPPORTED_PLATFORMS,
    cdx_url: str = DEFAULT_WAYBACK_CDX_URL,
    max_records_per_pattern: int = 100,
    max_pages: int = 2,
    page_size: int = 50,
    from_timestamp: str | None = None,
    prefixes: Iterable[str] | None = None,
    include_numeric_prefixes: bool = False,
    prefixes_per_run: int | None = None,
    prefix_cursor: int = 0,
    initial_resume_keys: Mapping[str, str] | None = None,
    request_delay_seconds: float = 0.5,
    timeout: float = 30.0,
    max_retries: int = 2,
    backoff_base: float = 1.0,
    backoff_max: float = 30.0,
    jitter: float = 0.25,
    user_agent: str = "OpenHireDiscovery/0.1",
    client: httpx.AsyncClient | None = None,
) -> HarvestSourceResult:
    """Harvest historical ATS URLs from the Wayback CDX API."""

    if client is not None:
        return await _harvest_wayback_with_client(
            client,
            platforms=platforms,
            cdx_url=cdx_url,
            max_records_per_pattern=max_records_per_pattern,
            max_pages=max_pages,
            page_size=page_size,
            from_timestamp=from_timestamp,
            prefixes=prefixes,
            include_numeric_prefixes=include_numeric_prefixes,
            prefixes_per_run=prefixes_per_run,
            prefix_cursor=prefix_cursor,
            initial_resume_keys=initial_resume_keys,
            request_delay_seconds=request_delay_seconds,
            timeout=timeout,
            max_retries=max_retries,
            backoff_base=backoff_base,
            backoff_max=backoff_max,
            jitter=jitter,
        )

    async with httpx.AsyncClient(
        follow_redirects=True,
        headers={"User-Agent": user_agent},
    ) as owned_client:
        return await _harvest_wayback_with_client(
            owned_client,
            platforms=platforms,
            cdx_url=cdx_url,
            max_records_per_pattern=max_records_per_pattern,
            max_pages=max_pages,
            page_size=page_size,
            from_timestamp=from_timestamp,
            prefixes=prefixes,
            include_numeric_prefixes=include_numeric_prefixes,
            prefixes_per_run=prefixes_per_run,
            prefix_cursor=prefix_cursor,
            initial_resume_keys=initial_resume_keys,
            request_delay_seconds=request_delay_seconds,
            timeout=timeout,
            max_retries=max_retries,
            backoff_base=backoff_base,
            backoff_max=backoff_max,
            jitter=jitter,
        )


async def _harvest_wayback_with_client(
    client: httpx.AsyncClient,
    *,
    platforms: Iterable[str],
    cdx_url: str,
    max_records_per_pattern: int,
    max_pages: int,
    page_size: int,
    from_timestamp: str | None,
    prefixes: Iterable[str] | None,
    include_numeric_prefixes: bool,
    prefixes_per_run: int | None,
    prefix_cursor: int,
    initial_resume_keys: Mapping[str, str] | None = None,
    request_delay_seconds: float,
    timeout: float,
    max_retries: int,
    backoff_base: float,
    backoff_max: float,
    jitter: float,
) -> HarvestSourceResult:
    result = HarvestSourceResult(source_name="wayback")
    selected = _validate_platforms(platforms)

    if prefixes is not None:
        chosen_prefixes, next_cursor = select_prefix_buckets(
            prefixes,
            include_numeric=include_numeric_prefixes,
            prefixes_per_run=prefixes_per_run,
            cursor=prefix_cursor,
        )
        prefix_list: list[str | None] = list(chosen_prefixes) if chosen_prefixes else [None]
        result.prefixes_used = chosen_prefixes
        result.next_prefix_cursor = next_cursor if chosen_prefixes else None
    else:
        prefix_list = [None]

    errors: list[str] = []
    now = _now()

    candidates: list[CandidateBoard] = []
    seen_patterns: set[str] = set()
    resume_state: dict[str, str] = (
        {
            str(k): str(v)
            for k, v in initial_resume_keys.items()
            if isinstance(k, str) and isinstance(v, str) and v
        }
        if isinstance(initial_resume_keys, Mapping)
        else {}
    )
    for prefix in prefix_list:
        for platform in selected:
            for base_pattern in WAYBACK_PATTERNS_BY_PLATFORM.get(platform, ()):
                pattern = _expand_prefix_pattern(base_pattern, prefix)
                if pattern in seen_patterns:
                    continue
                seen_patterns.add(pattern)
                resume_key: str | None = (
                    resume_state.get(pattern)
                    if base_pattern.startswith("*.")
                    else None
                )
                pattern_records = 0
                for page in range(max(1, max_pages)):
                    extra_filters = _WAYBACK_EXTRA_FILTERS_BY_PLATFORM.get(
                        platform, ()
                    )
                    filter_value: str | list[str] = (
                        ["statuscode:200", *extra_filters]
                        if extra_filters
                        else "statuscode:200"
                    )
                    params: dict[str, Any] = {
                        "url": pattern,
                        "output": "json",
                        "fl": "timestamp,original,statuscode",
                        "filter": filter_value,
                        "collapse": "urlkey",
                        "limit": str(max(1, page_size)),
                        "showResumeKey": "true",
                    }
                    if from_timestamp:
                        params["from"] = from_timestamp
                    if resume_key:
                        params["resumeKey"] = resume_key

                    try:
                        response = await _get_with_retry(
                            client,
                            cdx_url,
                            params=params,
                            timeout=timeout,
                            max_retries=max_retries,
                            backoff_base=backoff_base,
                            backoff_max=backoff_max,
                            jitter=jitter,
                        )
                        response.raise_for_status()
                        rows, resume_key = _parse_wayback_rows(response.json())
                        result.pages_fetched += 1
                        if base_pattern.startswith("*."):
                            if resume_key:
                                resume_state[pattern] = resume_key
                            else:
                                resume_state.pop(pattern, None)
                    except Exception as exc:  # noqa: BLE001 - query failure isolated
                        errors.append(
                            f"{pattern} page {page}: {type(exc).__name__}: {exc}"
                        )
                        break

                    for row in rows:
                        if pattern_records >= max_records_per_pattern:
                            break
                        pattern_records += 1
                        result.records_seen += 1
                        original = row["original"]
                        candidate = candidate_board_from_url(
                            original,
                            discovery_source="wayback",
                            source_url=original,
                            source_timestamp=_parse_wayback_timestamp(row["timestamp"]),
                            discovered_at=now,
                            metadata={"wayback_timestamp": row["timestamp"]},
                        )
                        if candidate is not None:
                            candidates.append(candidate)

                    if (
                        not rows
                        or not resume_key
                        or pattern_records >= max_records_per_pattern
                        or page + 1 >= max_pages
                    ):
                        break
                    if request_delay_seconds > 0:
                        await asyncio.sleep(request_delay_seconds)

                if request_delay_seconds > 0:
                    await asyncio.sleep(request_delay_seconds)

    result.candidates = deduplicate_candidates(candidates)
    result.next_resume_keys = resume_state
    result.error = "; ".join(errors) if errors else None
    result.completed_at = _now()
    return result


def _infer_repository_url(location: str) -> str | None:
    if location.startswith("https://raw.githubusercontent.com/"):
        parts = location.split("/")
        if len(parts) >= 5:
            return f"https://github.com/{parts[3]}/{parts[4]}"
    if location.startswith("https://github.com/"):
        parts = location.split("/")
        if len(parts) >= 5:
            return f"https://github.com/{parts[3]}/{parts[4]}"
    return None


def _clean_url_token(token: str) -> str:
    return token.rstrip(".,;:)]}\"'|`>")


def _raw_github_api_fallback_url(url: str) -> str | None:
    if not url.startswith("https://raw.githubusercontent.com/"):
        return None
    parts = url.removeprefix("https://raw.githubusercontent.com/").split("/", 3)
    if len(parts) < 4:
        return None
    owner, repo, branch, path = parts
    return f"https://api.github.com/repos/{owner}/{repo}/contents/{path}?ref={branch}"


_PLATFORM_SEED_ALIASES: dict[str, str] = {
    "zoho": "zohorecruit",
    "zoho_recruit": "zohorecruit",
    "zohorecruit": "zohorecruit",
}


DEFAULT_GITHUB_MAX_BYTES = 10_485_760  # 10 MiB


def _urls_from_json_items(
    items: Iterable[Any], default_platform: str | None
) -> list[tuple[str, bool]]:
    urls: list[tuple[str, bool]] = []
    for item in items:
        if isinstance(item, str):
            token = item.strip()
            if not token:
                continue
            if token.startswith(("http://", "https://")):
                urls.append((token, False))
            elif (
                default_platform in _BOARD_URL_TEMPLATES
                and is_valid_board_identifier(token)
            ):
                template = _BOARD_URL_TEMPLATES[default_platform]
                urls.append(
                    (template.format(slug=quote(token, safe="-._~")), True)
                )
        elif isinstance(item, Mapping):
            explicit_url = None
            for url_key in ("url", "board_url", "candidate_url", "job_board_url"):
                raw_url = item.get(url_key)
                if isinstance(raw_url, str) and raw_url.strip().startswith(
                    ("http://", "https://")
                ):
                    explicit_url = raw_url.strip()
                    break
            if explicit_url is not None:
                urls.append((explicit_url, False))
                continue

            item_platform = (
                item.get("ats_platform")
                or item.get("platform")
                or item.get("ats")
                or default_platform
            )
            platform = (
                str(item_platform).strip().lower()
                if item_platform is not None
                else None
            )
            if platform not in _BOARD_URL_TEMPLATES:
                continue

            slug_val = None
            for slug_key in (
                "slug",
                "token",
                "board_token",
                "board_identifier",
                "identifier",
                "company",
            ):
                raw_slug = item.get(slug_key)
                if isinstance(raw_slug, str) and raw_slug.strip():
                    slug_val = raw_slug.strip()
                    break
            if slug_val and is_valid_board_identifier(slug_val):
                template = _BOARD_URL_TEMPLATES[platform]
                urls.append(
                    (
                        template.format(slug=quote(slug_val, safe="-._~")),
                        platform == default_platform,
                    )
                )
    return urls


def _extract_csv_seed_urls(
    text: str, ats_platform: str | None
) -> list[tuple[str, bool]] | None:
    non_comment = [
        line
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if len(non_comment) < 2 or "," not in non_comment[0]:
        return None
    header_cells = {c.strip().lower() for c in non_comment[0].split(",")}
    known_csv_headers = {
        "source",
        "token",
        "platform",
        "ats",
        "ats_platform",
        "slug",
        "board_token",
        "board_identifier",
        "url",
        "board_url",
    }
    if not (header_cells & known_csv_headers):
        return None

    urls: list[tuple[str, bool]] = []
    reader = csv.DictReader(io.StringIO("\n".join(non_comment)))
    for row in reader:
        if not isinstance(row, Mapping):
            continue
        norm_row = {
            (k or "").strip().lower(): (v or "").strip()
            for k, v in row.items()
            if k is not None
        }
        explicit_url = None
        for ukey in ("url", "board_url", "candidate_url", "job_board_url", "link"):
            cand = norm_row.get(ukey) or ""
            if cand.startswith(("http://", "https://")):
                explicit_url = cand
                break
        if explicit_url:
            urls.append((explicit_url, False))
            continue

        raw_plat = (
            norm_row.get("ats_platform")
            or norm_row.get("platform")
            or norm_row.get("ats")
            or norm_row.get("source")
            or (ats_platform or "")
        ).lower()
        plat = _PLATFORM_SEED_ALIASES.get(raw_plat, raw_plat)
        if plat not in _BOARD_URL_TEMPLATES:
            continue

        token = ""
        for skey in ("token", "slug", "board_token", "board_identifier", "identifier"):
            if norm_row.get(skey):
                token = norm_row[skey]
                break
        if not token:
            continue
        if token.startswith(("http://", "https://")):
            urls.append((token, False))
            continue
        if plat == "zohorecruit" and (".zohorecruit." in token.lower()):
            urls.append((f"https://{token.strip('/')}/jobs/Careers", False))
            continue
        if is_valid_board_identifier(token):
            urls.append(
                (
                    _BOARD_URL_TEMPLATES[plat].format(slug=quote(token, safe="-._~")),
                    plat == ats_platform,
                )
            )
    return urls


def _extract_seed_urls(
    text: str, ats_platform: str | None, *, source_location: str | None = None
) -> list[tuple[str, bool]]:
    """Extract seed URLs from plain text, JSON, CSV, or Markdown seed lists."""

    stripped_body = text.lstrip()
    if stripped_body.startswith(("[", "{")):
        try:
            payload = json.loads(stripped_body)
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, list):
            return _urls_from_json_items(payload, ats_platform)
        if isinstance(payload, Mapping):
            urls: list[tuple[str, bool]] = []
            handled_platform_map = False
            for key, value in payload.items():
                norm_key = str(key).strip().lower()
                if norm_key in _BOARD_URL_TEMPLATES and isinstance(value, list):
                    urls.extend(_urls_from_json_items(value, norm_key))
                    handled_platform_map = True
            if handled_platform_map:
                return urls
            for container_key in ("companies", "boards", "data", "items", "jobs"):
                container = payload.get(container_key)
                if isinstance(container, list):
                    return _urls_from_json_items(container, ats_platform)
                if isinstance(container, Mapping):
                    return _urls_from_json_items(list(container.values()), ats_platform)

    loc_lower = (source_location or "").lower()
    if loc_lower.endswith(".csv") or "," in (text.splitlines()[0] if text else "") or "source,token" in text[:400]:
        csv_urls = _extract_csv_seed_urls(text, ats_platform)
        if csv_urls is not None:
            return csv_urls

    explicit = (_clean_url_token(match) for match in _URL_RE.findall(text))
    urls = [(url, False) for url in explicit if url]

    if not ats_platform or loc_lower.endswith(".md"):
        return urls

    template = _BOARD_URL_TEMPLATES[ats_platform]
    for line in text.splitlines():
        stripped = line.split("#", 1)[0].strip().strip("\"'")
        if not stripped or "http://" in stripped or "https://" in stripped:
            continue
        for token in re.split(r"[\s,]+", stripped):
            token = token.strip("[]{}()\"'")
            if _BARE_SLUG_RE.match(token):
                urls.append(
                    (template.format(slug=quote(token, safe="-._~")), True)
                )
    return urls


async def harvest_github_seeds(
    seed_sources: Iterable[Any],
    *,
    timeout: float = 30.0,
    max_bytes: int = DEFAULT_GITHUB_MAX_BYTES,
    max_retries: int = 1,
    backoff_base: float = 1.0,
    backoff_max: float = 30.0,
    jitter: float = 0.25,
    user_agent: str = "OpenHireDiscovery/0.1",
    client: httpx.AsyncClient | None = None,
) -> HarvestSourceResult:
    """Import configured raw URL lists or local seed files.

    Each seed spec can be a URL/path string or a mapping with keys such as
    ``source``, ``raw_url``, ``path``, ``repository_url``, ``license``,
    ``collection_date``, and ``ats_platform``. Local files are read directly;
    remote raw files are fetched over HTTP.
    """

    if client is not None:
        return await _harvest_github_with_client(
            client,
            seed_sources,
            timeout=timeout,
            max_bytes=max_bytes,
            max_retries=max_retries,
            backoff_base=backoff_base,
            backoff_max=backoff_max,
            jitter=jitter,
        )

    async with httpx.AsyncClient(
        follow_redirects=True,
        headers={"User-Agent": user_agent},
    ) as owned_client:
        return await _harvest_github_with_client(
            owned_client,
            seed_sources,
            timeout=timeout,
            max_bytes=max_bytes,
            max_retries=max_retries,
            backoff_base=backoff_base,
            backoff_max=backoff_max,
            jitter=jitter,
        )


async def _harvest_github_with_client(
    client: httpx.AsyncClient,
    seed_sources: Iterable[Any],
    *,
    timeout: float,
    max_bytes: int,
    max_retries: int,
    backoff_base: float,
    backoff_max: float,
    jitter: float,
) -> HarvestSourceResult:
    result = HarvestSourceResult(source_name="github")
    errors: list[str] = []
    candidates: list[CandidateBoard] = []
    now = _now()

    for spec in seed_sources:
        if isinstance(spec, str):
            seed = {"source": spec}
        elif isinstance(spec, Mapping):
            seed = dict(spec)
        else:
            errors.append(f"Unsupported seed spec: {type(spec).__name__}")
            continue

        location = (
            seed.get("raw_url")
            or seed.get("url")
            or seed.get("path")
            or seed.get("source")
        )
        if not location:
            errors.append("GitHub seed has no raw URL, path, or source")
            continue
        location = str(location)
        repository_url = seed.get("repository_url") or _infer_repository_url(location)
        license_name = seed.get("license") or "unknown"
        collection_date = _parse_collection_date(seed.get("collection_date"))
        ats_platform = seed.get("ats_platform")
        if ats_platform is not None and ats_platform not in SUPPORTED_PLATFORMS:
            errors.append(f"Unsupported seed platform: {ats_platform}")
            continue

        try:
            if location.startswith(("http://", "https://")):
                try:
                    response = await _get_with_retry(
                        client,
                        location,
                        timeout=timeout,
                        max_retries=max_retries,
                        backoff_base=backoff_base,
                        backoff_max=backoff_max,
                        jitter=jitter,
                    )
                    response.raise_for_status()
                except httpx.TransportError:
                    api_url = _raw_github_api_fallback_url(location)
                    if not api_url:
                        raise
                    response = await client.get(
                        api_url,
                        headers={"Accept": "application/vnd.github.raw+json"},
                        timeout=timeout,
                    )
                    response.raise_for_status()
                text = response.text[:max_bytes]
            else:
                local_path = Path(location)
                text = local_path.read_text(encoding="utf-8", errors="replace")[
                    :max_bytes
                ]
        except Exception as exc:  # noqa: BLE001 - one seed failure is isolated
            errors.append(
                f"{location}: {type(exc).__name__}: {exc}"
            )
            continue

        urls = _extract_seed_urls(text, ats_platform, source_location=location)
        result.records_seen += len(urls)

        for url, used_platform_hint in urls:
            metadata: dict[str, Any] = {
                "repository_url": repository_url,
                "license": license_name,
                "collection_date": collection_date.isoformat(),
                "seed_source": location,
            }
            if ats_platform and used_platform_hint:
                metadata["ats_platform_hint"] = ats_platform

            candidate = candidate_board_from_url(
                url,
                discovery_source="github",
                source_url=repository_url or location,
                source_timestamp=collection_date,
                discovered_at=now,
                metadata=metadata,
            )
            if candidate is not None:
                candidates.append(candidate)

    result.candidates = deduplicate_candidates(candidates)
    result.error = "; ".join(errors) if errors else None
    result.completed_at = _now()
    return result


async def harvest_search_provider(
    provider: SearchProvider,
    queries: Iterable[str],
    *,
    max_results_per_query: int = 10,
    max_queries: int = 10,
) -> HarvestSourceResult:
    """Harvest candidate URLs from an optional supplementary search provider."""

    result = HarvestSourceResult(source_name="search_engine")
    errors: list[str] = []
    candidates: list[CandidateBoard] = []
    now = _now()

    for query in list(queries)[: max(0, max_queries)]:
        try:
            urls = await provider.search(query, limit=max_results_per_query)
        except Exception as exc:  # noqa: BLE001 - search is supplementary
            errors.append(f"{query!r}: {type(exc).__name__}: {exc}")
            continue

        for url in urls:
            result.records_seen += 1
            candidate = candidate_board_from_url(
                url,
                discovery_source="search_engine",
                source_url=url,
                discovered_at=now,
                metadata={
                    "search_query": query,
                    "search_provider": provider.name,
                },
            )
            if candidate is not None:
                candidates.append(candidate)

    result.candidates = deduplicate_candidates(candidates)
    result.error = "; ".join(errors) if errors else None
    result.completed_at = _now()
    return result


def _validate_platforms(platforms: Iterable[str]) -> tuple[str, ...]:
    selected = tuple(dict.fromkeys(platform.lower() for platform in platforms))
    unknown = [platform for platform in selected if platform not in SUPPORTED_PLATFORMS]
    if unknown:
        raise ValueError(f"Unsupported ATS platform(s): {', '.join(unknown)}")
    return selected


def _cfg_map(mapping: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = mapping.get(key)
    return value if isinstance(value, Mapping) else {}


def _cfg_int(mapping: Mapping[str, Any], key: str, default: int) -> int:
    value = mapping.get(key, default)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _cfg_float(mapping: Mapping[str, Any], key: str, default: float) -> float:
    value = mapping.get(key, default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _cfg_bool(mapping: Mapping[str, Any], key: str, default: bool) -> bool:
    value = mapping.get(key, default)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _cfg_str_list(
    mapping: Mapping[str, Any], key: str, default: Iterable[str] | None
) -> list[str] | None:
    if key not in mapping:
        return list(default) if default is not None else None
    value = mapping.get(key)
    if value is None:
        return None
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, Iterable):
        return [str(item).strip() for item in value if str(item).strip()]
    return list(default) if default is not None else None


async def harvest_all(
    *,
    platforms: Iterable[str] = SUPPORTED_PLATFORMS,
    sources: Iterable[str] = ("common_crawl", "wayback", "github"),
    settings: Mapping[str, Any] | None = None,
    settings_path: str | Path | None = None,
    common_crawl_max_collections: int | None = None,
    common_crawl_max_records: int | None = None,
    common_crawl_max_pages: int | None = None,
    common_crawl_page_size: int | None = None,
    common_crawl_skip_platforms: Iterable[str] | None = None,
    common_crawl_prefixes: Iterable[str] | None = None,
    common_crawl_include_numeric: bool | None = None,
    common_crawl_prefixes_per_run: int | None = None,
    common_crawl_prefix_cursor: int | None = None,
    wayback_max_records: int | None = None,
    wayback_max_pages: int | None = None,
    wayback_page_size: int | None = None,
    wayback_from_timestamp: str | None = None,
    wayback_prefixes: Iterable[str] | None = None,
    wayback_include_numeric: bool | None = None,
    wayback_prefixes_per_run: int | None = None,
    wayback_prefix_cursor: int | None = None,
    wayback_resume_keys: Mapping[str, str] | None = None,
    github_seed_sources: Iterable[Any] | None = None,
    search_provider: SearchProvider | None = None,
    search_queries: Iterable[str] | None = None,
    search_max_results_per_query: int = 10,
    request_delay_seconds: float | None = None,
    timeout: float | None = None,
    max_retries: int | None = None,
    user_agent: str | None = None,
) -> HarvestReport:
    """Run the selected discovery sources concurrently and independently."""

    selected_platforms = _validate_platforms(platforms)
    selected_sources = tuple(dict.fromkeys(source.lower() for source in sources))
    allowed_sources = {"common_crawl", "wayback", "github", "search_engine"}
    unknown_sources = [
        source for source in selected_sources if source not in allowed_sources
    ]
    if unknown_sources:
        raise ValueError(
            f"Unsupported discovery source(s): {', '.join(unknown_sources)}"
        )

    settings_was_none = settings is None and settings_path is None
    if settings is None and settings_path is not None:
        settings = load_settings(settings_path)
    if settings is None:
        settings = {}

    discovery_cfg = _cfg_map(settings, "discovery")
    cc_cfg = _cfg_map(discovery_cfg, "common_crawl")
    wb_cfg = _cfg_map(discovery_cfg, "wayback")
    gh_cfg = _cfg_map(discovery_cfg, "github")
    rate_cfg = _cfg_map(discovery_cfg, "rate_limits")
    http_cfg = _cfg_map(settings, "http")
    gh_max_bytes = _cfg_int(gh_cfg, "max_bytes", DEFAULT_GITHUB_MAX_BYTES)

    effective_ua = user_agent or str(
        http_cfg.get("user_agent") or "OpenHireDiscovery/0.1"
    )
    effective_timeout = (
        timeout
        if timeout is not None
        else _cfg_float(rate_cfg, "timeout_seconds", 30.0)
    )
    effective_retries = (
        max_retries
        if max_retries is not None
        else _cfg_int(rate_cfg, "max_retries", 2)
    )
    backoff_base = _cfg_float(rate_cfg, "backoff_base_seconds", 1.0)
    backoff_max = _cfg_float(rate_cfg, "backoff_max_seconds", 30.0)
    jitter = _cfg_float(rate_cfg, "jitter_seconds", 0.25)

    cc_collinfo = str(cc_cfg.get("collinfo_url") or DEFAULT_COLLINFO_URL)
    cc_collections = (
        common_crawl_max_collections
        if common_crawl_max_collections is not None
        else _cfg_int(cc_cfg, "max_collections", 1)
    )
    cc_records = (
        common_crawl_max_records
        if common_crawl_max_records is not None
        else _cfg_int(cc_cfg, "max_records_per_pattern", 100)
    )
    cc_pages = (
        common_crawl_max_pages
        if common_crawl_max_pages is not None
        else _cfg_int(cc_cfg, "max_pages", 1)
    )
    cc_page_size = (
        common_crawl_page_size
        if common_crawl_page_size is not None
        else (
            _cfg_int(cc_cfg, "page_size", 100)
            if cc_cfg.get("page_size") is not None
            else None
        )
    )
    if common_crawl_skip_platforms is not None:
        cc_skip = tuple(common_crawl_skip_platforms)
    elif "skip_platforms" in cc_cfg:
        cc_skip = tuple(_cfg_str_list(cc_cfg, "skip_platforms", ()) or ())
    elif settings_was_none or len(selected_platforms) > 1:
        cc_skip = DEFAULT_COMMON_CRAWL_SKIP_PLATFORMS
    else:
        cc_skip = ()

    cc_prefixes = (
        list(common_crawl_prefixes)
        if common_crawl_prefixes is not None
        else _cfg_str_list(cc_cfg, "prefixes", DEFAULT_LETTER_PREFIXES)
    )
    cc_include_numeric = (
        common_crawl_include_numeric
        if common_crawl_include_numeric is not None
        else _cfg_bool(cc_cfg, "include_numeric_prefixes", False)
    )
    cc_prefixes_per_run = (
        common_crawl_prefixes_per_run
        if common_crawl_prefixes_per_run is not None
        else (
            _cfg_int(cc_cfg, "prefixes_per_run", 7)
            if "prefixes_per_run" in cc_cfg
            else 7
        )
    )
    cc_cursor = (
        common_crawl_prefix_cursor
        if common_crawl_prefix_cursor is not None
        else _cfg_int(cc_cfg, "prefix_cursor", 0)
    )
    cc_delay = (
        request_delay_seconds
        if request_delay_seconds is not None
        else _cfg_float(cc_cfg, "request_delay_seconds", 1.0)
    )

    wb_cdx = str(wb_cfg.get("cdx_url") or DEFAULT_WAYBACK_CDX_URL)
    wb_records = (
        wayback_max_records
        if wayback_max_records is not None
        else _cfg_int(wb_cfg, "max_records_per_pattern", 100)
    )
    wb_pages = (
        wayback_max_pages
        if wayback_max_pages is not None
        else _cfg_int(wb_cfg, "max_pages", 2)
    )
    wb_page_size = (
        wayback_page_size
        if wayback_page_size is not None
        else _cfg_int(wb_cfg, "page_size", 50)
    )
    wb_from = (
        wayback_from_timestamp
        if wayback_from_timestamp is not None
        else wb_cfg.get("from_timestamp")
    )
    wb_prefixes = (
        list(wayback_prefixes)
        if wayback_prefixes is not None
        else _cfg_str_list(wb_cfg, "prefixes", DEFAULT_LETTER_PREFIXES)
    )
    wb_include_numeric = (
        wayback_include_numeric
        if wayback_include_numeric is not None
        else _cfg_bool(wb_cfg, "include_numeric_prefixes", False)
    )
    wb_prefixes_per_run = (
        wayback_prefixes_per_run
        if wayback_prefixes_per_run is not None
        else (
            _cfg_int(wb_cfg, "prefixes_per_run", 7)
            if "prefixes_per_run" in wb_cfg
            else 7
        )
    )
    wb_cursor = (
        wayback_prefix_cursor
        if wayback_prefix_cursor is not None
        else _cfg_int(wb_cfg, "prefix_cursor", 0)
    )
    wb_resume_keys: dict[str, str] = {}
    if isinstance(wb_cfg.get("resume_keys"), Mapping):
        wb_resume_keys.update(
            {
                str(k): str(v)
                for k, v in wb_cfg["resume_keys"].items()
                if isinstance(k, str) and isinstance(v, str) and v
            }
        )
    if isinstance(wayback_resume_keys, Mapping):
        wb_resume_keys.update(
            {
                str(k): str(v)
                for k, v in wayback_resume_keys.items()
                if isinstance(k, str) and isinstance(v, str) and v
            }
        )
    wb_delay = (
        request_delay_seconds
        if request_delay_seconds is not None
        else _cfg_float(wb_cfg, "request_delay_seconds", 0.5)
    )

    if github_seed_sources is None:
        github_seed_sources = github_seed_sources_from_settings(settings)

    report = HarvestReport(source_results=[], candidates=[])
    tasks: list[tuple[str, Any]] = []

    async with httpx.AsyncClient(
        follow_redirects=True,
        headers={"User-Agent": effective_ua},
        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
    ) as client:
        if "common_crawl" in selected_sources:
            tasks.append(
                (
                    "common_crawl",
                    harvest_common_crawl(
                        platforms=selected_platforms,
                        skip_platforms=cc_skip,
                        collinfo_url=cc_collinfo,
                        max_collections=cc_collections,
                        max_records_per_pattern=cc_records,
                        max_pages=cc_pages,
                        page_size=cc_page_size,
                        prefixes=cc_prefixes,
                        include_numeric_prefixes=cc_include_numeric,
                        prefixes_per_run=cc_prefixes_per_run,
                        prefix_cursor=cc_cursor,
                        request_delay_seconds=max(0.0, cc_delay),
                        timeout=effective_timeout,
                        max_retries=effective_retries,
                        backoff_base=backoff_base,
                        backoff_max=backoff_max,
                        jitter=jitter,
                        user_agent=effective_ua,
                        client=client,
                    ),
                )
            )
        if "wayback" in selected_sources:
            tasks.append(
                (
                    "wayback",
                    harvest_wayback(
                        platforms=selected_platforms,
                        cdx_url=wb_cdx,
                        max_records_per_pattern=wb_records,
                        max_pages=wb_pages,
                        page_size=wb_page_size,
                        from_timestamp=str(wb_from) if wb_from else None,
                        prefixes=wb_prefixes,
                        include_numeric_prefixes=wb_include_numeric,
                        prefixes_per_run=wb_prefixes_per_run,
                        prefix_cursor=wb_cursor,
                        initial_resume_keys=wb_resume_keys,
                        request_delay_seconds=max(0.0, wb_delay),
                        timeout=effective_timeout,
                        max_retries=effective_retries,
                        backoff_base=backoff_base,
                        backoff_max=backoff_max,
                        jitter=jitter,
                        user_agent=effective_ua,
                        client=client,
                    ),
                )
            )
        if "github" in selected_sources:
            tasks.append(
                (
                    "github",
                    harvest_github_seeds(
                        github_seed_sources or [],
                        timeout=effective_timeout,
                        max_bytes=gh_max_bytes,
                        max_retries=effective_retries,
                        backoff_base=backoff_base,
                        backoff_max=backoff_max,
                        jitter=jitter,
                        user_agent=effective_ua,
                        client=client,
                    ),
                )
            )
        if (
            "search_engine" in selected_sources
            and search_provider is not None
            and search_queries
        ):
            tasks.append(
                (
                    "search_engine",
                    harvest_search_provider(
                        search_provider,
                        search_queries,
                        max_results_per_query=search_max_results_per_query,
                    ),
                )
            )

        outcomes = await asyncio.gather(
            *(task for _, task in tasks), return_exceptions=True
        )

    all_candidates: list[CandidateBoard] = []
    for (source_name, _), outcome in zip(tasks, outcomes):
        if isinstance(outcome, HarvestSourceResult):
            report.source_results.append(outcome)
            all_candidates.extend(outcome.candidates)
        elif isinstance(outcome, BaseException):
            report.source_results.append(
                HarvestSourceResult(
                    source_name=source_name,
                    error=f"{type(outcome).__name__}: {outcome}",
                    completed_at=_now(),
                )
            )
        else:  # pragma: no cover - defensive
            report.source_results.append(
                HarvestSourceResult(
                    source_name=source_name,
                    error="Source returned an unexpected result",
                    completed_at=_now(),
                )
            )

    report.source_results.sort(key=lambda item: item.source_name)
    report.candidates = deduplicate_candidates(all_candidates)
    report.completed_at = _now()
    return report
