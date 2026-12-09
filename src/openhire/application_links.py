"""Application URL extraction and async HTTP verification.

Implements masterplan Section 9. V1 is deliberately API-first and browser-free:
this module uses ``httpx`` and lightweight HTML inspection only. It never clicks
Apply buttons, never uses Playwright, and never constructs or guesses an
application URL from a template.

The original ``application_url`` is always preserved. Redirect destinations are
reported separately as ``final_url``.
"""

from __future__ import annotations

import asyncio
import random
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping
from urllib.parse import parse_qs, urlsplit

import httpx
from bs4 import BeautifulSoup

from .models import (
    ApplicationLinkCheck,
    ApplicationLinkStatus,
    ApplicationUrlType,
    NormalizedJob,
    utc_now,
)

DEFAULT_USER_AGENT = "OpenHireDiscovery/0.1 (+https://github.com/openhire-discovery)"

_LOGIN_URL_RE = re.compile(
    r"(?:^|/)(?:login|log-in|log_in|signin|sign-in|sign_in|auth|sso|oauth|account/login)(?:/|$)",
    re.IGNORECASE,
)

_CLOSED_MARKERS = (
    "no longer accepting applications",
    "no longer accepting",
    "position has been filled",
    "position filled",
    "this job has expired",
    "job has expired",
    "job posting has expired",
    "this posting is no longer available",
    "this job is no longer available",
    "this role is no longer available",
    "this position is no longer available",
    "position is no longer available",
    "the job you are looking for is no longer",
    "vacancy is closed",
    "vacancy has been closed",
    "applications are closed",
    "applications have closed",
    "this job is closed",
    "this position is closed",
    "job has been closed",
    "job not found",
    "posting not found",
)

_LOGIN_TEXT_MARKERS = (
    "sign in to continue",
    "log in to continue",
    "sign in to apply",
    "log in to apply",
    "please log in",
    "please sign in",
    "authentication required",
    "you must be logged in",
    "create an account to apply",
    "login required",
)

_APPLICATION_TEXT_MARKERS = (
    "apply for this job",
    "apply for this position",
    "submit application",
    "submit your application",
    "start application",
    "upload resume",
    "upload your resume",
    "resume/cv",
    "cover letter",
    "application form",
    "first name",
    "last name",
)

_KNOWN_ATS_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("lever.co", "lever"),
    ("greenhouse.io", "greenhouse"),
    ("greenhouse.com", "greenhouse"),
    ("ashbyhq.com", "ashby"),
    ("myworkdayjobs.com", "workday"),
    ("workdayjobs.com", "workday"),
    ("smartrecruiters.com", "smartrecruiters"),
    ("workable.com", "workable"),
    ("recruitee.com", "recruitee"),
    ("rippling.com", "rippling"),
    ("zohorecruit.in", "zohorecruit"),
    ("zohorecruit.com", "zohorecruit"),
    ("keka.com", "keka"),
    ("startup.jobs", "startup_jobs"),
    ("jobvite.com", "jobvite"),
    ("icims.com", "icims"),
    ("taleo.net", "taleo"),
    ("successfactors.com", "successfactors"),
)


