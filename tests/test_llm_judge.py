from __future__ import annotations

import json

import httpx
import respx

from openhire.database import Database
from openhire.llm_judge import (
    CACHE_RAW_DATA_KEY,
    PROMPT_VERSION,
    LLMJobVerdict,
    LLMJudgeSettings,
    OllamaJudge,
    build_profile_signature,
    cached_verdict_for_job,
    compute_job_hash,
)
from openhire.models import (
    BoardStatus,
    CompanyBoard,
    MatchCategory,
    MatchResult,
    NormalizedJob,
    SearchProfile,
)
from openhire.orchestrator import Orchestrator


def make_job(job_id: int, title: str, description: str, **overrides) -> NormalizedJob:
    data = {
        "id": job_id,
        "company_board_id": 1,
        "external_job_id": f"ext-{job_id}",
        "job_title": title,
        "description": description,
        "locations": ["Bengaluru, India"],
        "employment_type": "Full-time",
    }
    data.update(overrides)
    return NormalizedJob(**data)


def test_profile_signature_and_job_hash_invalidate_on_change() -> None:
    p1 = SearchProfile(role="Junior Backend Engineer", locations=["India"], skills=["Python"])
    p2 = SearchProfile(role="Junior Data Engineer", locations=["India"], skills=["Python"])
    assert build_profile_signature(p1) != build_profile_signature(p2)

    j1 = make_job(1, "Junior Backend Engineer", "Build FastAPI services.")
    j2 = make_job(1, "Junior Backend Engineer", "Requires 5+ years experience.")
    h1 = compute_job_hash(j1)
    h2 = compute_job_hash(j2)
    assert h1 != h2

    sig = build_profile_signature(p1)
    verdict = LLMJobVerdict(
        verdict="strong_match",
        reason="Great match.",
        india_eligible=True,
        entry_or_intern_friendly=True,
        model="qwen3.5:2b",
        job_hash=h1,
        profile_signature=sig,
    )
    raw = {CACHE_RAW_DATA_KEY: verdict.model_dump(mode="json")}

    assert cached_verdict_for_job(raw, job_hash=h1, profile_signature=sig, model="qwen3.5:2b") is not None
    assert cached_verdict_for_job(raw, job_hash=h2, profile_signature=sig, model="qwen3.5:2b") is None
    assert cached_verdict_for_job(raw, job_hash=h1, profile_signature=build_profile_signature(p2)) is None

    # Old stale v3/v3.5 verdicts without updated PROMPT_VERSION do not collide.
    assert sig != "legacy-v3-sig"
    assert PROMPT_VERSION == "v3.6"


