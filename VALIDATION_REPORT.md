# OpenHire Discovery — V1 Validation Report

**Report date:** 2026-12-04
**Experiment dates:** 2026-12-02 to 2026-12-03 (UTC)
**Database:** `data/openhire.db` (60 boards, 518 jobs, 11 search runs)
**Environment:** Python 3.13.5, `openpyxl` 3.1.5, Windows, local SQLite
**Scope:** V01–V10 and V12 of `masterplan.md` Section 24. V11 is intentionally
out of V1 scope (Workday and additional ATS platforms are deferred).

All numbers below were read from the live database or captured from the JSON
output of the listed commands. Nothing is estimated, projected, or invented.
Where a measurement was not possible, the report says so.

---

## 1. Run summary

### 1.1 Required command

```powershell
venv\Scripts\python.exe -m openhire search --role "Backend Developer Intern" --location "India" --skills "Python,FastAPI,SQL,REST APIs"
```

Measured result (search run 10):

| Field | Value |
|---|---|
| Started / completed | 2026-12-03T19:29:51Z / 2026-12-03T19:29:59Z |
| Duration | 8.639 s |
| Boards considered | 60 |
| Jobs considered | 518 |
| Strong / possible / weak / not relevant | 0 / 0 / 21 / 497 |
| Relevant jobs exported | 0 |
| Application links checked | 0 |
| Unresolved links | 0 |
| Failed requests | 0 |
| Status | completed |
| Workbook | `output\OpenHire_Backend_Developer_Intern_India_2026-12-03.xlsx` |

The workbook was generated with the 20-column schema and a header row but **no
job rows**, because no job reached the `possible_match` export threshold. This
is the real result, not a failure of the export step.

### 1.2 Poll of the current registry

```powershell
venv\Scripts\python.exe -m openhire poll --limit 50
```

Measured result (search run 9):

| Field | Value |
|---|---|
| Duration | 17.08 s |
| Boards polled / succeeded / failed | 24 / 24 / 0 |
| Jobs retrieved | 514 |
| New / updated / unchanged / unobserved | 450 / 1 / 63 / 4 |
| Failed requests | 0 |
| HTTP 429 from ATS APIs | 0 |

### 1.3 Supplementary matching/verification sample

The required search produced no exportable rows, so one clearly labelled
supplementary search was run to exercise matching and link verification:

```powershell
venv\Scripts\python.exe -m openhire search --role "Software Engineer" --alt-titles "Backend Engineer,Backend Developer" --location "Remote" --skills "Python,SQL,REST APIs" --output "output/validation_matching_sample.xlsx"
```

Measured result (search run 11):

| Field | Value |
|---|---|
| Duration | 24.717 s |
| Jobs considered | 518 |
| Strong / possible / weak / not relevant | 2 / 28 / 86 / 402 |
| Relevant jobs exported | 30 |
| Application links checked | 30 |
| Verified / same-page / unresolved | 26 / 4 / 0 |
| Failed requests | 0 |
| Workbook | `output\validation_matching_sample.xlsx` |

This sample is used only for V09 and V10 evidence. It does not replace the
required search result.

---

## 2. Registry and discovery measurements

### 2.1 Registry state at report time

| Status | Boards | Share of 60 |
|---|---:|---:|
| `active` | 21 | 35.0% |
| `empty` | 3 | 5.0% |
| `pending_validation` | 3 | 5.0% |
| `invalid` | 33 | 55.0% |
| **Total** | **60** | **100%** |

Per platform: Greenhouse 27, Ashby 25, Lever 8.

The registry has 21 active boards, below the 30-board operating target. Two
additional harvest attempts were made to raise it (Section 4); upstream
Common Crawl and Wayback failures prevented further validation.

### 2.2 Harvest runs

| Run | Date (UTC) | Type | Candidates | Validated | Active result | Failed source requests |
|---:|---|---|---:|---:|---:|---:|
| 1 | 2026-12-02 | initial harvest | 36 | 30 | 17 | 0 |
| 6 | 2026-12-03 | moderate harvest | 28 | 28 | 7 | 1 |
| 7 | 2026-12-03 | deep Wayback | 29 | 16 | 2 | 1 |
| 8 | 2026-12-03 | deep Common Crawl | 8 | 1 | 0 | 1 |

Run 1 source records: Common Crawl 149, Wayback 160, GitHub 0. Run 6: Common
Crawl 89 records (all pattern requests failed), Wayback 480 records, GitHub 0.
Run 7 fetched 30 Wayback pages / 1,500 records before HTTP 429. Run 8 fetched 5
Common Crawl pages / 149 records with three pattern requests failing.

