"""Deterministic relevance matching for OpenHire Discovery.

Implements masterplan Section 8. The engine is zero-cost and fully
deterministic: it performs no network calls and needs no LLM. Matching happens
in three stages:

1. Basic filtering: excluded keywords, employment type, incompatible roles, and
   location (including Indian city aliases and remote-work region guardrails).
2. Relevance scoring: title similarity, skills, experience signals, and
   responsibility/domain cues.
3. Classification: strong, possible, weak, or not relevant, with a reason.

The original ``job_title`` is only read, never rewritten.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, Iterable

from .models import MatchCategory, MatchResult, NormalizedJob, SearchProfile

# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

_WORD_SPLIT = re.compile(r"[^a-z0-9+#.]+")
_COMPACT_SPLIT = re.compile(r"[^a-z0-9]+")


@lru_cache(maxsize=8192)
def _normalize_short(value: str) -> str:
    text = value.casefold().replace("&", " and ")
    return _WORD_SPLIT.sub(" ", text).strip()


def _normalize_text(value: str | None) -> str:
    """Case-fold text and normalize punctuation while preserving ``+``/``#``."""

    if not value:
        return ""
    if len(value) <= 256:
        return _normalize_short(value)
    text = value.casefold().replace("&", " and ")
    return _WORD_SPLIT.sub(" ", text).strip()


@lru_cache(maxsize=4096)
def _compact_short(value: str) -> str:
    text = value.casefold()
    text = text.replace("u.s.", "us").replace("u.k.", "uk").replace("e.u.", "eu")
    return _COMPACT_SPLIT.sub(" ", text).strip()


def _compact(value: str | None) -> str:
    """Aggressively compact text for phrase checks such as ``U.S.`` -> ``us``."""

    if not value:
        return ""
    if len(value) <= 256:
        return _compact_short(value)
    text = value.casefold()
    text = text.replace("u.s.", "us").replace("u.k.", "uk").replace("e.u.", "eu")
    return _COMPACT_SPLIT.sub(" ", text).strip()


@lru_cache(maxsize=8192)
def _phrase_pattern(needle: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])")


def _compile_disjunction(
    phrases: Iterable[str], *, compact: bool = False
) -> re.Pattern[str] | None:
    normalizer = _compact if compact else _normalize_text
    needles = sorted(
        {normalizer(phrase) for phrase in phrases if normalizer(phrase)},
        key=lambda item: (-len(item), item),
    )
    if not needles:
        return None
    joined = "|".join(re.escape(needle) for needle in needles)
    return re.compile(rf"(?<![a-z0-9])(?:{joined})(?![a-z0-9])")


def _compile_phrase_entries(
    phrases: Iterable[str],
) -> tuple[tuple[str, re.Pattern[str]], ...]:
    entries: list[tuple[str, re.Pattern[str]]] = []
    for phrase in phrases:
        needle = _normalize_text(phrase)
        if needle:
            entries.append((phrase, _phrase_pattern(needle)))
    return tuple(entries)


def _contains_phrase(haystack: str, phrase: str) -> bool:
    needle = _normalize_text(phrase)
    if not needle:
        return False
    return _phrase_pattern(needle).search(haystack) is not None


def _compact_contains(haystack: str, phrase: str) -> bool:
    needle = _compact(phrase)
    if not needle:
        return False
    return _phrase_pattern(needle).search(haystack) is not None


def _has_any_phrase(text: str, phrases: Iterable[str]) -> bool:
    return any(_contains_phrase(text, phrase) for phrase in phrases)


def _first_phrase(text: str, phrases: Iterable[str]) -> str | None:
    for phrase in phrases:
        if _contains_phrase(text, phrase):
            return phrase
    return None


# ---------------------------------------------------------------------------
# Stage 1 vocabulary
# ---------------------------------------------------------------------------

ROLE_FAMILY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "software": (
        "software",
        "software engineering",
        "computer science",
        "engineering intern",
        "engineering internship",
        "developer",
        "programmer",
        "sde",
        "swe",
        "backend",
        "back end",
        "frontend",
        "front end",
        "full stack",
        "fullstack",
        "web",
        "mobile",
        "android",
        "ios",
        "devops",
        "sre",
        "site reliability",
        "platform",
        "cloud",
        "infrastructure",
        "systems",
        "network",
        "database",
        "security",
        "qa",
        "quality assurance",
        "test automation",
        "data engineer",
        "machine learning",
        "ml",
        "ai",
        "python",
        "java",
        "javascript",
        "typescript",
        "golang",
        "rust",
        "c++",
        "c#",
        "node",
        "react",
    ),
    "data": (
        "data analyst",
        "data scientist",
        "data science",
        "business intelligence",
        "bi analyst",
        "analytics",
        "statistician",
    ),
    "design": (
        "designer",
        "ux",
        "ui",
        "graphic",
        "product design",
        "creative",
        "visual",
    ),
    "product": (
        "product manager",
        "product owner",
        "program manager",
        "project manager",
        "scrum master",
        "product management",
    ),
    "sales": (
        "sales",
        "account executive",
        "business development",
        "customer success",
        "sales development",
        "revenue",
        "account manager",
        "bd",
    ),
    "marketing": (
        "marketing",
        "seo",
        "content",
        "social media",
        "brand",
        "growth",
        "communications",
        "copywriter",
    ),
    "finance": (
        "finance",
        "finops",
        "accountant",
        "accounting",
        "audit",
        "tax",
        "financial analyst",
        "controller",
        "treasury",
        "bookkeeper",
    ),
    "hr": (
        "human resources",
        "recruiter",
        "recruiting",
        "talent acquisition",
        "people operations",
        "people partner",
        "hr generalist",
        "hr manager",
        "talent",
        "hr",
    ),
    "legal": (
        "legal",
        "lawyer",
        "counsel",
        "compliance",
        "paralegal",
        "attorney",
    ),
    "operations": (
        "operations",
        "supply chain",
        "logistics",
        "procurement",
        "facilities",
        "office manager",
        "administrative",
        "admin",
        "warehouse",
        "manufacturing",
        "production",
    ),
    "support": (
        "customer support",
        "technical support",
        "help desk",
        "helpdesk",
        "desktop support",
        "field technician",
        "support engineer",
        "call center",
        "customer service",
        "it support",
        "it engineer",
        "it administrator",
    ),
    "healthcare": (
        "nurse",
        "doctor",
        "physician",
        "medical",
        "clinical",
        "pharmacist",
        "healthcare",
        "therapist",
    ),
    "education": (
        "teacher",
        "tutor",
        "professor",
        "instructor",
        "education",
        "trainer",
    ),
}

ROLE_FAMILY_NEIGHBORS: dict[str, set[str]] = {
    "software": {"software", "data"},
    "data": {"data", "software"},
    "design": {"design", "product"},
    "product": {"product", "data", "software"},
    "sales": {"sales", "marketing"},
    "marketing": {"marketing", "sales"},
    "finance": {"finance", "operations"},
    "hr": {"hr", "operations"},
    "legal": {"legal", "operations"},
    "operations": {"operations", "finance", "hr", "legal"},
    "support": {"support"},
    "healthcare": {"healthcare"},
    "education": {"education"},
}

JUNIOR_SENIORITY_EXCLUSIONS = (
    "senior",
    "sr",
    "staff",
    "principal",
    "manager",
    "director",
    "head",
    "vp",
    "vice president",
    "chief",
    "architect",
    "lead",
    "distinguished",
    "fellow",
    "experienced",
)

LOCATION_ALIASES: dict[str, tuple[str, ...]] = {
    "india": ("india", "bharat"),
    "bengaluru": ("bengaluru", "bangalore", "blr"),
    "chennai": ("chennai", "madras"),
    "gurugram": ("gurugram", "gurgaon"),
    "ncr": (
        "ncr",
        "national capital region",
        "delhi ncr",
        "delhi",
        "new delhi",
        "noida",
        "greater noida",
        "faridabad",
        "ghaziabad",
    ),
    "mumbai": ("mumbai", "bombay", "navi mumbai"),
    "pune": ("pune", "pimpri chinchwad"),
    "hyderabad": ("hyderabad", "secunderabad"),
    "kolkata": ("kolkata", "calcutta"),
    "ahmedabad": ("ahmedabad",),
    "jaipur": ("jaipur",),
    "kochi": ("kochi", "cochin", "ernakulam"),
    "coimbatore": ("coimbatore",),
    "trivandrum": ("trivandrum", "thiruvananthapuram"),
    "indore": ("indore",),
    "chandigarh": ("chandigarh",),
    "remote": ("remote", "work from home", "wfh", "anywhere", "distributed"),
    "global": ("global", "worldwide"),
    "apac": (
        "apac",
        "asia pacific",
        "asia-pacific",
    ),
    "singapore": ("singapore",),
    "australia": (
        "australia",
        "sydney",
        "melbourne",
        "brisbane",
        "perth",
        "new south wales",
        "victoria",
        "new zealand",
        "auckland",
        "anz",
    ),
    "japan": ("japan", "tokyo", "osaka"),
    "other_asia": (
        "china",
        "beijing",
        "shanghai",
        "hong kong",
        "taiwan",
        "taipei",
        "south korea",
        "korea",
        "seoul",
        "vietnam",
        "thailand",
        "bangkok",
        "indonesia",
        "jakarta",
        "philippines",
        "manila",
        "malaysia",
        "kuala lumpur",
    ),
    "mexico": ("mexico", "mexico city", "cdmx", "guadalajara", "monterrey"),
    "latam": (
        "latam",
        "latin america",
        "brazil",
        "sao paulo",
        "argentina",
        "colombia",
        "chile",
    ),
    "mea": (
        "dubai",
        "uae",
        "united arab emirates",
        "saudi arabia",
        "riyadh",
        "israel",
        "tel aviv",
        "south africa",
        "cape town",
        "johannesburg",
        "nigeria",
        "kenya",
        "egypt",
    ),
    "us": (
        "united states",
        "usa",
        "u.s.",
        "u.s",
        "us",
        "us only",
        "us based",
        "us-based",
        "americas",
        "north america",
        "san francisco",
        "new york",
        "nyc",
        "seattle",
        "austin",
        "boston",
        "los angeles",
        "chicago",
        "denver",
        "atlanta",
        "california",
        "bay area",
        "silicon valley",
        "washington dc",
        "san carlos",
        "palo alto",
        "mountain view",
        "hayward",
        "san jose",
        "cupertino",
        "sunnyvale",
        "redwood city",
        "texas",
        "massachusetts",
        "illinois",
        "colorado",
        "florida",
        "georgia",
        "virginia",
        "north carolina",
        "new jersey",
        "pennsylvania",
    ),
    "eu": (
        "european union",
        "european",
        "europe",
        "emea",
        "eu",
        "eea",
        "berlin",
        "germany",
        "paris",
        "france",
        "amsterdam",
        "netherlands",
        "dublin",
        "ireland",
        "madrid",
        "barcelona",
        "spain",
        "munich",
        "stockholm",
        "sweden",
        "zurich",
        "switzerland",
        "milan",
        "rome",
        "italy",
        "lisbon",
        "lisboa",
        "porto",
        "portugal",
        "warsaw",
        "krakow",
        "wroclaw",
        "poland",
        "prague",
        "czechia",
        "czech republic",
        "vienna",
        "austria",
        "copenhagen",
        "denmark",
        "helsinki",
        "finland",
        "norway",
        "brussels",
        "belgium",
        "sofia",
        "bulgaria",
        "bucharest",
        "romania",
        "hungary",
        "greece",
        "estonia",
        "lithuania",
        "latvia",
        "luxembourg",
    ),
    "uk": (
        "united kingdom",
        "uk",
        "great britain",
        "britain",
        "england",
        "scotland",
        "wales",
        "london",
        "manchester",
        "edinburgh",
        "cambridge",
        "bristol",
        "leeds",
        "glasgow",
        "birmingham",
        "oxford",
    ),
    "canada": (
        "canada",
        "toronto",
        "vancouver",
        "montreal",
        "ottawa",
        "calgary",
        "waterloo",
        "quebec",
    ),
}