@respx.mock
async def test_v35_judge_rescues_weak_matches_and_uses_track_aware_prompts() -> None:
    profile = SearchProfile(
        role="Junior Backend Engineer",
        locations=["India", "Remote Global"],
        core_skills=["Python", "SQL"],
        bonus_skills=["Django"],
        employment_types=["Full-time"],
        track_name="Junior Backend Engineer",
    )
    good_job = make_job(10, "Junior Backend Engineer", "0-2 years Python and SQL in Bengaluru.")
    weak_rescue_job = make_job(
        11,
        "Backend Engineer - Core API",
        "Work on Python, Django & PostgreSQL microservices. Entry-level friendly (0-2 yrs).",
        locations=["Hyderabad, India"],
    )
    sneaky_job = make_job(
        12,
        "Backend Engineer",
        "Must have TS/SCI clearance and 4+ years experience in US.",
        locations=["Remote"],
    )
    soft_maybe_job = make_job(
        13,
        "Software Engineer",
        "Build Python APIs cleanly.",
        locations=["Bengaluru, India"],
    )

    matches = {
        10: MatchResult(
            category=MatchCategory.STRONG_MATCH,
            score=0.82,
            reason="[Track: Junior Backend Engineer] Strong match",
        ),
        11: MatchResult(
            category=MatchCategory.WEAK_MATCH,
            score=0.49,
            reason="[Track: Junior Backend Engineer] Weak match",
        ),
        12: MatchResult(
            category=MatchCategory.POSSIBLE_MATCH,
            score=0.70,
            reason="[Track: Junior Backend Engineer] Possible match",
        ),
        13: MatchResult(
            category=MatchCategory.POSSIBLE_MATCH,
            score=0.68,
            reason="[Track: Junior Backend Engineer] Possible match",
        ),
    }

    respx.get("http://localhost:11434/api/tags").mock(
        return_value=httpx.Response(200, json={"models": []})
    )
    seen_prompts: list[str] = []

    def chat_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body.get("think") is False
        user_msg = body["messages"][1]["content"]
        seen_prompts.append(user_msg)
        if "TS/SCI clearance" in user_msg:
            content = json.dumps(
                {
                    "verdict": "not_relevant",
                    "reason": "Requires US security clearance and 4+ years.",
                    "india_eligible": False,
                    "entry_or_intern_friendly": False,
                    "experience_required_years": 4,
                    "foreign_currency_only": False,
                    "true_track": "off_track",
                    "disqualifiers": ["TS/SCI clearance", "4+ years experience"],
                }
            )
        elif "Core API" in user_msg:
            content = json.dumps(
                {
                    "verdict": "possible_match",
                    "reason": "Valid 0-2 yr India Python/Django backend role.",
                    "india_eligible": True,
                    "entry_or_intern_friendly": True,
                    "experience_required_years": 1,
                    "foreign_currency_only": False,
                    "true_track": "junior_backend",
                    "disqualifiers": [],
                }
            )
        elif "Build Python APIs cleanly" in user_msg:
            # Soft weak_match without concrete disqualifier must NOT wipe possible_match.
            content = json.dumps(
                {
                    "verdict": "weak_match",
                    "reason": "Few explicit details, no disqualifier.",
                    "india_eligible": True,
                    "entry_or_intern_friendly": True,
                    "experience_required_years": None,
                    "foreign_currency_only": False,
                    "true_track": "junior_backend",
                    "disqualifiers": [],
                }
            )
        else:
            content = json.dumps(
                {
                    "verdict": "strong_match",
                    "reason": "Explicit 0-2 YoE Bengaluru backend role.",
                    "india_eligible": True,
                    "entry_or_intern_friendly": True,
                    "experience_required_years": 2,
                    "foreign_currency_only": False,
                    "true_track": "junior_backend",
                    "disqualifiers": [],
                }
            )
        return httpx.Response(200, json={"message": {"content": content}})

    chat_route = respx.post("http://localhost:11434/api/chat").mock(side_effect=chat_handler)

    judge = OllamaJudge(LLMJudgeSettings(enabled=True, concurrency=1, rescue_min_score=0.42))
    report1 = await judge.evaluate_shortlist(
        [good_job, weak_rescue_job, sneaky_job, soft_maybe_job],
        matches,
        target=profile,
        raw_data_by_job_id={},
    )

    assert report1.available is True
    assert report1.evaluated == 4
    assert report1.promoted == 1
    assert report1.downgraded == 1
    assert any("Full-time entry-level track" in p for p in seen_prompts)
    assert matches[10].category is MatchCategory.STRONG_MATCH
    assert matches[11].category is MatchCategory.POSSIBLE_MATCH
    assert matches[11].score >= 0.64
    assert matches[12].category is MatchCategory.NOT_RELEVANT
    assert matches[13].category is MatchCategory.POSSIBLE_MATCH

    # Repeat run hits 100% cache with zero Ollama HTTP calls.
    matches2 = {
        10: MatchResult(category=MatchCategory.STRONG_MATCH, score=0.82, reason="Strong"),
        11: MatchResult(category=MatchCategory.WEAK_MATCH, score=0.49, reason="Weak"),
        12: MatchResult(category=MatchCategory.POSSIBLE_MATCH, score=0.70, reason="Possible"),
        13: MatchResult(category=MatchCategory.POSSIBLE_MATCH, score=0.68, reason="Possible"),
    }
    raw_cached = {jid: {CACHE_RAW_DATA_KEY: payload} for jid, payload in report1.cache_updates.items()}
    report2 = await judge.evaluate_shortlist(
        [good_job, weak_rescue_job, sneaky_job, soft_maybe_job],
        matches2,
        target=profile,
        raw_data_by_job_id=raw_cached,
    )
    assert report2.cache_hits == 4
    assert report2.evaluated == 0
    assert report2.promoted == 1
    assert chat_route.call_count == 4


@respx.mock
async def test_ollama_offline_falls_back_to_deterministic_scores() -> None:
    profile = SearchProfile(role="Backend Developer Intern", locations=["India"], skills=["Python"])
    job = make_job(1, "Backend Developer Intern", "Python FastAPI Bengaluru")
    matches = {1: MatchResult(category=MatchCategory.STRONG_MATCH, score=0.88, reason="Strong")}

    respx.get("http://localhost:11434/api/tags").mock(
        side_effect=httpx.ConnectError("connection refused")
    )

    report = await OllamaJudge(LLMJudgeSettings(enabled=True)).evaluate_shortlist(
        [job],
        matches,
        target=profile,
        raw_data_by_job_id={},
    )
    assert report.enabled is True
    assert report.available is False
    assert report.evaluated == 0
    assert report.fallback_reason is not None
    assert matches[1].category is MatchCategory.STRONG_MATCH


