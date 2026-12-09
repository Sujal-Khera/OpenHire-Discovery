# OpenHire Discovery

A local-first, board-harvesting-first job discovery engine.

OpenHire Discovery finds companies that are hiring **without requiring a predefined company list**. It harvests candidate company-board identifiers from public historical archives and seed lists, validates them against live Applicant Tracking System (ATS) endpoints, polls their public job inventories, scores vacancies against single- or multi-track profiles, verifies application links over HTTP, and exports a four-sheet Excel workbook.

The SQLite database (`data/openhire.db`) is the source of truth. Excel is a generated export.

`masterplan.md` in this repository is the authoritative specification for scope, architecture, schemas, statuses, endpoints, and behaviour. This README is an operator and engineering guide; where it differs from `masterplan.md`, the specification wins.

## Table of Contents

- [Capabilities & Supported ATS Platforms](#capabilities--supported-ats-platforms)
- [Requirements & Setup](#requirements--setup)
- [Multi-Track Profile & Matching Funnel](#multi-track-profile--matching-funnel)
- [Operational Schedule: When to Run Harvest, Poll, and Search](#operational-schedule-when-to-run-harvest-poll-and-search)
- [Measured Benchmarks & Sample Output](#measured-benchmarks--sample-output)
- [Using with OpenCode](#using-with-opencode)
- [Configuration](#configuration)
- [CLI Reference](#cli-reference)
- [Output & Data Model](#output--data-model)
- [Testing & Project Layout](#testing--project-layout)
- [Troubleshooting & Provenance](#troubleshooting--provenance)

---

## Capabilities & Supported ATS Platforms

1. **Harvest & Scale:** Discovers candidate boards from Common Crawl URL indexes, Internet Archive Wayback CDX (with `resumeKey` pagination for subdomain ATS portals), public GitHub JSON/CSV/Markdown seed repositories, and `data/india_focus_seeds.txt`. Stratified `0–9` / `a–z` backlog validation (`harvest --validate-pending-only`) burns down `pending_validation` queues across the full alphabet without re-querying archives.
2. **Validate & Canonicalize:** Validates every candidate live against public ATS endpoints, distinguishing `active`, `empty`, `invalid`, `unsupported`, `rate_limited`, and `temporarily_unavailable`. Supports EU API host fallback (`boards-api.eu.greenhouse.io` / `api.eu.lever.co`) and SmartRecruiters `company.identifier` case canonicalization.
3. **2-Tier Regional Polling:** Polls validated boards incrementally, preserving `first_discovered_at` and never immediately closing a job missed on one poll. Tier-1 (`target_region`) boards refresh every `12–24h`; Tier-2 (`other_region`) boards refresh weekly (`168h`); empty boards refresh every `60h`.
4. **2-Stage Intelligence Funnel:** Evaluates all enabled tracks in [`config/user_profile.yaml`](config/user_profile.yaml) in one shared Stage-1 fast-path, optionally refined by a local Ollama **Stage 2.5 Semantic Judge** cached in SQLite.
5. **HTTP Application-Link Verification:** Checks direct/same-page application URLs with `httpx` (no Playwright clicking), including custom-domain Greenhouse `?gh_jid=` embeds and SmartRecruiters `?oga=true` posting fallbacks.
6. **Delta Export:** Generates a 4-sheet `.xlsx` workbook with clickable URLs, compensation extraction (Ashby/Rippling/Keka), freshness columns, and `--only-new` / `--since-days` filtering.

### Supported ATS Adapters

| Platform | Adapter | Key Extraction & Handling Details |
|---|---|---|
| **Greenhouse** | `greenhouse.py` | `boards-api.greenhouse.io` + EU fallback (`boards-api.eu.greenhouse.io`); maps `first_published` / `updated_at`; classifies same-page & `?gh_jid=` embeds |
| **Lever** | `lever.py` | `api.lever.co` + EU fallback (`api.eu.lever.co`); concatenates `descriptionPlain`, `opening`, `lists[]`, and `additionalPlain`; keeps `hostedUrl` and `applyUrl` |
| **Ashby** | `ashby.py` | `api.ashbyhq.com/...?includeCompensation=true`; extracts compensation tiers, primary/secondary locations, `jobUrl`, and `applyUrl` |
| **Workable** | `workable.py` | `apply.workable.com/api/v1/widget/accounts/{slug}?details=true`; parses HTML descriptions, `telecommuting`, `url`, and `application_url` |
| **SmartRecruiters** | `smartrecruiters.py` | Preserves & canonicalizes case-sensitive `company.identifier`; paginates `limit=100`; lazily fetches `/postings/{id}` for priority regions or boards `<=25` jobs |
| **Rippling** | `rippling.py` | Paginates `ats.rippling.com/api/v2/board/{slug}/jobs`; lazily fetches detail payloads & `payRangeDetails` for priority regions or small boards |
| **Recruitee** | `recruitee.py` | `{slug}.recruitee.com/api/offers/`; retains `careers_url` and `careers_apply_url` |
| **Keka** | `keka.py` | Extracts `company_uuid` from `/careers` embed HTML or falls back to `/careers/api/jobs/default/active`; parses nested/top-level/header locations & `salaryRangeFormat` |
| **Zoho Recruit** | `zohorecruit.py` | Parses `.zohorecruit.in` / `.com` `input#jobs` JSON; lazily fetches `/jobs/Careers/{id}` (`var jobs = JSON.parse(...)`) when descriptions are empty or truncated (`<300` chars or `...`) |
| **Startup Jobs RSS** *(opt-in)* | `direct_feeds.py` | Parses `startup.jobs/feeds/jobs?role={slug}` RSS feeds; filters to India/Global-Remote; excluded from default `--ats` unless explicitly requested with `--ats startup_jobs` |

---

## Requirements & Setup

- **Python 3.11+**
- Internet access for live harvesting, validation, polling, and link checking
- Optional: local [Ollama](https://ollama.com/) (`ollama serve` + e.g. `ollama pull qwen3.5:2b`) for Stage 2.5 semantic judging
- Zero paid APIs, PostgreSQL, Redis, Docker, Kubernetes, or Playwright dependencies

From the project root:

```bash
python -m venv venv
```

Activate the environment:

```bash
# Linux / macOS
source venv/bin/activate

# Windows PowerShell
venv\Scripts\Activate.ps1
```

Install in editable mode (`httpx`, `beautifulsoup4`, `pydantic`, `openpyxl`, `pyyaml`, `pytest`, `pytest-asyncio`, `respx`):

```bash
pip install -e .
```

Verify the CLI:

```powershell
venv\Scripts\python.exe -m openhire --help
```

---

## Multi-Track Profile & Matching Funnel

### Multi-Track Profile (`config/user_profile.yaml`)

Instead of passing one set of CLI flags per role, [`config/user_profile.yaml`](config/user_profile.yaml) evaluates multiple career tracks in one in-memory pass and exports a single deduplicated workbook showing each job's highest-scoring `Matched Track`:

- **Target locations:** `India`, `Bengaluru`, `Hyderabad`, `Pune`, `Chennai`, `Gurugram`, `Remote India`, `Remote Global` (plus Indian city aliases such as Bangalore, Gurgaon, Delhi NCR/Noida, Mumbai, Kolkata, etc.).
- **Core vs. Bonus skills:** `core_skills` provide strong baseline credit when 1–2 core stack skills match, while `bonus_skills` add lift without penalizing valid roles for missing secondary frameworks.
- **Configured tracks:** `backend_intern`, `junior_backend`, `swe_fresher_generalist`, `data_etl_engineer`, and `ai_ml_python` (all with `open_to_similar_roles: true` while keeping strict location and seniority gates).
- **Exclusions & Freshness:** `global_exclusions.title_only` (seniority/non-eng words checked in titles only), `global_exclusions.description_phrases` (`US-only`, `must be located in the US`), `max_age_days: 180` (null dates still allowed; mild decay >90 days), and `ignored_urls_file: data/applied_jobs.txt` (silently skipped if absent).

### 2-Stage Intelligence Funnel

1. **Stage 1 & 2 (Deterministic Fast-Path — `src/openhire/matching.py`):**
   - Evaluates shared location gates and global exclusions once per job before scoring individual tracks.
   - Enforces strict employment-type gating (Internship-only tracks require intern/co-op/trainee/student signals when `employment_type` is null), spelled-out year detection (`three`–`ten years`), foreign-currency/geo traps (`GBP`/`£`, `EUR`/`€`, `CAD`, `AUD`, non-India US `$` ranges), non-India APAC restriction checks (`Tokyo`/`Japan`/`Singapore`/`Hong Kong`/`Australia`/`NZ`), contextual `Go` programming detection (ignoring English `"go to"` verbs), Roman-numeral stripping in title similarity, and off-track domain exclusions (QA/SDET, SAP/Oracle ERP, Business Analyst, Product Ops, Accounts Receivable, Escalation/Field Engineers).
2. **Stage 2.5 (Cached Local-LLM Semantic Judge — `src/openhire/llm_judge.py`):**
   - Shortlists deterministic `strong_match` + `possible_match` plus top `weak_match` (`score >= 0.42`) candidates (default cap `300`) and evaluates them via local Ollama (`POST http://localhost:11434/api/chat`, `temperature: 0`, `think: false`).
   - Enforces track-aware rules: Internship tracks require intern/0–1 yr fit; Full-time entry-level tracks accept `0–2` years or unspecified experience unless `>=3` years, Senior/Lead/Manager, or Master's/PhD-only requirements appear.
   - Rescues qualifying `weak_match` roles only when `true_track != "off_track"`, `india_eligible == True`, and `entry_or_intern_friendly == True`.
   - Caches verdicts inside `jobs.raw_data_json["_openhire_llm_judge"]` keyed by a SHA-256 hash of `(job_content, profile_signature, model, PROMPT_VERSION)` — zero extra SQLite tables, and falls back gracefully to deterministic scores if Ollama is offline.

---

## Operational Schedule: When to Run Harvest, Poll, and Search

### Cadence Decision Table

| Command / Action | When to Run (Frequency) | Why / What It Does | Typical Runtime *(measured)* |
|---|---|---|---|
| `poll --tier target` | **Daily (every 12–24h)** | Refreshes Tier-1 (`target_region`: India / APAC / Global-Remote) boards to surface fresh openings quickly | ~10–18 min (~1,064 Tier-1 boards at `500`/batch) |
| `search --profile config/user_profile.yaml --only-new` | **Daily (after polling)** or on-demand after editing profile/applied list | Scores jobs, judges only newly shortlisted uncached jobs via Ollama, verifies links, and exports new `<=7d` matches | ~2.5–6.2 min deterministic; ~25 min uncached full Ollama pass, seconds/minutes on cached daily deltas |
| `poll` *(all due boards)* | **Weekly (every 7 days)** | Refreshes Tier-2 (`other_region`) boards in case global employers open India/remote roles, plus empty boards (`60h` schedule) | ~65–77 min for full ~4,790-board sweep (`10` batches) |
| `harvest --ats "keka,zohorecruit,smartrecruiters" --limit 500` | **Weekly / Bi-weekly** | Advances Wayback `resumeKey` cursors and prefix waves to find newly indexed India-dense portals | ~4.2–4.6 min per wave |
| `harvest --validate-pending-only --limit 2000` | **As needed / Weekly** until backlog is `0` | Validates stored `pending_validation` rows in SQLite stratified across `0–9`/`a–z` without querying Common Crawl/Wayback | ~6.3 min per 2,000-board batch |
| Full `harvest` across all default ATS | **Monthly** | Refreshes GitHub seed lists and advances archive prefix sweeps without overloading external CDX endpoints | ~15–20 min (`--limit 1000`) |

### Copy-Paste Daily / Weekly / Monthly Playbook (Windows PowerShell)

**Daily — Refresh Tier-1 India/Remote boards + Export new matches:**

```powershell
# 1. Poll Tier-1 due boards (repeat until boards_polled == 0)
for ($i = 1; $i -le 5; $i++) {
  $res = (venv\Scripts\python.exe -m openhire poll --tier target | Out-String) | ConvertFrom-Json
  if ([int]$res.boards_polled -eq 0) { break }
}

# 2. Export newly discovered matches (uses local Ollama if running, else deterministic)
venv\Scripts\python.exe -m openhire search --profile config/user_profile.yaml --only-new
```

**Weekly — Sweep all due boards (Tier 1 + Tier 2) + India-dense harvest wave:**

```powershell
# Poll all due boards sequentially until boards_polled == 0
for ($i = 1; $i -le 15; $i++) {
  $res = (venv\Scripts\python.exe -m openhire poll | Out-String) | ConvertFrom-Json
  if ([int]$res.boards_polled -eq 0) { break }
}

# Run one India-dense discovery wave
venv\Scripts\python.exe -m openhire harvest --ats "keka,zohorecruit,smartrecruiters" --limit 500
```

**Monthly / Backlog Burn-Down:**

```powershell
# Validate 2,000 pending boards from SQLite backlog (stratified across 0-9 / a-z)
venv\Scripts\python.exe -m openhire harvest --validate-pending-only --limit 2000

# Full monthly archive + GitHub seed refresh
venv\Scripts\python.exe -m openhire harvest --limit 1000
```

---

## Measured Benchmarks & Sample Output

All figures below are measured directly from `data/openhire.db`, `search_runs`, and `output/OpenHire_MultiTrack_India__Bengaluru_2026-12-08.xlsx` (100% local execution, `$0` infrastructure/API cost).

### Measured Registry & Pipeline Scale

| ATS Platform | Active Boards | Empty Boards | Pending Validation | Total Jobs Polled | India-Tagged Jobs | India Density |
|---|---:|---:|---:|---:|---:|---:|
| `keka` | 345 | 4 | 0 | 6,721 | 5,646 | **84.0%** |
| `zohorecruit` | 52 | 4 | 0 | 2,247 | 1,816 | **80.8%** |
| `smartrecruiters` | 203 | 40 | 0 | 44,364 | 2,605 | 5.9% |
| `lever` | 749 | 197 | 2,081 | 26,811 | 1,724 | 6.4% |
| `greenhouse` | 1,267 | 203 | 5,931 | 43,201 | 1,928 | 4.5% |
| `ashby` | 1,426 | 152 | 1,152 | 32,077 | 995 | 3.1% |
| `workable` | 36 | 44 | 0 | 616 | 21 | 3.4% |
| `rippling` | 55 | 12 | 0 | 810 | 14 | 1.7% |
| **Total** | **4,133** | **656** | **9,164** | **156,847** | **14,749** | **9.4%** |

*(Registry also tracks `2,859` `invalid` and `26` `unsupported` boards across `16,838` total discovered boards; active boards split into `1,064` Tier-1 `target_region` and `3,069` Tier-2 `other_region`.)*

**Key empirical finding:** India-native `keka` and `zohorecruit` plus India-dense `smartrecruiters` boards account for **10,067 of 14,749 (68.3%)** India-tagged vacancies despite representing only **600 of 4,133 (14.5%)** active boards.

### Engineering Milestones

| Area | Measured Outcome |
|---|---|
| **Infrastructure Cost** | **$0** (local Python 3.13 + SQLite + openpyxl + optional local Ollama `qwen3.5:2b`) |
| **Database Schema** | Strictly **3 core tables** (`company_boards`, `jobs`, `search_runs`); cached LLM verdicts & unobserved counters live inside `jobs.raw_data_json` |
| **Multi-Track Search Speed** | Shared Stage-1 location/exclusion pre-pass + compiled regexes + diff-only DB writes evaluate **156,847 jobs across 5 tracks** in `~2.5–6.2 min` (deterministic) |
| **Link Verification Coverage** | **174 / 174** matched jobs verified over HTTP (`114` `verified`, `59` `same_page_application`, **`1` `inconclusive`**, `0` `unresolved`) |
| **LLM Judge Calibration** | `296` shortlisted candidates evaluated by `qwen3.5:2b` with **`0` errors** (`25` `weak_match` rescues, `120` false-positive demotions) -> `174` final matches |
| **Automated Test Suite** | **`365` passing pytest tests** (`0` failed, `0` skipped) with `respx` HTTP fixtures |

### Sample Multi-Track Output (`OpenHire_MultiTrack_India__Bengaluru_2026-12-08.xlsx`)

Representative verified matches across all 5 tracks (`174` total: `Junior Backend Engineer: 79`, `AI / ML Python Engineer: 34`, `SWE / Fresher Generalist: 21`, `Backend Developer Intern: 20`, `Data & ETL Engineer: 20`):

| Track | Company | ATS | Role | Location | Age (d) | Score | Link Status |
|---|---|---|---|---|---:|---:|---|
| `Backend Developer Intern` | `convin` | `keka` | Backend Intern | Bengaluru, KA, India | 11 | 1.000 | `verified` |
| `Backend Developer Intern` | `Rubiscape` | `zohorecruit` | Engineering Intern | Pune, India | — | 1.000 | `same_page_application` |
| `Junior Backend Engineer` | `avengers` | `keka` | Software Engineer | Chennai, TN, India | 46 | 1.000 | `verified` |
| `Junior Backend Engineer` | `parspec` | `ashby` | Software Engineer - 1 (Backend) | Hybrid - Bangalore, India | 21 | 1.000 | `verified` |
| `Junior Backend Engineer` | `NielsenIQ` | `smartrecruiters` | Software Engineer | Chennai, TN, India | 0 | 0.988 | `same_page_application` |
| `SWE / Fresher Generalist` | `bigohtech` | `keka` | Technical Graduate Trainee | Noida, UP, India | 18 | 1.000 | `verified` |
| `AI / ML Python Engineer` | `intangles` | `keka` | AI/ML Engineer (Agentic Systems) | Pune, MH, India | 20 | 0.982 | `verified` |
| `Data & ETL Engineer` | `Karya` | `greenhouse` | Data Engineer | Bengaluru, Karnataka, India | 63 | 1.000 | `same_page_application` |

### Explicit Scope & Known Trade-offs

- **Workday (deferred):** Lacks a single uniform keyless public JSON inventory endpoint across tenants; intentionally kept out of scope.
- **Darwinbox (skipped after live probe):** Live probes against Indian portals returned HTTP 403 / Cloudflare Turnstile anti-bot gates; skipped to honour API-first, CAPTCHA-respecting rules.
- **Unlicensed public trackers (skipped):** External repositories without an explicit permissive open-source license (such as `All rights reserved` trackers) are excluded after license inspection.
- **No Playwright / browser automation:** Application URLs are verified via `httpx`; bot-protected custom frontends that block non-browser requests are reported honestly as `inconclusive` unless carrying verified Greenhouse `gh_jid` or SmartRecruiters posting fallbacks.

---

## Using with OpenCode

You do **not** need to run `python -m openhire ...` commands by hand. After [Setup](#requirements--setup), open this repository in OpenCode and describe what you want in plain English. The [`job-discovery`](.opencode/skills/job-discovery/SKILL.md) skill maps your request to the CLI, runs it, reports only measured output, and returns the `.xlsx` path.

During routine operational requests (`harvest`, `poll`, `search`, registry status checks, Excel inspection, or run troubleshooting), OpenCode operates in **Execution-Only Mode**: it executes commands and reports real outputs without editing any repository code, tests, or configuration files.

### Simple Mental Model

| Operation | What it does | Role/location aware? |
|---|---|---|
| `harvest` | Finds and validates new company job boards | No — discovers employers broadly |
| `poll` | Downloads current jobs from known boards | No — refreshes due boards |
| `search` | Scores jobs against a profile or `--profile` YAML, verifies links, exports Excel | Yes — personalizes results |

> **Harvest occasionally → poll regularly → search whenever you want a fresh Excel file.**

### Quick OpenCode Prompts

- **Multi-track profile search:** `"Run search using config/user_profile.yaml and report the top matches and workbook path."`
- **Single-track / new-only search:** `"Run search using config/user_profile.yaml with --track backend_intern --only-new."`
- **Ad-hoc search:** `"Search for Backend Developer Intern roles in Bengaluru. Required skills: Python, FastAPI, SQL, REST APIs. Exclude senior, lead, manager."`
- **Daily refresh:** `"Poll Tier-1 target boards that are due, then run search with config/user_profile.yaml."`
- **Registry check:** `"Check the SQLite registry board counts by status without modifying any files."`

---

## Configuration

- Runtime settings: [`config/settings.yaml`](config/settings.yaml)
- ATS endpoint templates: [`config/ats_platforms.yaml`](config/ats_platforms.yaml)
- Multi-track search profile: [`config/user_profile.yaml`](config/user_profile.yaml)

Key sections in `config/settings.yaml`:

| Section | Purpose |
|---|---|
| `database.path` | SQLite file, default `data/openhire.db` |
| `http` | Timeouts, connection limits, retries, backoff, jitter, user agent |
| `discovery.sources` | Enable/disable `common_crawl`, `wayback`, `github`, `search_engine` |
| `discovery.common_crawl` / `wayback` | Index URLs, prefix rotation (`a`–`z`), `skip_platforms`, `resumeKey` support, limits |
| `discovery.github` | Local seed files (`data/india_focus_seeds.txt`) and raw GitHub JSON/CSV/Markdown sources |
| `validation` | Board-validation concurrency, retries, and timeouts |
| `polling` | `active_interval_hours: 12`, `non_priority_interval_hours: 168`, `empty_interval_hours: 60`, `priority_regions`, `max_boards_per_run: 500` |
| `matching` | Score thresholds (`0.75` strong, `0.60` possible, `0.30` weak) and `minimum_export_category` |
| `llm_judge` | `enabled`, `provider: ollama`, `model: qwen3.5:2b`, `endpoint`, `max_candidates: 300`, `rescue_min_score: 0.42`, `think: false` |
| `application_links` | HTTP verification timeout, retries, redirects |
| `export` | Output directory (`output`) and filename pattern |

Database & config path precedence: `--db` > `database.path` in settings > `data/openhire.db`; `--config` > `OPENHIRE_CONFIG_DIR/settings.yaml` > `config/settings.yaml`.

---

## CLI Reference

Global options (before or after subcommand): `--db <path>`, `--config <path>`.

### `harvest`

```bash
python -m openhire harvest
python -m openhire harvest --ats "keka,zohorecruit,smartrecruiters" --limit 500
python -m openhire harvest --validate-pending-only --limit 2000
```

| Option | Meaning |
|---|---|
| `--ats` | Comma-separated subset of `lever,greenhouse,ashby,workable,smartrecruiters,rippling,recruitee,zohorecruit,keka` (opt-in: `startup_jobs`) |
| `--limit` | Maximum number of candidates to validate |
| `--validate-pending-only` | Skip upstream discovery and validate existing `pending_validation` rows in SQLite (stratified `0–9`/`a–z`) |

### `poll`

```bash
python -m openhire poll
python -m openhire poll --tier target --limit 250
python -m openhire poll --ats "lever,ashby" --limit 100
python -m openhire poll --force
```

| Option | Meaning |
|---|---|
| `--ats` | Comma-separated subset of default platforms or opt-in `startup_jobs` |
| `--limit` | Maximum number of boards to poll |
| `--force` | Poll all pollable boards, ignoring `next_poll_at` |
| `--tier` | `target` (priority-region & unclassified boards) or `all` (default: `all`) |

### `search`

```bash
python -m openhire search --profile config/user_profile.yaml
python -m openhire search --profile config/user_profile.yaml --track backend_intern --only-new
python -m openhire search --role "Backend Developer Intern" --location "India" --skills "Python,FastAPI,SQL,REST APIs"
```

| Option | Meaning |
|---|---|
| `--profile` | Path to a multi-track YAML user profile (`config/user_profile.yaml`) |
| `--track` | Track key or name within `--profile` to evaluate exclusively |
| `--role` | Target role title (required unless `--profile` is set) |
| `--location` | Target location (required unless `--profile` is set) |
| `--skills` | Comma-separated required skills (required unless `--profile` is set) |
| `--alt-titles` | Comma-separated alternative titles |
| `--employment-type` | Comma-separated desired employment types (`Internship`, `Full-time`) |
| `--exclude` | Comma-separated excluded keywords |
| `--ats` | Comma-separated subset of supported ATS platforms |
| `--verify-links` / `--no-verify-links` | HTTP link verification (default: enabled) |
| `--include-pending-boards` | Include `pending_validation` boards in `Companies Discovered` (omitted by default) |
| `--llm-judge` / `--no-llm-judge` | Enable/disable Stage 2.5 local Ollama semantic judge (falls back gracefully if Ollama is offline) |
| `--llm-model` | Override Ollama model for Stage 2.5 (default: `qwen3.5:2b`) |
| `--only-new` | Export only newly discovered relevant jobs (`<=7` days unless `--since-days` is set) |
| `--since-days` | Restrict exported relevant jobs to those discovered within `N` days |
| `--output` | Workbook file or directory |

---

## Output & Data Model

Every command prints a JSON summary containing strictly measured counts (`duration_seconds`, `status`, `run_id`, `boards_polled`, `jobs_considered`, `relevant_jobs`, `matched_by_track`, `llm_judge`, `application_link_status_counts`, `output_path`, `errors`).

The generated `.xlsx` workbook contains four worksheets:

| Sheet | Contents |
|---|---|
| `Relevant Jobs` | 25 columns including `Company Name`, `ATS Platform`, `Job Title`, `Job Location`, `Job Summary`, `Required Skills`, clickable `Job Posting URL` & `Application URL`, `Application Link Status`, `Match Score`, `Match Category`, `Match Reason`, `Matched Track`, `Posted Age (Days)`, `Is New (<=7d)`, `Compensation`, and `LLM Verdict` |
| `Companies Discovered` | Validated boards in the persistent registry (excludes `pending_validation` unless `--include-pending-boards`) |
| `Search Log` | Harvest, poll, and search execution history from `search_runs` |
| `Extraction Issues` | Failed boards, non-lazy missing descriptions, and failed or missing application links |

SQLite (`data/openhire.db`) maintains **exactly three core tables** (`company_boards`, `jobs`, `search_runs`), storing locations and skills as JSON arrays and keeping polling/LLM cache state inside `jobs.raw_data_json`.

---

## Testing & Project Layout

Run the full automated test suite:

```powershell
venv\Scripts\pytest.exe -q
```

### Project Layout

```text
.
├── AGENTS.md
├── README.md
├── VALIDATION_REPORT.md
├── masterplan.md
├── pyproject.toml
├── .opencode/skills/job-discovery/SKILL.md
├── config/
│   ├── ats_platforms.yaml
│   ├── settings.yaml
│   └── user_profile.yaml
├── src/openhire/
│   ├── ats/                 # Lever, Greenhouse, Ashby, Workable, SmartRecruiters, Rippling, Recruitee, Keka, Zoho Recruit, Startup Jobs RSS
│   ├── application_links.py
│   ├── board_validator.py
│   ├── cli.py
│   ├── database.py
│   ├── discovery.py
│   ├── excel_exporter.py
│   ├── harvesting.py
│   ├── llm_judge.py
│   ├── main.py
│   ├── matching.py
│   ├── models.py
│   ├── orchestrator.py
│   └── polling.py
├── tests/                   # 365 unit, integration, and mocked E2E tests
├── data/                    # SQLite registry, india_focus_seeds.txt, optional applied_jobs.txt
├── output/                  # Generated Excel workbooks
└── logs/
```

---

## Troubleshooting & Provenance

- **`No module named openhire`:** Run `pip install -e .` or invoke `venv\Scripts\python.exe -m openhire`.
- **Ollama unavailable during `search`:** `search` automatically falls back to deterministic scoring (`llm_judge.available: false`). Start Ollama with `ollama serve` and ensure `qwen3.5:2b` is pulled if you want Stage 2.5 judging.
- **Too many `pending_validation` boards:** Run `harvest --validate-pending-only --limit 2000` in batches to validate stored candidates across `0–9` / `a–z` without hitting Common Crawl or Wayback.
- **Unresolved or inconclusive links:** Recorded honestly in `Extraction Issues` and `Application Link Status`; original application URLs are never overwritten by redirect targets.
- **Rate limits & provenance:** Respect upstream API/archive limits (lower concurrency or increase backoff in `config/settings.yaml`) and retain license/source provenance on all GitHub seed datasets.
