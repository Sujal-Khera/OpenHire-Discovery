# OpenHire Discovery
## Master Project Specification and Technical Architecture

**Version:** 1.1  
**Status:** Revised architecture, pending feasibility validation  
**Project type:** Local-first job discovery agent  
**Primary language:** Python  
**Agent interface:** OpenCode Skill  
**Primary database:** SQLite  
**Primary export:** Excel  
**Core philosophy:** Discover company boards first. Poll their public job inventories second.

---

# 1. Project Overview

## 1.1 What is OpenHire Discovery?

OpenHire Discovery is a job discovery engine designed to find previously unknown companies hiring for user-specified roles.

It does not require a predefined list of companies.

Instead, it discovers publicly accessible company job boards across supported Applicant Tracking Systems (ATS), stores their identifiers, and periodically retrieves their published vacancies.

The system then:

1. Identifies relevant job opportunities.
2. Extracts their descriptions.
3. Captures the direct job-posting URL.
4. Captures the actual application URL when available.
5. Checks the availability of the vacancy and its application destination.
6. Stores the results in SQLite.
7. Exports the results into an Excel workbook.

The primary target is the startup and smaller-company hiring ecosystem, including employers that are not particularly visible through conventional job-search platforms.

## 1.2 The problem

Conventional job discovery depends heavily on knowing which companies to search.

A candidate usually needs to:

- Identify potential employers.
- Find their career pages.
- Search through vacancies.
- Check whether the role is relevant.
- Open individual job descriptions.
- Locate the application form.
- Repeat the process for hundreds of employers.

This approach misses companies that the candidate does not already know.

OpenHire reverses this process.

**Traditional approach:**

Company list → Career pages → Job search → Application.

**OpenHire approach:**

ATS board discovery → Company registry → Job inventory polling → Relevance filtering → Application URL extraction → Excel.

## 1.3 Most important architectural change

The previous architecture relied on search engines as the primary discovery mechanism.

Version 1.1 changes that.

Search engines are now supplementary sources.

The primary discovery mechanism is a combination of:

1. Common Crawl URL indexes.
2. Internet Archive Wayback CDX.
3. Public GitHub ATS board lists.
4. Low-volume search-engine discovery.

These sources produce candidate company-board identifiers.

The system validates those identifiers against the live ATS platform before adding them to its active registry.

Once a board is registered, its public job inventory can be checked directly without searching the internet again for every vacancy.

## 1.4 Core product requirements

Every search must be able to produce:

- Company name.
- Company website, when identifiable.
- ATS platform.
- Job title.
- Job description.
- Job location.
- Employment type, when available.
- Relevant skills.
- Direct job-posting URL.
- Application URL or an explicit unresolved status.
- Job availability status.
- Discovery timestamp.
- Last verification timestamp.

The system must not invent missing fields.

---

# 2. Product Scope

## 2.1 V1 objectives

V1 must:

1. Harvest candidate ATS company-board identifiers.
2. Validate company boards against live public endpoints.
3. Store verified boards in SQLite.
4. Retrieve published jobs through ATS APIs.
5. Poll existing boards periodically.
6. Discover newly published jobs.
7. Identify jobs matching user-defined roles and skills.
8. Extract descriptions and URLs.
9. Distinguish posting URLs from application URLs.
10. Check link availability using HTTP requests.
11. Store job history and search-run information.
12. Export an Excel workbook.
13. Run through an OpenCode skill.

## 2.2 V1 non-goals

Do not build these initially:

- Workday integration.
- Automatic application submission.
- Candidate account creation.
- Login automation.
- CAPTCHA bypass.
- A web dashboard.
- A distributed crawler.
- Cloud infrastructure.
- A complex AI agent that independently browses every job.
- A large microservice architecture.
- Playwright-based Apply-button clicking for supported ATS platforms.

## 2.3 V1 ATS priorities

| Priority | ATS | V1 status |
|---|---|---|
| 1 | Lever | Implement |
| 2 | Greenhouse | Implement |
| 3 | Ashby | Implement |
| 4 | SmartRecruiters | Later |
| 5 | Workable | Later |
| 6 | Recruitee | Later |
| 7 | Workday | Deferred |

The first three platforms are the implementation target.

Additional platforms must be added through the common adapter interface.

Their endpoints and public accessibility must be validated before integration.

---

# 3. Revised System Architecture

## 3.1 High-level architecture

```text
                       USER
                         |
                         v
                  OPENCODE SKILL
                         |
                         v
                  SEARCH PROFILE
                         |
                         v
                OPENHIRE ORCHESTRATOR
                         |
          +--------------+--------------+
          |              |              |
          v              v              v
      COMMON         WAYBACK          GITHUB
      CRAWL            CDX           SOURCES
          |              |              |
          +--------------+--------------+
                         |
                         v
                 CANDIDATE SLUGS
                         |
                         v
                 NORMALIZATION
                         |
                         v
                 LIVE VALIDATION
                         |
                         v
                COMPANY BOARD REGISTRY
                         |
                         v
                ATS ADAPTER MANAGER
                         |
              +----------+----------+
              |          |          |
              v          v          v
            LEVER    GREENHOUSE    ASHBY
              |          |          |
              +----------+----------+
                         |
                         v
                 JOB INVENTORY
                         |
                         v
                 NORMALIZATION
                         |
                         v
                 RELEVANCE FILTER
                         |
                         v
                APPLICATION URL
                  EXTRACTION
                         |
                         v
                 HTTP VERIFICATION
                         |
                         v
                    SQLITE
                         |
                         v
                  EXCEL EXPORT
                         |
                         v
                    OUTPUT
```