---

## 3. Validation register

### V01 — How many Lever boards can Common Crawl reveal?

**Measured:** **0 Lever boards** in the registry carry Common Crawl provenance.
All 8 registered Lever boards (3 active, 5 invalid) came from Wayback.

Common Crawl did return a mixed-platform candidate pool in run 1 (17 unique
candidates) and run 8 (8 unique candidates), but per-platform raw counts were
not persisted. The report therefore uses registered provenance, not an inferred
split.

### V02 — How many Greenhouse boards can Common Crawl reveal?

**Measured:** **6 Greenhouse boards** carry Common Crawl in their provenance
record. Two more Greenhouse boards have `discovery_source = common_crawl` as the
primary source but retain only a Wayback provenance record, so the
deduplicated provenance count is 6. Those 6 CC-provenance boards are 5 active
and 1 invalid; the 2 additional primary-CC boards are active.

### V03 — How many Ashby boards can Common Crawl reveal?

**Measured:** **10 Ashby boards** carry Common Crawl provenance: 7 active and 3
still `pending_validation`. This is the largest Common Crawl contribution of the
three V1 platforms.

### V04 — How many additional boards does Wayback reveal?

**Measured:** **44 boards** are attributable to Wayback only. Deduplicated source
sets across all 60 boards:

| Source set | Boards |
|---|---:|
| Wayback only | 44 |
| Common Crawl only | 16 |
| GitHub only | 0 |
| Common Crawl + Wayback | 0 |

Wayback therefore added 44 boards that Common Crawl did not produce in these
runs, including every Lever board. The deep Wayback run yielded 29 candidates,
16 new/pending candidates and 2 newly active boards before HTTP 429 stopped
pagination at page 14 for the `boards.greenhouse.io/*` pattern.

### V05 — How useful are public GitHub slug lists?

**Measured:** **0 GitHub candidates.** All GitHub seed lists are empty in
`config/settings.yaml`:

```yaml
github:
  seed_repositories: []
  seed_files: []
  seed_sources: []
```

Both runs that recorded per-source counts (runs 1 and 6) show `github = 0`;
runs 7 and 8 do not report per-source counts. No public GitHub dataset was
downloaded, so no license or yield assessment can be made. **V05 is
unvalidated**, not passed. This is a genuine V1 coverage gap, not a positive
result.

**Update 2026-12-04 (harvest run 12, this session):** V05 now has measured
evidence from a *local curated* seed list rather than a public GitHub dataset.
A self-authored candidate list of tech startups / product companies (focus on
remote-friendly and India-hiring companies) was populated at
`data/ats_seeds.txt` and wired into `config/settings.yaml` under
`discovery.github.seed_files` (`source: data/ats_seeds.txt`, `license: unknown`,
no external license claim, no `repository_url`). The list contained **86
slugs** (Lever 8 / Greenhouse 35 / Ashby 43), each pre-screened once against
the live ATS endpoint; entries are **not trusted** — every candidate is
re-validated live at harvest time. Measured on run 12
(`python -m openhire harvest --ats lever,greenhouse,ashby --limit 200`,
2026-12-04): GitHub source contributed **86 candidates** (all 86 re-parsed from
the local file); `source_candidates = {common_crawl: 11, github: 86, wayback: 14}`.
No license assessment applies to a self-authored original list; **no public
GitHub dataset was downloaded**, so the "public GitHub slug list" half of V05
remains unvalidated. Candidate yield measured for this source: 86/86 parsed
(100%); live-active rate across the whole run is in V06.

### V06 — What percentage of harvested slugs are active?

**Measured (unique registry):** **21 of 60 slugs active = 35.0%.** Excluding the
3 still-pending slugs: 21 of 57 resolved = **36.8%**.

| Harvest wave | Selected | Active | Active rate |
|---|---:|---:|---:|
| Run 1 (initial) | 30 | 17 | 56.7% |
| Run 6 (moderate) | 28 | 7 | 25.0% |
| Run 7 (deep Wayback) | 16 | 2 | 12.5% |
| Run 8 (deep CC) | 1 | 0 | 0.0% |

The active rate falls sharply as discovery moves into deeper, noisier result
pages. Invalid identifiers observed in the registry include `$10.2K`, `$10.5K`,
`*`, `...`, `.sitemap.xml`, `${company}` and plausible-looking slugs that return
404.