NON_INDIA_LOCATION_GROUPS = frozenset(
    {
        "us",
        "eu",
        "uk",
        "canada",
        "mexico",
        "latam",
        "singapore",
        "australia",
        "japan",
        "other_asia",
        "mea",
    }
)

INDIA_CITY_GROUPS = frozenset(
    {
        "bengaluru",
        "chennai",
        "gurugram",
        "mumbai",
        "pune",
        "hyderabad",
        "kolkata",
        "ahmedabad",
        "jaipur",
        "kochi",
        "coimbatore",
        "trivandrum",
        "indore",
        "chandigarh",
    }
)
NCR_GROUPS = frozenset(
    {"ncr", "gurugram", "delhi", "noida", "faridabad", "ghaziabad"}
)

US_EU_UK_RESTRICTION_PHRASES: dict[str, tuple[str, ...]] = {
    "us": (
        "must be located in the us",
        "must reside in the us",
        "must be based in the us",
        "located in the united states",
        "based in the united states",
        "reside in the united states",
        "authorized to work in the us",
        "authorized to work in the united states",
        "must be authorized to work in the us",
        "work authorization in the us",
        "us work authorization",
        "eligible to work in the us",
        "eligible to work in the united states",
        "only considering candidates in the us",
        "only considering candidates in the united states",
        "open to candidates in the us",
        "open to candidates in the united states",
        "candidates in the us",
        "candidates in the united states",
        "residents of the us",
        "residents of the united states",
        "must live in the us",
        "must live in the united states",
        "must be a us resident",
        "must be a united states resident",
        "us only",
        "us-only",
        "us based",
        "us-based",
        "remote (us)",
        "remote - us",
        "remote us",
        "united states only",
        "united states based",
        "us based candidates",
        "open to us residents",
        "us resident",
        "us residents only",
        "us citizens only",
        "must be a us citizen",
    ),
    "eu": (
        "must be located in the eu",
        "must reside in the eu",
        "must be based in the eu",
        "located in the european union",
        "based in the european union",
        "located in europe",
        "based in europe",
        "authorized to work in the eu",
        "work authorization in the eu",
        "eu work authorization",
        "eligible to work in the eu",
        "eu only",
        "eu-only",
        "eu based",
        "eu-based",
        "remote (eu)",
        "remote - eu",
        "european union only",
        "europe only",
        "europe based",
    ),
    "uk": (
        "must be located in the uk",
        "must reside in the uk",
        "must be based in the uk",
        "located in the united kingdom",
        "based in the united kingdom",
        "right to work in the uk",
        "uk work authorization",
        "eligible to work in the uk",
        "uk only",
        "uk-only",
        "uk based",
        "uk-based",
        "remote (uk)",
        "remote - uk",
        "united kingdom only",
        "united kingdom based",
    ),
    "canada": (
        "must be located in canada",
        "must reside in canada",
        "must be based in canada",
        "located in canada",
        "based in canada",
        "authorized to work in canada",
        "eligible to work in canada",
        "canada only",
        "canada-only",
        "canada based",
        "canada-based",
        "remote (canada)",
        "remote - canada",
        "residents of canada",
    ),
    "mexico": (
        "must be located in mexico",
        "must reside in mexico",
        "must be based in mexico",
        "located in mexico",
        "based in mexico",
        "authorized to work in mexico",
        "eligible to work in mexico",
        "mexico only",
        "mexico-only",
        "remote (mexico)",
        "remote - mexico",
    ),
    "australia": (
        "must be located in australia",
        "must reside in australia",
        "must be based in australia",
        "authorized to work in australia",
        "work rights in australia",
        "australia only",
        "australia-only",
        "remote (australia)",
        "remote - australia",
    ),
}


_ONSITE_WORDS = ("in office", "in-office", "onsite", "on site", "on-site")
_REMOTE_WORDS = ("remote", "work from home", "wfh", "anywhere", "distributed")
_INDIA_OR_GLOBAL_GROUPS = frozenset({"india", "apac", "global"}) | INDIA_CITY_GROUPS

# Precompiled Stage 1 static patterns so matching never recompiles regexes per job.
_LOCATION_ALIAS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (group, pattern)
    for group, aliases in LOCATION_ALIASES.items()
    if (pattern := _compile_disjunction(aliases)) is not None
)
_ANYWHERE_RE = _phrase_pattern("anywhere")
_ANYWHERE_QUALIFIED_RE = re.compile(
    r"(?<![a-z0-9])anywhere\s+(?:in|within|across|throughout|around|on)\b"
)
_ANYWHERE_GLOBAL_QUALIFIER_RE = re.compile(
    r"(?<![a-z0-9])anywhere\s+(?:"
    r"in\s+(?:the\s+)?(?:world|globe)"
    r"|around\s+(?:the\s+)?(?:world|globe)"
    r"|across\s+(?:the\s+)?(?:world|globe)"
    r"|on\s+(?:earth|the\s+planet)"
    r")(?![a-z0-9])"
)
_ROLE_FAMILY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (family, pattern)
    for family, keywords in ROLE_FAMILY_KEYWORDS.items()
    if (pattern := _compile_disjunction(keywords)) is not None
)
_JUNIOR_SENIORITY_EXCLUSION_PATTERNS = _compile_phrase_entries(
    JUNIOR_SENIORITY_EXCLUSIONS
)
_JUNIOR_SENIORITY_ANY_RE = _compile_disjunction(JUNIOR_SENIORITY_EXCLUSIONS)
_RESTRICTION_REGION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (region, pattern)
    for region, phrases in US_EU_UK_RESTRICTION_PHRASES.items()
    if (pattern := _compile_disjunction(phrases, compact=True)) is not None
)
_REMOTE_TOKEN_RE = _phrase_pattern("remote")
_REMOTE_LOC_US_RE = _compile_disjunction(
    ("us", "usa", "u s", "united states", "united states of america")
)
_REMOTE_LOC_UK_RE = _compile_disjunction(
    ("uk", "u k", "united kingdom", "great britain", "britain")
)
_REMOTE_LOC_EU_RE = _compile_disjunction(
    ("eu", "european union", "european", "europe", "emea")
)
_STRUCTURED_GLOBAL_TOKEN_RE = _compile_disjunction(
    ("india", "apac", "asia pacific", "worldwide", "global"), compact=True
)
_DESC_INDIA_EXPLICIT_RE = _compile_disjunction(
    (
        "open to candidates in india",
        "eligible to work in india",
        "located in india",
        "based in india",
    ),
    compact=True,
)
_ONSITE_RE = _compile_disjunction(_ONSITE_WORDS)
_REMOTE_ENTRY_RE = _compile_disjunction(_REMOTE_WORDS)
_WM_REMOTE_RE = _compile_disjunction(("remote", "work from home", "wfh"))
_UNQUALIFIED_REMOTE_NORMALIZED = frozenset(
    {"remote", "work from home", "wfh", "anywhere", "distributed"}
)
_PROFILE_REMOTE_ONLY_WORDS = frozenset(
    {"remote", "work from home", "wfh", "anywhere", "distributed", "global", "worldwide"}
)
_EMP_INTERN_RE = _compile_disjunction(
    ("intern", "internship", "trainee", "co-op", "coop", "apprentice")
)
_EMP_PART_TIME_RE = _compile_disjunction(("part time", "part-time", "parttime"))
_EMP_FULL_TIME_RE = _compile_disjunction(
    ("full time", "full-time", "fulltime", "permanent", "employee")
)
_EMP_CONTRACT_RE = _compile_disjunction(
    ("contract", "contractor", "freelance", "temporary", "temp", "consultant")
)
_TARGET_JUNIOR_RE = _compile_disjunction(
    ("junior", "jr", "entry", "entry level", "fresher", "graduate")
)
_TARGET_SENIOR_RE = _compile_disjunction(
    ("senior", "sr", "staff", "principal", "lead", "director", "manager", "head")
)
_INFER_INTERN_RE = _compile_disjunction(
    (
        "internship",
        "intern position",
        "intern role",
        "summer intern",
        "winter intern",
        "co-op position",
        "co-op program",
    )
)
_INFER_CONTRACT_RE = _compile_disjunction(
    (
        "contract position",
        "contract role",
        "contractor role",
        "fixed-term contract",
        "fixed term contract",
        "employment type contract",
    )
)
_INFER_PART_TIME_RE = _compile_disjunction(
    (
        "part-time position",
        "part time position",
        "part-time role",
        "part time role",
        "employment type part-time",
        "employment type part time",
    )
)
_INFER_FULL_TIME_RE = _compile_disjunction(
    (
        "full-time",
        "full time",
        "fulltime",
        "permanent role",
        "permanent position",
    )
)


