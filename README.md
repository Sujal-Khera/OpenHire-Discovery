<div align="center">

# OpenHire Discovery

**Local-first, `$0`, board-harvesting-first job discovery engine across 9 ATS platforms and RSS feeds.**

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-3_Tables-003B57?style=flat-square&logo=sqlite&logoColor=white)
![ATS](https://img.shields.io/badge/ATS-9_Adapters_%2B_RSS-2E8B57?style=flat-square)
![Tests](https://img.shields.io/badge/pytest-365_passing-228B22?style=flat-square&logo=pytest&logoColor=white)
![Cost](https://img.shields.io/badge/Infra_Cost-%240-0F766E?style=flat-square)

[Quick Start](#quick-start) · [How It Works](#how-it-works) · [Measured Results](#measured-results) · [When to Run What](#when-to-run-what) · [Reference](#reference)

</div>

---

OpenHire Discovery finds companies that are hiring **without requiring a predefined company list**. It harvests candidate ATS board identifiers from Common Crawl, Wayback CDX, and public GitHub seed lists, validates them live, polls their public job inventories on a 2-tier regional schedule, scores vacancies across a multi-track profile (with optional local Ollama judging), verifies application links over HTTP, and exports a four-sheet Excel workbook.

> [!NOTE]
> `data/openhire.db` is the single source of truth; Excel workbooks in `output/` are generated exports. [`masterplan.md`](masterplan.md) is the authoritative specification for scope, schemas, statuses, and architecture.

## Why OpenHire

- **Zero predefined company lists:** Harvests board slugs directly from Common Crawl, Wayback CDX (`resumeKey` pagination), and curated GitHub JSON/CSV/Markdown seeds before validating them live.
- **India-dense 9-ATS coverage:** Combines India-native portals (`keka`, `zohorecruit`) and `smartrecruiters` (68.3% of India-tagged jobs on 14.5% of active boards) with `greenhouse`, `lever`, `ashby`, `workable`, `rippling`, `recruitee`, and opt-in `startup_jobs` RSS.
- **2-stage intelligence funnel:** Evaluates all enabled tracks in [`config/user_profile.yaml`](config/user_profile.yaml) in one deterministic pass, then optionally refines shortlisted candidates with a local Ollama semantic judge cached in SQLite.
- **Verified direct-apply exports:** Verifies posting/application destinations over `httpx` (no Playwright clicking), preserves original URLs alongside redirect destinations, and exports clean 4-sheet `.xlsx` reports.

## How It Works

```mermaid
flowchart LR
    A["Archives & GitHub Seeds"] --> B["Harvest & Live Validate"]
    B --> C["SQLite (3 Core Tables)"]
    C <--> D["2-Tier Regional Polling"]
    C --> E["Multi-Track Match (Deterministic + Ollama)"]
    E --> F["HTTP Link Check & Excel Export"]
```

1. **Harvest:** Discover candidate ATS boards from archives and seed files, validate them live, and store provenance in `company_boards`.
2. **Poll:** Refresh active boards incrementally into `jobs` (`12–24h` for Tier-1 target-region boards, `168h` for Tier-2 other-region boards, `60h` for empty boards).
3. **Search:** Score jobs against your single- or multi-track profile, optionally evaluate shortlisted matches via local Ollama, verify apply URLs via HTTP, and export `.xlsx`.

## Quick Start

```powershell
# 1. Create and activate virtual environment, then install editable package
python -m venv venv
venv\Scripts\Activate.ps1   # Linux/macOS: source venv/bin/activate
pip install -e .

# 2. Harvest & validate boards, poll active inventories, and run multi-track search
venv\Scripts\python.exe -m openhire harvest --ats "keka,zohorecruit,smartrecruiters" --limit 500
venv\Scripts\python.exe -m openhire poll --tier target
venv\Scripts\python.exe -m openhire search --profile config/user_profile.yaml
```

> [!TIP]
> You do not have to run CLI commands manually. Open this repo in OpenCode and describe what you want in plain English — the [`job-discovery`](.opencode/skills/job-discovery/SKILL.md) skill runs in **Execution-Only Mode** for routine `harvest`, `poll`, `search`, and status checks, reporting strictly measured outputs without modifying code or config files.

## Measured Results

All numbers below come directly from `data/openhire.db`, `search_runs`, and `output/OpenHire_MultiTrack_India__Bengaluru_2026-12-08.xlsx` (`$0` infra/API cost).

### Highlights

| Metric | Measured Result |
|---|---|
| **Discovered Registry** | **16,838** boards (`4,133` active [`1,064` Tier-1 `target_region`, `3,069` Tier-2 `other_region`], `656` empty, `9,164` `pending_validation`, `2,859` `invalid`, `26` `unsupported`) |
| **Live Job Inventory** | **156,847** total jobs polled, including **14,749** India-tagged roles (`9.4%`) |
| **India-Density Insight** | `keka` (`84.0%`), `zohorecruit` (`80.8%`), and `smartrecruiters` (`2,605` India roles) deliver **68.3%** (`10,067 / 14,749`) of India-tagged jobs from **14.5%** (`600 / 4,133`) of active boards |
| **Search Speed & Links** | **156,847 jobs across 5 tracks** in `2.5–6.2 min` deterministic; **174 / 174** matched apply links checked (`114` `verified`, `59` `same_page_application`, **`1` `inconclusive`**, `0` `unresolved`) |
| **Stage 2.5 LLM Judge** | `296` shortlisted candidates judged by local `qwen3.5:2b` with **`0` errors** (`25` `weak_match` rescues, `120` false-positive demotions) → `174` exported matches |

### Sample Multi-Track Matches

Representative verified matches across all 5 tracks (`Junior Backend Engineer: 79`, `AI / ML Python Engineer: 34`, `SWE / Fresher Generalist: 21`, `Backend Developer Intern: 20`, `Data & ETL Engineer: 20`):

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

<details>
<summary><strong>Full Per-ATS Breakdown</strong></summary>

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

</details>

## When to Run What

> Harvest occasionally → poll regularly → search whenever you want a fresh Excel sheet.

| Cadence | Command | Purpose | Measured Runtime |
|---|---|---|---|
| **Daily** | `poll --tier target` + `search --profile config/user_profile.yaml --only-new` | Refresh Tier-1 (`target_region`) boards and export newly discovered (`<=7d`) matches (cached Ollama verdicts make repeat runs fast) | `~10–18 min` poll + `~2.5–6.2 min` deterministic search (`~25 min` uncached full Ollama pass) |
| **Weekly** | `poll` + `harvest --ats "keka,zohorecruit,smartrecruiters" --limit 500` | Sweep Tier-2 (`other_region`) + empty boards and advance Wayback `resumeKey` / prefix discovery for India-dense ATS | `~65–77 min` full poll (`10` batches) + `~4.4 min` India harvest |
| **Backlog** | `harvest --validate-pending-only --limit 2000` | Burn down `pending_validation` rows in SQLite stratified across `0–9` / `a–z` without querying Common Crawl or Wayback | `~6.3 min` per `2,000` boards |
| **Monthly** | `harvest --limit 1000` | Refresh GitHub seed lists and advance archive prefix buckets across all default ATS | `~15–20 min` |

<details>
<summary><strong>Copy-Paste PowerShell Playbook</strong></summary>

```powershell
# Daily: Tier-1 refresh + new-only export
for ($i = 1; $i -le 5; $i++) {
  $res = (venv\Scripts\python.exe -m openhire poll --tier target | Out-String) | ConvertFrom-Json
  if ([int]$res.boards_polled -eq 0) { break }
}
venv\Scripts\python.exe -m openhire search --profile config/user_profile.yaml --only-new

# Weekly: Full due poll sweep + India-dense harvest wave
for ($i = 1; $i -le 15; $i++) {
  $res = (venv\Scripts\python.exe -m openhire poll | Out-String) | ConvertFrom-Json
  if ([int]$res.boards_polled -eq 0) { break }
}
venv\Scripts\python.exe -m openhire harvest --ats "keka,zohorecruit,smartrecruiters" --limit 500

# Backlog / Monthly
venv\Scripts\python.exe -m openhire harvest --validate-pending-only --limit 2000
venv\Scripts\python.exe -m openhire harvest --limit 1000
```

</details>

## Reference

<details>
<summary><strong>Supported ATS Platforms & Scope Trade-offs</strong></summary>

| Platform | Adapter | Key Extraction & Handling Details |
|---|---|---|
| **Greenhouse** | `greenhouse.py` | `boards-api.greenhouse.io` + EU fallback (`boards-api.eu.greenhouse.io`); maps `first_published` / `updated_at`; handles same-page & `?gh_jid=` embeds |
| **Lever** | `lever.py` | `api.lever.co` + EU fallback (`api.eu.lever.co`); concatenates `descriptionPlain`, `opening`, `lists[]`, and `additionalPlain`; keeps `hostedUrl` and `applyUrl` |
| **Ashby** | `ashby.py` | `api.ashbyhq.com/...?includeCompensation=true`; extracts compensation tiers, primary/secondary locations, `jobUrl`, and `applyUrl` |
| **Workable** | `workable.py` | `apply.workable.com/api/v1/widget/accounts/{slug}?details=true`; parses HTML descriptions, `telecommuting`, `url`, and `application_url` |
| **SmartRecruiters** | `smartrecruiters.py` | Preserves & canonicalizes case-sensitive `company.identifier`; paginates `limit=100`; lazily fetches `/postings/{id}` for priority regions or boards `<=25` jobs; `?oga=true` posting fallback |
| **Rippling** | `rippling.py` | Paginates `ats.rippling.com/api/v2/board/{slug}/jobs`; lazily fetches detail payloads & `payRangeDetails` for priority regions or small boards |
| **Recruitee** | `recruitee.py` | `{slug}.recruitee.com/api/offers/`; retains `careers_url` and `careers_apply_url` |
| **Keka** | `keka.py` | Extracts `company_uuid` from `/careers` HTML or falls back to `/careers/api/jobs/default/active`; parses nested, top-level, & header locations + `salaryRangeFormat` |
| **Zoho Recruit** | `zohorecruit.py` | Parses `.zohorecruit.in` / `.com` `input#jobs` JSON; lazily fetches `/jobs/Careers/{id}` (`var jobs = JSON.parse(...)`) when descriptions are empty or truncated (`<300` chars or `...`) |
| **Startup Jobs RSS** *(opt-in)* | `direct_feeds.py` | Parses `startup.jobs/feeds/jobs?role={slug}` RSS feeds; filters to India/Global-Remote; excluded from default `--ats` unless explicitly requested via `--ats startup_jobs` |

**Intentional exclusions:**
- **Workday:** Deferred; lacks a uniform keyless public JSON inventory endpoint across tenants.
- **Darwinbox:** Skipped after live HTTP probes returned 403 / Cloudflare Turnstile anti-bot gates.
- **Unlicensed trackers:** Public repositories without permissive open-source licenses (such as `All rights reserved`) are excluded during license checks.
- **No Playwright:** Application URLs are verified strictly via `httpx`; bot-protected custom frontends are reported honestly as `inconclusive` unless carrying verified Greenhouse `?gh_jid=` or SmartRecruiters posting fallbacks.

</details>

<details>
<summary><strong>CLI Reference</strong></summary>

Global flags (before or after subcommand): `--db <path>`, `--config <path>` (precedence: `--db` > `database.path` > `data/openhire.db`; `--config` > `OPENHIRE_CONFIG_DIR/settings.yaml` > `config/settings.yaml`).

```bash
# Harvest & Validate
python -m openhire harvest [--ats <csv>] [--limit N] [--validate-pending-only]

# Poll Due Boards
python -m openhire poll [--ats <csv>] [--limit N] [--force] [--tier target|all]

# Search & Export (Multi-Track YAML or Ad-Hoc Flags)
python -m openhire search --profile config/user_profile.yaml [--track <name>] [--only-new] [--since-days N] [--llm-judge | --no-llm-judge] [--llm-model <name>] [--verify-links | --no-verify-links] [--include-pending-boards] [--output <path>]
python -m openhire search --role "Backend Developer Intern" --location "India" --skills "Python,FastAPI,SQL,REST APIs" [--alt-titles <csv>] [--employment-type <csv>] [--exclude <csv>] [--ats <csv>]
```

Default `--ats` covers `lever,greenhouse,ashby,workable,smartrecruiters,rippling,recruitee,zohorecruit,keka` (`startup_jobs` is opt-in).

</details>

<details>
<summary><strong>Configuration, Multi-Track Profile & Stage 2.5 LLM Judge</strong></summary>

- **Runtime settings ([`config/settings.yaml`](config/settings.yaml)):** HTTP timeouts/retries/backoff, archive sources (`common_crawl`, `wayback` `resumeKey` cursors, `github` JSON/CSV/Markdown seeds + [`data/india_focus_seeds.txt`](data/india_focus_seeds.txt)), 2-tier `polling` intervals & `priority_regions`, `matching` thresholds (`0.75` strong, `0.60` possible, `0.30` weak), and `llm_judge` settings.
- **ATS templates ([`config/ats_platforms.yaml`](config/ats_platforms.yaml)):** Endpoint templates and capability metadata for all registered adapters.
- **Multi-track profile ([`config/user_profile.yaml`](config/user_profile.yaml)):**
  - Evaluates `backend_intern`, `junior_backend`, `swe_fresher_generalist`, `data_etl_engineer`, and `ai_ml_python` in one pass, keeping each job's highest-scoring `Matched Track`.
  - Uses `core_skills` vs. `bonus_skills`, `open_to_similar_roles`, `global_exclusions` (`title_only` vs. `description_phrases`), `max_age_days: 180`, and `ignored_urls_file: data/applied_jobs.txt`.
  - Deterministic guards handle Go-language context matching, Roman-numeral stripping in title similarity, non-India APAC restrictions, foreign-currency traps (`GBP`/`EUR`/`CAD`/`AUD`/US `$`), spelled-out years, and off-track domain exclusions.
- **Stage 2.5 Local Ollama Judge (`src/openhire/llm_judge.py`):**
  - Shortlists `strong_match` + `possible_match` + top `weak_match >= 0.42` (`max_candidates: 300`) and queries local Ollama (`POST http://localhost:11434/api/chat`, `temperature: 0`, `think: false`, default `qwen3.5:2b`).
  - Rescues `weak_match` only when `true_track != "off_track"`, `india_eligible == True`, and `entry_or_intern_friendly == True`.
  - Caches verdicts in `jobs.raw_data_json["_openhire_llm_judge"]` keyed by SHA-256 `(job_content, profile_signature, model, PROMPT_VERSION)`; falls back gracefully to deterministic scoring if Ollama is offline.

</details>

<details>
<summary><strong>Data Model, Excel Workbook & Project Layout</strong></summary>

- **SQLite (`data/openhire.db`):** Strictly **3 core tables** (`company_boards`, `jobs`, `search_runs`). Locations and skills are stored as JSON arrays; unobserved counters and cached LLM verdicts live in `jobs.raw_data_json`.
- **Excel Workbook (`output/OpenHire_{role}_{location}_{date}.xlsx`):**
  1. `Relevant Jobs` — 25 columns including `Job Summary`, `Required Skills`, clickable `Job Posting URL` & `Application URL`, `Application Link Status`, `Matched Track`, `Posted Age (Days)`, `Is New (<=7d)`, `Compensation`, and `LLM Verdict`.
  2. `Companies Discovered` — Validated registry boards (excludes `pending_validation` unless `--include-pending-boards`).
  3. `Search Log` — Execution history from `search_runs`.
  4. `Extraction Issues` — Failed boards, non-lazy missing descriptions, and failed/missing application links.
- **Testing:** Run `venv\Scripts\pytest.exe -q` (`365` unit, integration, and `respx`-mocked E2E tests).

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
│   ├── ats/                 # 9 ATS adapters + Startup Jobs RSS feed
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
├── tests/                   # 365 pytest tests
├── data/                    # SQLite registry, india_focus_seeds.txt, optional applied_jobs.txt
├── output/                  # Generated Excel workbooks
└── logs/
```

</details>

<details>
<summary><strong>Troubleshooting</strong></summary>

- **`No module named openhire`:** Run `pip install -e .` or invoke `venv\Scripts\python.exe -m openhire`.
- **Ollama offline during `search`:** `search` falls back cleanly to deterministic scores (`llm_judge.available: false`). Start `ollama serve` and pull `qwen3.5:2b` to enable Stage 2.5 judging.
- **Large `pending_validation` backlog:** Run `harvest --validate-pending-only --limit 2000` to validate stored boards across `0–9` / `a–z` without querying Common Crawl or Wayback.
- **Rate limits & inconclusive links:** Lower concurrency or increase backoff in `config/settings.yaml`; unresolved/inconclusive links are preserved honestly in `Extraction Issues` without overwriting original apply URLs.

</details>