def _as_str(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _direct_or_external(
    application_url: str | None, posting_url: str | None
) -> ApplicationUrlType:
    if not application_url:
        return ApplicationUrlType.UNRESOLVED
    application_site = _site_key(application_url)
    posting_site = _site_key(posting_url)
    if (
        application_site is not None
        and posting_site is not None
        and application_site != posting_site
    ):
        return ApplicationUrlType.EXTERNAL
    return ApplicationUrlType.DIRECT


@dataclass(frozen=True)
class ExtractedApplicationUrl:
    """Structured application URL extracted from an ATS payload."""

    url: str | None
    url_type: ApplicationUrlType
    source: str
    notes: str | None = None


def extract_application_url(
    raw_job: Mapping[str, Any] | None, ats_platform: str | None
) -> ExtractedApplicationUrl:
    """Extract only structured ATS application URLs; never guess or template."""

    platform = (ats_platform or "").strip().lower()
    payload = raw_job if isinstance(raw_job, Mapping) else {}

    if platform == "lever":
        url = _as_str(payload.get("applyUrl"))
        posting = _as_str(payload.get("hostedUrl"))
        return ExtractedApplicationUrl(
            url,
            _direct_or_external(url, posting),
            "lever.applyUrl",
        )
    if platform == "ashby":
        url = _as_str(payload.get("applyUrl"))
        posting = _as_str(payload.get("jobUrl"))
        return ExtractedApplicationUrl(
            url,
            _direct_or_external(url, posting),
            "ashby.applyUrl",
        )
    if platform == "greenhouse":
        return ExtractedApplicationUrl(
            _as_str(payload.get("absolute_url")),
            ApplicationUrlType.SAME_PAGE,
            "greenhouse.absolute_url",
            "Greenhouse application forms are hosted on the job page.",
        )
    if platform == "workable":
        url = _as_str(payload.get("application_url"))
        posting = _as_str(payload.get("url")) or _as_str(payload.get("shortlink"))
        return ExtractedApplicationUrl(
            url,
            _direct_or_external(url, posting),
            "workable.application_url",
        )
    if platform == "smartrecruiters":
        url = _as_str(payload.get("applyUrl"))
        posting = _as_str(payload.get("postingUrl"))
        return ExtractedApplicationUrl(
            url,
            _direct_or_external(url, posting),
            "smartrecruiters.applyUrl",
        )
    if platform == "rippling":
        return ExtractedApplicationUrl(
            _as_str(payload.get("url")),
            ApplicationUrlType.SAME_PAGE,
            "rippling.url",
            "Rippling application forms are hosted on the job page.",
        )
    if platform == "recruitee":
        url = _as_str(payload.get("careers_apply_url"))
        posting = _as_str(payload.get("careers_url"))
        return ExtractedApplicationUrl(
            url,
            _direct_or_external(url, posting),
            "recruitee.careers_apply_url",
        )
    if platform == "zohorecruit":
        url = _as_str(payload.get("url"))
        return ExtractedApplicationUrl(
            url,
            ApplicationUrlType.SAME_PAGE if url else ApplicationUrlType.UNRESOLVED,
            "zohorecruit.job_posting_url",
            "Zoho Recruit application forms are hosted on the job detail page.",
        )
    if platform == "keka":
        url = _as_str(payload.get("applicationUrl") or payload.get("url"))
        return ExtractedApplicationUrl(
            url,
            ApplicationUrlType.DIRECT if url else ApplicationUrlType.UNRESOLVED,
            "keka.applyjob",
        )
    if platform == "startup_jobs":
        url = _as_str(payload.get("guid")) or _as_str(payload.get("link"))
        return ExtractedApplicationUrl(
            url,
            ApplicationUrlType.SAME_PAGE if url else ApplicationUrlType.UNRESOLVED,
            "startup_jobs.guid",
        )
    return ExtractedApplicationUrl(
        None,
        ApplicationUrlType.UNRESOLVED,
        platform or "unknown",
        "Unsupported or unknown ATS platform; no URL was guessed.",
    )


def _extract_gh_jid(url: str | None) -> str | None:
    """Return Greenhouse's ``gh_jid`` query parameter when present."""

    if not url:
        return None
    try:
        query = parse_qs(urlsplit(url).query)
    except ValueError:
        return None
    values = query.get("gh_jid")
    if not values:
        return None
    value = (values[0] or "").strip()
    return value or None


def _is_custom_greenhouse_embed(url: str | None) -> str | None:
    """Return ``gh_jid`` when ``url`` is a non-Greenhouse domain embedding Greenhouse."""

    gh_jid = _extract_gh_jid(url)
    if gh_jid and _site_key(url) != "greenhouse":
        return gh_jid
    return None


def _host(url: str | None) -> str | None:
    if not url:
        return None
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.casefold() if host else None


def _site_key(url: str | None) -> str | None:
    host = _host(url)
    if not host:
        return None
    host = host.removeprefix("www.")
    for suffix, provider in _KNOWN_ATS_SUFFIXES:
        if host == suffix or host.endswith("." + suffix):
            return provider
    labels = host.split(".")
    if len(labels) >= 2:
        return ".".join(labels[-2:])
    return host


def _same_site(left: str | None, right: str | None) -> bool:
    left_key = _site_key(left)
    right_key = _site_key(right)
    return bool(left_key and right_key and left_key == right_key)


def _visible_text(html: str | None) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["script", "style", "noscript"]):
        tag.decompose()
    return " ".join(soup.get_text(" ", strip=True).casefold().split())


