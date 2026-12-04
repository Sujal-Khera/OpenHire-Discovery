# OpenHire Discovery

A local-first, board-harvesting-first job discovery engine.

OpenHire Discovery finds companies that are hiring **without requiring a
predefined company list**. It harvests candidate company-board identifiers from
public historical sources, validates them against live Applicant Tracking System
(ATS) endpoints, polls their public job inventories, matches vacancies to a
search profile, verifies application links over HTTP, and exports an Excel
workbook.

The SQLite database is the source of truth. Excel is a generated export.

`masterplan.md` in this repository is the authoritative specification for scope,
architecture, schemas, statuses, endpoints, and behaviour. This README is an
operator guide; where it differs from `masterplan.md`, the specification wins.

## What V1 does

1. **Harvest** candidate boards from Common Crawl, the Internet Archive Wayback
   CDX index, and configured public GitHub seed lists.
2. **Validate** each candidate against the documented public board endpoint for
   Lever, Greenhouse, or Ashby.
3. **Poll** validated boards and incrementally upsert their jobs.
4. **Match** jobs against a role, location, skills, alternative titles, and
   exclusions.
5. **Verify** application URLs with HTTP requests (no browser clicking).
6. **Export** a four-sheet Excel workbook.

Discovery is board-first and API-first. Search engines are optional and are never
the primary discovery backbone. No paid service is required.

## Requirements

- Python **3.11+**
- Internet access for live harvesting, validation, polling, and link checking
- No PostgreSQL, Redis, Docker, Kubernetes, hosted backend, or paid AI API

## Setup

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

Install the package in editable mode:

```bash
pip install -e .
```

This installs the `openhire` package and the runtime/test dependencies
(`httpx`, `beautifulsoup4`, `pydantic`, `openpyxl`, `pyyaml`, `pytest`,
`pytest-asyncio`, `respx`).

Verify the CLI:

```bash
python -m openhire --help
```

If your shell does not resolve `python`, use the interpreter directly:

```powershell
venv\Scripts\python.exe -m openhire --help
```

## Using with OpenCode (Recommended — No Manual Commands)