Low-volume search-engine discovery runs independently as a supplementary source and feeds additional candidate slugs into the same normalization pipeline.

## 3.2 Architectural principles

**Principle 1: Harvest first, poll later.**

Discover company boards independently of individual job searches.

**Principle 2: API-first extraction.**

Use structured ATS endpoints wherever publicly available.

**Principle 3: Search is supplementary.**

Do not make search-engine rankings the main determinant of which employers are discovered.

**Principle 4: Local-first operation.**

SQLite, Python and Excel are sufficient for V1.

**Principle 5: No unnecessary browser automation.**

Playwright is not part of the primary V1 extraction path.

**Principle 6: Persistent discovery.**

Previously discovered company boards should be reused across searches.

**Principle 7: Incremental polling.**

Only process new or changed jobs whenever possible.

**Principle 8: Honest verification.**

A discovered URL is not automatically a verified application destination.

---

# 4. Board Discovery and Slug Harvesting

This is the most important subsystem in V1.

## 4.1 What is a company-board slug?

An ATS company board commonly has a public identifier embedded in its URL.

Examples:

Lever:

`https://jobs.lever.co/company-slug`

Greenhouse:

`https://boards.greenhouse.io/company-slug`

Ashby:

`https://jobs.ashbyhq.com/company-slug`

The final path component often identifies the company's job board.

The identifier may not always be the company's official name.

The system must preserve the original identifier and the URL from which it was obtained.

## 4.2 Discovery sources

### Source A: Common Crawl

Common Crawl provides public URL indexes containing URLs collected from web crawls.

Official references:

- https://index.commoncrawl.org/
- https://commoncrawl.org/url-index

Use the CDX URL index to identify candidate URLs matching supported ATS hostnames and URL patterns.

Target domains:

```text
jobs.lever.co
boards.greenhouse.io
job-boards.greenhouse.io
jobs.ashbyhq.com
```

The harvesting process should:

1. Identify available crawl collections.
2. Select the required index collections.
3. Query supported ATS URL patterns.
4. Retrieve matching URL records.
5. Extract candidate board identifiers.
6. Deduplicate the identifiers.
7. Store their crawl provenance.
8. Validate the candidates against current public ATS endpoints.

Common Crawl should be treated as a historical and periodically refreshed source.

Important limitations:

- It does not index every ATS board.
- A URL may be several months old.
- A URL may represent an individual job rather than a company board.
- Wildcard queries can return large datasets.
- Query limits and pagination must be respected.
- Bulk harvesting may require a more suitable index-processing approach.

Do not assume that one wildcard request will return every company board.

For large-scale extraction, evaluate Common Crawl's columnar URL Index and its available analytical access methods.

Do not overload its public index servers.

### Source B: Internet Archive Wayback CDX

Official reference:

https://github.com/internetarchive/wayback/blob/master/wayback-cdx-server/README.md

Use the Wayback CDX endpoint to retrieve historically captured ATS URLs.

Target patterns:

```text
jobs.lever.co/*
boards.greenhouse.io/*
job-boards.greenhouse.io/*
jobs.ashbyhq.com/*
```

The process should:

1. Query historical URL records.
2. Extract candidate board identifiers.
3. Collapse duplicate snapshots.
4. Record the most recent capture timestamp.
5. Merge results with Common Crawl candidates.
6. Validate candidates against live ATS endpoints.

Wayback is useful for recovering historical company boards that may not appear in recent search results.

However:

- Historical presence does not establish that a board is still active.
- A company may have changed its ATS.
- A board may have been removed.
- A captured page may have been an individual vacancy.
- CDX results can be large and require pagination.

A Wayback result must never be marked as an active company board without live validation.

### Source C: Public GitHub slug lists

GitHub repositories may contain:

- ATS board identifiers.
- Public career-page URLs.
- Job-board datasets.
- Lists of companies using particular ATS platforms.
- Existing public ATS integration references.

Use GitHub as a supplementary seed source.

Each imported dataset must retain:

- Repository URL.
- Repository name.
- Collection date.
- License information, if available.
- Original record.
- Extracted board identifier.

Do not automatically trust a GitHub list.

Repositories may be:

- Outdated.
- Incomplete.
- Incorrect.
- Unmaintained.
- Subject to incompatible licenses.

Every candidate must go through live validation.

Never copy a dataset into the project without considering its license.

### Source D: Search engines

Search remains useful, but it is no longer the primary discovery mechanism.

Its purpose is to find:

- Recently launched startups.
- New company boards.
- Companies not present in historical archives.
- Recently indexed career pages.

Use low-volume targeted queries.

Example:

```text
site:jobs.lever.co "Backend Developer Intern" India

site:boards.greenhouse.io Python Developer India

site:jobs.ashbyhq.com Backend Engineer India
```

Use search queries periodically rather than for every job polling run.

The search-provider adapter must be replaceable.

Do not rely on automated Google or Bing HTML scraping as an unrestricted free service.

## 4.3 Candidate board normalization

All four sources should feed the same normalization function.

Example:

```python
{
    "ats_platform": "lever",
    "board_identifier": "example-company",
    "candidate_url": "https://jobs.lever.co/example-company",
    "discovery_source": "common_crawl",
    "source_timestamp": None,
    "discovered_at": None
}
```

The normalizer should:

- Parse the hostname.
- Identify the ATS.
- Remove irrelevant URL parameters.
- Separate board paths from individual job paths.
- Preserve regional ATS variations.
- Extract a candidate board identifier.
- Reject malformed paths.
- Record source provenance.

