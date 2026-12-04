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
from .discovery import SUPPORTED_PLATFORMS
from .harvesting import load_settings
from .models import SearchProfile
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
            f"V1 supports {', '.join(SUPPORTED_PLATFORMS)}"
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
        raise argparse.ArgumentTypeError("--limit must be zero or positive")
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
    harvest.add_argument(
        "--ats",
        type=_parse_platforms,
        default=tuple(SUPPORTED_PLATFORMS),
        help="Comma-separated ATS platforms (default: lever,greenhouse,ashby)",
    )
    harvest.add_argument(
        "--limit",
        type=_non_negative_int,
        default=None,
        help="Maximum number of harvested candidates to validate",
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
        default=tuple(SUPPORTED_PLATFORMS),
        help="Comma-separated ATS platforms (default: lever,greenhouse,ashby)",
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

    search = subparsers.add_parser(
        "search",
        help="Match registered jobs, verify application links, and export Excel.",
        description="Search the local registry for a profile and export an Excel workbook.",
    )
    _add_common_options(search)
    search.add_argument("--role", required=True, help="Target role title")
    search.add_argument(
        "--location", required=True, help="Target location (for example India)"
    )
    search.add_argument(
        "--skills", required=True, help="Comma-separated required skills"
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
        default=tuple(SUPPORTED_PLATFORMS),
        help="Comma-separated ATS platforms (default: lever,greenhouse,ashby)",
    )
    search.add_argument(
        "--verify-links",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Verify application URLs over HTTP (default: enabled)",
    )
    search.add_argument(
        "--output",
        default=None,
        help="Output workbook file or directory",
    )

    return parser


def profile_from_args(args: argparse.Namespace) -> SearchProfile:
    locations = [item.strip() for item in [args.location] if item.strip()]
    employment_raw = getattr(args, "employment_type", "") or ""
    return SearchProfile(
        role=args.role,
        alternative_titles=_split_csv(args.alt_titles),
        locations=locations,
        skills=_split_csv(args.skills),
        employment_types=_split_csv(employment_raw),
        excluded_keywords=_split_csv(args.exclude),
    )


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
            result = await orchestrator.harvest(
                platforms=args.ats, limit=args.limit
            )
        elif args.command == "poll":
            result = await orchestrator.poll(
                platforms=args.ats, limit=args.limit, force=args.force
            )
        elif args.command == "search":
            result = await orchestrator.search(
                profile_from_args(args),
                platforms=args.ats,
                verify_links=args.verify_links,
                output_path=args.output,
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
