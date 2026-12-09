---
name: job-discovery
description: Discover company job boards, poll their public vacancies, match jobs to a search profile, verify application links, and export an Excel workbook. Use when the user asks to find jobs, harvest ATS boards, refresh job data, or run an OpenHire search.
---

# Job Discovery

This skill is the OpenCode interface to the OpenHire Discovery Python
application. The application performs the work; this skill only translates a
natural-language request into CLI arguments, runs it, and reports the real
result.

`masterplan.md` is the authoritative specification. Read it before changing any
behaviour. Do not reimplement harvesting, polling, matching, link verification,
or export logic inside the skill.

## Strict Operational Boundary (Execution-Only Mode)

Whenever the user asks to run `harvest`, `poll`, `search`, check registry status,
inspect Excel output, or troubleshoot a run, OpenCode is in
**EXECUTION-ONLY MODE**.

In Execution-Only Mode:

- **NEVER** create, edit, or patch any file in `src/`, `tests/`, `config/`,
  `README.md`, `VALIDATION_REPORT.md`, `AGENTS.md`, `SKILL.md`, or
  `masterplan.md` — even if a run returns `0` jobs, encounters an upstream HTTP
  error (such as Wayback `429` or Common Crawl `502`/`504`), or hits a
  limitation.
- Only invoke the CLI (`python -m openhire ...`) or read-only inspection queries
  against the SQLite database / Excel workbook.
- If you spot a bug, unexpected filter outcome, or missing feature during an
  operational run, finish reporting the exact measured output honestly and ask
  the user whether they want to start a separate development task.

## Operating rules

- Board harvesting is the primary discovery mechanism. Never ask the user for a
  company list.
- Supported ATS platforms are **Lever**, **Greenhouse**, **Ashby**,
  **Workable**, **SmartRecruiters**, **Rippling**, **Recruitee**,
  **Zoho Recruit**, **Keka**, and **Startup Jobs RSS** (`startup_jobs`). Do not select Workday or unsupported platforms.
- Discovery is API-first. Do not use Playwright or click Apply buttons.
- The SQLite database is the source of truth. Excel is a generated export.
- Never invent, estimate, round, or extrapolate statistics.
- Never claim exhaustive company or vacancy coverage.
- Report failures, errors, unresolved links, and partial results honestly.

## Choose the operation

| User intent | Command |
|---|---|
| "Find jobs", "search for ...", "look for ..." | `search` |
| "Discover companies", "harvest boards", "find new boards" | `harvest` |
| "Refresh jobs", "poll boards", "check for new vacancies" | `poll` |
| "Refresh, then search", "poll first and then run the search" | `poll` for due boards, then `search` |
| "Set everything up" or an empty registry | `harvest`, then `poll`, then `search` |

If the user asks for a search and the registry has no usable boards, run
`harvest` and `poll` first, then repeat the search. A search never requires
freshly harvested boards on every request.

For a combined refresh-then-search request, run `poll` without `--force` unless
the user explicitly asks to refresh every board, then run `search` with the
user's profile. Do not add `harvest` unless the registry is empty or below the
usable-board threshold. Report the poll fields and the search fields separately,
and report the search `output_path`. If the poll retrieves no jobs, still run the
search and state that the workbook reflects the existing database.

To check registry size without changing anything, run:

```bash
python -c "import sqlite3; c=sqlite3.connect('data/openhire.db'); print(c.execute(\"select board_status, count(*) from company_boards group by board_status\").fetchall())"
```

If `active` plus `empty` is below 30, a moderate harvest and poll are
appropriate before the final search. Do not poll boards that are `invalid`,
`unsupported`, or `pending_validation`.

## Parse the request into CLI arguments

Map the user's words to these flags. Do not invent flags that the CLI does not
expose.

