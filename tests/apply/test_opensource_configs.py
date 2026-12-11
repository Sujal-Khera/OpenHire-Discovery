"""Tests for region-neutral open-source defaults, templates, presets, and env overrides."""

from __future__ import annotations

from pathlib import Path

import pytest

from openhire.harvesting import load_settings
from openhire.llm_judge import LLMJudgeSettings
from openhire.models import load_user_profile
from openhire.polling import DEFAULT_PRIORITY_REGIONS
from openhire_apply.answer_resolver import AnswerResolver
from openhire_apply.models import (
    CandidateJob,
    CandidateProfile,
    EmploymentPreferences,
    FieldType,
    FormField,
    IdentityConfig,
)
from openhire_apply.profile import load_candidate_profile
from openhire_apply.widget_driver import match_city_option

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_neutral_defaults_have_no_hardcoded_country_or_currency() -> None:
    ident = IdentityConfig()
    emp = EmploymentPreferences()
    assert ident.country == ""
    assert ident.country_code == ""
    assert emp.salary_currency == ""
    assert emp.india_work_authorized is None
    assert DEFAULT_PRIORITY_REGIONS == ("Remote", "Remote Global")


def test_example_templates_load_cleanly() -> None:
    settings = load_settings(REPO_ROOT / "config/settings.example.yaml")
    assert settings["polling"]["priority_regions"] == ["Remote", "Remote Global"]

    user_profile = load_user_profile(REPO_ROOT / "config/user_profile.example.yaml")
    assert "Remote" in user_profile.locations
    assert user_profile.tracks

    candidate = load_candidate_profile(REPO_ROOT / "config/candidate_profile.example.yaml")
    assert candidate.identity.full_name == "Alex Doe"
    assert candidate.identity.email == "alex.doe@example.com"
    assert candidate.employment_preferences.salary_currency == "USD"


@pytest.mark.parametrize(
    ("preset_name", "expected_currency", "expected_country"),
    [
        ("india.yaml", "INR", "India"),
        ("us.yaml", "USD", "United States"),
        ("eu.yaml", "EUR", "Germany"),
        ("global_remote.yaml", "USD", ""),
    ],
)
def test_regional_presets_validate(
    preset_name: str, expected_currency: str, expected_country: str
) -> None:
    profile = load_candidate_profile(REPO_ROOT / "config/presets" / preset_name)
    assert profile.employment_preferences.salary_currency == expected_currency
    assert profile.identity.country == expected_country
    assert profile.employment_preferences.preferred_cities


def test_missing_config_fallback_and_actionable_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Missing settings.yaml falls back to settings.example.yaml inside OPENHIRE_CONFIG_DIR
    example_dir = tmp_path / "cfg"
    example_dir.mkdir()
    (example_dir / "settings.example.yaml").write_text(
        "app:\n  name: openhire-test\n", encoding="utf-8"
    )
    monkeypatch.setenv("OPENHIRE_CONFIG_DIR", str(example_dir))
    assert load_settings()["app"]["name"] == "openhire-test"

    # Missing both raises actionable error referencing settings.example.yaml
    empty_dir = tmp_path / "empty_cfg"
    empty_dir.mkdir()
    monkeypatch.setenv("OPENHIRE_CONFIG_DIR", str(empty_dir))
    with pytest.raises(FileNotFoundError, match="settings.example.yaml"):
        load_settings()

    with pytest.raises(FileNotFoundError, match="user_profile.example.yaml"):
        load_user_profile(tmp_path / "missing_user_profile.yaml")

    with pytest.raises(FileNotFoundError, match=r"config[/\\]presets"):
        load_candidate_profile(tmp_path / "missing_candidate.yaml")


def test_env_and_policy_overrides_for_ollama_and_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preset_path = REPO_ROOT / "config/presets/us.yaml"
    monkeypatch.setenv("OPENHIRE_APPLY_PROFILE", str(preset_path))
    loaded = load_candidate_profile()
    assert loaded.identity.country == "United States"

    monkeypatch.setenv("OPENHIRE_OLLAMA_MODEL", "llama3.2:3b")
    monkeypatch.setenv("OPENHIRE_OLLAMA_ENDPOINT", "http://127.0.0.1:11435/")

    judge_cfg = LLMJudgeSettings.from_settings({"llm_judge": {"region_context": "US / Remote"}})
    assert judge_cfg.model == "llama3.2:3b"
    assert judge_cfg.endpoint == "http://127.0.0.1:11435"
    assert judge_cfg.region_context == "US / Remote"

    resolver_env = AnswerResolver(loaded)
    assert resolver_env.ollama_model == "llama3.2:3b"
    assert resolver_env.ollama_endpoint == "http://127.0.0.1:11435"

    monkeypatch.delenv("OPENHIRE_OLLAMA_MODEL")
    monkeypatch.delenv("OPENHIRE_OLLAMA_ENDPOINT")
    profile_with_policy = loaded.model_copy(
        update={
            "policies": loaded.policies.model_copy(
                update={
                    "ollama_model": "mistral:7b",
                    "ollama_endpoint": "http://localhost:22434/",
                }
            )
        }
    )
    resolver_policy = AnswerResolver(profile_with_policy)
    assert resolver_policy.ollama_model == "mistral:7b"
    assert resolver_policy.ollama_endpoint == "http://localhost:22434"


@pytest.mark.asyncio
async def test_country_aware_work_auth_and_global_city_aliases() -> None:
    us_profile = load_candidate_profile(REPO_ROOT / "config/presets/us.yaml")
    resolver = AnswerResolver(us_profile)
    job = CandidateJob(
        job_title="Backend Engineer",
        company_name="Example Corp",
        job_url="https://jobs.lever.co/example/1",
        application_url="https://jobs.lever.co/example/1/apply",
        ats_platform="lever",
    )

    us_auth_field = FormField(
        field_id="us_auth",
        selector="#us_auth",
        label="Are you legally authorized to work in the United States?",
        field_type=FieldType.RADIO_GROUP,
        options=["Yes", "No"],
    )
    res_auth = await resolver.resolve_field(us_auth_field, job)
    assert res_auth.matched_option == "Yes"

    us_spons_field = FormField(
        field_id="us_spons",
        selector="#us_spons",
        label="Will you now or in the future require US visa sponsorship (H-1B)?",
        field_type=FieldType.RADIO_GROUP,
        options=["Yes", "No"],
    )
    res_spons = await resolver.resolve_field(us_spons_field, job)
    assert res_spons.matched_option == "No"

    assert match_city_option(["San Francisco"], ["Austin", "Bay Area", "Seattle"]) == "Bay Area"
    assert match_city_option(["New York"], ["NYC", "Boston"]) == "NYC"
    assert match_city_option(["London"], ["Greater London", "Manchester"]) == "Greater London"
    assert match_city_option(["Remote"], ["Remote Global", "On-site"]) == "Remote Global"