@respx.mock
async def test_orchestrator_search_rejects_codat_gbp_and_caches_llm_verdicts(tmp_path) -> None:
    db = Database(tmp_path / "judge.db")
    try:
        board_id = db.upsert_candidate_board(
            CompanyBoard(
                ats_platform="lever",
                board_identifier="acme",
                board_url="https://jobs.lever.co/acme",
                company_name="Acme",
                discovery_source="unit_test",
                board_status=BoardStatus.ACTIVE,
            )
        )
        db.upsert_job(
            NormalizedJob(
                company_board_id=board_id,
                external_job_id="j1",
                job_title="Backend Developer Intern",
                description="Build Python FastAPI APIs in Bengaluru.",
                locations=["Bengaluru, India"],
                employment_type="Internship",
                job_posting_url="https://jobs.lever.co/acme/j1",
                application_url="https://jobs.lever.co/acme/j1/apply",
                raw_data={"id": "j1"},
            )
        )
        db.upsert_job(
            NormalizedJob(
                company_board_id=board_id,
                external_job_id="codat-gbp",
                job_title="Software Engineer (Data)",
                description="Build Python and SQL pipelines.",
                locations=["Remote"],
                employment_type="Full-time",
                job_posting_url="https://jobs.lever.co/acme/codat-gbp",
                application_url="https://jobs.lever.co/acme/codat-gbp/apply",
                raw_data={
                    "id": "codat-gbp",
                    "compensation": {"compensationTierSummary": "£75K – £95K • Offers Equity"},
                },
            )
        )

        respx.get("http://localhost:11434/api/tags").mock(
            return_value=httpx.Response(200, json={"models": []})
        )
        chat_route = respx.post("http://localhost:11434/api/chat").mock(
            return_value=httpx.Response(
                200,
                json={
                    "message": {
                        "content": json.dumps(
                            {
                                "verdict": "strong_match",
                                "reason": "Confirmed Bengaluru intern fit.",
                                "india_eligible": True,
                                "entry_or_intern_friendly": True,
                                "disqualifiers": [],
                            }
                        )
                    }
                },
            )
        )

        orch = Orchestrator(
            db,
            {"llm_judge": {"enabled": True}, "export": {"output_dir": str(tmp_path / "out")}},
        )
        profile = SearchProfile(
            role="Backend Developer Intern",
            locations=["India", "Remote India"],
            skills=["Python", "FastAPI"],
            employment_types=["Internship"],
        )

        run1 = await orch.search(
            profile,
            platforms=["lever"],
            verify_links=False,
            output_path=tmp_path / "out" / "r1.xlsx",
        )
        assert run1.llm_judge is not None
        assert run1.llm_judge["evaluated"] == 1
        assert run1.relevant_jobs == 1
        assert chat_route.call_count == 1
        codat_row = db.get_job_by_external_id(board_id, "codat-gbp")
        assert codat_row is not None and codat_row.match_category is MatchCategory.NOT_RELEVANT

        # Second search hits DB cache without calling Ollama again.
        run2 = await orch.search(
            profile,
            platforms=["lever"],
            verify_links=False,
            output_path=tmp_path / "out" / "r2.xlsx",
        )
        assert run2.llm_judge is not None
        assert run2.llm_judge["cache_hits"] == 1
        assert run2.llm_judge["evaluated"] == 0
        assert chat_route.call_count == 1
    finally:
        db.close()


def test_weak_match_promotion_requires_strict_non_offtrack_india_entry_flags() -> None:
    from openhire.llm_judge import apply_verdict_to_match

    weak = MatchResult(category=MatchCategory.WEAK_MATCH, score=0.50, reason="Weak match")

    # Missing true_track or off_track -> never promote
    for bad in (
        LLMJobVerdict(
            verdict="strong_match",
            reason="Python APIs in Bengaluru.",
            india_eligible=True,
            entry_or_intern_friendly=True,
            true_track="off_track",
        ),
        LLMJobVerdict(
            verdict="strong_match",
            reason="Python APIs in Bengaluru.",
            india_eligible=True,
            entry_or_intern_friendly=True,
            true_track=None,
        ),
        LLMJobVerdict(
            verdict="possible_match",
            reason="Unclear location.",
            india_eligible=None,
            entry_or_intern_friendly=True,
            true_track="junior_backend",
        ),
        LLMJobVerdict(
            verdict="possible_match",
            reason="Unclear experience.",
            india_eligible=True,
            entry_or_intern_friendly=None,
            true_track="junior_backend",
        ),
        LLMJobVerdict(
            verdict="possible_match",
            reason="Requires 4+ years experience.",
            india_eligible=True,
            entry_or_intern_friendly=True,
            experience_required_years=4.0,
            true_track="junior_backend",
        ),
    ):
        updated, promoted, _ = apply_verdict_to_match(weak, bad)
        assert promoted is False
        assert updated.category in (MatchCategory.WEAK_MATCH, MatchCategory.NOT_RELEVANT)

    good = LLMJobVerdict(
        verdict="possible_match",
        reason="1-2 years Python/SQL in Hyderabad.",
        india_eligible=True,
        entry_or_intern_friendly=True,
        experience_required_years=1.0,
        true_track="junior_backend",
    )
    rescued, promoted, downgraded = apply_verdict_to_match(weak, good)
    assert promoted is True
    assert downgraded is False
    assert rescued.category is MatchCategory.POSSIBLE_MATCH