Do not infer a company identifier from an arbitrary final URL segment without checking its URL structure.

## 4.4 Candidate classification

Classify each discovered URL as:

1. Company board candidate.
2. Individual job posting.
3. Careers landing page.
4. Unsupported ATS page.
5. Invalid URL.

Individual postings may reveal a company board identifier and should be used to discover that board.

They should not automatically be inserted as company-board records.

---

# 5. Live Board Validation

A harvested slug is only a candidate.

It becomes an active board record after successful validation.

## 5.1 Validation workflow

For each candidate:

1. Identify its ATS platform.
2. Construct the documented public board request.
3. Make an HTTP request.
4. Check the response status.
5. Validate the response format.
6. Confirm that the response represents a job board.
7. Extract the company name where possible.
8. Record the number of published jobs.
9. Save the board if validation succeeds.

## 5.2 Board status

Use these statuses:

| Status | Meaning |
|---|---|
| active | Public job inventory successfully retrieved |
| empty | Valid board, currently no published jobs |
| temporarily_unavailable | Server or network failure |
| rate_limited | Provider returned a rate-limit response |
| invalid | Identifier does not resolve to a valid board |
| unsupported | Platform or response format not supported |
| pending_validation | Candidate has not yet been checked |

A valid empty board must not be treated as an invalid board.

## 5.3 Validation frequency

New candidates should be validated immediately.

Existing boards should be revalidated according to their last successful poll.

A board that temporarily fails must not be permanently deleted.

---

# 6. ATS API Polling Engine

Once company boards are discovered and validated, the system should retrieve their job inventories directly.

This is the core recurring operation.

## 6.1 Lever adapter

Public API documentation:

https://github.com/Lever/postings-api

Typical public endpoint:

```text
GET https://api.lever.co/v0/postings/{site}?mode=json
```

The adapter should extract:

- Posting ID.
- Company/site identifier.
- Job title.
- Location.
- Description.
- Description in plain text.
- Employment information where available.
- Workplace type.
- Hosted job URL.
- Application URL.
- Additional job information.

Important fields include:

- `id`
- `text`
- `categories`
- `description`
- `descriptionPlain`
- `hostedUrl`
- `applyUrl`
- `workplaceType`

Lever explicitly exposes `hostedUrl` and `applyUrl` in its public postings data.

The adapter should retain both separately.

The API supports individual company boards, not a global search across all Lever customers.

Therefore, board harvesting is essential.

## 6.2 Greenhouse adapter

Official documentation:

https://docs.greenhouse.io/job-board

Typical public endpoint:

```text
GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true
```

The adapter should extract:

- Job ID.
- Internal job ID.
- Title.
- Location.
- Department.
- Office.
- Updated timestamp.
- Job description.
- Absolute posting URL.

Important fields:

- `id`
- `title`
- `location`
- `absolute_url`
- `content`
- `departments`
- `offices`

The `content=true` parameter exposes additional job information and descriptions.

Greenhouse requires special treatment for application links.

Its `absolute_url` is the direct job-posting URL. For a Greenhouse-hosted job board, the hosted posting page can itself contain the application form.

Therefore:

- Store `absolute_url` as the job-posting URL.
- Store the same URL as the application destination only when the hosted page is confirmed to contain the application form.
- Classify the destination as `same_page_application`.
- Do not invent a separate application URL.

Greenhouse also supports custom career pages, so an individual employer's actual posting URL may differ.

## 6.3 Ashby adapter

Official documentation:

https://developers.ashbyhq.com/docs/public-job-posting-api

Typical public endpoint:

```text
GET https://api.ashbyhq.com/posting-api/job-board/{JOB_BOARD_NAME}
```

The adapter should extract:

- Job title.
- Description.
- Description HTML.
- Description plain text.
- Primary location.
- Secondary locations.
- Department.
- Team.
- Workplace type.
- Employment type.
- Published timestamp.
- Job URL.
- Application URL.
- Listing status.

Important fields:

- `title`
- `descriptionHtml`
- `descriptionPlain`
- `location`
- `secondaryLocations`
- `employmentType`
- `publishedAt`
- `jobUrl`
- `applyUrl`
- `isListed`

Ashby explicitly provides both `jobUrl` and `applyUrl`.

Preserve these fields separately.

The adapter must respect the actual response schema and handle missing optional fields.

## 6.4 Future adapters

SmartRecruiters, Workable and Recruitee are the next candidates.

Potential documented or publicly exposed interfaces include:

- SmartRecruiters public postings API.
- Workable published-jobs widget/API.
- Recruitee careers offers endpoint.

These must be validated individually.

Workable's official integration documentation describes an API requiring an API token for its authenticated SPI endpoint. Do not assume every Workable endpoint is publicly accessible without credentials.

The exact public access method must be established through live testing.

Do not implement all future platforms in V1.

## 6.5 Common adapter contract

All adapters must expose the same interface.

```python
class BaseATSAdapter:

    def identify_board(self, candidate):
        pass

    def validate_board(self, board):
        pass

    def fetch_jobs(self, board):
        pass

    def normalize_job(self, raw_job):
        pass

    def extract_application_url(self, raw_job):
        pass
```

Optional methods:

```python
def fetch_job_details(self, job_id):
    pass

def get_board_metadata(self, board):
    pass

def check_board_health(self, board):
    pass
```

The orchestrator should not need to know the internal response format of individual ATS platforms.

---