@lru_cache(maxsize=4096)
def _location_groups_cached(normalized: str) -> frozenset[str]:
    if not normalized:
        return frozenset()
    groups = {
        group
        for group, pattern in _LOCATION_ALIAS_PATTERNS
        if pattern.search(normalized) is not None
    }
    # Treat "anywhere" as global only when unqualified (not e.g. "Anywhere in
    # France" or "Anywhere in the US" or any concrete regional location).
    if _ANYWHERE_RE.search(normalized) is not None:
        if not (groups - {"remote", "global"}):
            if (
                _ANYWHERE_QUALIFIED_RE.search(normalized) is None
                or _ANYWHERE_GLOBAL_QUALIFIER_RE.search(normalized) is not None
            ):
                groups.add("global")
    return frozenset(groups)


def _location_groups(text: str | None) -> set[str]:
    normalized = _normalize_text(text)
    if not normalized:
        return set()
    return set(_location_groups_cached(normalized))


def _acceptable_location_groups(profile_group: str) -> set[str]:
    if profile_group in INDIA_CITY_GROUPS:
        return {profile_group, "india", "apac", "global"}
    if profile_group == "ncr":
        return {"ncr", "india", "apac", "global"} | set(NCR_GROUPS)
    if profile_group == "india":
        return {"india", "apac", "global"} | set(INDIA_CITY_GROUPS)
    if profile_group == "apac":
        return {"apac", "india", "global"} | set(INDIA_CITY_GROUPS)
    return {profile_group, "global"}


def _role_families_from_norm(normalized: str) -> set[str]:
    if not normalized:
        return set()
    return {
        family
        for family, pattern in _ROLE_FAMILY_PATTERNS
        if pattern.search(normalized) is not None
    }


def _role_families(text: str | None) -> set[str]:
    return _role_families_from_norm(_normalize_text(text))


def _primary_role_family_from_norm(normalized: str) -> str | None:
    if not normalized:
        return None
    best_family: str | None = None
    best_pos: int | None = None
    for family, pattern in _ROLE_FAMILY_PATTERNS:
        match = pattern.search(normalized)
        if match is None:
            continue
        pos = match.start()
        if best_pos is None or pos < best_pos or (
            pos == best_pos and best_family is not None and family < best_family
        ):
            best_pos = pos
            best_family = family
    return best_family


def _primary_role_family(text: str | None) -> str | None:
    """Return the family named first in the title, e.g. software in
    ``Software Engineer - Finance`` but finance in ``Finance Systems Analyst``.
    """

    return _primary_role_family_from_norm(_normalize_text(text))


def _canonical_employment_type_from_norm(normalized: str) -> str | None:
    if not normalized:
        return None
    if _EMP_INTERN_RE is not None and _EMP_INTERN_RE.search(normalized) is not None:
        return "internship"
    if _EMP_PART_TIME_RE is not None and _EMP_PART_TIME_RE.search(normalized) is not None:
        return "part_time"
    if _EMP_FULL_TIME_RE is not None and _EMP_FULL_TIME_RE.search(normalized) is not None:
        return "full_time"
    if _EMP_CONTRACT_RE is not None and _EMP_CONTRACT_RE.search(normalized) is not None:
        return "contract"
    return "other"


def _canonical_employment_type(value: str | None) -> str | None:
    return _canonical_employment_type_from_norm(_normalize_text(value))


def _target_level(profile: SearchProfile) -> str:
    text = _normalize_text(
        " ".join(
            [profile.role, *profile.alternative_titles, *profile.employment_types]
        )
    )
    if _EMP_INTERN_RE is not None and _EMP_INTERN_RE.search(text) is not None:
        return "intern"
    if _TARGET_JUNIOR_RE is not None and _TARGET_JUNIOR_RE.search(text) is not None:
        return "junior"
    if _TARGET_SENIOR_RE is not None and _TARGET_SENIOR_RE.search(text) is not None:
        return "senior"
    return "unspecified"


@dataclass
class _LocationResult:
    passed: bool
    matched: bool
    reason: str
    label: str | None = None


class _PreparedJob:
    """Cache normalized representations of a job across matching stages."""

    __slots__ = (
        "job",
        "title_norm",
        "_desc_norm",
        "_summary_desc_norm",
        "_skills_searchable",
        "_compact_title",
        "_compact_summary_desc",
        "_compact_desc",
    )

    def __init__(self, job: NormalizedJob) -> None:
        self.job = job
        self.title_norm = _normalize_text(job.job_title)
        self._desc_norm: str | None = None
        self._summary_desc_norm: str | None = None
        self._skills_searchable: str | None = None
        self._compact_title: str | None = None
        self._compact_summary_desc: str | None = None
        self._compact_desc: str | None = None

    @property
    def desc_norm(self) -> str:
        if self._desc_norm is None:
            self._desc_norm = _normalize_text(self.job.description)
        return self._desc_norm

    @property
    def summary_desc_norm(self) -> str:
        if self._summary_desc_norm is None:
            summary_norm = _normalize_text(self.job.summary)
            desc_norm = self.desc_norm
            if summary_norm and desc_norm:
                self._summary_desc_norm = f"{summary_norm} {desc_norm}"
            else:
                self._summary_desc_norm = summary_norm or desc_norm
        return self._summary_desc_norm

    @property
    def skills_searchable(self) -> str:
        if self._skills_searchable is None:
            skills_norm = (
                _normalize_text(" ".join(self.job.skills))
                if self.job.skills
                else ""
            )
            parts = [
                part
                for part in (self.title_norm, self.summary_desc_norm, skills_norm)
                if part
            ]
            self._skills_searchable = " ".join(parts)
        return self._skills_searchable

    @property
    def compact_title(self) -> str:
        if self._compact_title is None:
            self._compact_title = _compact(self.job.job_title)
        return self._compact_title

    @property
    def compact_summary_desc(self) -> str:
        if self._compact_summary_desc is None:
            self._compact_summary_desc = _compact(
                " ".join([self.job.summary or "", self.job.description or ""])
            )
        return self._compact_summary_desc

    @property
    def compact_desc(self) -> str:
        if self._compact_desc is None:
            self._compact_desc = _compact(self.job.description)
        return self._compact_desc


def _remote_region_restrictions(
    job: NormalizedJob,
    location_text: str,
    job_groups: set[str],
    *,
    prepared: _PreparedJob | None = None,
) -> set[str]:
    compact_description = (
        prepared.compact_desc if prepared is not None else _compact(job.description)
    )
    compact_location = _compact(location_text)
    normalized_location = _normalize_text(location_text)
    regions: set[str] = set()
    for region, pattern in _RESTRICTION_REGION_PATTERNS:
        if (
            pattern.search(compact_description) is not None
            or pattern.search(compact_location) is not None
        ):
            regions.add(region)

    # A location such as "Remote - US" or "Remote - Mexico" is itself an
    # eligibility restriction.
    if _REMOTE_TOKEN_RE.search(compact_location) is not None:
        if _REMOTE_LOC_US_RE is not None and _REMOTE_LOC_US_RE.search(normalized_location) is not None:
            regions.add("us")
        if _REMOTE_LOC_UK_RE is not None and _REMOTE_LOC_UK_RE.search(normalized_location) is not None:
            regions.add("uk")
        if _REMOTE_LOC_EU_RE is not None and _REMOTE_LOC_EU_RE.search(normalized_location) is not None:
            regions.add("eu")

    # Structured location groups catch variants such as "Remote - Europe",
    # "Remote - Mexico", "Remote, Poland".
    regions |= job_groups & NON_INDIA_LOCATION_GROUPS
    return regions


def _is_restricted_away_from_india_apac(
    job: NormalizedJob,
    *,
    profile_groups: set[str] | frozenset[str],
    job_groups: set[str],
    location_text: str,
    prepared: _PreparedJob | None = None,
) -> bool:
    profile_targets_india_apac = bool(
        profile_groups & ({"india", "apac"} | INDIA_CITY_GROUPS)
    )
    if not profile_targets_india_apac:
        return False

    restricted = _remote_region_restrictions(
        job, location_text, job_groups, prepared=prepared
    )
    if not (restricted & NON_INDIA_LOCATION_GROUPS):
        return False
    # If the profile explicitly targets one of those regions, it is allowed.
    if profile_groups & restricted:
        return False

    # Never allow generic "global"/"worldwide" boilerplate in job descriptions
    # to override an explicit non-India structured location or restriction.
    structured_compact = _compact(location_text)
    if (
        _STRUCTURED_GLOBAL_TOKEN_RE is not None
        and _STRUCTURED_GLOBAL_TOKEN_RE.search(structured_compact) is not None
    ):
        return False
    desc_compact = (
        prepared.compact_desc if prepared is not None else _compact(job.description)
    )
    if (
        _DESC_INDIA_EXPLICIT_RE is not None
        and _DESC_INDIA_EXPLICIT_RE.search(desc_compact) is not None
    ):
        return False
    return True


def _split_location_entries(locations: list[str] | None) -> list[str]:
    entries: list[str] = []
    for loc in locations or []:
        if not isinstance(loc, str):
            continue
        for part in loc.split(";"):
            cleaned = part.strip()
            if cleaned:
                entries.append(cleaned)
    return entries


