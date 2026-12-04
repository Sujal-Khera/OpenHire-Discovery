# AGENTS.md — OpenHire Discovery Repository Rules

## Authoritative specification

`masterplan.md` in the repository root is the authoritative specification for this
project. **Read it completely before starting any implementation task.** Every
coding session and coding agent must treat it as the source of truth for scope,
architecture, statuses, schemas, endpoints, and behaviour.

If `masterplan.md` conflicts with this file, a README, a comment, or an existing
implementation, `masterplan.md` wins. If an implementation detail is ambiguous,
re-read the relevant section of `masterplan.md`; do not guess. If the
specification is genuinely uncertain, build a small validation experiment first
and record the result, as required by Section 22.

Section 22 says to read `SPEC.md`. In this repository, `masterplan.md` is the
current authoritative specification and fulfils that instruction. There is no
separate specification with higher authority.

## Mandatory pre-flight checklist

Before writing or changing code:

1. Read `masterplan.md` in full.
2. Identify the exact section that governs the task.
3. Check that the change stays inside V1 scope.
4. Check that no schema, status, endpoint, or ATS platform is being invented.
5. Plan tests for the change before implementation.

## Section 22 non-negotiables

Every coding agent must:

1. Read the authoritative specification before beginning an implementation task.
2. Understand that board harvesting is the primary discovery mechanism.
3. Never assume the user provides a company list.
4. Never make search engines the primary discovery backbone.
5. Use Common Crawl, Wayback, and curated GitHub sources as candidate sources.
6. Validate all harvested identifiers against live ATS endpoints.
7. Preserve source provenance.
8. Use API-first extraction.
9. Implement Lever, Greenhouse, and Ashby for V1.
10. Keep Workday out of V1.
11. Avoid Playwright-based application clicking in V1.
12. Use HTTP-based application URL verification.
13. Distinguish job-posting URLs from application URLs.
14. Use exactly three core database tables in V1.
15. Store locations and skills as JSON arrays initially.
16. Keep ATS adapters independent behind the common adapter contract.
17. Implement bounded concurrency and rate limiting.
18. Preserve existing job records during incremental updates.
19. Never fabricate missing fields.
20. Do not claim exhaustive company or vacancy discovery.
21. Do not add mandatory paid services.
22. Write tests for all new functionality.
23. Update the specification when a material architectural decision changes.

Do not expand V1 scope without a clear technical reason.

## Architecture guardrails

- Discovery is board-first: harvest candidate ATS board identifiers, validate
  them live, register valid boards, then poll their public job inventories.
- Supported V1 ATS platforms are **Lever**, **Greenhouse**, and **Ashby** only.
- Workday is deferred. SmartRecruiters, Workable, and Recruitee are later work.
- Do not add Playwright, browser automation, or Apply-button clicking to V1.
- Do not add paid dependencies, PostgreSQL, Redis, Docker, Kubernetes, or a
  hosted backend. The system must remain usable without a paid AI API.
- The SQLite database contains exactly three core tables:
  `company_boards`, `jobs`, and `search_runs`.
- Do not create additional SQLite tables for locations, skills, URLs, sources,
  errors, or any other entity during V1.
- The database is the source of truth. Excel is a generated export.

## Exact status vocabularies

Board statuses (masterplan Section 5.2):

- `active`
- `empty`
- `temporarily_unavailable`
- `rate_limited`
- `invalid`
- `unsupported`
- `pending_validation`

Application-link statuses (masterplan Section 9.3):

- `verified`
- `same_page_application`
- `login_required`
- `external_portal`
- `closed`
- `unavailable`
- `rate_limited`
- `inconclusive`
- `unresolved`

Do not add, rename, or collapse these values without updating `masterplan.md`
first.

## Engineering standards

- Target Python 3.11+.
- Use Pydantic v2 models for cross-module data structures.
- Use SQLite and `sqlite3`; do not introduce an ORM or another database.
- Use `httpx` asynchronously for network work, with timeouts, bounded
  concurrency, per-host limits, retries, exponential backoff, jitter, and HTTP
  429 handling.
- Use BeautifulSoup where HTML parsing is needed.
- Use `openpyxl` for Excel output.
- Keep errors isolated: one failed source, board, or link must not terminate a
  whole run.
- Preserve `first_discovered_at` on incremental upserts while advancing
  `last_seen_at`, validation timestamps, and polling timestamps.
- Do not mark a job permanently closed merely because it was absent from one
  poll.
- Never overwrite an original application URL with a redirect destination;
  retain both the original and final URLs.
- Keep implementation and configuration composable and replaceable.

## Testing and completion

- Every new module and behaviour must have automated tests.
- Run the full test suite with `pytest` before finishing a task.
- Report created and changed files, commands run, and test results.
- Do not weaken or delete a valid test merely to make the suite pass.
- If a material architectural decision changes, update `masterplan.md` and keep
  `AGENTS.md` consistent with it.

## Strict Operational Boundary (Execution-Only Mode)

Whenever the user asks to run `harvest`, `poll`, `search`, check registry status,
inspect Excel output, or troubleshoot a run, OpenCode and any coding agent are
in **EXECUTION-ONLY MODE**.

In Execution-Only Mode:

- Do **NOT** create, edit, or patch any file in `src/`, `tests/`, `config/`,
  `README.md`, `VALIDATION_REPORT.md`, `AGENTS.md`,
  `.opencode/skills/job-discovery/SKILL.md`, or `masterplan.md` — even if a run
  returns 0 jobs, encounters an upstream HTTP error, or hits a limitation.
- If a bug or missing feature is spotted during an operational run, finish
  reporting the exact measured output honestly and ask the user whether to start
  a separate development task.

## Definition of done

A task is complete only when:

1. The implementation matches the relevant sections of `masterplan.md`.
2. V1 scope and the hard constraints above have not been violated.
3. New functionality has tests.
4. `pytest` passes.
5. The final report lists the files created or changed and the test outcome.