def _has_phrase(text: str, phrase: str) -> bool:
    if not text or not phrase:
        return False
    pattern = rf"(?<![a-z0-9]){re.escape(phrase.casefold())}(?![a-z0-9])"
    return re.search(pattern, text) is not None


def _has_any(text: str, phrases: Iterable[str]) -> bool:
    return any(_has_phrase(text, phrase) for phrase in phrases)


def _has_application_form(soup: BeautifulSoup, text: str) -> bool:
    """Look for lightweight evidence of an application form."""

    for form in soup.find_all("form"):
        haystack = " ".join(
            [
                str(form.get("id") or ""),
                str(form.get("class") or ""),
                str(form.get("action") or ""),
                form.get_text(" ", strip=True),
            ]
        ).casefold()
        if any(
            token in haystack
            for token in ("application", "apply", "job_application")
        ):
            return True

    for field in soup.find_all(["input", "textarea", "select"]):
        name = str(field.get("name") or field.get("id") or "").casefold()
        field_type = str(field.get("type") or "").casefold()
        if field_type == "password":
            continue
        if any(
            token in name
            for token in (
                "first_name",
                "last_name",
                "full_name",
                "email",
                "resume",
                "cv",
                "cover_letter",
                "application",
            )
        ):
            return True

    return _has_any(
        text,
        (
            "submit application",
            "submit your application",
            "upload resume",
            "upload your resume",
            "application form",
            "resume/cv",
        ),
    )


def _has_login_markers(
    final_url: str, soup: BeautifulSoup, text: str
) -> bool:
    if _LOGIN_URL_RE.search(urlsplit(final_url).path or ""):
        return True
    if soup.find("input", {"type": "password"}) is not None:
        return True
    if _has_any(text, _LOGIN_TEXT_MARKERS):
        return True
    for heading in soup.find_all(["title", "h1", "h2"]):
        heading_text = " ".join(
            heading.get_text(" ", strip=True).casefold().split()
        )
        if _has_any(heading_text, ("login", "log in", "sign in")):
            return True
    return False


def _has_closed_markers(text: str) -> bool:
    return _has_any(text, _CLOSED_MARKERS)


def _is_generic_careers_url(url: str) -> bool:
    path = (urlsplit(url).path or "/").rstrip("/").casefold() or "/"
    generic = {
        "/",
        "/careers",
        "/career",
        "/jobs",
        "/job",
        "/about/careers",
        "/company/careers",
        "/home",
    }
    return path in generic


def _contains_job_title(text: str, job_title: str | None) -> bool:
    title = (job_title or "").strip().casefold()
    if not title:
        return False
    return _has_phrase(text, title)


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


@dataclass
class _FetchResult:
    response: httpx.Response | None = None
    http_status: int | None = None
    final_url: str | None = None
    error: str | None = None