# 7. Recurring Polling and Incremental Discovery

## 7.1 Core principle

Do not rediscover companies during every job search.

Harvest candidate boards periodically, validate them, and maintain a persistent registry.

The recurring polling engine should operate against that registry.

## 7.2 Polling workflow

```text
Existing company boards
         |
         v
Select boards due for polling
         |
         v
Fetch public job inventory
         |
         v
Normalize job records
         |
         v
Compare against SQLite
         |
     +---+---+
     |       |
     v       v
   New     Existing
    job       job
     |         |
     v         v
   Insert    Update
     |         |
     +----+----+
          |
          v
     Mark last seen
          |
          v
    Match user profiles
          |
          v
    Export new results
```

## 7.3 Incremental job detection

Primary identity:

```text
ATS platform + board identifier + external job ID
```

When an existing job is found:

- Update its description if changed.
- Update its location if changed.
- Update its posting URL if changed.
- Update its application URL if changed.
- Update its last-seen timestamp.
- Preserve its original discovery timestamp.

When a job disappears from the inventory:

- Do not immediately mark it closed.
- Record that it was not observed.
- Recheck on the next polling cycle.
- Mark it potentially unavailable only after appropriate validation.

Because V1 is limited to three tables, the unobserved counter for a job is
stored inside that job's existing `raw_data_json` under the reserved
`_openhire_poll` key (for example `missed_polls`, `last_unobserved_at` and
`first_unobserved_at`). This keeps the original ATS payload and the observation
state together without introducing a fourth table. A single missed poll never
changes `job_status` or marks the vacancy closed.

## 7.4 Polling frequency

Polling frequency must be configurable.

Suggested starting policy:

| Board state | Suggested interval |
|---|---|
| Recently active | Every 6–12 hours |
| Normal active board | Every 24 hours |
| Empty board | Every 48–72 hours |
| Repeatedly unavailable | Exponential backoff |
| Newly discovered board | Immediate initial poll |

These are initial operating policies, not ATS guarantees.

Actual frequency must be adjusted based on provider restrictions, response behavior, and measured job freshness.

## 7.5 Asynchronous polling

Use `httpx` with asynchronous requests.

Recommended features:

- Shared HTTP client.
- Connection pooling.
- Per-domain concurrency limits.
- Bounded task queues.
- Request timeouts.
- Exponential backoff.
- Retry handling.
- HTTP 429 handling.
- Caching.
- Structured logging.

Do not fire thousands of simultaneous requests.

A pool of 2,000–5,000 board identifiers does not imply that all can be polled in a few minutes.

Execution time depends on:

- Number of active boards.
- Response latency.
- API rate limits.
- Connection failures.
- Retry frequency.
- Job inventory size.
- Local network conditions.

The system must measure actual throughput.

It must not promise discovery of every new vacancy.

## 7.6 Search and harvesting refresh

Historical sources should be refreshed periodically.

Suggested policy:

- Common Crawl: process newly available crawl collections.
- Wayback: periodically search for new captures.
- GitHub: check configured repositories for changes.
- Search engines: run a small supplementary discovery batch weekly.

Store the last successful harvesting timestamp for each source.

Do not repeatedly process every historical snapshot when only new data is needed.

---

# 8. Relevance Matching

## 8.1 User search profiles

A search profile should be stored independently of discovered jobs.

Example:

```json
{
  "role": "Backend Developer Intern",
  "alternative_titles": [
    "Backend Engineering Intern",
    "Python Developer Intern",
    "Junior Backend Engineer"
  ],
  "locations": [
    "India",
    "Bengaluru",
    "Chennai",
    "Remote"
  ],
  "skills": [
    "Python",
    "FastAPI",
    "SQL",
    "REST APIs"
  ],
  "employment_types": [
    "Internship",
    "Full-time"
  ]
}
```

This is an illustrative search profile.

## 8.2 Matching process

Use three stages.

**Stage 1: Basic filtering**

- Employment type.
- Location.
- Excluded keywords.
- Clearly unrelated role categories.

**Stage 2: Relevance matching**

Evaluate:

- Title similarity.
- Technical skills.
- Job responsibilities.
- Required experience.
- Description semantics.

**Stage 3: Classification**

Classify jobs as:

- Strong match.
- Possible match.
- Weak match.
- Not relevant.

Store the reason for each classification.

## 8.3 Avoid unnecessary AI dependencies

V1 should use deterministic matching first.

An optional local or remote LLM may be introduced later for ambiguous job descriptions.

The system must remain usable without a paid AI API.

---

# 9. Application URL Extraction and Verification

## 9.1 Remove browser-based Apply clicking from V1

V1 must not use Playwright to click every Apply button.

The initial supported ATS platforms expose structured information that can usually provide the required destinations.

Use:

- Lever: `applyUrl`.
- Ashby: `applyUrl`.
- Greenhouse: `absolute_url`, with same-page application classification where appropriate.

This avoids unnecessary browser sessions and reduces complexity.

## 9.2 Common application-link model

Each job should store:

```json
{
  "job_posting_url": "...",
  "application_url": "...",
  "application_status": "verified",
  "application_url_type": "direct",
  "verification_method": "httpx",
  "verified_at": "..."
}
```

Possible URL types:

- direct
- same_page
- external
- unresolved

## 9.3 HTTP verification

Use `httpx` for initial checks.

The verifier should:

1. Send an HTTP request.
2. Follow ordinary redirects where appropriate.
3. Capture the final URL.
4. Record the HTTP status.
5. Detect login redirects where possible.
6. Identify obvious closed or unavailable pages.
7. Store the verification result.

