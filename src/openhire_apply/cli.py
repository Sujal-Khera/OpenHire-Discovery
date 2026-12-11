"""CLI entrypoint for OpenHire Apply (``python -m openhire_apply``)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Sequence

from .answer_resolver import DEFAULT_OLLAMA_ENDPOINT, DEFAULT_OLLAMA_MODEL
from .models import CandidateProfile, RunMode
from .profile import DEFAULT_PROFILE_PATH, load_candidate_profile
from .queue_loader import load_queue
from .runner import (
    DEFAULT_ARTIFACTS_DIR,
    DEFAULT_BROWSER_PROFILE_DIR,
    inspect_url,
    run_batch,
)
from .state_db import (
    ApplyStateDB,
    DEFAULT_APPLIED_JOBS_PATH,
    DEFAULT_STATE_DB_PATH,
)


def _add_common_run_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--source",
        required=True,
        help="Path to OpenHire .xlsx export, data/openhire.db, or direct form URL",
    )
    parser.add_argument(
        "--profile",
        default=str(DEFAULT_PROFILE_PATH),
        help="Path to candidate_profile.yaml",
    )
    parser.add_argument(
        "--ats",
        default="",
        help="Comma-separated ATS platform filter (e.g. keka,greenhouse)",
    )
    parser.add_argument(
        "--track",
        default="",
        help="Matched track filter (e.g. backend_intern)",
    )
    parser.add_argument(
        "--min-score",
        type=float,
        default=None,
        help="Minimum match score filter",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum jobs to queue from source",
    )
    parser.add_argument(
        "--per-ats-limit",
        type=int,
        default=None,
        help="Maximum jobs to queue per ATS platform (e.g. 1 with --ats keka,zohorecruit,ashby,lever)",
    )
    parser.add_argument(
        "--pause-for-review",
        action="store_true",
        help="Pause with the filled browser tab open until Enter is pressed",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run Chromium headless (useful for automated CI/testing)",
    )
    parser.add_argument(
        "--state-db",
        default=str(DEFAULT_STATE_DB_PATH),
        help="Path to apply_state.db",
    )
    parser.add_argument(
        "--applied-jobs",
        default=str(DEFAULT_APPLIED_JOBS_PATH),
        help="Path to OpenHire data/applied_jobs.txt",
    )
    parser.add_argument(
        "--artifacts-dir",
        default=str(DEFAULT_ARTIFACTS_DIR),
        help="Directory for screenshots and HTML/JSON audit reports",
    )
    parser.add_argument(
        "--browser-profile",
        default=str(DEFAULT_BROWSER_PROFILE_DIR),
        help="Persistent browser profile directory (use 'none' for ephemeral)",
    )
    parser.add_argument(
        "--ollama-endpoint",
        default=DEFAULT_OLLAMA_ENDPOINT,
        help="Local Ollama base URL",
    )
    parser.add_argument(
        "--ollama-model",
        default=DEFAULT_OLLAMA_MODEL,
        help="Local Ollama model name",
    )
    parser.add_argument(
        "--resume-settle-ms",
        type=int,
        default=8000,
        help="Max milliseconds to wait after resume upload for ATS auto-parsing (default: 8000)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="openhire_apply",
        description="OpenHire Apply — Local-first Playwright application automation companion",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # inspect
    p_inspect = sub.add_parser("inspect", help="Read-only DOM extraction of form fields")
    p_inspect.add_argument("--url", required=True, help="Target application URL")
    p_inspect.add_argument("--ats", default="generic", help="Optional ATS platform hint")
    p_inspect.add_argument("--headed", action="store_true", help="Run headed Chromium")

    # dry-run
    p_dry = sub.add_parser(
        "dry-run",
        help="Fill form, highlight Submit (NO CLICK), capture screenshot + HTML/JSON Fill Audit",
    )
    _add_common_run_args(p_dry)

    # assisted
    p_assisted = sub.add_parser(
        "assisted",
        help="Fill form, pause for human review/edit, and optionally learn answers",
    )
    _add_common_run_args(p_assisted)

    # auto-submit
    p_auto = sub.add_parser(
        "auto-submit",
        help="Submit applications only when --confirm-live-submit and all 5 safety gates pass",
    )
    _add_common_run_args(p_auto)
    p_auto.add_argument(
        "--confirm-live-submit",
        action="store_true",
        help="Explicitly authorize live Submit clicks when all 5 safety gates pass",
    )

    # answer-bank
    p_bank = sub.add_parser("answer-bank", help="Manage learned Q&A entries in answer_bank")
    p_bank.add_argument(
        "--state-db",
        default=str(DEFAULT_STATE_DB_PATH),
        help="Path to apply_state.db",
    )
    bank_sub = p_bank.add_subparsers(dest="bank_action", required=True)

    p_bank_list = bank_sub.add_parser("list", help="List stored answer_bank entries")
    p_bank_list.add_argument("--scope", choices=["global", "company"], default=None)

    p_bank_add = bank_sub.add_parser("add", help="Add or update an answer_bank entry")
    p_bank_add.add_argument("--question", required=True)
    p_bank_add.add_argument("--answer", required=True)
    p_bank_add.add_argument("--scope", choices=["global", "company"], default="global")
    p_bank_add.add_argument("--company", default="")
    p_bank_add.add_argument("--field-type", default="text")

    p_bank_del = bank_sub.add_parser("delete", help="Delete an answer_bank entry by ID")
    p_bank_del.add_argument("--id", type=int, required=True)

    return parser


def _handle_answer_bank(args: argparse.Namespace) -> int:
    db = ApplyStateDB(db_path=args.state_db)
    if args.bank_action == "list":
        entries = db.list_answers(scope=args.scope)
        print(json.dumps([e.model_dump(mode="json") for e in entries], indent=2))
        return 0
    if args.bank_action == "add":
        entry_id = db.upsert_answer(
            args.question,
            args.answer,
            scope=args.scope,
            company_name=args.company,
            field_type=args.field_type,
            verified_by_human=True,
        )
        print(f"Saved answer_bank entry id={entry_id}")
        return 0
    if args.bank_action == "delete":
        deleted = db.delete_answer(args.id)
        if not deleted:
            print(f"Answer entry id={args.id} not found", file=sys.stderr)
            return 1
        print(f"Deleted answer_bank entry id={args.id}")
        return 0
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "inspect":
        fields = asyncio.run(
            inspect_url(
                args.url,
                ats_platform=args.ats,
                headless=not args.headed,
            )
        )
        print(json.dumps([f.model_dump(mode="json") for f in fields], indent=2))
        return 0

    if args.command == "answer-bank":
        return _handle_answer_bank(args)

    mode = RunMode(args.command)
    if mode == RunMode.AUTO_SUBMIT and not getattr(args, "confirm_live_submit", False):
        print(
            "ERROR: auto-submit requires explicit --confirm-live-submit flag.",
            file=sys.stderr,
        )
        return 2

    profile_path = Path(args.profile)
    profile: CandidateProfile = load_candidate_profile(profile_path)
    state_db = ApplyStateDB(
        db_path=args.state_db,
        applied_jobs_path=args.applied_jobs,
    )
    ats_list = [x.strip() for x in args.ats.split(",") if x.strip()] if args.ats else None
    jobs = load_queue(
        args.source,
        ats=ats_list,
        track=args.track or None,
        min_score=args.min_score,
        limit=args.limit,
        per_ats_limit=args.per_ats_limit,
        state_db=state_db,
        applied_jobs_path=args.applied_jobs,
        skip_applied=True,
    )
    if not jobs:
        print("No eligible jobs found in queue.")
        return 0

    browser_dir = (
        None
        if str(args.browser_profile).strip().lower() == "none"
        else Path(args.browser_profile)
    )
    audits = asyncio.run(
        run_batch(
            jobs,
            mode=mode,
            profile=profile,
            state_db=state_db,
            allow_live_submit=bool(getattr(args, "confirm_live_submit", False)),
            headless=True if args.headless else False,
            pause_for_review=bool(args.pause_for_review),
            artifacts_dir=Path(args.artifacts_dir),
            applied_jobs_path=Path(args.applied_jobs),
            browser_profile_dir=browser_dir,
            resume_settle_ms=int(args.resume_settle_ms),
            ollama_endpoint=args.ollama_endpoint,
            ollama_model=args.ollama_model,
        )
    )
    for audit in audits:
        print(
            f"[attempt={audit.attempt_id}] mode={audit.mode.value} status={audit.status.value} "
            f"submit_clicked={audit.submit_clicked} html={audit.audit_html_path} "
            f"screenshot={audit.screenshot_path}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