class ApplicationLinkVerifier:
    """Async, browser-free verifier for application destinations."""

    def __init__(
        self,
        *,
        timeout: float = 20.0,
        max_concurrency: int = 8,
        per_host_concurrency: int = 2,
        max_retries: int = 2,
        backoff_base: float = 1.0,
        backoff_max: float = 30.0,
        jitter: float = 0.25,
        user_agent: str = DEFAULT_USER_AGENT,
        follow_redirects: bool = True,
    ) -> None:
        self.timeout = timeout
        self.max_concurrency = max(1, max_concurrency)
        self.per_host_concurrency = max(1, per_host_concurrency)
        self.max_retries = max(0, max_retries)
        self.backoff_base = max(0.0, backoff_base)
        self.backoff_max = max(0.0, backoff_max)
        self.jitter = max(0.0, jitter)
        self.user_agent = user_agent
        self.follow_redirects = follow_redirects

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def verify(
        self,
        job: NormalizedJob,
        *,
        ats_platform: str | None = None,
        raw_job: Mapping[str, Any] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> ApplicationLinkCheck:
        """Verify one job's application destination without mutating the job."""

        if client is not None:
            return await self._verify_with_client(
                job, ats_platform=ats_platform, raw_job=raw_job, client=client
            )

        async with httpx.AsyncClient(
            follow_redirects=self.follow_redirects,
            headers={"User-Agent": self.user_agent},
            limits=httpx.Limits(
                max_connections=max(self.max_concurrency * 2, 10),
                max_keepalive_connections=max(self.max_concurrency, 5),
            ),
        ) as owned_client:
            return await self._verify_with_client(
                job,
                ats_platform=ats_platform,
                raw_job=raw_job,
                client=owned_client,
            )

    async def verify_jobs(
        self,
        jobs: Iterable[NormalizedJob],
        *,
        ats_platform: str | None = None,
        raw_jobs: Iterable[Mapping[str, Any] | None] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> list[ApplicationLinkCheck]:
        """Verify jobs concurrently with bounded global and per-host limits."""

        job_list = list(jobs)
        raw_list = list(raw_jobs) if raw_jobs is not None else [None] * len(job_list)
        if len(raw_list) < len(job_list):
            raw_list.extend([None] * (len(job_list) - len(raw_list)))

        global_semaphore = asyncio.Semaphore(self.max_concurrency)
        host_semaphores: dict[str, asyncio.Semaphore] = {}

        async def run(
            job: NormalizedJob,
            raw_job: Mapping[str, Any] | None,
            active_client: httpx.AsyncClient,
        ) -> ApplicationLinkCheck:
            url = self._resolve_url(job, ats_platform, raw_job).url
            host = (_host(url) or "unknown").casefold()
            host_semaphore = host_semaphores.setdefault(
                host, asyncio.Semaphore(self.per_host_concurrency)
            )
            async with global_semaphore:
                async with host_semaphore:
                    try:
                        return await self._verify_with_client(
                            job,
                            ats_platform=ats_platform,
                            raw_job=raw_job,
                            client=active_client,
                        )
                    except Exception as exc:  # noqa: BLE001 - isolate single link failure
                        return ApplicationLinkCheck(
                            job_posting_url=job.job_posting_url,
                            application_url=url,
                            application_status=ApplicationLinkStatus.INCONCLUSIVE,
                            application_url_type=ApplicationUrlType.UNRESOLVED,
                            verification_method="httpx",
                            verification_status="inconclusive",
                            verified_at=utc_now(),
                            notes=f"{type(exc).__name__}: {exc}",
                        )

        if client is not None:
            return list(
                await asyncio.gather(
                    *(run(job, raw, client) for job, raw in zip(job_list, raw_list))
                )
            )

        async with httpx.AsyncClient(
            follow_redirects=self.follow_redirects,
            headers={"User-Agent": self.user_agent},
            limits=httpx.Limits(
                max_connections=max(self.max_concurrency * 2, 10),
                max_keepalive_connections=max(self.max_concurrency, 5),
            ),
        ) as owned_client:
            return list(
                await asyncio.gather(
                    *(
                        run(job, raw, owned_client)
                        for job, raw in zip(job_list, raw_list)
                    )
                )
            )

    # ------------------------------------------------------------------
    # URL resolution and fetching
    # ------------------------------------------------------------------

    def _resolve_url(
        self,
        job: NormalizedJob,
        ats_platform: str | None,
        raw_job: Mapping[str, Any] | None,
    ) -> ExtractedApplicationUrl:
        application_url = _as_str(job.application_url)
        if application_url is not None:
            platform = (ats_platform or "").strip().lower()
            posting_site = _site_key(job.job_posting_url)
            application_site = _site_key(application_url)
            if (
                posting_site is not None
                and application_site is not None
                and posting_site != application_site
            ):
                url_type = ApplicationUrlType.EXTERNAL
            elif (
                platform in {"greenhouse", "rippling", "zohorecruit"}
                or application_site == "greenhouse"
                or _extract_gh_jid(application_url) is not None
            ):
                url_type = ApplicationUrlType.SAME_PAGE
            else:
                url_type = ApplicationUrlType.DIRECT
            return ExtractedApplicationUrl(
                application_url, url_type, "job.application_url"
            )

        extracted = extract_application_url(raw_job, ats_platform)
        if extracted.url is not None:
            return extracted
        return ExtractedApplicationUrl(
            None,
            ApplicationUrlType.UNRESOLVED,
            extracted.source,
            extracted.notes or "No structured application URL was available.",
        )

    async def _verify_with_client(
        self,
        job: NormalizedJob,
        *,
        ats_platform: str | None,
        raw_job: Mapping[str, Any] | None,
        client: httpx.AsyncClient,
    ) -> ApplicationLinkCheck:
        extracted = self._resolve_url(job, ats_platform, raw_job)
        if extracted.url is None:
            return ApplicationLinkCheck(
                job_posting_url=job.job_posting_url,
                application_url=None,
                application_status=ApplicationLinkStatus.UNRESOLVED,
                application_url_type=ApplicationUrlType.UNRESOLVED,
                verification_method="httpx",
                verification_status="unresolved",
                verified_at=utc_now(),
                notes=extracted.notes,
            )

        if not extracted.url.lower().startswith(("http://", "https://")):
            return ApplicationLinkCheck(
                job_posting_url=job.job_posting_url,
                application_url=extracted.url,
                application_status=ApplicationLinkStatus.INCONCLUSIVE,
                application_url_type=extracted.url_type,
                verification_method="httpx",
                verification_status="inconclusive",
                verified_at=utc_now(),
                notes="Unsupported URL scheme for HTTP verification.",
            )

        fetch = await self._fetch(client, extracted.url)
        gh_jid = _is_custom_greenhouse_embed(extracted.url)
        if fetch.response is None:
            if gh_jid is not None:
                return ApplicationLinkCheck(
                    job_posting_url=job.job_posting_url,
                    application_url=extracted.url,
                    application_status=ApplicationLinkStatus.SAME_PAGE_APPLICATION,
                    application_url_type=ApplicationUrlType.SAME_PAGE,
                    verification_method="httpx",
                    verification_status="verified",
                    http_status=fetch.http_status,
                    final_url=fetch.final_url or extracted.url,
                    verified_at=utc_now(),
                    notes=(
                        f"Custom corporate career URL carries Greenhouse gh_jid={gh_jid}; "
                        f"corporate frontend blocked direct inspection ({fetch.error or 'request error'})."
                    ),
                )
            return ApplicationLinkCheck(
                job_posting_url=job.job_posting_url,
                application_url=extracted.url,
                application_status=ApplicationLinkStatus.INCONCLUSIVE,
                application_url_type=extracted.url_type,
                verification_method="httpx",
                verification_status="inconclusive",
                http_status=fetch.http_status,
                final_url=fetch.final_url or extracted.url,
                verified_at=utc_now(),
                notes=fetch.error or "HTTP request failed before a response.",
            )

        if (
            fetch.response.status_code == 403
            and (ats_platform or "").strip().lower() == "smartrecruiters"
            and _site_key(extracted.url) == "smartrecruiters"
        ):
            posting_candidate = _as_str(job.job_posting_url)
            if (
                posting_candidate
                and posting_candidate != extracted.url
                and (_host(posting_candidate) or "") == "jobs.smartrecruiters.com"
            ):
                fallback_fetch = await self._fetch(client, posting_candidate)
                if fallback_fetch.response is not None and fallback_fetch.response.status_code != 403:
                    return self._classify(
                        job,
                        ExtractedApplicationUrl(
                            extracted.url,
                            ApplicationUrlType.SAME_PAGE,
                            f"{extracted.source}+posting_fallback",
                        ),
                        fallback_fetch.response,
                        original_url=extracted.url,
                        custom_gh_jid=gh_jid,
                    )

        return self._classify(
            job,
            extracted,
            fetch.response,
            original_url=extracted.url,
            custom_gh_jid=gh_jid,
        )

    async def _fetch(
        self, client: httpx.AsyncClient, url: str
    ) -> _FetchResult:
        last_status: int | None = None
        last_final: str | None = url
        last_error: str | None = None

        for attempt in range(self.max_retries + 1):
            try:
                response = await client.get(
                    url,
                    timeout=self.timeout,
                    follow_redirects=self.follow_redirects,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt >= self.max_retries:
                    return _FetchResult(
                        http_status=last_status,
                        final_url=last_final,
                        error=last_error,
                    )
                await asyncio.sleep(self._retry_delay(attempt))
                continue

            last_status = response.status_code
            last_final = str(response.url)

            if response.status_code == 429:
                last_error = "HTTP 429 rate limited"
                if attempt >= self.max_retries:
                    return _FetchResult(response, last_status, last_final)
                await asyncio.sleep(
                    self._retry_delay(
                        attempt, retry_after=self._retry_after_seconds(response)
                    )
                )
                continue

            if response.status_code >= 500:
                last_error = f"HTTP {response.status_code}"
                if attempt >= self.max_retries:
                    return _FetchResult(response, last_status, last_final)
                await asyncio.sleep(self._retry_delay(attempt))
                continue

            return _FetchResult(response, last_status, last_final)

        return _FetchResult(
            http_status=last_status, final_url=last_final, error=last_error
        )

    def _retry_delay(self, attempt: int, *, retry_after: float | None = None) -> float:
        if retry_after is not None:
            base = min(self.backoff_max, max(0.0, retry_after))
        else:
            base = min(self.backoff_max, self.backoff_base * (2**attempt))
        return base + random.uniform(0.0, self.jitter)

    @staticmethod
    def _retry_after_seconds(response: httpx.Response) -> float | None:
        value = response.headers.get("Retry-After")
        if not value:
            return None
        try:
            return float(value)
        except ValueError:
            return None

    # ------------------------------------------------------------------
    # Classification
    # ------------------------------------------------------------------

    def _classify(
        self,
        job: NormalizedJob,
        extracted: ExtractedApplicationUrl,
        response: httpx.Response,
        *,
        original_url: str,
        custom_gh_jid: str | None = None,
    ) -> ApplicationLinkCheck:
        final_url = str(response.url)
        status = response.status_code
        text = _visible_text(response.text)
        soup = BeautifulSoup(response.text or "", "html.parser")
        same_site = _same_site(original_url, final_url)
        job_title_present = _contains_job_title(text, job.job_title)
        has_form = _has_application_form(soup, text)

        def result(
            application_status: ApplicationLinkStatus,
            verification_status: str,
            notes: str,
        ) -> ApplicationLinkCheck:
            return ApplicationLinkCheck(
                job_posting_url=job.job_posting_url,
                application_url=original_url,
                application_status=application_status,
                application_url_type=extracted.url_type,
                verification_method="httpx",
                verification_status=verification_status,
                http_status=status,
                final_url=final_url,
                verified_at=utc_now(),
                notes=notes,
            )

        if status == 429:
            return result(
                ApplicationLinkStatus.RATE_LIMITED,
                "rate_limited",
                "Verification was rate limited by the destination.",
            )

        if status == 401:
            return result(
                ApplicationLinkStatus.LOGIN_REQUIRED,
                "login_required",
                "Destination returned HTTP 401 and requires authentication.",
            )

        if status == 403:
            if _has_login_markers(final_url, soup, text):
                return result(
                    ApplicationLinkStatus.LOGIN_REQUIRED,
                    "login_required",
                    "HTTP 403 and login markers indicate authentication is required.",
                )
            if custom_gh_jid is not None:
                return result(
                    ApplicationLinkStatus.SAME_PAGE_APPLICATION,
                    "verified",
                    f"HTTP 403 from bot-protected corporate frontend for confirmed Greenhouse posting (gh_jid={custom_gh_jid}).",
                )
            return result(
                ApplicationLinkStatus.INCONCLUSIVE,
                "inconclusive",
                "HTTP 403 prevented verification; the link is not treated as dead.",
            )

        if status in (404, 410):
            if status == 410 or _has_closed_markers(text):
                return result(
                    ApplicationLinkStatus.CLOSED,
                    "closed",
                    f"HTTP {status} confirms the vacancy is no longer available.",
                )
            return result(
                ApplicationLinkStatus.UNAVAILABLE,
                "unavailable",
                f"HTTP {status} confirms the destination is unavailable.",
            )

        if status >= 500:
            if custom_gh_jid is not None:
                return result(
                    ApplicationLinkStatus.SAME_PAGE_APPLICATION,
                    "verified",
                    f"HTTP {status} from corporate frontend for confirmed Greenhouse posting (gh_jid={custom_gh_jid}).",
                )
            return result(
                ApplicationLinkStatus.INCONCLUSIVE,
                "inconclusive",
                f"HTTP {status} is a server error; usability could not be established.",
            )

        if status < 200 or status >= 400:
            return result(
                ApplicationLinkStatus.INCONCLUSIVE,
                "inconclusive",
                f"Unexpected HTTP {status}; usability could not be established.",
            )

        if _has_closed_markers(text):
            return result(
                ApplicationLinkStatus.CLOSED,
                "closed",
                "The page confirms the vacancy is closed.",
            )

        if _has_login_markers(final_url, soup, text):
            return result(
                ApplicationLinkStatus.LOGIN_REQUIRED,
                "login_required",
                "The destination is a login or authentication page.",
            )

        if _is_generic_careers_url(final_url) and not job_title_present and not has_form:
            return result(
                ApplicationLinkStatus.INCONCLUSIVE,
                "inconclusive",
                "The destination redirected to a generic careers page rather than "
                "a job-specific application destination.",
            )

        posting_site = _site_key(job.job_posting_url)
        final_site = _site_key(final_url)
        if not same_site or (
            posting_site is not None
            and final_site is not None
            and posting_site != final_site
        ):
            return result(
                ApplicationLinkStatus.EXTERNAL_PORTAL,
                "external_portal",
                f"The application destination belongs to another provider at {final_url}.",
            )

        if extracted.url_type is ApplicationUrlType.SAME_PAGE:
            if has_form or (job_title_present and _has_any(text, _APPLICATION_TEXT_MARKERS)):
                return result(
                    ApplicationLinkStatus.SAME_PAGE_APPLICATION,
                    "verified",
                    "Application form markers were confirmed on the job page.",
                )
            if (
                final_site in {"smartrecruiters", "zohorecruit", "startup_jobs"}
                and same_site
                and not _is_generic_careers_url(final_url)
            ):
                return result(
                    ApplicationLinkStatus.SAME_PAGE_APPLICATION,
                    "verified",
                    f"Official {final_site} job detail page responded HTTP {status}.",
                )
            if custom_gh_jid is not None:
                return result(
                    ApplicationLinkStatus.SAME_PAGE_APPLICATION,
                    "verified",
                    f"Custom corporate career page embeds Greenhouse posting (gh_jid={custom_gh_jid}).",
                )
            return result(
                ApplicationLinkStatus.INCONCLUSIVE,
                "inconclusive",
                "The job page responded, but no application-form markers were found.",
            )

        if (
            final_site == "smartrecruiters"
            and (urlsplit(final_url).hostname or "").casefold() == "jobs.smartrecruiters.com"
            and same_site
            and not _is_generic_careers_url(final_url)
        ):
            return result(
                ApplicationLinkStatus.SAME_PAGE_APPLICATION,
                "verified",
                "Official jobs.smartrecruiters.com job posting responded HTTP 200 without closed/login markers.",
            )

        if has_form or job_title_present or _has_any(text, _APPLICATION_TEXT_MARKERS):
            return result(
                ApplicationLinkStatus.VERIFIED,
                "verified",
                "Destination responded with an application form or job-specific content.",
            )

        return result(
            ApplicationLinkStatus.INCONCLUSIVE,
            "inconclusive",
            "HTTP 200 alone does not prove the application is usable.",
        )


async def verify_application_url(
    target: NormalizedJob | str,
    *,
    ats_platform: str | None = None,
    raw_job: Mapping[str, Any] | None = None,
    job_title: str | None = None,
    job_posting_url: str | None = None,
    verifier: ApplicationLinkVerifier | None = None,
    client: httpx.AsyncClient | None = None,
) -> ApplicationLinkCheck:
    """Convenience wrapper that accepts a job model or a bare application URL."""

    if isinstance(target, NormalizedJob):
        job = target
    else:
        job = NormalizedJob(
            job_title=job_title or "",
            application_url=str(target),
            job_posting_url=job_posting_url,
        )
    return await (verifier or ApplicationLinkVerifier()).verify(
        job,
        ats_platform=ats_platform,
        raw_job=raw_job,
        client=client,
    )