def _evaluate_location(
    job: NormalizedJob,
    profile: SearchProfile,
    *,
    compiled: _CompiledProfile | None = None,
    prepared: _PreparedJob | None = None,
) -> _LocationResult:
    if not profile.locations:
        return _LocationResult(True, False, "no location preference")

    if compiled is not None:
        profile_groups = compiled.profile_groups
        profile_requires_remote = compiled.profile_requires_remote
        profile_targets_india_apac = compiled.profile_targets_india_apac
        profile_non_remote_entries = compiled.profile_non_remote_entries
        profile_non_remote_patterns = compiled.profile_non_remote_patterns
        profile_has_concrete_place = compiled.profile_has_concrete_place
        acceptable_remote_groups = compiled.acceptable_remote_groups
        acceptable_concrete_union = compiled.acceptable_concrete_union
    else:
        profile_entries = [loc.strip() for loc in profile.locations if loc and loc.strip()]
        profile_groups = frozenset(_location_groups(" ".join(profile_entries)))
        profile_requires_remote = bool(profile_entries) and all(
            "remote" in _location_groups(loc) for loc in profile_entries
        )
        profile_targets_india_apac = bool(
            profile_groups & ({"india", "apac"} | INDIA_CITY_GROUPS)
        )
        profile_non_remote_entries = tuple(
            loc
            for loc in profile_entries
            if _normalize_text(loc) not in _PROFILE_REMOTE_ONLY_WORDS
        )
        profile_non_remote_patterns = tuple(
            _phrase_pattern(_normalize_text(loc))
            for loc in profile_non_remote_entries
            if _normalize_text(loc)
        )
        profile_has_concrete_place = bool(profile_groups - {"remote", "global"}) or bool(
            profile_non_remote_entries
        )
        concrete_groups = profile_groups - {"remote"}
        acceptable_remote_groups = frozenset().union(
            *(_acceptable_location_groups(pg) for pg in concrete_groups)
        )
        acceptable_concrete_union = acceptable_remote_groups

    entries = _split_location_entries(job.locations)
    wm_norm = _normalize_text(job.work_mode)
    wm_remote = bool(
        wm_norm and _WM_REMOTE_RE is not None and _WM_REMOTE_RE.search(wm_norm) is not None
    )
    wm_onsite = bool(
        wm_norm and _ONSITE_RE is not None and _ONSITE_RE.search(wm_norm) is not None
    )

    job_location_text = " ".join(entries)
    if job.work_mode:
        job_location_text = f"{job_location_text} {job.work_mode}".strip()

    if not entries and not wm_norm:
        if profile_requires_remote:
            return _LocationResult(
                False,
                False,
                "job does not list a remote option",
            )
        return _LocationResult(True, False, "job location not provided")

    # Classify each structured location entry independently first so non-India
    # locations (e.g., Remote (US), Remote (Canada), In-Office Lisboa Portugal)
    # cannot be rescued by generic boilerplate in the job description.
    entry_infos: list[tuple[str, str, frozenset[str], bool, bool]] = []
    for entry in entries:
        e_norm = _normalize_text(entry)
        e_groups = _location_groups_cached(e_norm)
        e_onsite = bool(
            e_norm and _ONSITE_RE is not None and _ONSITE_RE.search(e_norm) is not None
        )
        e_remote = (
            "remote" in e_groups
            or bool(
                e_norm
                and _REMOTE_ENTRY_RE is not None
                and _REMOTE_ENTRY_RE.search(e_norm) is not None
            )
        ) and not e_onsite
        entry_infos.append((entry, e_norm, e_groups, e_remote, e_onsite))

    if not entry_infos and wm_norm:
        entry_infos.append(
            (
                job.work_mode or "",
                wm_norm,
                _location_groups_cached(wm_norm),
                wm_remote and not wm_onsite,
                wm_onsite,
            )
        )

    all_job_groups: set[str] = set()
    for _, _, e_groups, _, _ in entry_infos:
        all_job_groups |= e_groups
    if wm_remote:
        all_job_groups.add("remote")

    any_explicit_remote_entry = any(e_remote for _, _, _, e_remote, _ in entry_infos)
    job_has_remote_option = (
        any_explicit_remote_entry
        or (wm_remote and not any(e_onsite for _, _, _, _, e_onsite in entry_infos))
    )

    # Work-mode gate when the profile asks for Remote (including Remote India).
    if profile_requires_remote:
        if wm_onsite and not any_explicit_remote_entry:
            return _LocationResult(
                False,
                False,
                f"job work mode '{job.work_mode}' is in-office/onsite without a remote option",
            )
        if not job_has_remote_option:
            return _LocationResult(
                False,
                False,
                f"job location '{job_location_text}' has no remote option",
            )

    # Evaluate structured location entries for concrete India/APAC/city matching
    # and Remote India eligibility.
    if profile_requires_remote:
        if not profile_has_concrete_place:
            return _LocationResult(True, True, "remote location matched", "Remote")

        remote_entries = [
            (entry, e_norm, e_groups)
            for entry, e_norm, e_groups, e_remote, e_onsite in entry_infos
            if (e_remote or wm_remote) and not e_onsite
        ]
        # Prefer explicit regional match among remote entries.
        for entry, e_norm, e_groups in remote_entries:
            if profile_targets_india_apac and (acceptable_remote_groups & e_groups):
                return _LocationResult(
                    True, True, f"remote location matched {entry}", entry
                )
            for pattern in profile_non_remote_patterns:
                if pattern.search(e_norm) is not None:
                    return _LocationResult(
                        True, True, f"remote location matched {entry}", entry
                    )

        # If structured locations explicitly name non-India regions and none are
        # unqualified "Remote" or India/APAC/Global, reject immediately.
        if entries:
            unqualified_remote = any(
                e_remote
                and not (e_groups & NON_INDIA_LOCATION_GROUPS)
                and not (e_groups & _INDIA_OR_GLOBAL_GROUPS)
                and e_norm in _UNQUALIFIED_REMOTE_NORMALIZED
                for _, e_norm, e_groups, e_remote, _ in entry_infos
            )
            if not unqualified_remote:
                return _LocationResult(
                    False,
                    False,
                    f"remote job locations '{job_location_text}' do not cover requested region",
                )

        # Unqualified "Remote" (or work_mode-only Remote): check description
        # restrictions so US/Canada/EU/UK/Mexico-only roles are rejected.
        if profile_targets_india_apac and _is_restricted_away_from_india_apac(
            job,
            profile_groups=profile_groups,
            job_groups=all_job_groups,
            location_text=job_location_text,
            prepared=prepared,
        ):
            return _LocationResult(
                False,
                False,
                "remote role is restricted away from India/APAC eligibility",
            )
        return _LocationResult(
            True, True, "remote role with no conflicting regional restriction", "Remote"
        )

    # Non-remote-only profiles (e.g., "India", "Bengaluru", or ["India", "Remote"]).
    # 1. Check direct regional/city matches across structured entries.
    for entry, e_norm, e_groups, _, _ in entry_infos:
        if acceptable_concrete_union & e_groups:
            return _LocationResult(
                True, True, f"location matched {entry}", entry
            )
        for pattern in profile_non_remote_patterns:
            if pattern.search(e_norm) is not None:
                return _LocationResult(
                    True, True, f"location matched {entry}", entry
                )

    # 2. Check remote eligibility when the profile allows Remote or accepts
    #    unrestricted remote roles (e.g., ["India"] with "Remote" or "Remote, Global").
    if job_has_remote_option:
        # Check if any remote entry explicitly matches global/APAC/India (handled above
        # except when profile had an unaliased city name) or is an unqualified Remote.
        unqualified_remote_entries = [
            (entry, e_groups)
            for entry, e_norm, e_groups, e_remote, e_onsite in entry_infos
            if (e_remote or wm_remote)
            and not e_onsite
            and not (e_groups & NON_INDIA_LOCATION_GROUPS)
            and (
                "global" in e_groups
                or e_norm in _UNQUALIFIED_REMOTE_NORMALIZED
            )
        ]
        if unqualified_remote_entries or (not entries and wm_remote and not wm_onsite):
            if profile_targets_india_apac and _is_restricted_away_from_india_apac(
                job,
                profile_groups=profile_groups,
                job_groups=all_job_groups,
                location_text=job_location_text,
                prepared=prepared,
            ):
                return _LocationResult(
                    False,
                    False,
                    "remote role is restricted away from India/APAC eligibility",
                )
            if "remote" in profile_groups:
                return _LocationResult(True, True, "remote location matched", "Remote")
            return _LocationResult(
                True, False, "remote role with no regional restriction"
            )

        if profile_targets_india_apac and _is_restricted_away_from_india_apac(
            job,
            profile_groups=profile_groups,
            job_groups=all_job_groups,
            location_text=job_location_text,
            prepared=prepared,
        ):
            return _LocationResult(
                False,
                False,
                "remote role is restricted away from India/APAC eligibility",
            )

    # 3. Do NOT fail open on unrecognized non-empty location strings when the
    #    user requested a concrete country or city.
    if profile_has_concrete_place:
        return _LocationResult(
            False,
            False,
            f"job location '{job_location_text}' does not match requested locations",
        )

    if not all_job_groups:
        return _LocationResult(True, False, "job location not recognised")

    return _LocationResult(
        False,
        False,
        f"job location '{job_location_text}' does not match requested locations",
    )


def _location_label(locations: list[str], profile_group: str) -> str:
    for location in locations or []:
        if _location_groups(location) & {profile_group}:
            return location
    return (locations[0] if locations else profile_group)


@dataclass
class _EmploymentResult:
    passed: bool
    matched: bool
    reason: str


def _infer_employment_from_description(description_norm: str | None) -> str | None:
    """Infer employment type from description only when explicitly stated."""

    text = description_norm
    if not text:
        return None
    if (
        ("intern" in text or "co op" in text)
        and _INFER_INTERN_RE is not None
        and _INFER_INTERN_RE.search(text) is not None
    ):
        return "internship"
    if (
        "contract" in text
        and _INFER_CONTRACT_RE is not None
        and _INFER_CONTRACT_RE.search(text) is not None
    ):
        return "contract"
    if (
        "part time" in text
        and _INFER_PART_TIME_RE is not None
        and _INFER_PART_TIME_RE.search(text) is not None
    ):
        return "part_time"
    if (
        ("full" in text or "permanent" in text)
        and _INFER_FULL_TIME_RE is not None
        and _INFER_FULL_TIME_RE.search(text) is not None
    ):
        return "full_time"
    return None