A simple HTTP 200 response is not proof that the application is usable.

For example:

- A login page may return 200.
- A generic careers page may return 200.
- A closed job page may return 200.
- A JavaScript application may return 200 without rendering its form.

Therefore, use the following statuses:

| Status | Meaning |
|---|---|
| verified | Destination responds and is consistent with the expected application destination |
| same_page_application | Application is hosted on the job page |
| login_required | Authentication is required |
| external_portal | Application destination belongs to another provider |
| closed | Vacancy is confirmed closed |
| unavailable | Destination is confirmed unavailable |
| rate_limited | Verification was restricted |
| inconclusive | HTTP check cannot establish usability |
| unresolved | No reliable application URL was found |

## 9.4 Preserve the original URL

Never overwrite the original application URL with a redirect destination.

Store:

- Original URL.
- Final URL.
- Verification status.
- HTTP status.
- Verification timestamp.

This is important because redirects may change over time.

## 9.5 Future fallback

Playwright may be introduced later for:

- ATS platforms without structured application URLs.
- Custom career portals.
- JavaScript-rendered application forms.
- Non-API job websites.

It is a fallback subsystem, not a core V1 dependency.

---

# 10. V1 Database Architecture

Reduce the database to exactly three core tables.

Do not introduce a normalized nine-table schema during prototyping.

## 10.1 Table 1: company_boards

This table stores the persistent company-board registry.

```sql
CREATE TABLE company_boards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    ats_platform TEXT NOT NULL,
    board_identifier TEXT NOT NULL,
    board_url TEXT NOT NULL,

    company_name TEXT,
    company_website TEXT,

    discovery_source TEXT,
    source_url TEXT,
    source_timestamp TEXT,

    board_status TEXT DEFAULT 'pending_validation',

    first_discovered_at TEXT,
    last_validated_at TEXT,
    last_polled_at TEXT,
    next_poll_at TEXT,

    consecutive_failures INTEGER DEFAULT 0,

    metadata_json TEXT,

    UNIQUE (ats_platform, board_identifier)
);
```

Responsibilities:

- Store candidate and verified boards.
- Prevent duplicate board identifiers.
- Retain discovery provenance.
- Track board validation.
- Track polling schedules.
- Store optional metadata.

## 10.2 Table 2: jobs

This table stores normalized job vacancies.

```sql
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    company_board_id INTEGER NOT NULL,

    external_job_id TEXT,
    job_title TEXT NOT NULL,
    normalized_title TEXT,

    description TEXT,
    summary TEXT,

    locations_json TEXT,
    skills_json TEXT,

    employment_type TEXT,
    experience_level TEXT,
    work_mode TEXT,

    job_posting_url TEXT,
    application_url TEXT,

    application_status TEXT DEFAULT 'unresolved',
    verification_status TEXT DEFAULT 'unverified',

    http_status INTEGER,
    final_application_url TEXT,

    match_score REAL,
    match_category TEXT,
    match_reason TEXT,

    job_status TEXT DEFAULT 'unknown',

    date_posted TEXT,
    first_discovered_at TEXT,
    last_seen_at TEXT,
    last_verified_at TEXT,

    extraction_method TEXT,
    raw_data_json TEXT,

    FOREIGN KEY (company_board_id)
        REFERENCES company_boards(id),

    UNIQUE (company_board_id, external_job_id)
);
```

Important implementation notes:

- `locations_json` stores multiple locations.
- `skills_json` stores extracted skills.
- `raw_data_json` preserves the original ATS response when useful.
- `raw_data_json` also stores the reserved `_openhire_poll` object used to track
  disappeared-job observation counters without adding a table.
- The normalized fields remain the source for matching and export.
- If an ATS does not provide an external job ID, use a carefully constructed fallback identity.

## 10.3 Table 3: search_runs

This table stores execution and discovery history.

```sql
CREATE TABLE search_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    search_type TEXT NOT NULL,
    search_profile_json TEXT,

    discovery_source TEXT,
    ats_platform TEXT,

    started_at TEXT,
    completed_at TEXT,

    candidate_boards_found INTEGER DEFAULT 0,
    boards_validated INTEGER DEFAULT 0,
    boards_polled INTEGER DEFAULT 0,

    jobs_retrieved INTEGER DEFAULT 0,
    new_jobs_found INTEGER DEFAULT 0,
    relevant_jobs_found INTEGER DEFAULT 0,

    application_links_verified INTEGER DEFAULT 0,
    unresolved_links INTEGER DEFAULT 0,

    failed_requests INTEGER DEFAULT 0,

    status TEXT,
    summary_json TEXT,
    error_summary TEXT
);
```

This table provides execution traceability.

## 10.4 Why only three tables?

The first version needs to demonstrate:

- Company-board discovery.
- Job retrieval.
- Deduplication.
- Incremental updates.
- Relevance filtering.
- Excel export.

Three tables are sufficient.

Separate tables for locations, skills, URLs, discovery sources and errors can be introduced later if query complexity or data volume justifies them.

Do not optimize the schema for a hypothetical future system.

---

# 11. Excel Export

Use `openpyxl`.

The database remains the source of truth.

Excel is generated from the current database and search profile.

## 11.1 Worksheet: Relevant Jobs

Columns:

1. Company Name
2. Company Website
3. ATS Platform
4. Job Title
5. Job Location
6. Work Mode
7. Employment Type
8. Job Summary
9. Full Job Description
10. Required Skills
11. Job Posting URL
12. Application URL
13. Application Link Status
14. Job Status
15. Date Posted
16. Date Discovered
17. Last Verified
18. Match Score
19. Match Category
20. Match Reason

