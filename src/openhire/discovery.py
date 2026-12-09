"""Candidate URL normalization, classification, and provenance merging.

The harvester receives URLs from very different sources. This module turns each
URL into a structured classification (masterplan Section 4.4) and only extracts
a board identifier when the URL structure is understood. It never assumes that
the last path segment is a company identifier.

It also implements the optional, replaceable search-provider interface. A search
provider is supplementary; failures are handled by the harvester and must never
prevent board harvesting or polling.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Iterable, Mapping
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .models import CandidateBoard

UTC = timezone.utc


class CandidateClassification(StrEnum):
    """Candidate URL classifications from masterplan Section 4.4."""

    COMPANY_BOARD = "company_board"
    INDIVIDUAL_JOB = "individual_job"
    CAREERS_LANDING = "careers_landing"
    UNSUPPORTED = "unsupported"
    INVALID = "invalid"


ATS_HOSTS: dict[str, str] = {
    "jobs.lever.co": "lever",
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
    "jobs.ashbyhq.com": "ashby",
    "apply.workable.com": "workable",
    "jobs.smartrecruiters.com": "smartrecruiters",
    "ats.rippling.com": "rippling",
}

SUPPORTED_PLATFORMS: tuple[str, ...] = (
    "lever",
    "greenhouse",
    "ashby",
    "workable",
    "smartrecruiters",
    "rippling",
    "recruitee",
    "zohorecruit",
    "keka",
    "startup_jobs",
)
OPT_IN_PLATFORMS: frozenset[str] = frozenset({"startup_jobs"})
DEFAULT_PLATFORMS: tuple[str, ...] = tuple(
    p for p in SUPPORTED_PLATFORMS if p not in OPT_IN_PLATFORMS
)

CASE_SENSITIVE_PLATFORMS: frozenset[str] = frozenset({"smartrecruiters"})


def is_case_sensitive_platform(platform: str | None) -> bool:
    """Return True when a platform requires preserving board identifier casing."""

    return (platform or "").strip().lower() in CASE_SENSITIVE_PLATFORMS


COMMON_CRAWL_URL_PATTERNS: tuple[str, ...] = (
    "jobs.lever.co/*",
    "boards.greenhouse.io/*",
    "job-boards.greenhouse.io/*",
    "jobs.ashbyhq.com/*",
    "apply.workable.com/*",
    "jobs.smartrecruiters.com/*",
    "ats.rippling.com/*",
    "*.recruitee.com/*",
    "*.zohorecruit.in/*",
    "*.zohorecruit.com/*",
    "*.keka.com/careers*",
)

_CAREER_PATH_WORDS = {
    "career",
    "careers",
    "jobs",
    "job",
    "join",
    "join-us",
    "work-with-us",
    "hiring",
    "opportunities",
}

_RESERVED_IDENTIFIERS = {
    "favicon.ico",
    "robots.txt",
    "sitemap.xml",
    "sitemaps.xml",
    "manifest.json",
    "ads.txt",
    "security.txt",
    "humans.txt",
    "index.html",
    "assets",
    "static",
    "api",
    "v1",
    "embed",
    "health",
    "status",
    "null",
    "undefined",
}

_STATIC_FILE_EXTENSIONS = (
    ".xml",
    ".html",
    ".htm",
    ".php",
    ".aspx",
    ".jsp",
    ".txt",
    ".json",
    ".js",
    ".css",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".pdf",
    ".map",
    ".woff",
    ".woff2",
)

# Board identifiers are company slugs, not arbitrary URL path text. A strict
# pattern keeps historical-index artifacts such as "$10.2K", "*", "...",
# ".sitemap.xml", "${company}", "11:11Media", and "1pyra)mid_health&care" out of
# the registry before any live validation request is spent on them. A dot is
# only allowed inside an identifier, never as the first or last character, and
# consecutive dots ("..") are rejected.
_SLUG_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9\-._&+]*[A-Za-z0-9])?$")


@dataclass(frozen=True)
class UrlInfo:
    """Structured result of normalizing and classifying one URL."""

    original_url: str
    normalized_url: str
    classification: CandidateClassification
    ats_platform: str | None = None
    board_identifier: str | None = None
    board_url: str | None = None
    job_identifier: str | None = None
    reason: str | None = None

    @property
    def is_board_candidate(self) -> bool:
        return self.classification in (
            CandidateClassification.COMPANY_BOARD,
            CandidateClassification.INDIVIDUAL_JOB,
        )


def _validate_normalized_identifier(value: str) -> str | None:
    """Validate an already-decoded board identifier string."""

    if not value or len(value) > 200:
        return None
    if value in {".", ".."} or ".." in value:
        return None
    if "/" in value or "\\" in value:
        return None
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        return None
    lowered = value.lower()
    if lowered in _RESERVED_IDENTIFIERS:
        return None
    if lowered.endswith(_STATIC_FILE_EXTENSIONS):
        return None
    if not _SLUG_RE.fullmatch(value):
        return None
    return value


def is_valid_board_identifier(identifier: str) -> bool:
    """Return True when ``identifier`` is a valid normalized company slug."""

    if not isinstance(identifier, str):
        return False
    return _validate_normalized_identifier(identifier.strip()) is not None


def _clean_identifier(raw_segment: str) -> str | None:
    """Validate and decode one board-identifier path segment."""

    try:
        value = unquote(raw_segment).strip()
    except (TypeError, ValueError):
        return None

    return _validate_normalized_identifier(value)


def _canonical_board_url(platform: str, host: str, identifier: str) -> str:
    encoded = quote(identifier, safe="-._~")
    if platform == "lever":
        return f"https://jobs.lever.co/{encoded}"
    if platform == "greenhouse":
        return f"https://{host}/{encoded}"
    if platform == "ashby":
        return f"https://jobs.ashbyhq.com/{encoded}"
    if platform == "workable":
        return f"https://apply.workable.com/{encoded}"
    if platform == "smartrecruiters":
        return f"https://jobs.smartrecruiters.com/{encoded}"
    if platform == "rippling":
        return f"https://ats.rippling.com/{encoded}/jobs"
    if platform == "recruitee":
        return f"https://{encoded}.recruitee.com"
    if platform == "zohorecruit":
        domain = "zohorecruit.com" if host.endswith(".zohorecruit.com") else "zohorecruit.in"
        return f"https://{encoded}.{domain}/jobs/Careers"
    if platform == "keka":
        return f"https://{encoded}.keka.com/careers"
    if platform == "startup_jobs":
        return f"https://startup.jobs/roles/{encoded}"
    return f"https://{host}/{encoded}"


def _segments_for_path(path: str) -> list[str] | None:
    """Split and validate a raw URL path before decoding it."""

    raw_segments = [segment for segment in (path or "/").split("/") if segment]
    for segment in raw_segments:
        lowered = segment.lower()
        if segment in {".", ".."} or "\\" in segment:
            return None
        if "%2f" in lowered or "%5c" in lowered:
            return None

    decoded: list[str] = []
    for segment in raw_segments:
        try:
            value = unquote(segment)
        except (TypeError, ValueError):
            return None
        if "/" in value or "\\" in value or "\x00" in value:
            return None
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            return None
        decoded.append(value)
    return decoded


def _invalid(original_url: str, reason: str) -> UrlInfo:
    return UrlInfo(
        original_url=original_url,
        normalized_url=original_url.strip(),
        classification=CandidateClassification.INVALID,
        reason=reason,
    )


def classify_candidate_url(url: str) -> UrlInfo:
    """Normalize and classify one candidate URL.

    Board identifiers are extracted only for the known URL structures of Lever,
    Greenhouse, and Ashby. Individual job URLs still yield the board identifier
    because they legitimately reveal which company board owns the posting.
    """

    if not isinstance(url, str):
        return _invalid(str(url), "URL is not a string")

    original = url.strip()
    if not original:
        return _invalid(original, "URL is empty")

    try:
        parts = urlsplit(original)
    except ValueError as exc:
        return _invalid(original, f"Malformed URL: {exc}")

    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        return _invalid(original, "Only http and https URLs are supported")
    if not parts.hostname:
        return _invalid(original, "URL has no hostname")
    if parts.username or parts.password:
        return _invalid(original, "URLs containing credentials are not accepted")

    host = parts.hostname.lower().strip(".")
    segments = _segments_for_path(parts.path)
    if segments is None:
        return _invalid(original, "URL path contains unsafe or encoded separators")

    query = parse_qs(parts.query, keep_blank_values=True)
    platform = ATS_HOSTS.get(host)

    if platform is None and host in {"recruitee.com", "www.recruitee.com"}:
        return UrlInfo(
            original_url=original,
            normalized_url=f"{scheme}://{parts.netloc}/",
            classification=CandidateClassification.UNSUPPORTED,
            ats_platform="recruitee",
            reason="Recruitee root has no company subdomain",
        )

    if platform is None and host.endswith(".recruitee.com"):
        subdomain = host.removesuffix(".recruitee.com")
        if (
            not subdomain
            or "." in subdomain
            or subdomain
            in {
                "www",
                "api",
                "app",
                "help",
                "blog",
                "careers",
                "docs",
                "support",
                "status",
                "mail",
                "cdn",
                "assets",
            }
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=original.split("#", 1)[0],
                classification=CandidateClassification.UNSUPPORTED,
                ats_platform="recruitee",
                reason="Non-company Recruitee subdomain",
            )
        identifier = _clean_identifier(subdomain)
        if identifier is None:
            return _invalid(original, "Invalid Recruitee board subdomain")
        board_url = _canonical_board_url("recruitee", host, identifier)
        if not segments or (
            len(segments) == 1
            and segments[0].lower() in {"o", "offers", "jobs", "en"}
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.COMPANY_BOARD,
                ats_platform="recruitee",
                board_identifier=identifier,
                board_url=board_url,
            )
        if (
            len(segments) >= 2
            and segments[0].lower() in {"o", "offers", "jobs"}
            and segments[1].strip()
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.INDIVIDUAL_JOB,
                ats_platform="recruitee",
                board_identifier=identifier,
                board_url=board_url,
                job_identifier=segments[1].strip(),
            )
        return UrlInfo(
            original_url=original,
            normalized_url=board_url,
            classification=CandidateClassification.UNSUPPORTED,
            ats_platform="recruitee",
            board_identifier=identifier,
            board_url=board_url,
            reason="Unsupported Recruitee path structure",
        )

    if platform is None and (
        host in {"zohorecruit.in", "www.zohorecruit.in", "zohorecruit.com", "www.zohorecruit.com"}
        or host.endswith(".zohorecruit.in")
        or host.endswith(".zohorecruit.com")
    ):
        suffix = ".zohorecruit.com" if host.endswith(".zohorecruit.com") else ".zohorecruit.in"
        if host in {"zohorecruit.in", "www.zohorecruit.in", "zohorecruit.com", "www.zohorecruit.com"}:
            return UrlInfo(
                original_url=original,
                normalized_url=f"{scheme}://{parts.netloc}/",
                classification=CandidateClassification.UNSUPPORTED,
                ats_platform="zohorecruit",
                reason="Zoho Recruit root has no company subdomain",
            )
        subdomain = host.removesuffix(suffix)
        if (
            not subdomain
            or "." in subdomain
            or subdomain
            in {
                "www",
                "api",
                "app",
                "help",
                "blog",
                "docs",
                "support",
                "status",
                "mail",
                "cdn",
                "assets",
                "recruit",
                "accounts",
            }
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=original.split("#", 1)[0],
                classification=CandidateClassification.UNSUPPORTED,
                ats_platform="zohorecruit",
                reason="Non-company Zoho Recruit subdomain",
            )
        identifier = _clean_identifier(subdomain)
        if identifier is None:
            return _invalid(original, "Invalid Zoho Recruit board subdomain")
        board_url = _canonical_board_url("zohorecruit", host, identifier)
        lowered = [segment.lower() for segment in segments]
        if (
            not lowered
            or lowered == ["careers"]
            or lowered == ["jobs"]
            or lowered == ["jobs", "careers"]
            or lowered == ["recruit", "portal.na"]
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.COMPANY_BOARD,
                ats_platform="zohorecruit",
                board_identifier=identifier,
                board_url=board_url,
            )
        if len(lowered) >= 3 and lowered[:2] == ["jobs", "careers"] and segments[2].strip():
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.INDIVIDUAL_JOB,
                ats_platform="zohorecruit",
                board_identifier=identifier,
                board_url=board_url,
                job_identifier=segments[2].strip(),
            )
        return UrlInfo(
            original_url=original,
            normalized_url=board_url,
            classification=CandidateClassification.UNSUPPORTED,
            ats_platform="zohorecruit",
            board_identifier=identifier,
            board_url=board_url,
            reason="Unsupported Zoho Recruit path structure",
        )

    if platform is None and host in {"startup.jobs", "www.startup.jobs"}:
        role_param = query.get("role", [None])[0]
        if segments[:2] == ["feeds", "jobs"] and isinstance(role_param, str) and role_param.strip():
            identifier = _clean_identifier(role_param.strip())
            if identifier is None:
                return _invalid(original, "Invalid startup.jobs feed role")
            board_url = _canonical_board_url("startup_jobs", host, identifier)
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.COMPANY_BOARD,
                ats_platform="startup_jobs",
                board_identifier=identifier,
                board_url=board_url,
            )
        if len(segments) >= 2 and segments[0].lower() == "roles" and segments[1].strip():
            identifier = _clean_identifier(segments[1].strip())
            if identifier is None:
                return _invalid(original, "Invalid startup.jobs role board")
            board_url = _canonical_board_url("startup_jobs", host, identifier)
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.COMPANY_BOARD,
                ats_platform="startup_jobs",
                board_identifier=identifier,
                board_url=board_url,
            )
        return UrlInfo(
            original_url=original,
            normalized_url=original.split("#", 1)[0],
            classification=CandidateClassification.UNSUPPORTED,
            ats_platform="startup_jobs",
            reason="Unsupported startup.jobs URL path",
        )

    if platform is None and (host in {"keka.com", "www.keka.com"} or host.endswith(".keka.com")):
        if host in {"keka.com", "www.keka.com"}:
            return UrlInfo(
                original_url=original,
                normalized_url=f"{scheme}://{parts.netloc}/",
                classification=CandidateClassification.UNSUPPORTED,
                ats_platform="keka",
                reason="Keka root has no company subdomain",
            )
        subdomain = host.removesuffix(".keka.com")
        if (
            not subdomain
            or "." in subdomain
            or subdomain
            in {
                "www",
                "api",
                "app",
                "help",
                "blog",
                "docs",
                "support",
                "status",
                "mail",
                "cdn",
                "assets",
                "hr",
                "csdemo",
                "login",
            }
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=original.split("#", 1)[0],
                classification=CandidateClassification.UNSUPPORTED,
                ats_platform="keka",
                reason="Non-company Keka subdomain",
            )
        identifier = _clean_identifier(subdomain)
        if identifier is None:
            return _invalid(original, "Invalid Keka board subdomain")
        board_url = _canonical_board_url("keka", host, identifier)
        lowered = [segment.lower() for segment in segments]
        if lowered == ["careers"]:
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.COMPANY_BOARD,
                ats_platform="keka",
                board_identifier=identifier,
                board_url=board_url,
            )
        if (
            len(lowered) >= 3
            and lowered[0] == "careers"
            and lowered[1] in {"jobdetails", "applyjob"}
            and segments[2].strip()
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.INDIVIDUAL_JOB,
                ats_platform="keka",
                board_identifier=identifier,
                board_url=board_url,
                job_identifier=segments[2].strip(),
            )
        if len(lowered) >= 2 and lowered[:2] == ["careers", "api"]:
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.COMPANY_BOARD,
                ats_platform="keka",
                board_identifier=identifier,
                board_url=board_url,
            )
        return UrlInfo(
            original_url=original,
            normalized_url=board_url,
            classification=CandidateClassification.UNSUPPORTED,
            ats_platform="keka",
            board_identifier=identifier,
            board_url=board_url,
            reason="Unsupported Keka path structure",
        )

    if platform is None:
        lowered_segments = {segment.lower() for segment in segments}
        if lowered_segments & _CAREER_PATH_WORDS or "career" in host:
            return UrlInfo(
                original_url=original,
                normalized_url=original.split("#", 1)[0],
                classification=CandidateClassification.CAREERS_LANDING,
                reason="Non-ATS careers/jobs landing page",
            )
        return UrlInfo(
            original_url=original,
            normalized_url=original.split("#", 1)[0],
            classification=CandidateClassification.UNSUPPORTED,
            reason="Unsupported host or ATS",
        )

    if not segments:
        return UrlInfo(
            original_url=original,
            normalized_url=f"{scheme}://{parts.netloc}/",
            classification=CandidateClassification.CAREERS_LANDING,
            ats_platform=platform,
            reason="ATS root has no company-board identifier",
        )

    if platform == "lever":
        identifier = _clean_identifier(segments[0])
        if identifier is None:
            return _invalid(original, "Invalid Lever board identifier")

        board_url = _canonical_board_url(platform, host, identifier)
        if len(segments) == 1:
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.COMPANY_BOARD,
                ats_platform=platform,
                board_identifier=identifier,
                board_url=board_url,
            )

        job_identifier = segments[1].strip() or None
        if job_identifier is None or job_identifier.lower() in {"apply", "embed"}:
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.UNSUPPORTED,
                ats_platform=platform,
                board_identifier=identifier,
                board_url=board_url,
                reason="Lever path has no job identifier",
            )
        return UrlInfo(
            original_url=original,
            normalized_url=board_url,
            classification=CandidateClassification.INDIVIDUAL_JOB,
            ats_platform=platform,
            board_identifier=identifier,
            board_url=board_url,
            job_identifier=job_identifier,
        )

    if platform == "greenhouse":
        first = segments[0].lower()

        if first == "embed":
            if len(segments) >= 2 and segments[1].lower() in {"job_board", "jobboard"}:
                identifier_value = (
                    query.get("for", [None])[0]
                    if query.get("for")
                    else (segments[2] if len(segments) > 2 else None)
                )
                identifier = (
                    _clean_identifier(identifier_value)
                    if isinstance(identifier_value, str)
                    else None
                )
                if identifier is None:
                    return _invalid(original, "Greenhouse embed URL has no valid board token")
                board_url = _canonical_board_url(platform, host, identifier)
                return UrlInfo(
                    original_url=original,
                    normalized_url=board_url,
                    classification=CandidateClassification.COMPANY_BOARD,
                    ats_platform=platform,
                    board_identifier=identifier,
                    board_url=board_url,
                )

            if len(segments) >= 2 and segments[1].lower() in {"job_app", "jobapp"}:
                identifier_value = (
                    query.get("for", [None])[0]
                    if query.get("for")
                    else (segments[2] if len(segments) > 2 else None)
                )
                identifier = (
                    _clean_identifier(identifier_value)
                    if isinstance(identifier_value, str)
                    else None
                )
                if identifier is None:
                    return _invalid(original, "Greenhouse embed URL has no valid board token")
                board_url = _canonical_board_url(platform, host, identifier)
                job_identifier = (
                    query.get("token", [None])[0] if query.get("token") else None
                )
                return UrlInfo(
                    original_url=original,
                    normalized_url=board_url,
                    classification=CandidateClassification.INDIVIDUAL_JOB,
                    ats_platform=platform,
                    board_identifier=identifier,
                    board_url=board_url,
                    job_identifier=job_identifier,
                )

            return UrlInfo(
                original_url=original,
                normalized_url=original.split("#", 1)[0],
                classification=CandidateClassification.UNSUPPORTED,
                ats_platform=platform,
                reason="Unsupported Greenhouse embed path",
            )

        identifier = _clean_identifier(segments[0])
        if identifier is None:
            return _invalid(original, "Invalid Greenhouse board token")
        board_url = _canonical_board_url(platform, host, identifier)

        if len(segments) == 1:
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.COMPANY_BOARD,
                ats_platform=platform,
                board_identifier=identifier,
                board_url=board_url,
            )

        second = segments[1].lower()
        if second == "jobs":
            if len(segments) == 2:
                return UrlInfo(
                    original_url=original,
                    normalized_url=board_url,
                    classification=CandidateClassification.COMPANY_BOARD,
                    ats_platform=platform,
                    board_identifier=identifier,
                    board_url=board_url,
                )
            job_identifier = segments[2].strip() or None
            if job_identifier is None:
                return UrlInfo(
                    original_url=original,
                    normalized_url=board_url,
                    classification=CandidateClassification.UNSUPPORTED,
                    ats_platform=platform,
                    board_identifier=identifier,
                    board_url=board_url,
                    reason="Greenhouse job path has no job identifier",
                )
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.INDIVIDUAL_JOB,
                ats_platform=platform,
                board_identifier=identifier,
                board_url=board_url,
                job_identifier=job_identifier,
            )

        if second in {"job", "postings"} and len(segments) >= 3:
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.INDIVIDUAL_JOB,
                ats_platform=platform,
                board_identifier=identifier,
                board_url=board_url,
                job_identifier=segments[2],
            )

        return UrlInfo(
            original_url=original,
            normalized_url=board_url,
            classification=CandidateClassification.UNSUPPORTED,
            ats_platform=platform,
            board_identifier=identifier,
            board_url=board_url,
            reason="Unsupported Greenhouse path structure",
        )

    if platform == "workable":
        first = segments[0].lower()
        if first in {"j", "api", "accounts", "embed", "careers", "events"}:
            return UrlInfo(
                original_url=original,
                normalized_url=original.split("#", 1)[0],
                classification=CandidateClassification.UNSUPPORTED,
                ats_platform=platform,
                reason="Workable URL has no company-board identifier",
            )
        identifier = _clean_identifier(segments[0])
        if identifier is None:
            return _invalid(original, "Invalid Workable board identifier")
        board_url = _canonical_board_url(platform, host, identifier)
        if len(segments) == 1 or (
            len(segments) == 2 and segments[1].lower() == "jobs"
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.COMPANY_BOARD,
                ats_platform=platform,
                board_identifier=identifier,
                board_url=board_url,
            )
        if (
            len(segments) >= 3
            and segments[1].lower() in {"j", "jobs"}
            and segments[2].strip()
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.INDIVIDUAL_JOB,
                ats_platform=platform,
                board_identifier=identifier,
                board_url=board_url,
                job_identifier=segments[2].strip(),
            )
        return UrlInfo(
            original_url=original,
            normalized_url=board_url,
            classification=CandidateClassification.UNSUPPORTED,
            ats_platform=platform,
            board_identifier=identifier,
            board_url=board_url,
            reason="Unsupported Workable path structure",
        )

    if platform == "smartrecruiters":
        first = segments[0].lower()
        if first in {
            "ni",
            "oneclick-ui",
            "external-referrals",
            "api",
            "embed",
            "careers",
        }:
            return UrlInfo(
                original_url=original,
                normalized_url=original.split("#", 1)[0],
                classification=CandidateClassification.UNSUPPORTED,
                ats_platform=platform,
                reason="SmartRecruiters URL has no company-board identifier",
            )
        # SmartRecruiters identifiers can be case-sensitive; preserve segments[0] casing.
        identifier = _clean_identifier(segments[0])
        if identifier is None:
            return _invalid(original, "Invalid SmartRecruiters board identifier")
        board_url = _canonical_board_url(platform, host, identifier)
        if len(segments) == 1 or (
            len(segments) == 2 and segments[1].lower() == "postings"
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.COMPANY_BOARD,
                ats_platform=platform,
                board_identifier=identifier,
                board_url=board_url,
            )
        job_identifier = segments[1].strip() or None
        if job_identifier is None:
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.UNSUPPORTED,
                ats_platform=platform,
                board_identifier=identifier,
                board_url=board_url,
                reason="SmartRecruiters path has no job identifier",
            )
        return UrlInfo(
            original_url=original,
            normalized_url=board_url,
            classification=CandidateClassification.INDIVIDUAL_JOB,
            ats_platform=platform,
            board_identifier=identifier,
            board_url=board_url,
            job_identifier=job_identifier,
        )

    if platform == "rippling":
        first = segments[0].lower()
        if first in {"api", "embed", "apply"}:
            return UrlInfo(
                original_url=original,
                normalized_url=original.split("#", 1)[0],
                classification=CandidateClassification.UNSUPPORTED,
                ats_platform=platform,
                reason="Rippling URL has no company-board identifier",
            )
        identifier = _clean_identifier(segments[0])
        if identifier is None:
            return _invalid(original, "Invalid Rippling board identifier")
        board_url = _canonical_board_url(platform, host, identifier)
        if len(segments) == 1 or (
            len(segments) == 2 and segments[1].lower() == "jobs"
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.COMPANY_BOARD,
                ats_platform=platform,
                board_identifier=identifier,
                board_url=board_url,
            )
        if (
            len(segments) >= 3
            and segments[1].lower() == "jobs"
            and segments[2].strip()
        ):
            return UrlInfo(
                original_url=original,
                normalized_url=board_url,
                classification=CandidateClassification.INDIVIDUAL_JOB,
                ats_platform=platform,
                board_identifier=identifier,
                board_url=board_url,
                job_identifier=segments[2].strip(),
            )
        return UrlInfo(
            original_url=original,
            normalized_url=board_url,
            classification=CandidateClassification.UNSUPPORTED,
            ats_platform=platform,
            board_identifier=identifier,
            board_url=board_url,
            reason="Unsupported Rippling path structure",
        )

    # Ashby
    identifier = _clean_identifier(segments[0])
    if identifier is None:
        return _invalid(original, "Invalid Ashby board identifier")
    board_url = _canonical_board_url(platform, host, identifier)

    if len(segments) == 1:
        return UrlInfo(
            original_url=original,
            normalized_url=board_url,
            classification=CandidateClassification.COMPANY_BOARD,
            ats_platform=platform,
            board_identifier=identifier,
            board_url=board_url,
        )

    second = segments[1].strip()
    if not second or second.lower() in {"apply", "application", "embed"}:
        return UrlInfo(
            original_url=original,
            normalized_url=board_url,
            classification=CandidateClassification.UNSUPPORTED,
            ats_platform=platform,
            board_identifier=identifier,
            board_url=board_url,
            reason="Ashby path has no job identifier",
        )

    return UrlInfo(
        original_url=original,
        normalized_url=board_url,
        classification=CandidateClassification.INDIVIDUAL_JOB,
        ats_platform=platform,
        board_identifier=identifier,
        board_url=board_url,
        job_identifier=second,
    )


# Friendly aliases for callers that use normalization terminology.
normalize_candidate_url = classify_candidate_url
classify_url = classify_candidate_url


def candidate_board_from_url(
    url: str,
    *,
    discovery_source: str,
    source_url: str | None = None,
    source_timestamp: datetime | None = None,
    discovered_at: datetime | None = None,
    metadata: dict[str, Any] | None = None,
) -> CandidateBoard | None:
    """Return a candidate board if the URL identifies a supported company board.

    Both board-level URLs and individual job URLs are accepted. The stored
    candidate URL is always the canonical board URL, not the individual posting.
    """

    info = classify_candidate_url(url)
    if (
        not info.is_board_candidate
        or not info.ats_platform
        or not info.board_identifier
        or not info.board_url
    ):
        return None

    return CandidateBoard(
        ats_platform=info.ats_platform,
        board_identifier=info.board_identifier,
        candidate_url=info.board_url,
        discovery_source=discovery_source,
        source_url=source_url or info.original_url,
        source_timestamp=source_timestamp,
        discovered_at=discovered_at,
        metadata=dict(metadata or {}),
    )


# Friendly alias used by source adapters.
extract_candidate_board = candidate_board_from_url


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _timestamp_key(value: datetime | None) -> float:
    aware = _aware(value)
    return aware.timestamp() if aware is not None else float("-inf")


def _provenance_entry(candidate: CandidateBoard) -> dict[str, Any]:
    return {
        "discovery_source": candidate.discovery_source,
        "source_url": candidate.source_url,
        "candidate_url": candidate.candidate_url,
        "source_timestamp": _aware(candidate.source_timestamp).isoformat()
        if candidate.source_timestamp is not None
        else None,
        "discovered_at": _aware(candidate.discovered_at).isoformat()
        if candidate.discovered_at is not None
        else None,
    }


def deduplicate_candidates(candidates: Iterable[CandidateBoard]) -> list[CandidateBoard]:
    """Deduplicate boards by platform/identifier and merge their provenance.

    The candidate with the most recent source timestamp becomes the primary
    record, which satisfies the Wayback requirement to retain the most recent
    capture timestamp. All source records are retained in
    ``metadata["provenance"]`` as a list, and the earliest discovery timestamp is
    preserved.
    """

    grouped: dict[tuple[str, str], list[tuple[int, CandidateBoard]]] = {}
    for index, candidate in enumerate(candidates):
        platform_norm = candidate.ats_platform.strip().lower()
        ident_clean = candidate.board_identifier.strip()
        key = (
            platform_norm,
            ident_clean
            if is_case_sensitive_platform(platform_norm)
            else ident_clean.lower(),
        )
        grouped.setdefault(key, []).append((index, candidate))

    deduplicated: list[CandidateBoard] = []
    for group in grouped.values():
        primary_index, primary = max(
            group,
            key=lambda item: (
                _timestamp_key(item[1].source_timestamp or item[1].discovered_at),
                -item[0],
            ),
        )

        merged_metadata: dict[str, Any] = {}
        provenance: list[dict[str, Any]] = []
        seen_provenance: set[str] = set()

        for _, candidate in group:
            for key, value in candidate.metadata.items():
                if key == "provenance":
                    continue
                merged_metadata.setdefault(key, value)

            entries: list[Any] = []
            existing = candidate.metadata.get("provenance")
            if isinstance(existing, list):
                entries.extend(existing)
            entries.append(_provenance_entry(candidate))

            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                marker = json.dumps(entry, sort_keys=True, default=str)
                if marker in seen_provenance:
                    continue
                seen_provenance.add(marker)
                provenance.append(entry)

        merged_metadata["provenance"] = provenance

        discovered_values = [
            _aware(candidate.discovered_at)
            for _, candidate in group
            if candidate.discovered_at is not None
        ]
        earliest_discovered = (
            min(discovered_values, key=_timestamp_key) if discovered_values else None
        )

        if is_case_sensitive_platform(primary.ats_platform):
            chosen_identifier = primary.board_identifier
            canonical_url = primary.candidate_url
        else:
            chosen_identifier = next(
                (
                    candidate.board_identifier
                    for _, candidate in group
                    if candidate.board_identifier == candidate.board_identifier.lower()
                ),
                primary.board_identifier,
            )
            canonical_url = primary.candidate_url
            if (
                chosen_identifier != primary.board_identifier
                and primary.board_identifier in primary.candidate_url
            ):
                canonical_url = primary.candidate_url.replace(
                    primary.board_identifier, chosen_identifier, 1
                )

        deduplicated.append(
            primary.model_copy(
                update={
                    "board_identifier": chosen_identifier,
                    "candidate_url": canonical_url,
                    "metadata": merged_metadata,
                    "discovered_at": earliest_discovered or primary.discovered_at,
                }
            )
        )

    # Stable order: platform, then board identifier.
    deduplicated.sort(key=lambda item: (item.ats_platform, item.board_identifier.lower()))
    return deduplicated


def extract_smartrecruiters_company_identifier(payload: Any) -> str | None:
    """Return SmartRecruiters' authoritative ``company.identifier`` when exposed."""

    if not isinstance(payload, Mapping):
        return None
    content = payload.get("content")
    if isinstance(content, list):
        for item in content[:10]:
            if isinstance(item, Mapping):
                company = item.get("company")
                if isinstance(company, Mapping):
                    ident = company.get("identifier")
                    if isinstance(ident, str) and ident.strip():
                        return ident.strip()
    company = payload.get("company")
    if isinstance(company, Mapping):
        ident = company.get("identifier")
        if isinstance(ident, str) and ident.strip():
            return ident.strip()
    return None