def _evaluate_employment(
    job: NormalizedJob,
    profile: SearchProfile,
    *,
    compiled: _CompiledProfile | None = None,
    prepared: _PreparedJob | None = None,
) -> _EmploymentResult:
    requested = (
        compiled.requested_employment_types
        if compiled is not None
        else frozenset(
            value
            for value in (
                _canonical_employment_type(item) for item in profile.employment_types
            )
            if value is not None
        )
    )
    if not requested:
        return _EmploymentResult(True, False, "no employment-type preference")

    title_norm = prepared.title_norm if prepared is not None else _normalize_text(job.job_title)
    title_type = _canonical_employment_type_from_norm(title_norm)
    advertised = _canonical_employment_type(job.employment_type)

    # A title that explicitly says "Intern", "Contract", or "Part-time" is
    # authoritative over a missing or generic employment_type field.
    if title_type == "internship":
        effective: str | None = "internship"
    elif advertised is not None and advertised != "other":
        effective = advertised
    elif title_type is not None and title_type != "other":
        effective = title_type
    else:
        desc_norm = (
            prepared.summary_desc_norm
            if prepared is not None
            else _normalize_text(" ".join([job.summary or "", job.description or ""]))
        )
        effective = _infer_employment_from_description(desc_norm)

    if effective is None or effective == "other":
        return _EmploymentResult(True, False, "employment type not provided")

    if effective in requested:
        return _EmploymentResult(True, True, f"employment type matched {effective}")

    return _EmploymentResult(
        False,
        False,
        f"employment type '{effective}' does not match requested "
        f"{sorted(requested)}",
    )


@dataclass
class _ExclusionResult:
    passed: bool
    keyword: str | None = None
    location: str = "title"


def _evaluate_exclusions(
    job: NormalizedJob,
    profile: SearchProfile,
    *,
    compiled: _CompiledProfile | None = None,
    prepared: _PreparedJob | None = None,
) -> _ExclusionResult:
    title = prepared.title_norm if prepared is not None else _normalize_text(job.job_title)
    target_level = compiled.target_level if compiled is not None else _target_level(profile)

    if compiled is not None:
        if not compiled.has_multi_exclusions:
            if (
                compiled.excluded_title_any_re is not None
                and compiled.excluded_title_any_re.search(title) is not None
            ):
                for keyword, _, pattern, _ in compiled.excluded_rules:
                    if pattern is not None and pattern.search(title) is not None:
                        return _ExclusionResult(False, keyword, "title")
        else:
            for keyword, is_multi, pattern, compact_pattern in compiled.excluded_rules:
                if (pattern is not None and pattern.search(title) is not None) or (
                    is_multi
                    and compact_pattern is not None
                    and compact_pattern.search(
                        prepared.compact_title
                        if prepared is not None
                        else _compact(job.job_title)
                    )
                    is not None
                ):
                    return _ExclusionResult(False, keyword, "title")

                if is_multi:
                    desc_norm = (
                        prepared.summary_desc_norm
                        if prepared is not None
                        else _normalize_text(
                            " ".join([job.summary or "", job.description or ""])
                        )
                    )
                    if pattern is not None and pattern.search(desc_norm) is not None:
                        return _ExclusionResult(False, keyword, "description")
                    desc_compact = (
                        prepared.compact_summary_desc
                        if prepared is not None
                        else _compact(
                            " ".join([job.summary or "", job.description or ""])
                        )
                    )
                    if (
                        compact_pattern is not None
                        and compact_pattern.search(desc_compact) is not None
                    ):
                        return _ExclusionResult(False, keyword, "description")
    else:
        for keyword in profile.excluded_keywords:
            normalized_keyword = _normalize_text(keyword)
            if not normalized_keyword:
                continue
            is_multi_word = len(normalized_keyword.split()) >= 2

            if _contains_phrase(title, keyword) or (
                is_multi_word
                and _compact_contains(
                    prepared.compact_title if prepared is not None else _compact(job.job_title),
                    keyword,
                )
            ):
                return _ExclusionResult(False, keyword, "title")

            if is_multi_word:
                desc_norm = (
                    prepared.summary_desc_norm
                    if prepared is not None
                    else _normalize_text(
                        " ".join([job.summary or "", job.description or ""])
                    )
                )
                desc_compact = (
                    prepared.compact_summary_desc
                    if prepared is not None
                    else _compact(" ".join([job.summary or "", job.description or ""]))
                )
                if _contains_phrase(desc_norm, keyword) or _compact_contains(
                    desc_compact, keyword
                ):
                    return _ExclusionResult(False, keyword, "description")

    # Seniority is a title concern only; descriptions may mention senior
    # colleagues without changing the advertised level of the role.
    if target_level in {"intern", "junior"}:
        if (
            _JUNIOR_SENIORITY_ANY_RE is not None
            and _JUNIOR_SENIORITY_ANY_RE.search(title) is not None
        ):
            for keyword, pattern in _JUNIOR_SENIORITY_EXCLUSION_PATTERNS:
                if pattern.search(title) is not None:
                    return _ExclusionResult(False, keyword, "title")
    return _ExclusionResult(True)


@dataclass
class _RoleResult:
    passed: bool
    reason: str
    direct: bool = False


BACKEND_PROFILE_KEYWORDS = (
    "backend",
    "back end",
    "back-end",
    "server side",
    "server-side",
    "api developer",
    "api engineer",
)

BACKEND_SKILL_CUES = frozenset(
    {
        "python",
        "fastapi",
        "django",
        "flask",
        "sql",
        "postgresql",
        "postgres",
        "mysql",
        "rest",
        "rest api",
        "rest apis",
        "restful api",
        "microservices",
        "node",
        "nodejs",
        "node.js",
        "golang",
        "go",
        "java",
        "spring",
        "redis",
        "kafka",
        "distributed systems",
    }
)

MISMATCHED_ENGINEERING_TRACKS: dict[str, tuple[str, ...]] = {
    "ios": ("ios", "iphone", "ipad", "macos", "swift", "objective-c"),
    "android": ("android",),
    "mobile": ("mobile", "react native", "flutter"),
    "frontend": (
        "frontend",
        "front end",
        "front-end",
        "ui engineer",
        "ux engineer",
        "ui developer",
    ),
    "embedded": ("embedded",),
    "firmware": ("firmware",),
    "hardware": (
        "hardware",
        "asic",
        "fpga",
        "rtl",
        "pcb",
        "electrical",
        "mechanical",
        "robotics",
    ),
    "qa": ("qa", "quality assurance", "sdet", "test automation", "manual test"),
    "security": ("security", "infosec", "appsec", "cybersecurity", "pentest"),
}


_FULLSTACK_RE = _compile_disjunction(("fullstack", "full stack", "full-stack"))
_BACKEND_PROFILE_RE = _compile_disjunction(BACKEND_PROFILE_KEYWORDS)
_BACKEND_WORD_RE = _compile_disjunction(("backend", "back end", "back-end"))
_MISMATCHED_TRACK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (track, pattern)
    for track, keywords in MISMATCHED_ENGINEERING_TRACKS.items()
    if (pattern := _compile_disjunction(keywords)) is not None
)


def _profile_targets_backend(profile: SearchProfile) -> bool:
    title_text = _normalize_text(" ".join([profile.role, *profile.alternative_titles]))
    if _FULLSTACK_RE is not None and _FULLSTACK_RE.search(title_text) is not None:
        return False
    if _BACKEND_PROFILE_RE is not None and _BACKEND_PROFILE_RE.search(title_text) is not None:
        return True
    if "software" in _role_families_from_norm(title_text):
        skill_hits = sum(
            1 for skill in profile.skills if _normalize_text(skill) in BACKEND_SKILL_CUES
        )
        return skill_hits >= 2
    return False


def _requested_engineering_tracks(profile: SearchProfile) -> frozenset[str]:
    text = _normalize_text(
        " ".join([profile.role, *profile.alternative_titles, *profile.skills])
    )
    return frozenset(
        track
        for track, pattern in _MISMATCHED_TRACK_PATTERNS
        if pattern.search(text) is not None
    )


def _evaluate_role(
    job: NormalizedJob,
    profile: SearchProfile,
    *,
    compiled: _CompiledProfile | None = None,
    prepared: _PreparedJob | None = None,
) -> _RoleResult:
    title_norm = prepared.title_norm if prepared is not None else _normalize_text(job.job_title)
    targets_backend = (
        compiled.targets_backend
        if compiled is not None
        else _profile_targets_backend(profile)
    )
    requested_tracks = (
        compiled.requested_tracks
        if compiled is not None
        else _requested_engineering_tracks(profile)
    )

    # When targeting backend roles/skills, reject explicitly mismatched
    # engineering tracks in the title (even if the title has no generic
    # software family keyword, e.g., "Firmware Engineer" or "Hardware Engineer")
    # unless requested or paired with backend.
    if targets_backend:
        if _BACKEND_WORD_RE is None or _BACKEND_WORD_RE.search(title_norm) is None:
            for track, pattern in _MISMATCHED_TRACK_PATTERNS:
                if track in requested_tracks:
                    continue
                if pattern.search(title_norm) is not None:
                    return _RoleResult(
                        False,
                        f"role '{job.job_title}' targets '{track}' track rather "
                        f"than requested backend role '{profile.role}'",
                    )

    if compiled is not None:
        profile_families = compiled.profile_families
        related = compiled.related_families
    else:
        profile_text = " ".join([profile.role, *profile.alternative_titles])
        profile_families = frozenset(_role_families(profile_text))
        related = frozenset().union(
            *(ROLE_FAMILY_NEIGHBORS.get(family, {family}) for family in profile_families)
        )

    job_families = _role_families_from_norm(title_norm)
    if not profile_families or not job_families:
        return _RoleResult(True, "role family could not be classified")

    # Reject titles whose leading family is clearly unrelated, such as
    # "Finance Systems Analyst" or "Talent Network - Recruiting Team" for a
    # software search. A keyword such as "systems" later in the title must not
    # let a non-engineering role slip through Stage 1. Titles such as
    # "Software Engineer - Finance" stay eligible because their leading family
    # is the requested one.
    unexpected = job_families - related
    primary = _primary_role_family_from_norm(title_norm)
    if unexpected and primary not in related:
        if not (profile_families & job_families):
            return _RoleResult(
                False,
                f"role '{job.job_title}' is unrelated to requested role "
                f"'{profile.role}': it is a {', '.join(sorted(unexpected))} role "
                f"rather than a {', '.join(sorted(profile_families))} role",
            )
        return _RoleResult(
            False,
            f"role '{job.job_title}' is unrelated to requested role "
            f"'{profile.role}': it is primarily a {primary or 'different'} role "
            f"rather than a {', '.join(sorted(profile_families))} role",
        )

    # Direct alignment follows the leading family, not any incidental keyword
    # later in the title. "Software Engineer - Finance" is direct; "Data Analyst
    # - Software" is only a related role for a software search.
    direct = (
        primary in profile_families
        if primary is not None
        else bool(profile_families & job_families)
    )
    if direct:
        return _RoleResult(True, "role family matched", direct=True)

    if related & job_families:
        return _RoleResult(True, "related role family")

    return _RoleResult(
        False,
        f"role '{job.job_title}' is unrelated to requested role "
        f"'{profile.role}'",
    )