### V07 — How quickly can validated boards be polled?

**Measured:** the 24-board poll (run 9) retrieved 514 jobs in **17.08 s**:
**0.71 s per board** and **30.1 jobs retrieved per second**, with 0 failures.
An earlier 8-board poll (run 5) retrieved 68 jobs in **3.86 s** (0.48 s/board,
17.6 jobs/s) with 0 failures. Per-host concurrency was 2 throughout.

### V08 — What percentage of jobs contain full descriptions?

**Measured:** **517 of 518 jobs (99.8%)** have a non-empty description. Average
description length is 6,336 characters (min 13, max 17,868).

| Platform | Jobs | Non-empty | Avg chars | Min / max |
|---|---:|---:|---:|---|
| Ashby | 260 | 260 | 7,806 | 237 / 17,868 |
| Greenhouse | 176 | 176 | 5,249 | 13 / 12,912 |
| Lever | 82 | 81 | 3,979 | 1,460 / 9,578 |

The one missing Lever description is `Security Engineer - AI Agents
(Healthcare)` on board `100ms`; the ATS payload contained no description text.
The shortest non-empty description is `Hr Head` on Greenhouse board `1` (13
characters). Both are recorded as-is; no text was fabricated.

### V09 — How reliable are structured application URLs?

**Measured: 518 of 518 jobs (100%)** store an `application_url` that exactly
matches the apply field returned by the ATS API:

| Platform | Jobs | Matches raw apply field | Matches raw posting field |
|---|---:|---:|---:|
| Ashby (`applyUrl` / `jobUrl`) | 260 | 260 | 260 |
| Greenhouse (`absolute_url`) | 176 | 176 | 176 |
| Lever (`applyUrl` / `hostedUrl`) | 82 | 82 | 82 |

Of the 518 jobs, **342 (66.0%)** have an application URL that differs from the
job-posting URL and **176 (34.0%)** use the same page. All 176 same-page cases
are Greenhouse, where the hosted job page is the application page.

Live verification of the 30 relevant jobs: **26 verified (86.7%)**, **4
same-page (13.3%)**, **0 unavailable/closed/rate-limited**, **0 unresolved**,
**0 failed requests**. The remaining 488 jobs were not link-checked because
they fell below the export threshold.

Manual spot checks confirmed the expected shapes: Ashby `applyUrl` ends in
`/application`, Lever `applyUrl` ends in `/apply`, and Greenhouse reuses
`absolute_url`.

### V10 — How well does matching work?

**Required search (Backend Developer Intern, India, Python/FastAPI/SQL/REST
APIs):** 518 jobs considered; **0 strong, 0 possible, 21 weak, 497 not
relevant**. No job was exported and no link was checked. Only **2 of 518 jobs**
listed India in their location data (a Backend Architect role and an HR Head
role), and neither was an intern-level match. The zero-export result is
therefore consistent with the available inventory, but it also shows that
India coverage is currently very thin.

**Supplementary review sample (Software Engineer, Remote, Python/SQL/REST
APIs):** 30 relevant jobs (2 strong, 28 possible). A manual review of all 30
found:

| Manual judgement | Jobs | Share |
|---|---:|---:|
| Directly relevant software/backend/platform engineering | 10 | 33.3% |
| Adjacent technical role (DevOps, test, ML, fellowship) | 8 | 26.7% |
| Not relevant to the profile (security, IT, manufacturing, finance, data science) | 12 | 40.0% |

Precision at the `possible_match` threshold is therefore **33.3% directly
relevant** and **60.0% relevant or adjacent** on this 30-job sample. Both
`strong_match` results were senior robotics software roles in San Carlos, CA,
even though the search location was `Remote`; title and skill similarity
dominated the score while location did not prevent a strong label. This is the
clearest matcher weakness measured in V1: the `possible_match` bucket is broad
and location weighting is too weak.

The required intern-level search was conservative: it returned 21 weak matches
and zero false positives at the export threshold. The weakness is recall and
coverage, not unsafe exports.

### V12 — What polling frequency is sustainable?

**Measured:** A 24-board poll completed in 17.08 s with 0 failed requests, 0
HTTP 429 responses, and per-host concurrency capped at 2. The configured
500-board per-run cap was not exercised in this run.

Configured cadence in `config/settings.yaml`:

| Board state | Interval |
|---|---|
| Active | 12 h |
| Normal | 24 h |
| Empty | 60 h |
| Failure backoff | 6 h → 168 h |

