"""Tests for 3-tier dynamic field answer resolver and anti-hallucination park rules."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from openhire_apply.answer_resolver import AnswerResolver
from openhire_apply.models import (
    CandidateJob,
    CandidateProfile,
    FieldType,
    FormField,
    ResolutionTier,
)
from openhire_apply.state_db import ApplyStateDB


def _job() -> CandidateJob:
    return CandidateJob(
        job_url="https://example.com/jobs/1",
        application_url="https://example.com/jobs/1/apply",
        ats_platform="generic",
        company_name="Acme Labs",
        job_title="Backend Engineer Intern",
        matched_track="backend_intern",
        description="Build Python FastAPI microservices.",
    )


@pytest.mark.parametrize(
    ("label", "ftype", "options", "expected_val"),
    [
        ("Full Name", FieldType.TEXT, [], "Aarav Sharma"),
        ("First Name", FieldType.TEXT, [], "Aarav"),
        ("Last Name", FieldType.TEXT, [], "Sharma"),
        ("Email Address", FieldType.EMAIL, [], "aarav.sharma@example.com"),
        ("Phone Number", FieldType.TEL, [], "9876543210"),
        ("Country Code", FieldType.TEXT, [], "+91"),
        ("LinkedIn Profile", FieldType.URL, [], "https://linkedin.com/in/example"),
        ("GitHub URL", FieldType.URL, [], "https://github.com/example"),
        ("Portfolio Website", FieldType.URL, [], "https://example.dev"),
        ("Current City", FieldType.TEXT, [], "Bengaluru"),
        ("State", FieldType.TEXT, [], "Karnataka"),
        ("Country", FieldType.TEXT, [], "India"),
        ("University", FieldType.TEXT, [], "Example Institute of Technology"),
        ("Degree", FieldType.TEXT, [], "B.Tech"),
        ("Major / Field of Study", FieldType.TEXT, [], "Computer Science and Engineering"),
        ("Graduation Year", FieldType.NUMBER, [], "2026"),
        ("CGPA", FieldType.TEXT, [], "8.6"),
        ("Years of Experience", FieldType.SELECT_NATIVE, ["0-1 years", "1-3 years"], "0-1 years"),
        ("Current CTC (INR)", FieldType.TEXT, [], "0"),
        ("Expected CTC (INR)", FieldType.TEXT, [], "800000"),
        ("Expected Stipend (INR)", FieldType.TEXT, [], "30000"),
        ("Notice Period", FieldType.COMBOBOX_CUSTOM, ["Immediate", "15 days", "30 days"], "Immediate"),
        ("Are you an immediate joiner?", FieldType.RADIO_GROUP, ["Yes", "No"], "Yes"),
        ("Willing to relocate?", FieldType.SELECT_NATIVE, ["Yes", "No"], "Yes"),
        ("Are you legally authorized to work in India?", FieldType.RADIO_GROUP, ["Yes", "No"], "Yes"),
        ("Do you require US/EU visa sponsorship?", FieldType.RADIO_GROUP, ["Yes", "No"], "Yes"),
        ("Gender", FieldType.SELECT_NATIVE, ["Male", "Female", "Decline to self-identify"], "Male"),
    ],
)
async def test_tier1_deterministic_profile_rules(
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    label: str,
    ftype: FieldType,
    options: list[str],
    expected_val: str,
) -> None:
    resolver = AnswerResolver(sample_profile, state_db=temp_state_db)
    fld = FormField(
        field_id="f1",
        selector="#f1",
        label=label,
        field_type=ftype,
        required=True,
        options=options,
    )
    res = await resolver.resolve_field(fld, _job())
    assert res.tier == ResolutionTier.PROFILE
    assert res.confidence == 1.0
    assert res.needs_human is False
    assert str(res.effective_value) == expected_val


async def test_gender_falls_back_to_eeo_opt_out_when_unset(
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
) -> None:
    profile_no_gender = sample_profile.model_copy(deep=True)
    profile_no_gender.identity.gender = ""
    resolver = AnswerResolver(profile_no_gender, state_db=temp_state_db)
    fld = FormField(
        field_id="g1",
        selector="#g1",
        label="Gender",
        field_type=FieldType.SELECT_NATIVE,
        required=False,
        options=["Male", "Female", "Decline to self-identify"],
    )
    res = await resolver.resolve_field(fld, _job())
    assert res.tier == ResolutionTier.PROFILE
    assert str(res.effective_value) == "Decline to self-identify"


async def test_tier2_answer_bank_resolution(
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
) -> None:
    temp_state_db.upsert_answer(
        "How did you hear about us?",
        "Company Career Page",
        scope="global",
    )
    resolver = AnswerResolver(sample_profile, state_db=temp_state_db)
    fld = FormField(
        field_id="f2",
        selector="#f2",
        label="How did you hear about us? *",
        field_type=FieldType.TEXT,
        required=True,
    )
    res = await resolver.resolve_field(fld, _job())
    assert res.tier == ResolutionTier.ANSWER_BANK
    assert res.confidence == 1.0
    assert res.needs_human is False
    assert res.effective_value == "Company Career Page"


@respx.mock
async def test_tier3_ollama_high_confidence_and_low_confidence_park(
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
) -> None:
    resolver = AnswerResolver(sample_profile, state_db=temp_state_db)
    fld = FormField(
        field_id="why",
        selector="#why_role",
        label="Why do you want to join this role?",
        field_type=FieldType.TEXTAREA,
        required=True,
    )

    # High confidence >= 0.85
    route = respx.post("http://localhost:11434/api/chat").mock(
        return_value=httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "value": "I built OpenHire Discovery with Python and FastAPI and want to contribute to Acme Labs backend services.",
                            "matched_option": None,
                            "confidence": 0.92,
                            "needs_human": False,
                            "reasoning": "Grounded in candidate project_highlights.",
                        }
                    )
                }
            },
        )
    )
    res_high = await resolver.resolve_field(fld, _job())
    assert route.called
    sent_payload = json.loads(route.calls.last.request.content)
    assert sent_payload["stream"] is False
    assert sent_payload["think"] is False
    assert sent_payload["options"]["temperature"] == 0
    assert "properties" in sent_payload["format"]

    assert res_high.tier == ResolutionTier.LLM
    assert res_high.confidence == 0.92
    assert res_high.needs_human is False

    # Low confidence < 0.85 -> mandatory needs_human = True
    respx.post("http://localhost:11434/api/chat").mock(
        return_value=httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "value": "Uncertain guess",
                            "matched_option": None,
                            "confidence": 0.62,
                            "needs_human": False,
                            "reasoning": "Not enough context",
                        }
                    )
                }
            },
        )
    )
    res_low = await resolver.resolve_field(fld, _job())
    assert res_low.tier == ResolutionTier.LLM
    assert res_low.needs_human is True


@respx.mock
async def test_tier3_ollama_offline_fallback(
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
) -> None:
    respx.post("http://localhost:11434/api/chat").mock(
        side_effect=httpx.ConnectError("Connection refused")
    )
    resolver = AnswerResolver(sample_profile, state_db=temp_state_db)
    fld = FormField(
        field_id="custom",
        selector="#custom",
        label="Describe your favorite backend architecture",
        field_type=FieldType.TEXTAREA,
        required=True,
    )
    res = await resolver.resolve_field(fld, _job())
    assert res.tier == ResolutionTier.UNFILLED
    assert res.needs_human is True
    assert res.confidence == 0.0


@pytest.mark.parametrize(
    "sensitive_label",
    [
        "Enter your PAN card number",
        "Aadhaar Number",
        "Passport Number",
        "SSN (Last 4 digits)",
        "Reference phone number",
        "Upload last 3 months salary slip",
        "LeetCode profile URL",
        "Confirm non-compete agreement terms",
    ],
)
async def test_sensitive_fields_always_escalate_needs_human(
    sample_profile: CandidateProfile,
    temp_state_db: ApplyStateDB,
    sensitive_label: str,
) -> None:
    resolver = AnswerResolver(sample_profile, state_db=temp_state_db)
    fld = FormField(
        field_id="sens",
        selector="#sens",
        label=sensitive_label,
        field_type=FieldType.TEXT,
        required=True,
    )
    res = await resolver.resolve_field(fld, _job())
    assert res.needs_human is True
    assert res.tier == ResolutionTier.UNFILLED