@dataclass
class _StageOneResult:
    passed: bool
    reasons: list[str] = field(default_factory=list)
    location_matched: bool = False
    location_label: str | None = None
    employment_matched: bool = False
    role_aligned: bool = False


def _stage_one(
    job: NormalizedJob,
    profile: SearchProfile,
    *,
    compiled: _CompiledProfile | None = None,
    prepared: _PreparedJob | None = None,
) -> _StageOneResult:
    exclusion = _evaluate_exclusions(
        job, profile, compiled=compiled, prepared=prepared
    )
    if not exclusion.passed:
        return _StageOneResult(
            False,
            [
                f"{exclusion.location} contains excluded keyword "
                f"'{exclusion.keyword}'"
            ],
        )

    employment = _evaluate_employment(
        job, profile, compiled=compiled, prepared=prepared
    )
    if not employment.passed:
        return _StageOneResult(False, [employment.reason])

    role = _evaluate_role(job, profile, compiled=compiled, prepared=prepared)
    if not role.passed:
        return _StageOneResult(False, [role.reason])

    location = _evaluate_location(
        job, profile, compiled=compiled, prepared=prepared
    )
    if not location.passed:
        return _StageOneResult(False, [location.reason])

    reasons = [location.reason]
    if employment.matched:
        reasons.append(employment.reason)
    return _StageOneResult(
        True,
        reasons,
        location_matched=location.matched,
        location_label=location.label,
        employment_matched=employment.matched,
        role_aligned=role.direct,
    )


# ---------------------------------------------------------------------------
# Stage 2: relevance scoring
# ---------------------------------------------------------------------------

SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    "rest api": ("rest apis", "restful api", "restful apis", "rest"),
    "rest apis": ("rest api", "restful api", "restful apis", "rest"),
    "javascript": ("js",),
    "js": ("javascript",),
    "typescript": ("ts",),
    "ts": ("typescript",),
    "postgresql": ("postgres", "psql"),
    "postgres": ("postgresql", "psql"),
    "node.js": ("nodejs", "node js", "node"),
    "nodejs": ("node.js", "node js", "node"),
    "node": ("node.js", "nodejs", "node js"),
    "react.js": ("reactjs", "react js", "react"),
    "reactjs": ("react.js", "react js", "react"),
    "react": ("react.js", "reactjs", "react js"),
    "fastapi": ("fast api",),
    "sql": ("structured query language",),
    "machine learning": ("ml",),
    "ml": ("machine learning",),
    "artificial intelligence": ("ai",),
    "ai": ("artificial intelligence",),
    "ci/cd": ("cicd", "ci cd"),
    "c++": ("cpp",),
    "cpp": ("c++",),
    "c#": ("csharp", "c sharp"),
    "csharp": ("c#", "c sharp"),
    "amazon web services": ("aws",),
    "aws": ("amazon web services",),
}

_GENERIC_TITLE_TOKENS = frozenset(
    {
        "a",
        "an",
        "and",
        "the",
        "of",
        "for",
        "with",
        "intern",
        "internship",
        "junior",
        "entry",
        "senior",
        "staff",
        "principal",
        "lead",
        "developer",
        "engineer",
        "software",
        "programmer",
        "sde",
        "swe",
    }
)

BACKEND_CUES = (
    "backend",
    "back end",
    "api",
    "apis",
    "server",
    "database",
    "sql",
    "microservice",
    "microservices",
    "rest",
    "python",
    "django",
    "flask",
    "fastapi",
    "node",
    "java",
    "golang",
    "rust",
    "kubernetes",
    "docker",
    "aws",
    "gcp",
    "azure",
    "git",
    "data structure",
    "algorithm",
    "distributed",
    "scalable",
    "latency",
    "queue",
    "redis",
    "postgres",
)

FRONTEND_CUES = (
    "frontend",
    "front end",
    "react",
    "vue",
    "angular",
    "css",
    "html",
    "ui",
    "ux",
    "figma",
    "design system",
    "accessibility",
)

DATA_CUES = (
    "data",
    "sql",
    "pipeline",
    "etl",
    "analytics",
    "python",
    "spark",
    "warehouse",
    "tableau",
    "statistics",
    "machine learning",
    "model",
)


@dataclass
class _SkillMatchResult:
    matched: list[str]
    missing: list[str]
    score: float
    weight: float


_PREFERRED_CONTEXT_RE = _compile_disjunction(
    ("preferred", "nice to have", "bonus", "plus", "desired")
)
_REQUIRED_CONTEXT_RE = _compile_disjunction(
    ("required", "requirements", "must have", "qualifications", "minimum")
)
_BACKEND_CUE_PATTERNS = _compile_phrase_entries(BACKEND_CUES)
_FRONTEND_CUE_PATTERNS = _compile_phrase_entries(FRONTEND_CUES)
_DATA_CUE_PATTERNS = _compile_phrase_entries(DATA_CUES)


def _skill_aliases(skill: str) -> list[str]:
    normalized = _normalize_text(skill)
    aliases = [skill]
    aliases.extend(SKILL_ALIASES.get(normalized, ()))
    return aliases


def _skill_weight_compiled(
    description: str, alias_patterns: tuple[re.Pattern[str], ...]
) -> float:
    for pattern in alias_patterns:
        match = pattern.search(description)
        if match is None:
            continue
        context = description[max(0, match.start() - 120) : match.start()]
        if (
            _PREFERRED_CONTEXT_RE is not None
            and _PREFERRED_CONTEXT_RE.search(context) is not None
        ):
            return 0.7
        if (
            _REQUIRED_CONTEXT_RE is not None
            and _REQUIRED_CONTEXT_RE.search(context) is not None
        ):
            return 1.0
        return 0.8
    return 0.8


def _match_skills(
    job: NormalizedJob,
    profile: SearchProfile,
    *,
    compiled: _CompiledProfile | None = None,
    prepared: _PreparedJob | None = None,
    compute_weights: bool = True,
) -> _SkillMatchResult:
    if not profile.skills:
        return _SkillMatchResult([], [], 0.5, 0.5)

    searchable = (
        prepared.skills_searchable
        if prepared is not None
        else _normalize_text(
            " ".join(
                [
                    job.job_title,
                    job.summary or "",
                    job.description or "",
                    *job.skills,
                ]
            )
        )
    )
    description = (
        (prepared.desc_norm if prepared is not None else _normalize_text(job.description))
        if compute_weights
        else ""
    )
    matched: list[str] = []
    missing: list[str] = []
    weight = 0.0
    skill_matchers = (
        compiled.skill_matchers
        if compiled is not None
        else _compile_skill_matchers(profile.skills)
    )
    for skill, alias_needles, any_pattern, alias_patterns in skill_matchers:
        if (
            any_pattern is not None
            and any(needle in searchable for needle in alias_needles)
            and any_pattern.search(searchable) is not None
        ):
            matched.append(skill)
            if compute_weights:
                weight += _skill_weight_compiled(description, alias_patterns)
        else:
            missing.append(skill)

    if not compute_weights:
        return _SkillMatchResult(matched, missing, 0.0, 0.0)
    score = weight / len(profile.skills)
    return _SkillMatchResult(matched, missing, min(1.0, score), min(1.0, weight))


def _core_title_tokens(text: str) -> set[str]:
    tokens = set(_normalize_text(text).split())
    return tokens - _GENERIC_TITLE_TOKENS


def _title_similarity(candidate: str, job_title: str) -> float:
    left = _normalize_text(candidate)
    right = _normalize_text(job_title)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0

    sequence = SequenceMatcher(None, left, right).ratio()
    left_tokens = set(left.split())
    right_tokens = set(right.split())
    union = left_tokens | right_tokens
    jaccard = len(left_tokens & right_tokens) / len(union) if union else 0.0
    score = max(sequence, 0.6 * sequence + 0.4 * jaccard)

    if left in right or right in left:
        score = max(score, 0.9)

    left_core = _core_title_tokens(candidate)
    right_core = _core_title_tokens(job_title)
    if left_core and right_core:
        overlap = left_core & right_core
        if overlap:
            score = max(
                score,
                min(1.0, 0.75 + 0.25 * len(overlap) / len(left_core)),
            )
    return max(0.0, min(1.0, score))


def _best_title_match(
    job_title: str,
    profile: SearchProfile,
    *,
    compiled: _CompiledProfile | None = None,
    prepared: _PreparedJob | None = None,
) -> tuple[float, str | None]:
    right = prepared.title_norm if prepared is not None else _normalize_text(job_title)
    if not right:
        return 0.0, None
    right_tokens = set(right.split())
    right_core = right_tokens - _GENERIC_TITLE_TOKENS

    candidates = (
        compiled.title_candidates
        if compiled is not None
        else _compile_title_candidates(profile)
    )
    best_score = 0.0
    best_label: str | None = None
    for candidate, left, left_tokens, left_core in candidates:
        if not left:
            score = 0.0
        elif left == right:
            score = 1.0
        else:
            sequence = SequenceMatcher(None, left, right).ratio()
            union = left_tokens | right_tokens
            jaccard = len(left_tokens & right_tokens) / len(union) if union else 0.0
            score = max(sequence, 0.6 * sequence + 0.4 * jaccard)
            if left in right or right in left:
                score = max(score, 0.9)
            if left_core and right_core:
                overlap = left_core & right_core
                if overlap:
                    score = max(
                        score,
                        min(1.0, 0.75 + 0.25 * len(overlap) / len(left_core)),
                    )
            score = max(0.0, min(1.0, score))
        if score > best_score:
            best_score = score
            best_label = candidate
    return best_score, best_label


_REQUIRED_YEARS_RE = re.compile(
    r"(?P<low>\d{1,2})\s*(?:\+|plus)?\s*"
    r"(?:(?:-|–|—|to)\s*(?P<high>\d{1,2}))?\s*(?:years?|yrs?)",
    re.IGNORECASE,
)