| Meaning | Flag | Notes |
|---|---|---|
| Multi-track profile | `--profile` | Path to multi-track YAML (e.g. `config/user_profile.yaml`); replaces `--role/--location/--skills`. |
| Track filter | `--track` | Optional track key/name within `--profile`. |
| Target role | `--role` | Required for `search` unless `--profile` is set. Keep the user's wording. |
| Alternative titles | `--alt-titles` | Comma-separated, optional. |
| Location | `--location` | Required for `search` unless `--profile` is set. |
| Skills | `--skills` | Comma-separated, required unless `--profile` is set. |
| Employment types | `--employment-type` | Comma-separated, optional (for example `Internship,Full-time`). |
| Exclusions | `--exclude` | Comma-separated keywords or titles to reject. |
| ATS platforms | `--ats` | Comma-separated subset of `lever,greenhouse,ashby,workable,smartrecruiters,rippling,recruitee,zohorecruit,keka,startup_jobs`. |
| Link verification | `--verify-links` / `--no-verify-links` | Verification is on by default. |
| Pending boards | `--include-pending-boards` | Include `pending_validation` rows in `Companies Discovered` (omitted by default). |
| Semantic judge | `--llm-judge` / `--no-llm-judge` | Toggle Stage 2.5 local Ollama semantic judge (`--llm-model` overrides model). |
| Delta filters | `--only-new` / `--since-days` | Restrict exported relevant jobs to newly discovered roles (`<=7d` or `N` days). |
| Output file or directory | `--output` | Optional. Use an explicit path when the user asks for one. |
| Database | `--db` | Optional. Defaults to `data/openhire.db`. |
| Config file | `--config` | Optional. Defaults to `config/settings.yaml`. |
| Validation limit | `--limit` | `harvest` and `poll` only. Bounds the operation. |
| Pending backlog only | `--validate-pending-only` | `harvest` only. Validates existing `pending_validation` rows in SQLite without re-harvesting. |
| Ignore poll schedule | `--force` | `poll` only. Use only when the user asks to refresh everything. |
| Regional polling tier | `--tier` | `poll` only (`target` or `all`, default `all`). |

The CLI accepts flags before or after the subcommand. Prefer putting them after
the subcommand.

Examples:

```bash
python -m openhire search --profile config/user_profile.yaml
python -m openhire search --profile config/user_profile.yaml --track backend_intern
```

```bash
python -m openhire search \
  --role "Backend Developer Intern" \
  --location "India" \
  --skills "Python,FastAPI,SQL,REST APIs" \
  --employment-type "Internship,Full-time"
```

```bash
python -m openhire search \
  --role "Data Analyst" \
  --alt-titles "Business Intelligence Analyst,Analytics Intern" \
  --location "Bengaluru" \
  --skills "SQL,Python,Excel" \
  --exclude "Senior,Manager" \
  --ats "lever,greenhouse" \
  --output "output/data-analyst.xlsx"
```

```bash
python -m openhire harvest --ats "lever,greenhouse,ashby,workable,smartrecruiters,rippling,recruitee,zohorecruit,keka" --limit 50
python -m openhire harvest --validate-pending-only --limit 500
python -m openhire poll --ats "lever,greenhouse,ashby,workable,smartrecruiters,rippling,recruitee,zohorecruit,keka" --limit 100
python -m openhire poll --tier target --limit 250
python -m openhire search --profile config/user_profile.yaml --only-new --since-days 3
```

On Windows, use the project interpreter explicitly if the shell does not
resolve `python`:

```powershell
venv\Scripts\python.exe -m openhire search --role "Backend Developer Intern" --location "India" --skills "Python,FastAPI,SQL,REST APIs"
```

## Execute and report

1. Run the command and capture its JSON output. Do not suppress stderr.
2. Report the measured fields that apply to the operation.
3. Report the exact workbook path returned in `output_path`.
4. Report failures and unresolved links separately. Do not hide them.

Report these fields when present:

- `run_id`, `started_at`, `completed_at`, `duration_seconds`, `status`
- `platforms` and `sources`
- `candidates_found`, `candidates_persisted`, `candidates_validated`,
  `validation_status_counts`
- `registry_boards`, `registry_active_boards`, `registry_empty_boards`
- `selected_boards`, `boards_polled`, `jobs_retrieved`, `new_jobs`,
  `updated_jobs`, `unobserved_jobs`
- `boards_considered`, `jobs_considered`, `relevant_jobs`, `match_counts`,
  `matched_by_track`
- `application_links_checked`, `application_link_status_counts`,
  `unresolved_links`, `failed_requests`
- `errors` and any `error_summary`
- `output_path`

If the command exits non-zero, show the real error. Do not fabricate a
successful summary or a workbook path.

## Architecture reference

Consult `masterplan.md` for the authoritative rules:

- Sections 4–6: discovery, live board validation, ATS polling.
- Section 8: matching.
- Section 9: application-link verification and statuses.
- Sections 10–11: SQLite schema and Excel export.
- Sections 14 and 21: execution modes and this skill's contract.
- Sections 22 and 24: mandatory agent rules and validation register.
