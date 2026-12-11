"""Stage 2.5 local-LLM semantic job evaluator backed by Ollama."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Mapping, Sequence

import httpx
from pydantic import Field

from .matching import extract_raw_compensation_text
from .models import (
    MatchCategory,
    MatchResult,
    NormalizedJob,
    SearchProfile,
    UserProfileConfig,
    _OpenHireModel,
    build_search_profiles,
)

UTC = timezone.utc
LOGGER = logging.getLogger(__name__)
CACHE_RAW_DATA_KEY = "_openhire_llm_judge"
PROMPT_VERSION = "v3.6"

_SYSTEM_PROMPT = (
    "You are an expert technical recruiting evaluator scoring job postings for a "
    "candidate in India across internships and entry-level (0-2 years experience) "
    "software, backend, data/ETL, or AI/ML engineering roles.\n"
    "Require ALL THREE criteria to pass:\n"
    "1. Role-domain fit: actual software, backend, data/ETL, or AI/ML engineering. "
    "Reject (true_track='off_track', verdict='not_relevant') QA/SDET, SAP/ERP, Oracle DBA/Apex, "
    "Product Ops, Business Analyst, Accounts Receivable, Escalation/Support, Sales/Marketing, or Hardware/Optical.\n"
    "2. Location & currency eligibility: India OR truly Global Remote. Mark india_eligible=false for "
    "Tokyo/Japan/Singapore/Hong Kong/Australia/NZ-only APAC roles, US/UK/EU/Canada-only roles, "
    "or foreign-currency pay (GBP/EUR/CAD/AUD/USD) without explicit India or Global-remote eligibility.\n"
    "3. Experience fit: Check Track Policy. For Internship-only tracks require intern/co-op/trainee/student fit. "
    "For Full-time tracks allow 0-2 years OR unspecified experience ONLY if there is NO "
    "'experienced', '3+ years', '>=3 years', 'Expert', Senior/Staff/Lead/Manager, or Master's/PhD-only requirement.\n"
    "Reason rule: 'reason' MUST summarize concrete facts observed in the job text only (skills, years, location). "
    "NEVER quote, repeat, or paraphrase 'Track Policy' or these prompt instructions inside 'reason'.\n\n"
    "Respond ONLY with a single valid JSON object matching this exact schema:\n"
    "{\n"
    '  "verdict": "strong_match" | "possible_match" | "weak_match" | "not_relevant",\n'
    '  "reason": "<one concise sentence citing job text facts only>",\n'
    '  "india_eligible": true | false,\n'
    '  "entry_or_intern_friendly": true | false,\n'
    '  "experience_required_years": <number or null>,\n'
    '  "foreign_currency_only": true | false,\n'
    '  "true_track": "<best matching track key or off_track>",\n'
    '  "disqualifiers": ["<concrete disqualifier only, empty list if none>"]\n'
    "}"
)


class LLMJobVerdict(_OpenHireModel):
    """Structured semantic verdict from the local Ollama judge."""

    verdict: Literal["strong_match", "possible_match", "weak_match", "not_relevant"]
    reason: str = ""
    india_eligible: bool | None = None
    entry_or_intern_friendly: bool | None = None
    experience_required_years: float | None = None
    foreign_currency_only: bool | None = None
    true_track: str | None = None
    disqualifiers: list[str] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    is_true_entry_level: bool | None = None
    location_eligible: bool | None = None
    model: str | None = None
    job_hash: str | None = None
    profile_signature: str | None = None
    evaluated_at: datetime | None = None


@dataclass(frozen=True)
class LLMJudgeSettings:
    """Normalized configuration for Stage 2.5 LLM judging."""

    enabled: bool = True
    provider: str = "ollama"
    model: str = "qwen3.5:2b"
    endpoint: str = "http://localhost:11434"
    timeout_seconds: float = 60.0
    max_candidates: int = 300
    rescue_min_score: float = 0.42
    concurrency: int = 1
    description_max_chars: int = 2600
    think: bool = False
    region_context: str = ""

    @classmethod
    def from_settings(
        cls,
        settings: Mapping[str, Any] | None,
        *,
        enabled_override: bool | None = None,
        model_override: str | None = None,
    ) -> LLMJudgeSettings:
        raw = settings.get("llm_judge", {}) if isinstance(settings, Mapping) else {}
        if not isinstance(raw, Mapping):
            raw = {}
        enabled = (
            enabled_override
            if enabled_override is not None
            else bool(raw.get("enabled", True))
        )
        env_model = os.environ.get("OPENHIRE_OLLAMA_MODEL", "").strip()
        env_endpoint = os.environ.get("OPENHIRE_OLLAMA_ENDPOINT", "").strip()
        model = (
            model_override.strip()
            if isinstance(model_override, str) and model_override.strip()
            else str(raw.get("model") or env_model or "qwen3.5:2b").strip()
        )
        endpoint = (
            str(raw.get("endpoint") or env_endpoint or "http://localhost:11434")
            .strip()
            .rstrip("/")
        )
        max_candidates = raw.get("max_candidates", raw.get("max_jobs_per_search", 300))
        return cls(
            enabled=enabled,
            provider=str(raw.get("provider") or "ollama").strip().lower(),
            model=model,
            endpoint=endpoint,
            timeout_seconds=max(1.0, float(raw.get("timeout_seconds", 60.0))),
            max_candidates=max(0, int(max_candidates)),
            rescue_min_score=max(0.0, float(raw.get("rescue_min_score", 0.42))),
            concurrency=max(1, int(raw.get("concurrency", 1))),
            description_max_chars=max(400, int(raw.get("description_max_chars", 2600))),
            think=bool(raw.get("think", False)),
            region_context=str(raw.get("region_context") or "").strip(),
        )


@dataclass
class LLMJudgeReport:
    """Execution stats for one Stage 2.5 pass."""

    enabled: bool = False
    available: bool = False
    model: str = ""
    shortlisted: int = 0
    cache_hits: int = 0
    evaluated: int = 0
    promoted: int = 0
    downgraded: int = 0
    errors: int = 0
    fallback_reason: str | None = None
    verdicts_by_job_id: dict[int, LLMJobVerdict] = field(default_factory=dict)
    cache_updates: dict[int, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "enabled": self.enabled,
            "available": self.available,
            "model": self.model,
            "shortlisted": self.shortlisted,
            "cache_hits": self.cache_hits,
            "evaluated": self.evaluated,
            "promoted": self.promoted,
            "downgraded": self.downgraded,
            "errors": self.errors,
        }
        if self.fallback_reason is not None:
            payload["fallback_reason"] = self.fallback_reason
        return payload


def build_profile_signature(target: SearchProfile | UserProfileConfig) -> str:
    """Return a deterministic short hash representing the active search target + prompt version."""

    if isinstance(target, UserProfileConfig):
        profiles = build_search_profiles(target)
        payload: dict[str, Any] = {
            "prompt_version": PROMPT_VERSION,
            "locations": [loc.strip().casefold() for loc in target.locations],
            "tracks": [
                {
                    "track": track_key,
                    "role": p.role.strip().casefold(),
                    "skills": [s.strip().casefold() for s in p.skills],
                    "core_skills": [s.strip().casefold() for s in p.core_skills],
                    "bonus_skills": [s.strip().casefold() for s in p.bonus_skills],
                    "employment_types": [e.strip().casefold() for e in p.employment_types],
                    "excluded": [x.strip().casefold() for x in p.excluded_keywords],
                    "max_age_days": p.max_age_days,
                }
                for track_key, p in profiles
            ],
        }
    else:
        payload = {
            "prompt_version": PROMPT_VERSION,
            "locations": [loc.strip().casefold() for loc in target.locations],
            "role": target.role.strip().casefold(),
            "alt_titles": [t.strip().casefold() for t in target.alternative_titles],
            "skills": [s.strip().casefold() for s in target.skills],
            "core_skills": [s.strip().casefold() for s in target.core_skills],
            "bonus_skills": [s.strip().casefold() for s in target.bonus_skills],
            "employment_types": [e.strip().casefold() for e in target.employment_types],
            "excluded": [x.strip().casefold() for x in target.excluded_keywords],
            "max_age_days": target.max_age_days,
        }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def compute_job_hash(job: NormalizedJob) -> str:
    """Return a short content hash to invalidate cached LLM verdicts on edits."""

    desc = " ".join((job.description or "")[:3000].split()).casefold()
    payload = {
        "title": (job.job_title or "").strip().casefold(),
        "locations": [loc.strip().casefold() for loc in job.locations],
        "employment_type": (job.employment_type or "").strip().casefold(),
        "experience_level": (job.experience_level or "").strip().casefold(),
        "work_mode": (job.work_mode or "").strip().casefold(),
        "description": desc,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def cached_verdict_for_job(
    raw_data: Mapping[str, Any] | None,
    *,
    job_hash: str,
    profile_signature: str,
    model: str | None = None,
) -> LLMJobVerdict | None:
    """Return a cached ``LLMJobVerdict`` when hashes and model match."""

    if not isinstance(raw_data, Mapping):
        return None
    cached = raw_data.get(CACHE_RAW_DATA_KEY)
    if not isinstance(cached, Mapping):
        return None
    if cached.get("job_hash") != job_hash:
        return None
    if cached.get("profile_signature") != profile_signature:
        return None
    if model and cached.get("model") and cached.get("model") != model:
        return None
    try:
        return LLMJobVerdict.model_validate(cached)
    except Exception:  # noqa: BLE001
        return None


def _build_track_policy_map(
    target: SearchProfile | UserProfileConfig,
) -> dict[str, str]:
    policies: dict[str, str] = {}
    if isinstance(target, UserProfileConfig):
        items = build_search_profiles(target)
    else:
        items = [(target.track_name or target.role, target)]

    for track_key, profile in items:
        label = (profile.track_name or track_key).strip()
        emp_types = [e.strip() for e in profile.employment_types if e.strip()]
        emp_lower = {e.casefold() for e in emp_types}
        if emp_lower == {"internship"}:
            exp_rule = "Internship track: require intern / co-op / trainee / student / 0-1 yr fresher fit."
        else:
            exp_rule = (
                "Full-time entry-level track: ACCEPT 0-2 years experience OR unspecified experience. "
                "Reject ONLY if >=3 years, Senior/Staff/Lead/Manager ownership, or Master's/PhD-only is explicitly required."
            )
        skill_list = ", ".join(profile.skills[:12])
        policy = (
            f"Track={label} (key={track_key}) | Role={profile.role} | "
            f"Employment={', '.join(emp_types) or 'Any'} | Skills={skill_list} | Policy: {exp_rule}"
        )
        policies[label.casefold()] = policy
        policies[track_key.strip().casefold()] = policy
    return policies


def _summarize_target(target: SearchProfile | UserProfileConfig) -> str:
    if isinstance(target, UserProfileConfig):
        track_lines = []
        for key, track in target.tracks.items():
            if not track.enabled:
                continue
            skill_view = track.core_skills or track.skills or target.shared_skills.core
            track_lines.append(
                f"- {track.name or key} ({key}): role={track.role}, "
                f"employment_types={track.employment_types}, core_skills={skill_view}"
            )
        return (
            f"Candidate locations: {', '.join(target.locations)}\n"
            f"Core skills: {', '.join(target.shared_skills.core)}\n"
            f"Secondary skills: {', '.join(target.shared_skills.secondary)}\n"
            f"Tracks:\n" + "\n".join(track_lines)
        )
    return (
        f"Candidate locations: {', '.join(target.locations)}\n"
        f"Role: {target.role}\n"
        f"Alternative titles: {', '.join(target.alternative_titles)}\n"
        f"Skills: {', '.join(target.skills)}\n"
        f"Employment types: {', '.join(target.employment_types)}"
    )


def _format_job_prompt(
    job: NormalizedJob,
    *,
    company_name: str | None,
    matched_track: str | None,
    track_policy: str | None,
    compensation: str | None,
    description_max_chars: int,
) -> str:
    desc = (job.description or job.summary or "").strip()
    if len(desc) > description_max_chars:
        desc = desc[:description_max_chars].rstrip() + "..."
    return (
        f"Track Policy: {track_policy or matched_track or 'Default'}\n"
        f"Company: {company_name or 'Unknown'}\n"
        f"Title: {job.job_title}\n"
        f"Locations: {', '.join(job.locations) or 'Unspecified'}\n"
        f"Work Mode: {job.work_mode or 'Unspecified'}\n"
        f"Employment Type: {job.employment_type or 'Unspecified'}\n"
        f"Experience Level: {job.experience_level or 'Unspecified'}\n"
        f"Compensation: {compensation or 'Unspecified'}\n"
        f"Description:\n{desc or '(no description provided)'}"
    )


def _has_concrete_disqualifier(verdict: LLMJobVerdict) -> bool:
    if verdict.india_eligible is False or verdict.location_eligible is False:
        return True
    if verdict.foreign_currency_only is True:
        return True
    if verdict.experience_required_years is not None and verdict.experience_required_years >= 3.0:
        return True
    if (verdict.true_track or "").strip().casefold() == "off_track":
        return True
    if verdict.disqualifiers:
        return True
    if verdict.entry_or_intern_friendly is False or verdict.is_true_entry_level is False:
        return verdict.verdict == "not_relevant"
    return False


def apply_verdict_to_match(
    match: MatchResult, verdict: LLMJobVerdict
) -> tuple[MatchResult, bool, bool]:
    """Adjust deterministic ``MatchResult`` using an ``LLMJobVerdict``.

    Returns ``(updated_match, was_promoted, was_downgraded)``.
    """

    reason_tag = (
        f"[LLM {verdict.verdict}: {verdict.reason.strip()}]"
        if verdict.reason.strip()
        else f"[LLM {verdict.verdict}]"
    )
    base_reason = match.reason or ""
    combined_reason = f"{base_reason}; {reason_tag}".strip("; ").strip()
    base_score = float(match.score or 0.0)
    hard_disq = _has_concrete_disqualifier(verdict)

    # Recall path: rescue deterministic weak_match (>= 0.42) confirmed by LLM.
    if match.category is MatchCategory.WEAK_MATCH:
        true_track_norm = (verdict.true_track or "").strip().casefold()
        exp_ok = (
            verdict.experience_required_years is None
            or verdict.experience_required_years <= 2.0
        )
        can_rescue = (
            verdict.verdict in ("strong_match", "possible_match")
            and not hard_disq
            and bool(true_track_norm)
            and true_track_norm != "off_track"
            and verdict.india_eligible is True
            and verdict.entry_or_intern_friendly is True
            and verdict.foreign_currency_only is not True
            and exp_ok
        )
        if can_rescue:
            if verdict.verdict == "strong_match":
                new_cat = MatchCategory.STRONG_MATCH
                new_score = round(max(base_score, 0.78), 4)
            else:
                new_cat = MatchCategory.POSSIBLE_MATCH
                new_score = round(max(base_score, 0.64), 4)
            return (
                match.model_copy(
                    update={
                        "score": new_score,
                        "category": new_cat,
                        "reason": combined_reason,
                    }
                ),
                True,
                False,
            )
        if hard_disq or verdict.verdict == "not_relevant":
            return (
                match.model_copy(
                    update={
                        "score": round(min(base_score, 0.28), 4),
                        "category": MatchCategory.NOT_RELEVANT,
                        "reason": combined_reason,
                    }
                ),
                False,
                True,
            )
        return (
            match.model_copy(update={"reason": combined_reason}),
            False,
            False,
        )

    # Precision path for deterministic strong_match / possible_match:
    # Demote ONLY when a concrete disqualifier is identified (never via vague "maybe").
    if hard_disq:
        capped_score = round(min(base_score, 0.35), 4)
        return (
            match.model_copy(
                update={
                    "score": capped_score,
                    "category": MatchCategory.NOT_RELEVANT,
                    "reason": combined_reason,
                }
            ),
            False,
            True,
        )

    if verdict.verdict == "weak_match":
        # Soft downgrade without hard disqualifier: move strong -> possible, keep possible unless disq.
        if match.category is MatchCategory.STRONG_MATCH:
            return (
                match.model_copy(
                    update={
                        "score": round(min(base_score, 0.72), 4),
                        "category": MatchCategory.POSSIBLE_MATCH,
                        "reason": combined_reason,
                    }
                ),
                False,
                True,
            )
        return (
            match.model_copy(update={"reason": combined_reason}),
            False,
            False,
        )

    boosted_score = base_score
    if verdict.verdict == "strong_match":
        boosted_score = round(min(1.0, base_score + 0.03), 4)
    return (
        match.model_copy(
            update={
                "score": boosted_score,
                "reason": combined_reason,
            }
        ),
        False,
        False,
    )


class OllamaJudge:
    """Async Stage 2.5 semantic judge backed by Ollama's local REST API."""

    def __init__(self, settings: LLMJudgeSettings | None = None) -> None:
        self.settings = settings or LLMJudgeSettings()

    @staticmethod
    def _parse_verdict_json(raw_text: str) -> dict[str, Any]:
        text = raw_text.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if len(lines) >= 2:
                text = "\n".join(
                    line for line in lines if not line.strip().startswith("```")
                ).strip()
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("Ollama JSON payload is not an object")

        raw_verdict = str(parsed.get("verdict") or "possible_match").strip().lower()
        verdict_map = {
            "strong_match": "strong_match",
            "possible_match": "possible_match",
            "weak_match": "weak_match",
            "not_relevant": "not_relevant",
            "strong_yes": "strong_match",
            "yes": "possible_match",
            "maybe": "weak_match",
            "no": "not_relevant",
        }
        verdict = verdict_map.get(raw_verdict, "possible_match")

        disq_raw = parsed.get("disqualifiers") or parsed.get("red_flags")
        disqualifiers = (
            [str(item).strip() for item in disq_raw if str(item).strip()]
            if isinstance(disq_raw, list)
            else []
        )
        exp_raw = parsed.get("experience_required_years")
        exp_years: float | None = None
        if isinstance(exp_raw, (int, float)) and not isinstance(exp_raw, bool):
            exp_years = float(exp_raw)

        india_ok = parsed.get("india_eligible")
        if not isinstance(india_ok, bool):
            india_ok = parsed.get("location_eligible")
        entry_ok = parsed.get("entry_or_intern_friendly")
        if not isinstance(entry_ok, bool):
            entry_ok = parsed.get("is_true_entry_level")

        true_track = parsed.get("true_track")
        return {
            "verdict": verdict,
            "reason": str(parsed.get("reason") or "").strip(),
            "india_eligible": india_ok if isinstance(india_ok, bool) else None,
            "entry_or_intern_friendly": entry_ok if isinstance(entry_ok, bool) else None,
            "experience_required_years": exp_years,
            "foreign_currency_only": (
                parsed.get("foreign_currency_only")
                if isinstance(parsed.get("foreign_currency_only"), bool)
                else None
            ),
            "true_track": str(true_track).strip() if isinstance(true_track, str) and true_track.strip() else None,
            "disqualifiers": disqualifiers[:8],
            "red_flags": disqualifiers[:8],
            "is_true_entry_level": entry_ok if isinstance(entry_ok, bool) else None,
            "location_eligible": india_ok if isinstance(india_ok, bool) else None,
        }

    async def evaluate_one(
        self,
        job: NormalizedJob,
        *,
        target_summary: str,
        matched_track: str | None,
        track_policy: str | None,
        compensation: str | None,
        company_name: str | None,
        job_hash: str,
        profile_signature: str,
        client: httpx.AsyncClient,
    ) -> LLMJobVerdict:
        prompt = _format_job_prompt(
            job,
            company_name=company_name,
            matched_track=matched_track,
            track_policy=track_policy,
            compensation=compensation,
            description_max_chars=self.settings.description_max_chars,
        )
        system_prompt = _SYSTEM_PROMPT
        if self.settings.region_context:
            system_prompt = (
                f"{_SYSTEM_PROMPT}\nCandidate regional context: {self.settings.region_context}\n"
            )
        response = await client.post(
            f"{self.settings.endpoint}/api/chat",
            json={
                "model": self.settings.model,
                "stream": False,
                "think": self.settings.think,
                "format": "json",
                "options": {"temperature": 0, "num_predict": 220},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=self.settings.timeout_seconds,
        )
        response.raise_for_status()
        body = response.json()
        message = body.get("message") if isinstance(body, Mapping) else None
        content = (
            message.get("content")
            if isinstance(message, Mapping)
            else body.get("response") if isinstance(body, Mapping) else None
        )
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Empty content in Ollama response")

        parsed = self._parse_verdict_json(content)
        return LLMJobVerdict(
            **parsed,
            model=self.settings.model,
            job_hash=job_hash,
            profile_signature=profile_signature,
            evaluated_at=datetime.now(UTC),
        )

    async def evaluate_shortlist(
        self,
        jobs: Sequence[NormalizedJob],
        matches_by_job_id: dict[int, MatchResult],
        *,
        target: SearchProfile | UserProfileConfig,
        raw_data_by_job_id: Mapping[int, Mapping[str, Any] | None],
        company_names_by_board_id: Mapping[int, str | None] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> LLMJudgeReport:
        """Evaluate strong/possible matches plus high-potential weak matches."""

        report = LLMJudgeReport(
            enabled=self.settings.enabled,
            model=self.settings.model,
        )
        if not self.settings.enabled or self.settings.max_candidates <= 0:
            return report

        primary: list[NormalizedJob] = []
        rescue: list[NormalizedJob] = []
        for job in jobs:
            if job.id is None or job.id not in matches_by_job_id:
                continue
            m = matches_by_job_id[job.id]
            if m.category in (MatchCategory.STRONG_MATCH, MatchCategory.POSSIBLE_MATCH):
                primary.append(job)
            elif (
                m.category is MatchCategory.WEAK_MATCH
                and (m.score or 0.0) >= self.settings.rescue_min_score
            ):
                rescue.append(job)

        primary.sort(key=lambda item: matches_by_job_id[item.id or 0].score or 0.0, reverse=True)
        rescue.sort(key=lambda item: matches_by_job_id[item.id or 0].score or 0.0, reverse=True)
        shortlist = [*primary, *rescue][: self.settings.max_candidates]
        report.shortlisted = len(shortlist)
        if not shortlist:
            report.available = True
            return report

        profile_signature = build_profile_signature(target)
        to_evaluate: list[tuple[NormalizedJob, str]] = []
        for job in shortlist:
            assert job.id is not None
            job_hash = compute_job_hash(job)
            cached = cached_verdict_for_job(
                raw_data_by_job_id.get(job.id),
                job_hash=job_hash,
                profile_signature=profile_signature,
                model=self.settings.model,
            )
            if cached is not None:
                report.cache_hits += 1
                report.verdicts_by_job_id[job.id] = cached
                updated, promoted, downgraded = apply_verdict_to_match(
                    matches_by_job_id[job.id], cached
                )
                matches_by_job_id[job.id] = updated
                if promoted:
                    report.promoted += 1
                if downgraded:
                    report.downgraded += 1
            else:
                to_evaluate.append((job, job_hash))

        if not to_evaluate:
            report.available = True
            return report

        if self.settings.provider != "ollama":
            report.fallback_reason = (
                f"Unsupported llm_judge provider: {self.settings.provider}"
            )
            return report

        target_summary = _summarize_target(target)
        track_policy_map = _build_track_policy_map(target)
        board_names = company_names_by_board_id or {}

        async def _run(active_client: httpx.AsyncClient) -> None:
            try:
                probe = await active_client.get(
                    f"{self.settings.endpoint}/api/tags",
                    timeout=min(5.0, self.settings.timeout_seconds),
                )
                if probe.status_code >= 400:
                    report.fallback_reason = (
                        f"Ollama returned HTTP {probe.status_code} on /api/tags"
                    )
                    return
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                report.fallback_reason = (
                    f"Ollama unavailable at {self.settings.endpoint}: {type(exc).__name__}"
                )
                LOGGER.warning("%s; using deterministic scores", report.fallback_reason)
                return

            report.available = True
            semaphore = asyncio.Semaphore(self.settings.concurrency)

            async def eval_item(job: NormalizedJob, job_hash: str) -> None:
                assert job.id is not None
                matched = matches_by_job_id[job.id]
                matched_track: str | None = None
                if isinstance(matched.reason, str) and matched.reason.startswith("[Track: "):
                    end_idx = matched.reason.find("]")
                    if end_idx != -1:
                        matched_track = matched.reason[8:end_idx].strip() or None
                track_policy = (
                    track_policy_map.get(matched_track.casefold())
                    if matched_track
                    else next(iter(track_policy_map.values()), None)
                )
                raw_data = raw_data_by_job_id.get(job.id) or job.raw_data
                comp_text = extract_raw_compensation_text(raw_data)
                company_name = (
                    board_names.get(job.company_board_id)
                    if job.company_board_id is not None
                    else None
                )
                async with semaphore:
                    try:
                        verdict = await self.evaluate_one(
                            job,
                            target_summary=target_summary,
                            matched_track=matched_track,
                            track_policy=track_policy,
                            compensation=comp_text,
                            company_name=company_name,
                            job_hash=job_hash,
                            profile_signature=profile_signature,
                            client=active_client,
                        )
                    except (
                        httpx.TimeoutException,
                        httpx.TransportError,
                        httpx.HTTPStatusError,
                        ValueError,
                    ) as exc:
                        report.errors += 1
                        LOGGER.warning(
                            "Ollama judge failed for job_id=%s: %s: %s",
                            job.id,
                            type(exc).__name__,
                            exc,
                        )
                        return

                report.evaluated += 1
                report.verdicts_by_job_id[job.id] = verdict
                report.cache_updates[job.id] = verdict.model_dump(mode="json")
                updated, promoted, downgraded = apply_verdict_to_match(matched, verdict)
                matches_by_job_id[job.id] = updated
                if promoted:
                    report.promoted += 1
                if downgraded:
                    report.downgraded += 1

            await asyncio.gather(*(eval_item(j, h) for j, h in to_evaluate))

        if client is not None:
            await _run(client)
        else:
            async with httpx.AsyncClient() as owned_client:
                await _run(owned_client)

        return report