def _required_years(description: str | None) -> int | None:
    if not description:
        return None
    text = description.casefold()
    required: list[int] = []
    any_year: list[int] = []
    for match in _REQUIRED_YEARS_RE.finditer(text):
        context = text[max(0, match.start() - 100) : match.end() + 60]
        value = int(match.group("low"))
        if value <= 0 or value > 30:
            continue
        if any(
            ignore in context
            for ignore in ("founded", "warranty", "company history", "years ago")
        ):
            continue
        any_year.append(value)
        if any(
            keyword in context
            for keyword in (
                "experience",
                "required",
                "requirement",
                "minimum",
                "at least",
                "building",
                "developing",
                "engineering",
                "software",
                "industry",
                "professional",
                "hands-on",
                "hands on",
                "proven",
                "background",
            )
        ):
            required.append(value)
    if required:
        return max(required)
    return min(any_year) if any_year else None


_MID_LEVEL_TITLE_RE = re.compile(
    r"\b(?:ii|iii|iv|intermediate|mid[- ]level)\b|\b(?:engineer|developer|sde)\s+[234]\b",
    re.IGNORECASE,
)


def _job_level(
    job: NormalizedJob, years: int | None, *, title_norm: str | None = None
) -> str:
    title = title_norm if title_norm is not None else _normalize_text(job.job_title)
    if _EMP_INTERN_RE is not None and _EMP_INTERN_RE.search(title) is not None:
        return "intern"
    if _TARGET_JUNIOR_RE is not None and _TARGET_JUNIOR_RE.search(title) is not None:
        return "junior"
    if _TARGET_SENIOR_RE is not None and _TARGET_SENIOR_RE.search(title) is not None:
        return "senior"
    if _MID_LEVEL_TITLE_RE.search(job.job_title or ""):
        return "mid"
    if years is not None and years >= 5:
        return "senior"
    if years is not None and years >= 2:
        return "mid"
    return "unspecified"


@dataclass
class _ExperienceResult:
    score: float
    detail: str
    cap: float | None = None


def _experience_signal(
    job: NormalizedJob,
    profile: SearchProfile,
    *,
    compiled: _CompiledProfile | None = None,
    prepared: _PreparedJob | None = None,
) -> _ExperienceResult:
    target = compiled.target_level if compiled is not None else _target_level(profile)
    years = _required_years(job.description)
    job_level = _job_level(
        job,
        years,
        title_norm=prepared.title_norm if prepared is not None else None,
    )

    if target == "intern":
        if years is not None and years >= 5:
            score = 0.0
            cap: float | None = 0.40
        elif years is not None and years >= 3:
            score = 0.10
            cap = 0.50
        elif years is not None and years == 2:
            score = 0.35
            cap = 0.55
        elif job_level == "intern":
            score = 1.0
            cap = None
        elif job_level == "junior":
            score = 0.85
            cap = None
        elif job_level == "mid":
            score = 0.25
            cap = 0.55
        elif years is None or years <= 1:
            score = 0.7
            cap = None
        else:  # pragma: no cover - covered by branches above
            score = 0.45
            cap = 0.55
        detail = _experience_detail(job_level, years, target)
        return _ExperienceResult(score, detail, cap)

    if target == "junior":
        if years is not None and years >= 5:
            score = 0.0
            cap = 0.45
        elif years is not None and years >= 3:
            score = 0.15
            cap = 0.52
        elif job_level == "junior":
            score = 1.0
            cap = None
        elif job_level == "intern":
            score = 0.7
            cap = None
        elif job_level == "mid":
            score = 0.45
            cap = 0.58
        elif years is None or years <= 2:
            score = 0.9
            cap = None
        else:  # pragma: no cover
            score = 0.5
            cap = 0.55
        return _ExperienceResult(score, _experience_detail(job_level, years, target), cap)

    if target == "senior":
        if job_level == "senior":
            score = 1.0
        elif job_level == "intern":
            score = 0.1
        elif job_level == "junior":
            score = 0.3
        elif years is not None and years >= 5:
            score = 1.0
        else:
            score = 0.6
        return _ExperienceResult(score, _experience_detail(job_level, years, target))

    score = 0.7
    if job_level == "intern":
        score = 0.75
    elif job_level == "junior":
        score = 0.85
    elif job_level == "senior":
        score = 0.8
    return _ExperienceResult(score, _experience_detail(job_level, years, target))


def _experience_detail(job_level: str, years: int | None, target: str) -> str:
    if years is not None:
        years_text = f"description asks for {years}+ years"
    else:
        years_text = "no explicit years requirement"
    return f"{job_level}-level role for a {target}-level search ({years_text})"


def _responsibility_signal(
    job: NormalizedJob,
    profile: SearchProfile,
    *,
    compiled: _CompiledProfile | None = None,
    prepared: _PreparedJob | None = None,
) -> tuple[float, str]:
    if prepared is not None:
        skills_norm = _normalize_text(" ".join(job.skills)) if job.skills else ""
        if prepared.summary_desc_norm and skills_norm:
            text = f"{prepared.summary_desc_norm} {skills_norm}"
        else:
            text = prepared.summary_desc_norm or skills_norm
    else:
        text = _normalize_text(
            " ".join([job.summary or "", job.description or "", *job.skills])
        )
    if not text:
        return 0.5, "no description available for responsibility cues"

    profile_families = (
        compiled.profile_families
        if compiled is not None
        else frozenset(_role_families(" ".join([profile.role, *profile.alternative_titles])))
    )
    if profile_families & {"software", "data"}:
        if "data" in profile_families and "software" not in profile_families:
            hits = [cue for cue, pat in _DATA_CUE_PATTERNS if pat.search(text) is not None]
            return min(1.0, len(hits) / 4), (
                f"data/domain cues: {', '.join(hits[:6])}" if hits else "no data cues found"
            )

        backend_hits = [
            cue for cue, pat in _BACKEND_CUE_PATTERNS if pat.search(text) is not None
        ]
        frontend_hits = [
            cue for cue, pat in _FRONTEND_CUE_PATTERNS if pat.search(text) is not None
        ]
        score = min(1.0, len(backend_hits) / 4)
        if frontend_hits and len(frontend_hits) > len(backend_hits):
            score *= 0.5
        detail = (
            f"backend/domain cues: {', '.join(backend_hits[:6])}"
            if backend_hits
            else "no backend responsibility cues found"
        )
        return score, detail

    core_patterns = (
        compiled.profile_core_token_patterns
        if compiled is not None
        else _compile_phrase_entries(
            sorted(_core_title_tokens(" ".join([profile.role, *profile.alternative_titles])))
        )
    )
    if not core_patterns:
        return 0.5, "role responsibilities could not be classified"
    hits = [token for token, pat in core_patterns if pat.search(text) is not None]
    return min(1.0, len(hits) / 2), (
        f"role cues: {', '.join(hits)}" if hits else "no role responsibility cues found"
    )


@dataclass
class _StageTwoResult:
    score: float
    title_score: float
    title_label: str | None
    skill_result: _SkillMatchResult
    experience: _ExperienceResult
    responsibility_score: float
    responsibility_detail: str


def _stage_two(
    job: NormalizedJob,
    profile: SearchProfile,
    stage_one: _StageOneResult,
    *,
    compiled: _CompiledProfile | None = None,
    prepared: _PreparedJob | None = None,
) -> _StageTwoResult:
    title_score, title_label = _best_title_match(
        job.job_title, profile, compiled=compiled, prepared=prepared
    )
    skill_result = _match_skills(
        job, profile, compiled=compiled, prepared=prepared, compute_weights=True
    )
    experience = _experience_signal(
        job, profile, compiled=compiled, prepared=prepared
    )
    responsibility_score, responsibility_detail = _responsibility_signal(
        job, profile, compiled=compiled, prepared=prepared
    )

    score = (
        0.40 * title_score
        + 0.35 * skill_result.score
        + 0.10 * experience.score
        + 0.15 * responsibility_score
    )
    if stage_one.location_matched:
        score += 0.03
    if stage_one.employment_matched:
        score += 0.02
    score = max(0.0, min(1.0, score))
    if experience.cap is not None:
        score = min(score, experience.cap)

    return _StageTwoResult(
        score=score,
        title_score=title_score,
        title_label=title_label,
        skill_result=skill_result,
        experience=experience,
        responsibility_score=responsibility_score,
        responsibility_detail=responsibility_detail,
    )


# ---------------------------------------------------------------------------
# Stage 3: classification
# ---------------------------------------------------------------------------

CATEGORY_LABELS = {
    MatchCategory.STRONG_MATCH: "Strong match",
    MatchCategory.POSSIBLE_MATCH: "Possible match",
    MatchCategory.WEAK_MATCH: "Weak match",
    MatchCategory.NOT_RELEVANT: "Not relevant",
}


TITLE_ALIGNMENT_THRESHOLD = 0.55


def _classify(
    score: float,
    title_score: float,
    *,
    title_aligned: bool,
    strong_threshold: float,
    possible_threshold: float,
    weak_threshold: float,
) -> MatchCategory:
    # A high total score is not enough: the title must align with the requested
    # role, otherwise a finance/HR/manufacturing/IT role can reach possible or
    # strong through skills that merely appear in its description.
    if (
        score >= strong_threshold
        and title_score >= TITLE_ALIGNMENT_THRESHOLD
        and title_aligned
    ):
        return MatchCategory.STRONG_MATCH
    if (
        score >= possible_threshold
        and title_score >= TITLE_ALIGNMENT_THRESHOLD
        and title_aligned
    ):
        return MatchCategory.POSSIBLE_MATCH
    if score >= weak_threshold:
        return MatchCategory.WEAK_MATCH
    return MatchCategory.NOT_RELEVANT


def _skills_reason(skill_result: _SkillMatchResult, profile: SearchProfile) -> str:
    if not profile.skills:
        return "no skills requested"
    total = len(profile.skills)
    text = f"matched {len(skill_result.matched)}/{total} skills"
    if skill_result.matched:
        text += f" ({', '.join(skill_result.matched)})"
    if skill_result.missing:
        text += f"; missing {', '.join(skill_result.missing)}"
    return text


def _stage_three_reason(
    category: MatchCategory,
    stage_two: _StageTwoResult,
    stage_one: _StageOneResult,
    profile: SearchProfile,
) -> str:
    parts = [f"score {stage_two.score:.2f}"]
    if stage_two.title_label is not None:
        parts.append(
            f"title similarity {stage_two.title_score:.0%} to "
            f"'{stage_two.title_label}'"
        )
    else:
        parts.append(f"title similarity {stage_two.title_score:.0%}")
    if stage_one.location_matched:
        parts.append(f"location matched {stage_one.location_label or 'requested region'}")
    parts.append(_skills_reason(stage_two.skill_result, profile))
    parts.append(stage_two.experience.detail)
    parts.append(stage_two.responsibility_detail)
    return f"{CATEGORY_LABELS[category]}: " + "; ".join(parts)