The database confirms `next_poll_at` is scheduled 12 h after a successful active
poll.

Discovery sources are the real rate-limit bottleneck, not ATS polling:

- **Wayback:** HTTP 429 on `boards.greenhouse.io/*` at page 14 and on three other
  patterns at page 0 during the deep run (30 pages / 1,500 records fetched).
- **Common Crawl:** repeated HTTP 502/504 responses. Run 6 failed all nine
  pattern requests; run 8 failed three of five; the final bounded Common Crawl
  attempt again returned 502/504 and produced 8 candidates, of which only 1 was
  new and it validated as invalid.

At the measured scale, two active polls per day are sustainable. Larger or more
frequent discovery runs need more delay/backoff; the current Wayback and Common
Crawl behaviour is not stable enough for aggressive harvesting.

---

## 4. Bottlenecks and limitations

1. **Wayback rate limiting.** Deep pagination stops with HTTP 429 after about
   30 pages / 1,500 records. This caps the number of new candidates per run.
2. **Common Crawl instability.** The index returned 502/504 across collections
   in three separate attempts. A single probe returned HTTP 200, but the
   harvest itself still lost three of five pattern requests.
3. **Candidate noise.** 33 of 60 registered slugs are invalid (55%), including
   obvious Wayback artifacts. Validation rejects them correctly, but they
   consume request budget.
4. **Low deep-page yield.** The deep Wayback run converted 16 validated
   candidates into only 2 active boards (12.5%); the deep Common Crawl run
   converted 1 candidate into 0 active boards.
5. **No GitHub seed data.** V05 cannot be assessed because no public seed lists
   or repositories are configured.
6. **Thin India inventory.** Only 2 of 518 jobs listed India, so the required
   India search had nothing suitable to export.
7. **Matcher precision and location weighting.** On the supplementary sample,
   one third of `possible_match` jobs were directly relevant; the rest were
   adjacent or unrelated. Location did not prevent strong matches for US
   on-site roles under a Remote search.
8. **Link verification coverage.** Only the 30 exported jobs were checked; the
   other 488 remain `unresolved` until a search includes them.

### Post-fix re-match (2026-12-04)

The three issues above were addressed after the measured baseline: malformed
slugs are rejected before validation, location is a hard Stage 1 gate, and
`possible_match` now requires title alignment and a 0.60 score. A read-only
re-match of the same 518 stored jobs shows:

- Run 10 profile (`Backend Developer Intern`, `India`): 0 relevant, 10 weak,
  508 not relevant.
- Run 11 profile (`Software Engineer`, `Remote`): 3 possible, 0 strong, 50 weak,
  465 not relevant. The 30 pre-fix relevant rows were mostly US on-site or
  US-restricted roles that the requested location gate now excludes.

This is an in-memory re-match of stored jobs, not a new live harvesting run.

---

## 5. Test evidence

The deterministic end-to-end test exercises harvest → validate → poll → match →
verify → export with recorded fixtures and production components:

```powershell
venv\Scripts\python.exe -m pytest tests/test_e2e.py -q
```

Full suite result after the post-validation fixes on 2026-12-04:
**213 passed in 54.83 s**. No test was weakened or removed to produce these
results.

---

## 6. Artifacts

| Artifact | Path |
|---|---|
| Required search workbook (0 job rows) | `output\OpenHire_Backend_Developer_Intern_India_2026-12-03.xlsx` |
| Supplementary 30-job workbook | `output\validation_matching_sample.xlsx` |
| Live database | `data/openhire.db` |
| Configuration | `config/settings.yaml`, `config/ats_platforms.yaml` |
| Skill interface | `.opencode/skills/job-discovery/SKILL.md` |
| Operator documentation | `README.md` |
| End-to-end test | `tests/test_e2e.py`, `tests/fixtures/e2e/` |

---

## 7. Conclusion

The V1 pipeline is operational end to end: 60 boards were harvested and
validated, 518 jobs were retrieved, 99.8% carry full descriptions, all 518
structured application URLs match the ATS payloads, and 30 exported jobs were
link-checked with 0 unresolved and 0 failed requests. The main measured
weaknesses are discovery-source instability (Wayback 429, Common Crawl 502/504),
a 35% active rate on harvested slugs, no GitHub seed evidence, thin India
coverage, and a broad `possible_match` bucket with weak location weighting.
These are documented limitations of the measured V1 run, not assumptions. The
post-validation fixes address the candidate-noise and matcher-precision items;
Section 4 records the post-fix re-match.