Both URLs must be clickable.

Do not hide unresolved application links.

## 11.2 Worksheet: Companies Discovered

Columns:

- Company Name.
- Official Website.
- ATS Platform.
- Board Identifier.
- Board URL.
- Discovery Source.
- First Discovered.
- Last Validated.
- Last Polled.
- Board Status.
- Relevant Job Count.

## 11.3 Worksheet: Search Log

Columns:

- Run ID.
- Search Type.
- Search Profile.
- Discovery Source.
- ATS Platform.
- Candidate Boards.
- Validated Boards.
- Boards Polled.
- Jobs Retrieved.
- New Jobs.
- Relevant Jobs.
- Execution Duration.
- Status.

## 11.4 Worksheet: Extraction Issues

Columns:

- Company.
- ATS Platform.
- Job Title.
- Job Posting URL.
- Failure Stage.
- Error Type.
- Error Description.
- Verification Status.

## 11.5 Workbook behavior

The workbook must:

- Have filters.
- Freeze header rows.
- Use readable widths.
- Wrap descriptions.
- Format dates.
- Use clickable URLs.
- Show application status.
- Preserve original titles.
- Avoid duplicate jobs.
- Include unresolved records where relevant.

Suggested filename:

```text
OpenHire_Backend_Intern_India_YYYY-MM-DD.xlsx
```

---

# 12. Revised V1 Project Structure

Keep the project small.

```text
openhire-discovery/
│
├── SPEC.md
├── AGENTS.md
├── README.md
├── pyproject.toml
├── .env.example
│
├── .opencode/
│   └── skills/
│       └── job-discovery/
│           └── SKILL.md
│
├── config/
│   ├── ats_platforms.yaml
│   └── settings.yaml
│
├── src/
│   └── openhire/
│       │
│       ├── main.py
│       ├── cli.py
│       ├── orchestrator.py
│       │
│       ├── discovery.py
│       ├── harvesting.py
│       ├── board_validator.py
│       ├── polling.py
│       │
│       ├── ats/
│       │   ├── base.py
│       │   ├── lever.py
│       │   ├── greenhouse.py
│       │   └── ashby.py
│       │
│       ├── matching.py
│       ├── application_links.py
│       ├── database.py
│       ├── excel_exporter.py
│       └── models.py
│
├── tests/
│   ├── test_harvesting.py
│   ├── test_board_validation.py
│   ├── test_polling.py
│   ├── test_ats_adapters.py
│   ├── test_matching.py
│   ├── test_application_links.py
│   └── test_export.py
│
├── data/
│   └── openhire.db
│
├── output/
│
└── logs/
```

Do not split every function into a separate file.

The above is a proposed organization, not a requirement to create empty modules before they are needed.

---

# 13. Technical Stack

| Component | Technology |
|---|---|
| Programming language | Python |
| HTTP requests | httpx |
| Asynchronous execution | asyncio |
| HTML parsing | BeautifulSoup |
| Data validation | Pydantic |
| Database | SQLite |
| Excel | openpyxl |
| Configuration | YAML |
| Testing | pytest |
| Agent interface | OpenCode Skill |
| Optional browser fallback | Playwright |
| Optional semantic matching | Local or external LLM |

V1 should not require:

- Redis.
- Celery.
- PostgreSQL.
- Docker.
- Kubernetes.
- A hosted backend.
- A paid AI API.

---

# 14. Scheduling and Execution Modes

The application should support three modes.

## Mode A: Initial Harvest

Purpose: Populate the company-board registry.

Operations:

1. Query Common Crawl.
2. Query Wayback.
3. Import configured GitHub lists.
4. Normalize candidate URLs.
5. Deduplicate candidates.
6. Validate live boards.
7. Save valid boards.

This is the initial setup operation.

It should not run from scratch on every user search.

## Mode B: Refresh Discovery

Purpose: Find additional companies.

Operations:

1. Process newly available Common Crawl collections.
2. Check new Wayback captures.
3. Check configured GitHub repositories.
4. Run supplementary search queries.
5. Validate newly discovered boards.
6. Update the registry.

Suggested initial schedule: weekly, configurable.

## Mode C: Poll Jobs

Purpose: Find new vacancies.

Operations:

1. Select boards due for polling.
2. Retrieve job inventories.
3. Normalize jobs.
4. Detect new and updated records.
5. Match jobs against active search profiles.
6. Verify application URLs.
7. Update SQLite.
8. Export new results.

Suggested initial schedule: every 12–24 hours, subject to measured performance and source restrictions.

---

# 15. Free-First Operating Model

The project should avoid mandatory paid subscriptions.

## 15.1 Free components

- Python.
- SQLite.
- httpx.
- BeautifulSoup.
- openpyxl.
- Playwright, if later needed.
- Common Crawl public indexes.
- Wayback CDX.
- Public GitHub repositories.
- Public ATS endpoints where available.

## 15.2 Important distinction

Free access does not mean unlimited access.

The system must respect:

- API terms.
- Query limits.
- Rate limits.
- Crawl-index server policies.
- Repository licenses.
- ATS usage restrictions.

Do not claim that polling thousands of boards will always be free, unrestricted or complete.

## 15.3 No mandatory search provider

The system should remain functional through its existing board registry even if supplementary search is unavailable.

This is one of the principal advantages of the new architecture.

---

# 16. Error Handling

The system must handle failures independently.