# ---------------------------------------------------------------------------
# Public engine
# ---------------------------------------------------------------------------


def _compile_skill_matchers(
    skills: Iterable[str],
) -> tuple[
    tuple[
        str,
        tuple[str, ...],
        re.Pattern[str] | None,
        tuple[re.Pattern[str], ...],
    ],
    ...,
]:
    compiled: list[
        tuple[
            str,
            tuple[str, ...],
            re.Pattern[str] | None,
            tuple[re.Pattern[str], ...],
        ]
    ] = []
    for skill in skills:
        aliases = _skill_aliases(skill)
        any_pat = _compile_disjunction(aliases)
        needles: list[str] = []
        alias_pats: list[re.Pattern[str]] = []
        for alias in aliases:
            needle = _normalize_text(alias)
            if needle:
                needles.append(needle)
                alias_pats.append(_phrase_pattern(needle))
        compiled.append((skill, tuple(needles), any_pat, tuple(alias_pats)))
    return tuple(compiled)


def _compile_title_candidates(
    profile: SearchProfile,
) -> tuple[tuple[str, str, set[str], set[str]], ...]:
    candidates: list[tuple[str, str, set[str], set[str]]] = []
    for candidate in (profile.role, *profile.alternative_titles):
        left = _normalize_text(candidate)
        tokens = set(left.split()) if left else set()
        core = tokens - _GENERIC_TITLE_TOKENS
        candidates.append((candidate, left, tokens, core))
    return tuple(candidates)


@dataclass(frozen=True)
class _CompiledProfile:
    """Precomputed static regexes and normalized sets for a ``SearchProfile``."""

    target_level: str
    excluded_rules: tuple[
        tuple[str, bool, re.Pattern[str] | None, re.Pattern[str] | None], ...
    ]
    has_multi_exclusions: bool
    excluded_title_any_re: re.Pattern[str] | None
    requested_employment_types: frozenset[str]
    targets_backend: bool
    requested_tracks: frozenset[str]
    profile_families: frozenset[str]
    related_families: frozenset[str]
    profile_groups: frozenset[str]
    profile_requires_remote: bool
    profile_targets_india_apac: bool
    profile_non_remote_entries: tuple[str, ...]
    profile_non_remote_patterns: tuple[re.Pattern[str], ...]
    profile_has_concrete_place: bool
    acceptable_remote_groups: frozenset[str]
    acceptable_concrete_union: frozenset[str]
    title_candidates: tuple[tuple[str, str, set[str], set[str]], ...]
    skill_matchers: tuple[
        tuple[
            str,
            tuple[str, ...],
            re.Pattern[str] | None,
            tuple[re.Pattern[str], ...],
        ],
        ...,
    ]
    profile_core_token_patterns: tuple[tuple[str, re.Pattern[str]], ...]


def _profile_key(profile: SearchProfile) -> tuple[Any, ...]:
    return (
        profile.role,
        tuple(profile.alternative_titles),
        tuple(profile.locations),
        tuple(profile.skills),
        tuple(profile.employment_types),
        tuple(profile.excluded_keywords),
    )


@lru_cache(maxsize=64)
def _compile_profile_cached(key: tuple[Any, ...]) -> _CompiledProfile:
    role, alt_titles, locations, skills, emp_types, excluded_keywords = key
    profile = SearchProfile(
        role=role,
        alternative_titles=list(alt_titles),
        locations=list(locations),
        skills=list(skills),
        employment_types=list(emp_types),
        excluded_keywords=list(excluded_keywords),
    )

    excluded_rules: list[
        tuple[str, bool, re.Pattern[str] | None, re.Pattern[str] | None]
    ] = []
    title_needles: list[str] = []
    has_multi = False
    for keyword in profile.excluded_keywords:
        normalized_keyword = _normalize_text(keyword)
        if not normalized_keyword:
            continue
        is_multi = len(normalized_keyword.split()) >= 2
        if is_multi:
            has_multi = True
        title_needles.append(normalized_keyword)
        pat = _phrase_pattern(normalized_keyword)
        compact_kw = _compact(keyword) if is_multi else ""
        compact_pat = _phrase_pattern(compact_kw) if compact_kw else None
        excluded_rules.append((keyword, is_multi, pat, compact_pat))

    excluded_title_any_re = (
        None if has_multi or not title_needles else _compile_disjunction(title_needles)
    )

    requested_employment_types = frozenset(
        value
        for value in (
            _canonical_employment_type(item) for item in profile.employment_types
        )
        if value is not None
    )

    profile_text = " ".join([profile.role, *profile.alternative_titles])
    profile_families = frozenset(_role_families(profile_text))
    related_families = frozenset().union(
        *(ROLE_FAMILY_NEIGHBORS.get(family, {family}) for family in profile_families)
    )

    profile_entries = [loc.strip() for loc in profile.locations if loc and loc.strip()]
    profile_groups = frozenset(_location_groups(" ".join(profile_entries)))
    profile_requires_remote = bool(profile_entries) and all(
        "remote" in _location_groups(loc) for loc in profile_entries
    )
    profile_targets_india_apac = bool(
        profile_groups & ({"india", "apac"} | INDIA_CITY_GROUPS)
    )
    profile_non_remote_entries = tuple(
        loc
        for loc in profile_entries
        if _normalize_text(loc) not in _PROFILE_REMOTE_ONLY_WORDS
    )
    profile_non_remote_patterns = tuple(
        _phrase_pattern(_normalize_text(loc))
        for loc in profile_non_remote_entries
        if _normalize_text(loc)
    )
    profile_has_concrete_place = bool(profile_groups - {"remote", "global"}) or bool(
        profile_non_remote_entries
    )
    concrete_profile_groups = profile_groups - {"remote"}
    acceptable_union = frozenset().union(
        *(_acceptable_location_groups(pg) for pg in concrete_profile_groups)
    )

    core_tokens = sorted(_core_title_tokens(profile_text))
    return _CompiledProfile(
        target_level=_target_level(profile),
        excluded_rules=tuple(excluded_rules),
        has_multi_exclusions=has_multi,
        excluded_title_any_re=excluded_title_any_re,
        requested_employment_types=requested_employment_types,
        targets_backend=_profile_targets_backend(profile),
        requested_tracks=_requested_engineering_tracks(profile),
        profile_families=profile_families,
        related_families=related_families,
        profile_groups=profile_groups,
        profile_requires_remote=profile_requires_remote,
        profile_targets_india_apac=profile_targets_india_apac,
        profile_non_remote_entries=profile_non_remote_entries,
        profile_non_remote_patterns=profile_non_remote_patterns,
        profile_has_concrete_place=profile_has_concrete_place,
        acceptable_remote_groups=acceptable_union,
        acceptable_concrete_union=acceptable_union,
        title_candidates=_compile_title_candidates(profile),
        skill_matchers=_compile_skill_matchers(profile.skills),
        profile_core_token_patterns=_compile_phrase_entries(core_tokens),
    )


class MatchingEngine:
    """Deterministic, zero-cost three-stage matcher (masterplan Section 8)."""

    def __init__(
        self,
        *,
        strong_threshold: float = 0.75,
        possible_threshold: float = 0.60,
        weak_threshold: float = 0.30,
    ) -> None:
        if not (weak_threshold < possible_threshold < strong_threshold):
            raise ValueError(
                "thresholds must satisfy weak < possible < strong"
            )
        self.strong_threshold = strong_threshold
        self.possible_threshold = possible_threshold
        self.weak_threshold = weak_threshold

    def match(self, job: NormalizedJob, profile: SearchProfile) -> MatchResult:
        """Return a deterministic :class:`MatchResult` for one job."""

        compiled = _compile_profile_cached(_profile_key(profile))
        prepared = _PreparedJob(job)
        stage_one = _stage_one(
            job, profile, compiled=compiled, prepared=prepared
        )
        if not stage_one.passed:
            skills = _match_skills(
                job,
                profile,
                compiled=compiled,
                prepared=prepared,
                compute_weights=False,
            )
            reason = "Not relevant: " + "; ".join(stage_one.reasons)
            if profile.skills:
                reason += "; " + _skills_reason(skills, profile)
            return MatchResult(
                category=MatchCategory.NOT_RELEVANT,
                score=0.0,
                reason=reason,
                matched_skills=skills.matched,
                missing_skills=skills.missing,
            )

        stage_two = _stage_two(
            job, profile, stage_one, compiled=compiled, prepared=prepared
        )
        category = _classify(
            stage_two.score,
            stage_two.title_score,
            title_aligned=stage_one.role_aligned,
            strong_threshold=self.strong_threshold,
            possible_threshold=self.possible_threshold,
            weak_threshold=self.weak_threshold,
        )
        reason = _stage_three_reason(category, stage_two, stage_one, profile)
        return MatchResult(
            category=category,
            score=round(stage_two.score, 4),
            reason=reason,
            matched_skills=stage_two.skill_result.matched,
            missing_skills=stage_two.skill_result.missing,
        )

    def match_job(self, job: NormalizedJob, profile: SearchProfile) -> MatchResult:
        """Alias for :meth:`match` for callers that prefer an explicit name."""

        return self.match(job, profile)

    def match_jobs(
        self, jobs: Iterable[NormalizedJob], profile: SearchProfile
    ) -> list[MatchResult]:
        """Match a batch of jobs, preserving input order."""

        return [self.match(job, profile) for job in jobs]


def match_job(
    job: NormalizedJob,
    profile: SearchProfile,
    *,
    engine: MatchingEngine | None = None,
) -> MatchResult:
    """Convenience wrapper around :class:`MatchingEngine`."""

    return (engine or MatchingEngine()).match(job, profile)


def match_jobs(
    jobs: Iterable[NormalizedJob],
    profile: SearchProfile,
    *,
    engine: MatchingEngine | None = None,
) -> list[MatchResult]:
    """Match a batch of jobs with a shared engine."""

    return (engine or MatchingEngine()).match_jobs(jobs, profile)

