from __future__ import annotations

import json

import pytest

from openhire.cli import (
    build_parser,
    profile_from_args,
    resolve_database_path,
)
from openhire.main import main


class FakeResult:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def to_dict(self) -> dict:
        return self.payload


class FakeOrchestrator:
    instances: list["FakeOrchestrator"] = []
    payload: dict = {"mode": "search", "relevant_jobs": 2}
    error: Exception | None = None

    def __init__(self, database, settings) -> None:
        self.database = database
        self.settings = settings
        self.calls: list[tuple] = []
        FakeOrchestrator.instances.append(self)

    async def harvest(self, **kwargs):
        self.calls.append(("harvest", kwargs))
        if FakeOrchestrator.error:
            raise FakeOrchestrator.error
        return FakeResult(FakeOrchestrator.payload)

    async def poll(self, **kwargs):
        self.calls.append(("poll", kwargs))
        if FakeOrchestrator.error:
            raise FakeOrchestrator.error
        return FakeResult(FakeOrchestrator.payload)

    async def search(self, profile, **kwargs):
        self.calls.append(("search", profile, kwargs))
        if FakeOrchestrator.error:
            raise FakeOrchestrator.error
        return FakeResult(FakeOrchestrator.payload)


@pytest.fixture(autouse=True)
def reset_fake_orchestrator(monkeypatch):
    FakeOrchestrator.instances = []
    FakeOrchestrator.payload = {"mode": "search", "relevant_jobs": 2}
    FakeOrchestrator.error = None
    monkeypatch.setattr("openhire.cli.Orchestrator", FakeOrchestrator)
    yield


def common_args(tmp_path) -> list[str]:
    return [
        "--db",
        str(tmp_path / "openhire.db"),
        "--config",
        str(tmp_path / "missing-settings.yaml"),
    ]


def test_parser_supports_all_three_commands_and_profile_flags() -> None:
    parser = build_parser()

    harvest = parser.parse_args(
        ["harvest", "--ats", "lever,ashby", "--limit", "5"]
    )
    assert harvest.command == "harvest"
    assert harvest.ats == ("lever", "ashby")
    assert harvest.limit == 5

    poll = parser.parse_args(["poll", "--force"])
    assert poll.command == "poll"
    assert poll.force is True

    search = parser.parse_args(
        [
            "search",
            "--role",
            "Backend Developer Intern",
            "--location",
            "India",
            "--skills",
            "Python, FastAPI, SQL",
            "--alt-titles",
            "Python Developer Intern, Junior Backend Engineer",
            "--employment-type",
            "Internship, Full-time",
            "--exclude",
            "sales",
            "--ats",
            "lever",
            "--no-verify-links",
            "--output",
            "results.xlsx",
        ]
    )
    profile = profile_from_args(search)

    assert search.command == "search"
    assert search.verify_links is False
    assert profile.role == "Backend Developer Intern"
    assert profile.locations == ["India"]
    assert profile.skills == ["Python", "FastAPI", "SQL"]
    assert profile.alternative_titles == [
        "Python Developer Intern",
        "Junior Backend Engineer",
    ]
    assert profile.employment_types == ["Internship", "Full-time"]
    assert profile.excluded_keywords == ["sales"]


def test_parser_rejects_platforms_outside_v1() -> None:
    parser = build_parser()

    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["harvest", "--ats", "workday"])

    assert excinfo.value.code == 2


def test_resolve_database_path_prefers_cli_then_settings(tmp_path) -> None:
    explicit = tmp_path / "explicit.db"
    assert resolve_database_path(str(explicit), {}) == explicit

    settings = {"database": {"path": "data/from-config.db"}}
    assert str(resolve_database_path(None, settings)).endswith(
        "data\\from-config.db"
    ) or str(resolve_database_path(None, settings)).endswith(
        "data/from-config.db"
    )


def test_main_search_dispatches_and_prints_measured_summary(
    tmp_path, capsys
) -> None:
    FakeOrchestrator.payload = {
        "mode": "search",
        "run_id": 7,
        "relevant_jobs": 3,
        "application_links_checked": 3,
        "output_path": "output/results.xlsx",
    }

    code = main(
        [
            "search",
            *common_args(tmp_path),
            "--role",
            "Backend Developer Intern",
            "--location",
            "India",
            "--skills",
            "Python,SQL",
            "--ats",
            "lever",
            "--output",
            str(tmp_path / "results.xlsx"),
        ]
    )

    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output == FakeOrchestrator.payload

    instance = FakeOrchestrator.instances[0]
    assert instance.calls[0][0] == "search"
    profile = instance.calls[0][1]
    kwargs = instance.calls[0][2]
    assert profile.role == "Backend Developer Intern"
    assert profile.skills == ["Python", "SQL"]
    assert kwargs["platforms"] == ("lever",)
    assert kwargs["verify_links"] is True
    assert str(kwargs["output_path"]).endswith("results.xlsx")


def test_main_harvest_dispatches_ats_and_limit(tmp_path, capsys) -> None:
    FakeOrchestrator.payload = {
        "mode": "harvest",
        "candidates_validated": 4,
        "registry_active_boards": 3,
    }

    code = main(
        [
            "harvest",
            *common_args(tmp_path),
            "--ats",
            "lever,ashby",
            "--limit",
            "4",
        ]
    )

    assert code == 0
    assert json.loads(capsys.readouterr().out) == FakeOrchestrator.payload
    kwargs = FakeOrchestrator.instances[0].calls[0][1]
    assert kwargs["platforms"] == ("lever", "ashby")
    assert kwargs["limit"] == 4


def test_main_poll_dispatches_force(tmp_path, capsys) -> None:
    FakeOrchestrator.payload = {
        "mode": "poll",
        "boards_polled": 2,
        "new_jobs": 5,
    }

    code = main(
        [
            "poll",
            *common_args(tmp_path),
            "--ats",
            "greenhouse",
            "--force",
            "--limit",
            "2",
        ]
    )

    assert code == 0
    assert json.loads(capsys.readouterr().out) == FakeOrchestrator.payload
    kwargs = FakeOrchestrator.instances[0].calls[0][1]
    assert kwargs["platforms"] == ("greenhouse",)
    assert kwargs["force"] is True
    assert kwargs["limit"] == 2


def test_main_reports_errors_and_returns_nonzero(tmp_path, capsys) -> None:
    FakeOrchestrator.error = RuntimeError("boom")

    code = main(
        [
            "harvest",
            *common_args(tmp_path),
        ]
    )

    assert code == 1
    captured = capsys.readouterr()
    assert "error: boom" in captured.err


def test_main_emits_utf8_json_and_handles_invalid_limit(tmp_path, capsys) -> None:
    FakeOrchestrator.payload = {
        "mode": "search",
        "company": "São Paulo Café — ₹10L",
    }

    code = main(
        [
            "search",
            *common_args(tmp_path),
            "--role",
            "Backend Developer Intern",
            "--location",
            "India",
            "--skills",
            "Python",
            "--employment-type",
            "Internship",
        ]
    )

    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["company"] == "São Paulo Café — ₹10L"
    profile = FakeOrchestrator.instances[0].calls[0][1]
    assert profile.employment_types == ["Internship"]

    bad_code = main(["harvest", *common_args(tmp_path), "--limit", "-5"])
    assert bad_code == 2