You do **not** need to run `python -m openhire ...` commands by hand. After
[Setup](#setup), open this repository in OpenCode and type a message in the chat.
The [`job-discovery`](.opencode/skills/job-discovery/SKILL.md) skill turns your
message into the right commands, runs the Python application, reports the numbers
the run actually measured, and gives you the Excel workbook path.

The skill never estimates, rounds, or makes up counts. It also reports failed
sources, errors, and unresolved application links honestly. A `search` needs a
role, location, and skills, so include them in your message. The skill will not
guess missing values.

During routine operational requests (`harvest`, `poll`, `search`, registry status
checks, Excel inspection, or run troubleshooting), OpenCode operates in
**Execution-Only Mode**: it executes the CLI and reports real outputs without
editing any repository code, tests, or configuration files.

### The simple mental model

You do not "configure a job board." You give OpenCode a search brief in plain
English. The engine has three jobs, and only one of them cares about your
interests.

| Operation | What it does | Role/location aware? |
|---|---|---|
| `harvest` | Finds and validates new company job boards | No — it discovers companies in general |
| `poll` | Downloads current jobs from known company boards | No — it refreshes all due boards |
| `search` | Filters jobs by your role, location, skills, titles, and exclusions; verifies links; exports Excel | Yes — this is your personal search |

The normal pattern is:

> **Harvest occasionally → poll regularly → search whenever you want a fresh Excel file.**

You never need to type `python -m openhire ...`. You type a message in the
OpenCode chat, and the skill runs the commands, reports measured numbers, and
gives you the Excel path.

**Important:** harvest and poll are not personalised. Saying "harvest backend
jobs in India" does not make discovery role-specific. Harvest finds companies;
search filters their jobs. That is why you usually harvest broadly and search
narrowly.

### What to say in a search message

For `search`, five things matter. Only the first three are required.

| Your interest | How to say it | Example |
|---|---|---|
| **Role** | "Search for ..." | `Backend Developer Intern` |
| **Location** | "in ..." | `India`, `Bengaluru`, `Pune`, `Remote` |
| **Skills** | "Required skills: ..." | `Python, FastAPI, SQL, REST APIs` |
| **Alternative titles** | "Include alternative titles ..." | `Backend Engineer Intern, Software Engineer Intern` |
| **Employment types** | "Employment type: ..." | `Internship, Full-time` |
| **Exclusions** | "Exclude ..." | `senior, staff, principal, manager, sales` |

Optional extras:

| Extra | How to say it |
|---|---|
| Limit ATS platforms | "Only use Lever and Greenhouse" |
| Choose workbook path | "Write the workbook to `output/backend-india.xlsx`" |
| Bound a harvest or poll | "Validate at most 50 candidates" / "Poll at most 100 boards" |
| Refresh everything | "Ignore the schedule and poll every board now" |
| Faster draft | "Skip application-link verification" |

A good search message is just:

```text
Search for <role> in <location>.
Alternative titles: <title 1>, <title 2>.
Required skills: <skill 1>, <skill 2>, <skill 3>.
Exclude: <word 1>, <word 2>.
Export the results to Excel and give me the workbook path.
```

Keep the skills list focused. List 3–6 skills you actually want. Listing many
skills you barely have can lower scores.

### How locations work

Location affects your results, so it helps to know a few rules.

- **One location per search.** The supported pattern is one location string. For
  two cities, run two searches and get two workbooks, or search broadly with
  `India`.
- **Recognised Indian locations include:** India, Bengaluru/Bangalore, Chennai,
  Gurugram/Gurgaon, Delhi NCR/Noida, Mumbai, Pune, Hyderabad, Kolkata, Ahmedabad,
  Jaipur, Kochi, Coimbatore, Trivandrum, Indore, and Chandigarh.
- **Remote** matches remote/WFH roles and rejects jobs that are exclusively
  `In-Office` or `Onsite`.
- **India is broad.** It accepts Indian city locations, explicit APAC/Global
  tagged roles, and unrestricted remote roles — while rejecting roles whose
  structured locations are exclusively non-India countries (including US,
  Canada, Mexico, UK, Europe, Singapore, and Australia).
- **A city is stricter.** `Bengaluru` accepts Bengaluru, India-wide, and
  explicit APAC/Global-tagged roles, but rejects roles restricted to other
  cities or countries.
- **`Remote India` requires both.** Searching `Remote India` requires both
  remote eligibility and India/APAC/Global eligibility; US/Canada/EU/UK/Mexico-only
  remote roles and `In-Office`/`Onsite` roles without a remote option are
  rejected.
- **Concrete non-matching locations are rejected.** When you specify a concrete
  country or city, non-empty location strings that do not match it (such as
  `In-Office, Lisboa, Portugal`) are rejected rather than failing open. Generic
  "global" or "worldwide" boilerplate in a job description never overrides an
  explicit non-India location field.

If you care about several cities, use separate messages:

```text
Search for Backend Developer Intern roles in Bengaluru. Required skills: Python,
SQL, REST APIs. Export to Excel.
```

```text
Search for Backend Developer Intern roles in Hyderabad. Required skills: Python,
SQL, REST APIs. Export to Excel.
```

Or search `India` once and review the location column in the workbook.

### How to "configure" your interests

There is no saved personal profile in V1. Your message is the profile. The
database stores company boards, jobs, and search runs, not user preferences.

- To change role, location, skills, or exclusions, change the message.
- To repeat a search, resend the brief, or say "same search but in Pune" in the
  same OpenCode conversation.
- To make searches faster or stricter, tune `config/settings.yaml`.
- To discover more companies, improve discovery sources, not the search message.

#### What `config/settings.yaml` is for

Use it for engine behaviour, not for your role or city.

```yaml
matching:
  minimum_export_category: possible_match   # default

polling:
  active_interval_hours: 12
  normal_interval_hours: 24

export:
  output_dir: output
  filename_pattern: "OpenHire_{role}_{location}_{date}.xlsx"
```

Practical tuning:

| Goal | Change |
|---|---|
| Fewer, higher-confidence rows | `matching.minimum_export_category: strong_match` |
| More rows, including weaker matches | `matching.minimum_export_category: weak_match` |
| Fresher job data | Lower `polling.active_interval_hours` / `polling.normal_interval_hours` |
| Different default workbook location | Change `export.output_dir` |
| More company boards discovered | Add GitHub seed lists or raise Common Crawl/Wayback limits |
| Less aggressive senior filtering | Not configurable — avoid `Intern`/`Junior` wording and remove your own senior exclusions |

Start with the defaults. Tune only after you see what the first workbook looks
like. See [Configuration](#configuration) for the full settings reference.

### Detailed scenarios

#### Scenario 1 — Your very first run

```text
I'm starting from scratch. Harvest and validate ATS company boards from Lever,
Greenhouse, and Ashby, then poll the newly validated boards, then search for
Backend Developer Intern roles in India.

Alternative titles: Backend Engineer Intern, Software Engineer Intern,
API Developer Intern.
Required skills: Python, FastAPI, SQL, REST APIs, Git.
Exclude: senior, staff, principal, lead, manager, sales, marketing, support.
Export the results to Excel and give me the workbook path and measured stats.
```

What happens:

1. The skill checks whether the registry has usable boards.
2. It harvests and validates boards.
3. It polls them.
4. It searches and exports.

A first run can take a while. To keep it bounded, add:

```text
... validate at most 50 candidates and poll at most 100 boards.
```

#### Scenario 2 — Weekly board discovery only

```text
Run the weekly board discovery. Harvest and validate new ATS boards from Lever,
Greenhouse, and Ashby, limiting validation to 50 candidates. Report candidates
found, candidates validated, validation status counts, and total active/empty
boards. Don't run a job search yet.
```

Use this to grow the registry without generating a workbook.

#### Scenario 3 — Daily job refresh only

```text
Run the daily refresh. Poll only the boards that are due. Report boards polled,
jobs retrieved, new jobs, updated jobs, and unobserved jobs. Don't run a search.
```

If you deliberately want everything refreshed now:

```text
Refresh everything: ignore the schedule and poll all pollable boards. This may
take longer. Report the measured poll stats.
```

That uses `--force`, so use it sparingly.

#### Scenario 4 — Your main search: Backend Developer Intern, India

```text
Search for Backend Developer Intern roles in India.

Alternative titles: Backend Engineer Intern, Software Engineer Intern,
API Developer Intern, Server Side Intern.
Required skills: Python, FastAPI, SQL, REST APIs, Git.
Exclude: senior, staff, principal, lead, manager, director, sales, marketing,
support.
Export to Excel and give me the exact workbook path plus the relevant job count.
```

Why these five parts matter:

- **Role** anchors the title match.
- **Alternative titles** stop you missing equivalent job titles.
- **Skills** raise scores for jobs that mention what you know. Keep this list
  focused.
- **Exclusions** remove unwanted titles and descriptions.
- **Export** makes the workbook.

For intern/junior searches, the matcher already rejects senior-sounding titles
such as Senior, Staff, Principal, Manager, and Lead. Single-word exclusions
check job titles only (so descriptions saying "mentored by senior engineers" or
"support backend services" do not reject an intern role), while multi-word
restriction phrases (such as `US-only` or `must be located in the US`) check
both title and description.

#### Scenario 5 — City-specific search

```text
Search for Data Analyst roles in Bengaluru.

Alternative titles: Business Intelligence Analyst, Analytics Intern, BI Intern.
Required skills: SQL, Python, Excel, Power BI.
Exclude: senior, manager, sales, finance.
Only use Lever and Greenhouse.
Write the workbook to output/data-analyst-bengaluru.xlsx.
```

Use a city when you genuinely want that city. If you get too few results, switch
to `India` or add more alternative titles.

#### Scenario 6 — Multiple cities

Send separate messages:

```text
Search for Backend Developer Intern roles in Pune. Required skills: Python, SQL,
REST APIs. Exclude senior, manager, sales. Export to Excel.
```

```text
Now do the same search in Hyderabad, with the same skills and exclusions, and
export to a separate workbook.
```

Separate searches give clean per-city workbooks and make it obvious where each
job is.

#### Scenario 7 — Remote roles open to India

```text
Search for remote Backend Developer Intern roles that are open to candidates in
India.

Alternative titles: Backend Engineer Intern, Software Engineer Intern.
Required skills: Python, SQL, REST APIs.
Exclude: senior, staff, principal, manager, US-only, must be located in the US.
Export to Excel.
```

The matcher rejects remote roles explicitly restricted to US/EU/UK eligibility
when you search from an India/APAC profile. The exclusions catch restriction
wording in descriptions too.

#### Scenario 8 — Career pivot: Data Analyst, India

```text
Search for Data Analyst roles in India.

Alternative titles: Business Intelligence Analyst, Analytics Intern,
Reporting Analyst, MIS Analyst.
Required skills: SQL, Excel, Python, Power BI.
Exclude: senior, manager, director, sales, telecalling, finance.
Export the results to Excel and report relevant jobs and unresolved links.
```

This is the same workflow with a different profile. No database change or
reharvest is needed unless the registry is empty or stale.

#### Scenario 9 — One-shot: refresh, then search and export

```text
Refresh first: poll the boards that are due. Then search for Backend Developer
Intern roles in India with alternative titles Backend Engineer Intern and
Software Engineer Intern. Required skills: Python, FastAPI, SQL, REST APIs.
Exclude senior, staff, principal, lead, manager. Export the workbook and report
both the poll stats and the search stats, including the output path.
```

The skill runs `poll`, then `search`, and reports both. It does not harvest again
unless the registry is empty or too small.

#### Scenario 10 — Check the registry

```text
Check the registry without changing anything: show the board counts by status
and tell me whether there are enough usable boards for a search.
```

This is the quick way to answer "why did my search return so little?"

#### Scenario 11 — Troubleshoot a weak run

```text
Troubleshoot my last search: show unresolved and inconclusive application links,
failed requests, and any source errors from the last harvest or poll. Don't change
the database. Tell me which items need attention.
```

Also useful:

```text
I got too few relevant jobs. Check the registry size and tell me whether I should
harvest and poll first, or whether I should broaden the location or add
alternative titles.
```

#### Scenario 12 — Iterate on the previous search

```text
Repeat the last search, but use Pune instead of India and add PostgreSQL to the
skills. Keep the same alternative titles and exclusions. Export to a new workbook.
```

OpenCode has the conversation context, so you do not need to repeat the whole
brief every time.

### What you get back

For each run, the skill reports real measured fields such as:

- `boards_polled`, `jobs_retrieved`, `new_jobs`, `updated_jobs`
- `jobs_considered`, `relevant_jobs`, `match_counts`
- `application_links_checked`, `application_link_status_counts`
- `unresolved_links`, `failed_requests`, `errors`
- `output_path` — the exact Excel file

The workbook has four sheets:

| Sheet | What it shows |
|---|---|
| Relevant Jobs | Jobs matching your brief |
| Companies Discovered | The persistent board registry |
| Search Log | Harvest, poll, and search history |
| Extraction Issues | Failed boards, missing descriptions, unresolved links |

If a command fails, the skill shows the real error. It will not make up a
successful summary or a workbook path. The full field list is in
[Output](#output).

### Precision vs recall: what to change when results are wrong

| Problem | What to try |
|---|---|
| Too few jobs | Broaden `India` instead of a city; add alternative titles; refresh with `poll`; check registry size |
| Too many irrelevant jobs | Use a specific city; add exclusions; use a more precise role title; set `matching.minimum_export_category: strong_match` |
| Right role, wrong seniority | Put `Intern` or `Junior` in the role; add seniority exclusions |
| Missing skills | List 3–6 skills you actually want; adding too many can lower scores |
| Missing city jobs | Check whether the job is tagged with that city; try `India` or the exact posting location |
| No workbook at all | Check the error output — a failed command must be reported, not hidden |

### Common mistakes to avoid

- **Don't ask for a company list.** Harvest discovers companies for you.
- **Don't expect harvest to be role-specific.** It is not. Only `search` filters
  by role.
- **Don't put two cities in one search.** Run two searches instead.
- **Don't omit skills.** `search` requires them.
- **Don't request Workday, SmartRecruiters, Workable, or Recruitee.** V1
  supports Lever, Greenhouse, and Ashby only.
- **Don't treat "no results" as "no jobs exist."** The registry, location
  strictness, or your skill list may be the cause.
- **Don't expect exhaustive coverage.** The tool reports what it actually
  harvested and validated.

### Quick cheat sheet

| What you want | Start your message with |
|---|---|
| Find a role | "Search for [role] in [location]. Required skills: ..." |
| Discover companies | "Harvest and validate new ATS boards from Lever, Greenhouse, and Ashby..." |
| Refresh jobs | "Poll the boards that are due..." |
| Refresh then search | "Poll the boards that are due, then search for..." |
| Check registry | "Check the registry status without changing anything..." |
| Fix a bad run | "Troubleshoot my last search..." |
| Limit work | "Validate at most 50 candidates..." / "Poll at most 100 boards..." |
| Choose output | "Write the workbook to `output/my-search.xlsx`" |

The manual CLI reference further below is still accurate. Use it for scripting,
CI, or debugging; it is not required for normal use with OpenCode.

## Configuration

Runtime configuration lives in [`config/settings.yaml`](config/settings.yaml).
ATS endpoint templates live in [`config/ats_platforms.yaml`](config/ats_platforms.yaml).

Key sections:

| Section | Purpose |
|---|---|
| `database.path` | SQLite file, default `data/openhire.db` |
| `http` | Timeouts, connection limits, retries, backoff, jitter, user agent |
| `discovery.sources` | Enable/disable `common_crawl`, `wayback`, `github` |
| `discovery.common_crawl` / `wayback` | Index URLs, prefix buckets (`a`–`z` rotation), `skip_platforms`, record/page limits, delays |
| `discovery.github` | Seed files, repositories, or raw JSON/text lists to import |
| `validation` | Board-validation concurrency, retries, and timeouts |
| `polling` | Poll intervals, failure backoff, per-run board cap |
| `matching` | Score thresholds and the minimum exported match category |
| `application_links` | HTTP verification timeout, retries, redirects |
| `export` | Output directory and filename pattern |

Override paths per command:

```bash
python -m openhire --db data/my-registry.db --config config/settings.yaml search ...
```

Precedence for the database path:

1. `--db`
2. `database.path` in the settings file
3. `data/openhire.db`

The config file is resolved from `--config`, then `OPENHIRE_CONFIG_DIR`
(expects `settings.yaml` inside it), then `config/settings.yaml`.

> `.env.example` documents intended environment variable names, but V1 does not
> automatically load a `.env` file. Only `OPENHIRE_CONFIG_DIR` is read directly
> by the CLI. Put runtime settings in `config/settings.yaml`.

## CLI commands (manual / scripting reference)

The CLI has exactly three V1 commands. These are the commands the
`job-discovery` skill invokes for you; run them directly only when scripting,
debugging, or working without OpenCode.

### `harvest`

Discover candidate ATS boards, validate them live, and update the registry.
Candidates are persisted with discovery provenance even when validation is
bounded with `--limit`.

```bash
python -m openhire harvest
python -m openhire harvest --ats "lever,greenhouse,ashby" --limit 50
python -m openhire harvest --ats "greenhouse" --limit 20
```

Options:

| Option | Meaning |
|---|---|
| `--ats` | Comma-separated subset of `lever,greenhouse,ashby` |
| `--limit` | Maximum number of harvested candidates to validate |

Harvesting is an initial/periodic setup operation. It does not run from scratch
on every user search.

- **Alphabetical prefix bucketing:** Common Crawl and Wayback CDX sort URLs in
  alphabetical SURT order. By default, `config/settings.yaml` skips numeric
  prefixes (`0–9`) and rotates across `a`–`z` letter buckets (`prefixes_per_run: 7`),
  persisting the wave cursor in `search_runs` so each harvest samples across the
  alphabet and subsequent runs advance to new letters.
- **Lever on Common Crawl:** `jobs.lever.co` blocks Common Crawl's `CCBot` via
  `robots.txt`, so `discovery.common_crawl.skip_platforms` skips `lever` by
  default to avoid wasted timeouts/retries. Lever boards are harvested via
  Wayback CDX and configured seed lists.

### `poll`

Retrieve current jobs from registered boards and incrementally upsert them.
Existing jobs keep their `first_discovered_at`; `last_seen_at` advances. A job
missing from one poll is **not** immediately marked closed.

```bash
python -m openhire poll
python -m openhire poll --ats "lever,ashby" --limit 100
python -m openhire poll --force
```

Options:

| Option | Meaning |
|---|---|
| `--ats` | Comma-separated subset of `lever,greenhouse,ashby` |
| `--limit` | Maximum number of boards to poll |
| `--force` | Poll all pollable boards, ignoring `next_poll_at` |

Without `--force`, only boards whose `next_poll_at` is due are polled. Newly
validated boards with no schedule are treated as due.

### `search`

Match registered jobs, verify application links, persist the run, and export an
Excel workbook.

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

Options:

| Option | Meaning |
|---|---|
| `--role` | Target role title (required) |
| `--location` | Target location (required) |
| `--skills` | Comma-separated required skills (required) |
| `--alt-titles` | Comma-separated alternative titles |
| `--employment-type` | Comma-separated desired employment types (e.g. `Internship,Full-time`) |
| `--exclude` | Comma-separated excluded keywords |
| `--ats` | Comma-separated subset of `lever,greenhouse,ashby` |
| `--verify-links` / `--no-verify-links` | HTTP link verification (default: enabled) |
| `--output` | Workbook file or directory |

`search` reads the existing registry. If the registry is empty or has few usable
boards, run `harvest` and `poll` first.

## Output

Each command prints a JSON summary containing only measured counts. It never
estimates or extrapolates. Important fields include:

- `duration_seconds`, `status`, `run_id`
- `candidates_found`, `candidates_validated`, `validation_status_counts`
- `registry_boards`, `registry_active_boards`, `registry_empty_boards`
- `boards_polled`, `jobs_retrieved`, `new_jobs`, `updated_jobs`,
  `unobserved_jobs`
- `jobs_considered`, `relevant_jobs`, `match_counts`
- `application_links_checked`, `application_link_status_counts`,
  `unresolved_links`, `failed_requests`
- `output_path` (the exact workbook path)
- `errors` (per-source failures, when any)

The search command writes an Excel workbook to `output/` by default, named with
the pattern `OpenHire_{role}_{location}_{date}.xlsx`. The `output_path` field in
the JSON result is authoritative.

The workbook has four worksheets:

| Sheet | Contents |
|---|---|
| `Relevant Jobs` | Jobs at or above the configured match category |
| `Companies Discovered` | The persistent board registry |
| `Search Log` | Harvest, poll, and search execution history |
| `Extraction Issues` | Failed boards, missing descriptions, and failed or missing application links |

Posting and application URLs are clickable. Original application URLs are kept
even when a redirect produces a different final URL. Unresolved links remain
visible with their status.

## Data model

SQLite contains exactly **three core tables**:

- `company_boards`
- `jobs`
- `search_runs`

Locations and skills are stored as JSON arrays. Additional entities are not given
their own tables in V1.

## V1 limitations

- **Supported ATS platforms only:** Lever, Greenhouse, and Ashby. Workday is
  explicitly out of V1. SmartRecruiters, Workable, Recruitee, Personio,
  Teamtailor, Breezy HR, BambooHR, and others are later work.
- **No paid search APIs.** Supplementary search-engine discovery is optional,
  disabled by default, and never required for the pipeline.
- **No browser automation.** V1 does not use Playwright or click Apply buttons.
  Application URLs are verified with ordinary HTTP requests.
- **No exhaustive discovery claim.** Historical indexes and public seed lists are
  incomplete. Counts describe what was actually harvested and validated.
- **ATS coverage limits.** If a company uses an unsupported ATS, its vacancies
  are not discoverable through V1 adapters.
- **Rate limits and outages.** Sources and ATS endpoints can be slow, rate-limit,
  or fail. Failures are isolated and reported; they do not terminate a whole run.
- **Application verification is not proof of usability.** A login page, generic
  careers page, closed role, or JavaScript app can return HTTP 200. Statuses such
  as `login_required`, `external_portal`, `closed`, `inconclusive`, and
  `unresolved` are reported honestly.
- **No hosted backend.** The system runs locally and may be run on a schedule by
  the operator.

## Testing

Run the full suite from the project root:

```bash
python -m pytest -q
```

On Windows without an activated virtual environment:

```powershell
venv\Scripts\python.exe -m pytest -q
```

The suite includes unit tests for each module and `tests/test_e2e.py`, a
deterministic end-to-end test that exercises harvest → validate → poll → match →
verify → export using recorded HTTP fixtures.

The measured V1 validation evidence for V01–V10/V12 is recorded in
`VALIDATION_REPORT.md`. Those numbers come from the live database and captured
CLI output; they are not re-generated by the test suite.

## Project layout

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
│   └── settings.yaml
├── src/openhire/
│   ├── ats/                 # Lever, Greenhouse, Ashby adapters
│   ├── application_links.py
│   ├── board_validator.py
│   ├── cli.py
│   ├── database.py
│   ├── discovery.py
│   ├── excel_exporter.py
│   ├── harvesting.py
│   ├── main.py
│   ├── matching.py
│   ├── models.py
│   ├── orchestrator.py
│   └── polling.py
├── tests/
├── data/                    # SQLite registry (created on first use)
├── output/                  # Generated Excel workbooks
└── logs/
```

## Troubleshooting

- **`No module named openhire`** — run `pip install -e .` or use
  `venv\Scripts\python.exe -m openhire`.
- **No relevant jobs** — the registry may be empty or stale. Run `harvest`, then
  `poll`, then repeat `search`. Widen `--location`, add `--alt-titles`, or lower
  the exported category only if it is appropriate for the task.
- **Harvest reports source errors** — inspect `errors` in the JSON output.
  Common Crawl, Wayback, and GitHub are independent; one failure does not stop
  the others.
- **Small registry** — Common Crawl and Wayback return a bounded sample based on
  the configured limits. Increase the limits or add GitHub seed lists in
  `config/settings.yaml`.
- **Unresolved or inconclusive links** — these are recorded, not hidden. Review
  the `Extraction Issues` sheet and the `Application Link Status` column.
- **Rate limits** — lower concurrency or increase backoff in
  `config/settings.yaml`. Do not bypass provider limits.

## License and provenance

Keep the licenses and provenance of GitHub seed lists and other public sources
when importing them. Discovery provenance is stored in the registry so that
candidate origins remain auditable.
