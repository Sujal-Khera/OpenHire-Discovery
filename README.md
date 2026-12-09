<div align="center">

# OpenHire

**Find real, direct-apply jobs straight from company career boards — without job-board spam, subscriptions, or a preset company list.**

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Cost](https://img.shields.io/badge/%240-Local--First-0F766E?style=flat-square)
![ATS](https://img.shields.io/badge/9_ATS_Platforms-_%2B_RSS-2E8B57?style=flat-square)
![Tests](https://img.shields.io/badge/365_Tests-Passing-228B22?style=flat-square&logo=pytest&logoColor=white)
![Storage](https://img.shields.io/badge/SQLite-%2B_Excel-003B57?style=flat-square&logo=sqlite&logoColor=white)

[Why OpenHire](#why-openhire) · [Quick Start](#quick-start) · [Daily Routine](#when-to-run-what) · [Real Results](#real-results) · [FAQ](#honest-faq) · [Technical Reference](#technical-reference)

</div>

```text
$ venv\Scripts\python.exe -m openhire search --profile config/user_profile.yaml --llm-judge
> Scanning 16,838 boards (156,847 live jobs) across 5 career tracks...
> Ollama qwen3.5:2b judged 296 shortlisted roles (25 rescued, 120 filtered, 0 errors)
> Verified 174 apply links (114 verified, 59 same-page, 1 inconclusive, 0 unresolved)
> Exported: output\OpenHire_MultiTrack_India__Bengaluru_2026-12-08.xlsx (1541.7s, $0)
```

---

## Why OpenHire

- **No company list?** It discovers thousands of company career boards automatically from public web archives and open seed lists.
- **Tired of dead links?** It checks application links live over HTTP before putting a role in your spreadsheet.
- **Drowning in US-only or senior noise?** It filters for your exact locations, skills, and experience level — and an optional local Ollama judge reads the fine print to catch hidden traps.
- **Missing Indian startups?** Alongside Greenhouse, Lever, and Ashby, it taps directly into India-heavy **Keka**, **Zoho Recruit**, and **SmartRecruiters** boards.
- **Same stale listings every day?** Run with `--only-new` to export only fresh postings since your last run, and list applied URLs in `data/applied_jobs.txt` to hide them forever.
- **Where does your data go?** Nowhere. Everything runs on your laptop in one local SQLite file (`data/openhire.db`) and exports to Excel. **$0 forever.**

---

## How It Works

```mermaid
flowchart LR
    A["Discover Boards"] --> B["Poll Open Jobs"]
    B --> C["Match & Verify"]
    C --> D["Excel Sheet"]
```

| Step | What it does |
|---|---|
| `harvest` | Finds company career boards across web archives and seed lists, then checks which ones are live. |
| `poll` | Downloads open jobs from active boards into your local database without duplicating old ones. |
| `search` | Scores jobs against your profile, verifies apply links over HTTP, and exports a clean `.xlsx` sheet. |

> **Harvest occasionally. Poll regularly. Search whenever you want a fresh spreadsheet.**

---

## Quick Start

Requires **Python 3.11+** and internet access. Optional: local [Ollama](https://ollama.com/) (`ollama serve` + `qwen3.5:2b`).

1. **Create a virtual environment and install:**

   ```powershell
   python -m venv venv
   venv\Scripts\Activate.ps1   # Linux/macOS: source venv/bin/activate
   pip install -e .
   ```

2. **Discover India-dense boards, poll open jobs, and export your first matches:**

   ```powershell
   venv\Scripts\python.exe -m openhire harvest --ats "keka,zohorecruit,smartrecruiters" --limit 500
   venv\Scripts\python.exe -m openhire poll --tier target
   venv\Scripts\python.exe -m openhire search --profile config/user_profile.yaml
   ```

> [!TIP]
> **Prefer plain English over flags?** Open this repo in OpenCode or Antigravity and type what you want — the [`job-discovery`](.opencode/skills/job-discovery/SKILL.md) skill runs in **Execution-Only Mode** (no code edits) for routine commands:
> - *"Poll Tier-1 boards that are due, then run search using config/user_profile.yaml."*
> - *"Export only new backend intern roles in Bengaluru from the last 7 days."*
> - *"Check the registry board counts without changing any files."*

---

## When to Run What

| Schedule | What to run | Why | Typical time |
|---|---|---|---|
| **Daily** | `poll --tier target` + `search --profile config/user_profile.yaml --only-new` | Refresh active India/remote boards and export newly discovered (`<=7d`) jobs | ~10–18 min poll + ~3–6 min deterministic search |
| **Weekly** | `poll` + `harvest --ats "keka,zohorecruit,smartrecruiters" --limit 500` | Sweep all global boards (`168h` tier) and discover new India-dense portals | ~65–77 min full poll + ~4.4 min harvest |
| **When Expanding** | `harvest --validate-pending-only --limit 2000` | Check stored `pending_validation` boards across `0–9` / `a–z` without querying archives | ~6.3 min per 2,000 boards |
| **Monthly** | `harvest --limit 1000` | Refresh GitHub seed lists and advance Common Crawl / Wayback archives | ~15–20 min |

<details>
<summary>Copy-paste Daily / Weekly / Monthly PowerShell scripts</summary>

```powershell
# Daily: Tier-1 India/Remote refresh + new-only export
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

---

## Real Results

**Measured Funnel:** `16,838` boards discovered → `4,133` active → `156,847` live jobs polled → `14,749` in India → **`174` verified matches** (`114` verified, `59` same-page, `1` inconclusive, `0` unresolved), **`$0` spent**.

| Registry Stage | Measured Count | Details |
|---|---|---|
| **Boards Discovered** | `16,838` | `4,133` active (`1,064` Tier-1 target, `3,069` Tier-2 other), `656` empty, `9,164` pending, `2,859` invalid, `26` unsupported |
| **Live Jobs Polled** | `156,847` | `14,749` India-tagged (`9.4%`) across 8 active ATS platforms |
| **Multi-Track Matches** | `174` | `Junior Backend` (`79`), `AI / ML Python` (`34`), `SWE / Fresher` (`21`), `Backend Intern` (`20`), `Data & ETL` (`20`) |
| **LLM Judge (`qwen3.5:2b`)** | `296` evaluated | `25` weak-match rescues, `120` false-positive demotions, `0` errors (`25.7 min` uncached; cached on repeat runs) |

**Keka (84% India), Zoho Recruit (81% India), and SmartRecruiters delivered 68.3% of all India jobs from just 14.5% of active boards.**

*Measured on one real India-focused local run (`OpenHire_MultiTrack_India__Bengaluru_2026-12-08.xlsx`); your results depend on your target roles, locations, and active board pool.*

### Sample Matches

| Track | Company | Role | Location | Age | Link |
|---|---|---|---|---:|---|
| `Backend Intern` | `convin` | Backend Intern | Bengaluru, KA, India | 11d | `verified` |
| `Backend Intern` | `Rubiscape` | Engineering Intern | Pune, India | — | `same_page_application` |
| `Junior Backend` | `avengers` | Software Engineer | Chennai, TN, India | 46d | `verified` |
| `Junior Backend` | `parspec` | Software Engineer - 1 (Backend) | Hybrid - Bangalore, India | 21d | `verified` |
| `Junior Backend` | `NielsenIQ` | Software Engineer | Chennai, TN, India | 0d | `same_page_application` |
| `SWE / Fresher` | `bigohtech` | Technical Graduate Trainee | Noida, UP, India | 18d | `verified` |
| `AI / ML Python` | `intangles` | AI/ML Engineer (Agentic Systems) | Pune, MH, India | 20d | `verified` |
| `Data & ETL` | `Karya` | Data Engineer | Bengaluru, Karnataka, India | 63d | `same_page_application` |

<details>
<summary>Full per-ATS breakdown</summary>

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

---

## Honest FAQ

- **Does it auto-apply for me?** No — it finds, verifies, and shortlists direct-apply links; you review and click Submit.
- **Does it need paid APIs or an OpenAI key?** No. Everything runs for `$0` using public endpoints and an optional local Ollama model (`qwen3.5:2b`), falling back cleanly if Ollama is off.
- **Why aren't Darwinbox or Workday supported?** OpenHire is strictly API-first and respects anti-bot gates (Darwinbox blocks with Cloudflare Turnstile; Workday lacks a uniform keyless JSON feed).
- **Can the LLM judge invent salaries or skills?** Never — all fields come strictly from ATS payloads, and LLM verdicts are cached locally in SQLite.
- **What is the source of truth?** `data/openhire.db` (3 SQLite tables). Excel workbooks are disposable exports; see [`masterplan.md`](masterplan.md) for the full spec.

---

## Technical Reference

<details>
<summary>1. Supported ATS Platforms (9 ATS + Opt-in RSS)</summary>

| Platform | Adapter | Notes |
|---|---|---|
| **Greenhouse** | `greenhouse.py` | US + EU host fallback (`boards-api.eu.greenhouse.io`), `first_published` dates, `?gh_jid=` embed handling |
| **Lever** | `lever.py` | US + EU host fallback (`api.eu.lever.co`), concatenates `lists[]` + `additionalPlain`, keeps `hostedUrl` & `applyUrl` |
| **Ashby** | `ashby.py` | `?includeCompensation=true` salary tiers, primary/secondary locations, `jobUrl` & `applyUrl` |
| **Workable** | `workable.py` | Public widget API (`?details=true`), HTML descriptions, `telecommuting`, `url`, `application_url` |
| **SmartRecruiters** | `smartrecruiters.py` | Canonicalizes `company.identifier`, paginates `limit=100`, lazy detail fetch (`<=25` or priority regions), `?oga=true` fallback |
| **Rippling** | `rippling.py` | Paginates v2 board API, lazy detail fetch + `payRangeDetails` |
| **Recruitee** | `recruitee.py` | `{slug}.recruitee.com/api/offers/`, retains `careers_url` & `careers_apply_url` |
| **Keka** | `keka.py` | Extracts `company_uuid` or falls back to `/careers/api/jobs/default/active`, nested/top-level/header locations, `salaryRangeFormat` |
| **Zoho Recruit** | `zohorecruit.py` | `.in` / `.com` `input#jobs` HTML parser + lazy `/jobs/Careers/{id}` fetch for empty or truncated (`<300` chars / `...`) text |
| **Startup Jobs RSS** *(opt-in)* | `direct_feeds.py` | `startup.jobs/feeds/jobs?role={slug}` RSS feed filtered to India/Global-Remote; opt in with `--ats startup_jobs` |

*Unlicensed public trackers (`All rights reserved`) and browser-clicking tools (Playwright) are intentionally excluded.*

</details>

<details>
<summary>2. CLI & Profile Reference</summary>

Global flags (before or after subcommand): `--db <path>`, `--config <path>` (precedence: `--db` > `database.path` > `data/openhire.db`; `--config` > `OPENHIRE_CONFIG_DIR/settings.yaml` > `config/settings.yaml`).

```bash
python -m openhire harvest [--ats <csv>] [--limit N] [--validate-pending-only]
python -m openhire poll [--ats <csv>] [--limit N] [--force] [--tier target|all]
python -m openhire search --profile config/user_profile.yaml [--track <name>] [--only-new] [--since-days N] [--llm-judge | --no-llm-judge] [--llm-model <name>] [--verify-links | --no-verify-links] [--include-pending-boards] [--output <path>]
python -m openhire search --role "Backend Developer Intern" --location "India" --skills "Python,FastAPI,SQL,REST APIs" [--alt-titles <csv>] [--employment-type <csv>] [--exclude <csv>] [--ats <csv>]
```

- **Multi-track profile ([`config/user_profile.yaml`](config/user_profile.yaml)):** Evaluates `backend_intern`, `junior_backend`, `swe_fresher_generalist`, `data_etl_engineer`, and `ai_ml_python` in one pass using `core_skills` vs. `bonus_skills`, `global_exclusions` (`title_only` vs. `description_phrases`), `max_age_days: 180`, and `ignored_urls_file: data/applied_jobs.txt`.
- **Runtime settings ([`config/settings.yaml`](config/settings.yaml)) & ATS config ([`config/ats_platforms.yaml`](config/ats_platforms.yaml)):** Configure HTTP retries/backoff, archive `resumeKey` & prefix rotation, [`data/india_focus_seeds.txt`](data/india_focus_seeds.txt), 2-tier polling intervals (`12h`/`24h`/`168h`/`60h`), matching thresholds (`0.75`/`0.60`/`0.30`), and `llm_judge` (`qwen3.5:2b`, `max_candidates: 300`, `rescue_min_score: 0.42`, `temperature: 0`).
- **Stage 2.5 LLM Cache (`src/openhire/llm_judge.py`):** Caches verdicts in `jobs.raw_data_json["_openhire_llm_judge"]` keyed by SHA-256 `(job_content, profile_signature, model, PROMPT_VERSION)`, rescuing `weak_match` only when `true_track != "off_track"`, `india_eligible == True`, and `entry_or_intern_friendly == True`.

</details>

<details>
<summary>3. Data Model, Excel Columns & Project Layout</summary>

- **SQLite (`data/openhire.db`):** Strictly **3 core tables** (`company_boards`, `jobs`, `search_runs`). Locations and skills are JSON arrays; polling state and cached LLM verdicts live in `jobs.raw_data_json`.
- **Excel Workbook (`output/OpenHire_{role}_{location}_{date}.xlsx`):**
  1. `Relevant Jobs` — 25 columns including `Job Summary`, `Required Skills`, clickable `Job Posting URL` & `Application URL`, `Application Link Status`, `Matched Track`, `Posted Age (Days)`, `Is New (<=7d)`, `Compensation`, and `LLM Verdict`.
  2. `Companies Discovered` — Validated registry boards (excludes `pending_validation` unless `--include-pending-boards`).
  3. `Search Log` — Execution history from `search_runs`.
  4. `Extraction Issues` — Failed boards, non-lazy missing descriptions, and failed/missing application links.
- **Test suite:** `venv\Scripts\pytest.exe -q` (`365` passing tests with `respx` HTTP fixtures).

```text
.
├── AGENTS.md / masterplan.md / VALIDATION_REPORT.md
├── .opencode/skills/job-discovery/SKILL.md
├── config/                  # ats_platforms.yaml, settings.yaml, user_profile.yaml
├── src/openhire/
│   ├── ats/                 # 9 ATS adapters + direct_feeds.py
│   ├── application_links.py / board_validator.py / cli.py
│   ├── database.py / discovery.py / excel_exporter.py
│   ├── harvesting.py / llm_judge.py / matching.py
│   └── models.py / orchestrator.py / polling.py
├── tests/                   # 365 pytest tests
├── data/                    # openhire.db, india_focus_seeds.txt, applied_jobs.txt
└── output/ & logs/
```

</details>

<details>
<summary>4. Troubleshooting</summary>

- **`No module named openhire`:** Run `pip install -e .` or invoke `venv\Scripts\python.exe -m openhire`.
- **Ollama offline during `search`:** `search` falls back cleanly to deterministic scores (`llm_judge.available: false`). Start `ollama serve` and pull `qwen3.5:2b` to enable Stage 2.5 judging.
- **Large `pending_validation` backlog:** Run `harvest --validate-pending-only --limit 2000` to validate stored boards across `0–9` / `a–z` without hitting Common Crawl or Wayback.
- **Rate limits & inconclusive links:** Lower concurrency or increase backoff in `config/settings.yaml`; unresolved/inconclusive links are preserved honestly in `Extraction Issues` without overwriting original apply URLs.

</details>
