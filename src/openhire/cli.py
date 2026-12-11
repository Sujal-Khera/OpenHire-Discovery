"""Command-line interface for the three V1 execution modes.

Commands mirror ``masterplan.md`` Sections 14 and 21::

    python -m openhire harvest [--ats lever,greenhouse,ashby] [--limit N]
    python -m openhire poll [--ats ...] [--limit N] [--force]
    python -m openhire search --role "..." --location "..." --skills "..."
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any, Sequence

from .database import Database
from .discovery import DEFAULT_PLATFORMS, SUPPORTED_PLATFORMS
from .harvesting import load_settings
from .models import SearchProfile, UserProfileConfig, load_user_profile
from .orchestrator import Orchestrator

DEFAULT_CONFIG_PATH = Path("config") / "settings.yaml"


def _parse_platforms(value: str) -> tuple[str, ...]:
    selected = tuple(
        dict.fromkeys(
            platform.strip().lower()
            for platform in value.split(",")
            if platform.strip()
        )
    )
    unknown = [
        platform for platform in selected if platform not in SUPPORTED_PLATFORMS
    ]
    if unknown:
        raise argparse.ArgumentTypeError(
            f"unsupported ATS platform(s): {', '.join(unknown)}; "
            f"supported ATS platforms: {', '.join(SUPPORTED_PLATFORMS)}"
        )
    return selected or tuple(SUPPORTED_PLATFORMS)


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer value: {value!r}") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("value must be zero or positive")
    return parsed


def _add_common_options(parser: argparse.ArgumentParser) -> None:
    # ``argparse.SUPPRESS`` lets top-level --db/--config values survive when the
    # same option is not repeated after the subcommand.
    parser.add_argument(
        "--db",
        default=argparse.SUPPRESS,
        help="SQLite database path (overrides config/settings.yaml)",
    )
    parser.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="Path to settings.yaml",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m openhire",
        description="Local-first job discovery: harvest boards, poll jobs, and export matches.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite database path (overrides config/settings.yaml)",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to settings.yaml (default: config/settings.yaml)",
    )
    subparsers = parser.add_subparsers(dest="command")

    harvest = subparsers.add_parser(
        "harvest",
        help="Discover and validate company boards.",
        description="Harvest candidates, validate live ATS boards, and update the registry.",
    )
    _add_common_options(harvest)
    _default_ats_help = ",".join(DEFAULT_PLATFORMS)
    harvest.add_argument(
        "--ats",
        type=_parse_platforms,
        default=tuple(DEFAULT_PLATFORMS),
        help=f"Comma-separated ATS platforms (default: {_default_ats_help}; opt-in: startup_jobs)",
    )
    harvest.add_argument(
        "--limit",
        type=_non_negative_int,
        default=None,
        help="Maximum number of harvested candidates to validate",
    )
    harvest.add_argument(
        "--validate-pending-only",
        action="store_true",
        default=False,
        help="Skip upstream discovery and validate existing pending_validation rows in SQLite",
    )

    poll = subparsers.add_parser(
        "poll",
        help="Retrieve jobs from registered boards.",
        description="Poll due boards and incrementally upsert their public job inventories.",
    )
    _add_common_options(poll)
    poll.add_argument(
        "--ats",
        type=_parse_platforms,
        default=tuple(DEFAULT_PLATFORMS),
        help=f"Comma-separated ATS platforms (default: {_default_ats_help}; opt-in: startup_jobs)",
    )
    poll.add_argument(
        "--limit",
        type=_non_negative_int,
        default=None,
        help="Maximum number of boards to poll",
    )
    poll.add_argument(
        "--force",
        action="store_true",
        help="Poll all pollable boards, ignoring next_poll_at schedules",
    )
    poll.add_argument(
        "--tier",
        choices=("target", "all"),
        default="all",
        help="Regional polling tier filter (default: all due boards; target keeps priority-region and unclassified boards)",
    )

    search = subparsers.add_parser(
        "search",
        help="Match registered jobs, verify application links, and export Excel.",
        description="Search the local registry for a profile and export an Excel workbook.",
    )
    _add_common_options(search)
    search.add_argument(
        "--profile",
        default=None,
        help="Path to multi-track user_profile.yaml (optional; replaces --role/--location/--skills)",
    )
    search.add_argument(
        "--track",
        default=None,
        help="Track key or name within --profile to run exclusively (optional)",
    )
    search.add_argument("--role", default=None, help="Target role title")
    search.add_argument(
        "--location",
        default=None,
        help="Target location (e.g. Remote, United States, Europe, India)",
    )
    search.add_argument(
        "--skills", default=None, help="Comma-separated required skills"
    )
    search.add_argument(
        "--alt-titles",
        default="",
        help="Comma-separated alternative job titles",
    )
    search.add_argument(
        "--employment-type",
        default="",
        help="Comma-separated desired employment types (for example Internship,Full-time)",
    )
    search.add_argument(
        "--exclude",
        default="",
        help="Comma-separated excluded keywords",
    )
    search.add_argument(
        "--ats",
        type=_parse_platforms,
        default=tuple(DEFAULT_PLATFORMS),
        help=f"Comma-separated ATS platforms (default: {_default_ats_help}; opt-in: startup_jobs)",
    )
    search.add_argument(
        "--verify-links",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Verify application URLs over HTTP (default: enabled)",
    )
    search.add_argument(
        "--include-pending-boards",
        action="store_true",
        default=False,
        help="Include pending_validation boards in Companies Discovered sheet",
    )
    search.add_argument(
        "--llm-judge",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable/disable Stage 2.5 local Ollama LLM judge (default: settings.yaml)",
    )
    search.add_argument(
        "--llm-model",
        default=None,
        help="Override Ollama model for Stage 2.5 LLM judge (e.g., qwen3.5:2b)",
    )
    search.add_argument(
        "--only-new",
        action="store_true",
        default=False,
        help="Export only newly discovered relevant jobs (<=7 days unless --since-days is set)",
    )
    search.add_argument(
        "--since-days",
        type=_non_negative_int,
        default=None,
        help="Restrict exported relevant jobs to those discovered within N days",
    )
    search.add_argument(
        "--output",
        default=None,
        help="Output workbook file or directory",
    )

    return parser


def profile_from_args(args: argparse.Namespace) -> SearchProfile:
    role = getattr(args, "role", None)
    location = getattr(args, "location", None)
    skills = getattr(args, "skills", None)
    if not role or not location or not skills:
        raise ValueError(
            "search requires --profile or all of --role, --location, and --skills"
        )
    locations = [item.strip() for item in [location] if item.strip()]
    employment_raw = getattr(args, "employment_type", "") or ""
    return SearchProfile(
        role=role,
        alternative_titles=_split_csv(args.alt_titles),
        locations=locations,
        skills=_split_csv(skills),
        employment_types=_split_csv(employment_raw),
        excluded_keywords=_split_csv(args.exclude),
    )


def search_target_from_args(
    args: argparse.Namespace,
) -> tuple[SearchProfile | UserProfileConfig, str | None]:
    profile_path = getattr(args, "profile", None)
    track = getattr(args, "track", None)
    if profile_path:
        user_profile = load_user_profile(profile_path)
        return user_profile, track
    return profile_from_args(args), None


def resolve_config_path(config_arg: str | None) -> Path:
    if config_arg:
        return Path(config_arg).expanduser()
    config_dir = os.environ.get("OPENHIRE_CONFIG_DIR")
    if config_dir:
        return Path(config_dir) / "settings.yaml"
    return DEFAULT_CONFIG_PATH


def resolve_database_path(
    db_arg: str | None, settings: dict[str, Any]
) -> Path:
    if db_arg:
        return Path(db_arg).expanduser()
    database = settings.get("database")
    configured = database.get("path") if isinstance(database, dict) else None
    return Path(str(configured or "data/openhire.db")).expanduser()


async def execute(
    args: argparse.Namespace, settings: dict[str, Any]
) -> dict[str, Any]:
    """Run one command and return only measured counts."""

    database_path = resolve_database_path(
        getattr(args, "db", None), settings
    )
    database = Database(database_path)
    try:
        orchestrator = Orchestrator(database, settings)
        if args.command == "harvest":
            harvest_kwargs: dict[str, Any] = {
                "platforms": args.ats,
                "limit": args.limit,
            }
            if getattr(args, "validate_pending_only", False):
                harvest_kwargs["validate_pending_only"] = True
            result = await orchestrator.harvest(**harvest_kwargs)
        elif args.command == "poll":
            poll_kwargs: dict[str, Any] = {
                "platforms": args.ats,
                "limit": args.limit,
                "force": args.force,
            }
            tier = getattr(args, "tier", "all")
            if tier != "all":
                poll_kwargs["tier"] = tier
            result = await orchestrator.poll(**poll_kwargs)
        elif args.command == "search":
            target_profile, track = search_target_from_args(args)
            search_kwargs: dict[str, Any] = {
                "platforms": args.ats,
                "verify_links": args.verify_links,
                "output_path": args.output,
            }
            if track is not None:
                search_kwargs["track"] = track
            if getattr(args, "include_pending_boards", False):
                search_kwargs["include_pending_boards"] = True
            if getattr(args, "llm_judge", None) is not None:
                search_kwargs["llm_judge"] = args.llm_judge
            if getattr(args, "llm_model", None) is not None:
                search_kwargs["llm_model"] = args.llm_model
            if getattr(args, "only_new", False):
                search_kwargs["only_new"] = True
            if getattr(args, "since_days", None) is not None:
                search_kwargs["since_days"] = args.since_days
            result = await orchestrator.search(
                target_profile,
                **search_kwargs,
            )
        else:  # pragma: no cover - argparse prevents this
            raise ValueError(f"Unknown command: {args.command}")
        return result.to_dict()
    finally:
        database.close()


def load_settings_if_present(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return load_settings(path)


def format_result(result: dict[str, Any]) -> str:
    return json.dumps(result, indent=2, ensure_ascii=False, default=str)


def run(
    argv: Sequence[str] | None = None,
) -> tuple[int, str | None]:
    """Parse and execute a command, returning ``(exit_code, output)``."""

    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 2, None
    if args.command == "search" and not getattr(args, "profile", None):
        missing = [
            flag
            for flag, attr in (
                ("--role", "role"),
                ("--location", "location"),
                ("--skills", "skills"),
            )
            if not getattr(args, attr, None)
        ]
        if missing:
            parser.error(
                "the following arguments are required without --profile: "
                + ", ".join(missing)
            )

    config_path = resolve_config_path(getattr(args, "config", None))
    settings = load_settings_if_present(config_path)
    result = asyncio.run(execute(args, settings))
    return 0, format_result(result)


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "build_parser",
    "execute",
    "format_result",
    "profile_from_args",
    "resolve_config_path",
    "resolve_database_path",
    "run",
]