def extract_company_name_from_payload(payload: Any) -> str | None:
    """Extract a real company name from a public ATS payload if exposed.

    Never fabricates a name when the provider omits it.
    """

    def _clean_str(value: Any) -> str | None:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return None

    def _from_mapping(
        mapping: Mapping[str, Any], *, allow_bare_name: bool = True
    ) -> str | None:
        keys = (
            ("company_name", "companyName", "organizationName", "name")
            if allow_bare_name
            else ("company_name", "companyName", "organizationName")
        )
        for key in keys:
            value = _clean_str(mapping.get(key))
            if value:
                return value
        for container_key in ("company", "organization", "jobBoard"):
            container = mapping.get(container_key)
            if isinstance(container, Mapping):
                for nested_key in ("name", "displayName", "title"):
                    value = _clean_str(container.get(nested_key))
                    if value:
                        return value
        return None

    if isinstance(payload, Mapping):
        direct = _from_mapping(payload, allow_bare_name=True)
        if direct:
            return direct
        for list_key in ("jobs", "content", "offers", "items"):
            items = payload.get(list_key)
            if isinstance(items, list):
                for item in items[:10]:
                    if isinstance(item, Mapping):
                        nested = _from_mapping(item, allow_bare_name=False)
                        if nested:
                            return nested
        return None

    if isinstance(payload, list):
        for item in payload[:10]:
            if isinstance(item, Mapping):
                nested = _from_mapping(item, allow_bare_name=False)
                if nested:
                    return nested
        return None

    return None


class SearchProviderError(RuntimeError):
    """Raised by an optional search provider when a query cannot complete."""


class SearchProvider(ABC):
    """Replaceable, low-volume supplementary search interface.

    Implementations must be asynchronous and should return candidate URLs, not
    already-classified boards. Search is supplementary; a provider failure is
    caught by the harvester and never stops board harvesting or polling.
    """

    name: str = "search"

    @abstractmethod
    async def search(self, query: str, *, limit: int = 10) -> list[str]:
        """Return up to ``limit`` candidate URLs for one query."""

    async def close(self) -> None:
        """Release any provider resources. Default implementation is a no-op."""