| Failure | Required behavior |
|---|---|
| Common Crawl unavailable | Continue with other discovery sources |
| Wayback unavailable | Continue with existing registry |
| GitHub repository unavailable | Skip source and log failure |
| Search provider blocked | Continue without search discovery |
| Invalid board slug | Mark invalid |
| Empty board | Retain as valid |
| ATS rate limit | Back off |
| Temporary server failure | Retry within configured limits |
| Missing description | Preserve record with missing-data status |
| Missing application URL | Mark unresolved |
| Failed URL check | Classify, do not fabricate |
| Excel export failure | Preserve database and report failure |

## 16.1 Retry strategy

Use:

- Bounded retries.
- Exponential backoff.
- Randomized jitter.
- Per-host concurrency limits.
- Request timeouts.
- Structured logs.

Repeatedly failing boards should be moved to a lower polling priority.

## 16.2 Resume behavior

The application must resume from stored state.

If a harvesting run is interrupted, previously processed candidates must not need to be downloaded and normalized again unnecessarily.

If polling is interrupted, completed board results should remain committed.

---

# 17. Testing and Feasibility Validation

Do not build the entire system before testing the new discovery strategy.

## 17.1 Prototype 1: Common Crawl

Test:

- Whether the index exposes relevant ATS URL patterns.
- Whether board-level URLs can be extracted.
- How many unique candidates are found.
- How much duplication exists.
- How old the discovered URLs are.
- How long harvesting takes.
- Whether queries can be paginated or processed efficiently.

## 17.2 Prototype 2: Wayback

Test:

- Historical board discovery.
- Snapshot timestamps.
- Duplicate records.
- Board identifier extraction.
- Live validation success.

## 17.3 Prototype 3: GitHub

Test:

- Available public datasets.
- Number of unique identifiers.
- Repository freshness.
- License suitability.
- Live board validation.

## 17.4 Prototype 4: ATS polling

Use a sample of validated boards.

Test:

- Lever inventory retrieval.
- Greenhouse inventory retrieval.
- Ashby inventory retrieval.
- Description completeness.
- Application URL availability.
- Response latency.
- Error rates.

## 17.5 Prototype 5: Incremental detection

Run the same board poll twice.

Verify:

- Existing jobs are not duplicated.
- Changed jobs are updated.
- New jobs are inserted.
- Missing jobs are not immediately marked closed.
- Search history is retained.

## 17.6 Prototype 6: Excel

Generate a workbook and manually inspect:

- Company names.
- Job titles.
- Full descriptions.
- Job posting URLs.
- Application URLs.
- Verification status.

---

# 18. V1 Acceptance Criteria

The following are proposed engineering targets, not existing measured results.

## Board discovery

- Harvest candidates from at least two independent historical sources.
- Successfully validate at least 10 unique boards across the supported ATS platforms.
- Preserve discovery provenance.
- Deduplicate identical board identifiers.
- Distinguish active, empty and invalid boards.

## Job retrieval

- Successfully retrieve jobs from validated boards.
- Normalize at least 90% of accessible API records.
- Preserve full descriptions wherever the API exposes them.
- Capture direct posting URLs.
- Preserve source job identifiers.

## Application links

- Extract structured application URLs wherever provided.
- Correctly classify Greenhouse same-page application destinations.
- Verify URLs using HTTP checks.
- Distinguish unavailable, login-required, rate-limited and inconclusive results.
- Never invent application URLs.

## Matching

- Achieve at least 80% precision on a manually reviewed sample.
- Preserve match explanations.
- Support multiple title variations.

## Persistence

- Use exactly three core V1 tables.
- Avoid duplicate job records.
- Support repeat polling.
- Preserve first-discovered and last-seen timestamps.

## Export

- Generate the four required worksheets.
- Include clickable posting and application links.
- Preserve unresolved links and their statuses.
- Include full descriptions where available.

## Reliability

- A failed discovery source must not terminate the entire run.
- A failed ATS board must not stop other boards from being processed.
- Rate limits must trigger backoff.
- Interrupted operations must be recoverable.

---

# 19. Revised Implementation Roadmap

The previous implementation plan was unnecessarily large.

V1 should be built in five practical phases.

## Phase 1: Validate the discovery sources

Estimated effort: 2–3 days.

Build small standalone scripts to:

1. Query Common Crawl.
2. Query Wayback.
3. Import GitHub seed lists.
4. Normalize identifiers.
5. Count unique candidates.
6. Validate candidates against live boards.

Deliverable: A measured candidate-board dataset.

Exit condition: At least 10 unique active boards identified and validated, subject to actual source availability.

## Phase 2: Build the polling engine

Estimated effort: 2–3 days.

Implement:

- Three ATS adapters.
- Shared HTTP client.
- Async polling.
- Rate limiting.
- Job normalization.
- SQLite persistence.

Deliverable: A working local database containing jobs from discovered boards.

Exit condition: Repeat polling does not generate duplicate jobs.

## Phase 3: Matching and application links

Estimated effort: 1–2 days.

Implement:

- Search-profile matching.
- Title and skill filtering.
- Location filtering.
- Application URL extraction.
- HTTP verification.
- Application status classification.

Deliverable: Relevant job records with direct posting and application destinations.

## Phase 4: Excel export

Estimated effort: 1–2 days.

Implement:

- Relevant Jobs.
- Companies Discovered.
- Search Log.
- Extraction Issues.

Deliverable: A usable Excel workbook.

## Phase 5: OpenCode integration

Estimated effort: 1 day.

Implement:

- Skill instructions.
- Natural-language input parsing.
- Python application invocation.
- Execution summaries.
- Workbook output reporting.

Deliverable: A functioning OpenCode job-discovery skill.

These are development estimates, not guaranteed completion dates.

---

# 20. Future Enhancements

Only consider these after V1 is stable.

### Additional ATS platforms

- SmartRecruiters.
- Workable.
- Recruitee.
- Personio.
- Teamtailor.
- Breezy HR.
- BambooHR.
- Workday.

### Better discovery

- More historical archives.
- Company-domain enrichment.
- Additional public ATS registries.
- Search-provider rotation where permitted.
- Discovery-source quality scoring.

### Better job matching

- Local embedding models.
- Semantic job matching.
- Candidate-profile comparison.
- Better experience-level detection.
- Salary extraction.

### Better monitoring

- New-job alerts.
- Expired-job notifications.
- Changed-description tracking.
- Company hiring activity.
- Application URL change detection.

### Optional browser fallback

Introduce Playwright only when a supported requirement cannot be fulfilled through public structured data and ordinary HTTP requests.

---

# 21. OpenCode Skill Instructions

The skill is the interface, not the extraction engine.

It must:

1. Accept the user's natural-language request.
2. Convert it into a search profile.
3. Select relevant ATS platforms.
4. Invoke the Python application.
5. Display execution statistics.
6. Provide the Excel output.

The skill must support three operations:

- `harvest`: Discover and validate company boards.
- `poll`: Retrieve current jobs from registered boards.
- `search`: Match jobs against a user-defined profile and export results.

Suggested commands:

```bash
python -m openhire harvest
```

```bash
python -m openhire poll
```

```bash
python -m openhire search \
  --role "Backend Developer Intern" \
  --location "India" \
  --skills "Python,FastAPI,SQL"
```

The CLI must also support configurable ATS selection and output paths.

The actual implementation should expose these commands only after the corresponding modules are ready.

---

# 22. Mandatory Coding-Agent Instructions

This document is the authoritative project specification.

Every coding agent must:

1. Read `SPEC.md` before beginning any implementation task.
2. Understand that board harvesting is the primary discovery mechanism.
3. Never assume the user provides a company list.
4. Never make search engines the primary discovery backbone.
5. Use Common Crawl, Wayback and curated GitHub sources as candidate sources.
6. Validate all harvested identifiers against live ATS endpoints.
7. Preserve source provenance.
8. Use API-first extraction.
9. Implement Lever, Greenhouse and Ashby for V1.
10. Keep Workday out of V1.
11. Avoid Playwright-based application clicking in V1.
12. Use HTTP-based application URL verification.
13. Distinguish job URLs from application URLs.
14. Use exactly three core database tables in V1.
15. Store locations and skills as JSON arrays initially.
16. Keep ATS adapters independent.
17. Implement bounded concurrency and rate limiting.
18. Preserve existing job records during incremental updates.
19. Never fabricate missing fields.
20. Do not claim exhaustive company or vacancy discovery.
21. Do not add mandatory paid services.
22. Write tests for all new functionality.
23. Update the specification when a material architectural decision changes.

Do not expand V1 scope without a clear technical reason.

If an implementation detail is uncertain, build a small validation experiment before committing to an architectural assumption.

---

# 23. Final Architecture Decision

The approved V1 architecture is:

**A local-first Python application that harvests candidate ATS company-board identifiers from Common Crawl, Wayback and public GitHub datasets, supplements discovery with occasional search-engine queries, validates discovered boards against public ATS endpoints, and asynchronously polls their job inventories.**

It uses:

- Common Crawl for historical URL discovery.
- Wayback for historical board recovery.
- GitHub for supplementary seed datasets.
- Search engines for occasional new-board discovery.
- Lever, Greenhouse and Ashby APIs for job retrieval.
- httpx for application URL verification.
- SQLite with three core tables for persistence.
- openpyxl for Excel generation.
- OpenCode Skill for user interaction.

The V1 system does not depend on browser-based clicking or a paid search provider.

The primary development objective is not to build a sophisticated crawler.

It is to build a reliable pipeline that continuously converts previously unknown company-board identifiers into relevant, actionable job opportunities.

---

# 24. Validation Register

The following assumptions must be experimentally validated.

| ID | Question | Evidence required |
|---|---|---|
| V01 | How many Lever boards can Common Crawl reveal? | Unique candidate count |
| V02 | How many Greenhouse boards can Common Crawl reveal? | Unique candidate count |
| V03 | How many Ashby boards can Common Crawl reveal? | Unique candidate count |
| V04 | How many additional boards does Wayback reveal? | Deduplicated source comparison |
| V05 | How useful are public GitHub slug lists? | License and validation report |
| V06 | What percentage of harvested slugs are active? | Live validation results |
| V07 | How quickly can validated boards be polled? | Actual benchmark |
| V08 | What percentage of jobs contain full descriptions? | ATS extraction sample |
| V09 | How reliable are structured application URLs? | Manual comparison |
| V10 | How well does matching work? | Manually reviewed sample |
| V11 | Which additional ATS provides the best discovery value? | Validated board yield |
| V12 | What polling frequency is sustainable? | Rate-limit and latency measurements |

No item should be marked complete based on an assumption.

Record the experiment, date, sample size, results and limitations.

---

**End of OpenHire Discovery Master Specification.**

**Version 1.1: Board-harvesting-first architecture.**

**V1 implementation priority: Discover boards, poll jobs, resolve URLs, export results.**