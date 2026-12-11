# OpenHire Apply — Master Reference & Feasibility Specification

> **Document Status:** Authoritative V1 Reference Spec  
> **Companion To:** OpenHire Discovery (`data/openhire.db` & `data/applied_jobs.txt`)  
> **Core Goal:** Local-first, `$0` Playwright automation engine capable of safely inspecting, dry-run filling, and auto-submitting job applications across **9 ATS platforms** (`keka`, `zohorecruit`, `greenhouse`, `ashby`, `lever`, `smartrecruiters`, `workable`, `rippling`, `recruitee`).

---

## 1. Executive Summary & Architectural Boundary

**OpenHire Apply** is a standalone companion package designed to turn verified, direct-apply leads from **OpenHire Discovery** into completed job applications—without compromising OpenHire Discovery's zero-Playwright, API-first architecture.

### Strict Separation of Concerns
1. **OpenHire Discovery stays untouched:** Zero Playwright or browser dependencies are added to `openhire`. Discovery's 3-table SQLite database (`data/openhire.db`) is opened in **read-only mode** (`?mode=ro`) by OpenHire Apply.
2. **Independent State Store:** OpenHire Apply owns its own SQLite database (`data/apply_state.db`) to track application queues, per-field fill audits, learned Q&A mappings, screenshots, and submission receipts.
3. **Closed-Loop Feedback:** Whenever OpenHire Apply confirms a live submission, it appends the canonical job URL to OpenHire Discovery's `data/applied_jobs.txt`. Future discovery searches automatically hide submitted roles.
4. **Safety-First Progression:** The engine is built to reach **full `auto-submit`**, but enforces hard code-level guards so development and testing (`inspect` and `dry-run` modes) can **never** accidentally submit a live application.

---

## 2. End-to-End System Architecture

```mermaid
flowchart TD
    A["OpenHire Discovery<br/>(data/openhire.db or .xlsx)"] --> B["Queue Loader &<br/>Duplicate Guard"]
    B --> C["Playwright Browser Controller<br/>(Persistent Chromium Context)"]
    C --> D["Thin ATS Adapter<br/>(1 of 9 Platforms)"]
    D --> E["Step 1: Resume Upload First<br/>(Wait for ATS Auto-Parser)"]
    E --> F["Step 2: Universal DOM + ARIA<br/>Field Extractor"]
    F --> G["Step 3: 3-Tier Answer Resolver<br/>Profile → Answer Bank → Local Ollama"]
    G --> H["Step 4: Widget Driver<br/>(Inputs, React-Select, Radios, Files)"]
    H --> I{"Conditional Fields<br/>Revealed? (Max 3 Passes)"}
    I -->|Yes| F
    I -->|No| J{"Execution Mode &<br/>5 Pre-Flight Safety Gates"}
    J -->|"dry-run (Default)"| K["Highlight Submit (NO CLICK)<br/>Full Screenshot + HTML Fill Audit"]
    J -->|"assisted / Gate Blocked"| L["Pause for Human Review,<br/>CAPTCHA, or New Q&A"]
    J -->|"auto-submit (All 5 Pass)"| M["Click Submit + Verify Receipt<br/>Log to apply_state.db & applied_jobs.txt"]
```

### Why a Two-Layer Automation Design?
Hardcoding CSS selectors for every question across 9 ATS platforms fails immediately because employers constantly add custom screening questions, conditional sub-fields, and custom React dropdowns. OpenHire Apply splits the work cleanly:
* **Layer A — Thin ATS Adapters (9 files):** Handle *only* platform-specific chrome—navigating to the form, clicking "Apply", uploading the resume PDF first, clicking multi-step "Next" buttons, detecting platform-specific CAPTCHA/OTP walls, clicking "Submit", and verifying the confirmation screen.
* **Layer B — Shared Universal Form Engine:** Inspects the live DOM and accessibility tree on every step, resolves answers through a 3-tier waterfall, fills any standard or custom widget, and re-scans for dynamically revealed fields.

---

## 3. Data & Configuration Contracts

### 3.1 Candidate Profile (`config/candidate_profile.yaml`)
A single local YAML file (strictly listed in `.gitignore`, never committed) serving as the deterministic source of truth for ~80% of all application fields:

```yaml
identity:
  first_name: "Aarav"
  last_name: "Sharma"
  full_name: "Aarav Sharma"
  email: "aarav.sharma@example.com"
  phone: "9876543210"
  country_code: "+91"
  city: "Bengaluru"
  state: "Karnataka"
  country: "India"
  postal_code: "560001"

links:
  linkedin: "https://linkedin.com/in/example"
  github: "https://github.com/example"
  portfolio: "https://example.dev"

education:
  degree: "B.Tech"
  major: "Computer Science and Engineering"
  university: "Example Institute of Technology"
  graduation_year: 2026
  cgpa: "8.6"
  cgpa_scale: "10.0"

employment_preferences:
  years_of_experience: 0
  current_ctc_inr: "0"
  expected_ctc_inr: "800000"
  expected_stipend_inr: "30000"
  notice_period_days: 0
  immediate_joiner: true
  willing_to_relocate: true
  preferred_cities: ["Bengaluru", "Hyderabad", "Pune", "Chennai", "Remote"]
  india_work_authorized: true
  requires_sponsorship_india: false
  requires_sponsorship_us_eu: true

resumes:
  default: "resumes/backend_resume.pdf"
  backend_intern: "resumes/backend_intern_resume.pdf"
  junior_backend: "resumes/backend_resume.pdf"
  data_etl_engineer: "resumes/data_resume.pdf"
  ai_ml_python: "resumes/ai_ml_resume.pdf"
  swe_fresher_generalist: "resumes/swe_resume.pdf"

project_highlights:
  - "Built OpenHire Discovery, a local-first Python/SQLite job engine indexing 150k+ jobs across 9 ATS APIs."
  - "Designed FastAPI REST services with SQLite/PostgreSQL, async httpx polling, and 365+ automated pytest tests."

policies:
  auto_fill_eeo: "decline_to_answer"   # Safe default for voluntary demographic fields
  max_applications_per_run: 10         # Hard safety cap per CLI invocation
  min_delay_between_submits_sec: 25    # Anti-spam pacing floor
  llm_confidence_threshold: 0.85       # Below this -> park for human review
```

### 3.2 State Database (`data/apply_state.db`)
Three dedicated SQLite tables owned exclusively by OpenHire Apply:

1. **`application_attempts`**
   * `id`, `job_url`, `application_url`, `ats_platform`, `company_name`, `job_title`, `matched_track`, `mode` (`inspect`, `dry-run`, `assisted`, `auto-submit`), `status` (`queued`, `dry_run_passed`, `dry_run_incomplete`, `paused_needs_human`, `paused_needs_verification`, `submitted`, `failed`), `screenshot_path`, `audit_json_path`, `confirmation_text`, `error_message`, `created_at`, `submitted_at`.
2. **`field_audit_log`**
   * `id`, `attempt_id`, `step_index`, `field_label`, `field_type`, `required`, `options_json`, `filled_value`, `resolution_tier` (`profile`, `answer_bank`, `llm`, `unfilled`), `confidence`, `needs_human`.
3. **`answer_bank`**
   * `id`, `question_hash`, `normalized_question`, `scope` (`global`, `company`), `company_key`, `answer_value`, `field_type`, `verified_by_human`, `updated_at`.

---

## 4. Universal Field Extractor & Widget Driver

### 4.1 Normalized `FormField` Schema
On every form step, the extractor walks visible DOM controls and accessibility attributes to emit a list of `FormField` objects:
* `field_id`: Stable locator handle / DOM fingerprint.
* `label`: Resolved in priority order from `<label for>`, enclosing `<label>`, `aria-labelledby`, `aria-label`, `fieldset > legend`, or nearest preceding label/heading.
* `field_type`: `text`, `email`, `tel`, `number`, `url`, `textarea`, `file`, `select_native`, `combobox_custom`, `radio_group`, `checkbox_single`, `checkbox_group`, `date`.
* `required`: True if `required`, `aria-required="true"`, or label contains `*` / `(required)`.
* `current_value`: Current DOM value (essential for checking what an ATS resume parser auto-filled).
* `options`: List of visible selectable option strings for dropdowns, radio groups, and checkbox groups.

### 4.2 Critical Interaction Protocols
1. **Resume-Upload-First Rule:** Keka, Zoho Recruit, Lever, and SmartRecruiters automatically parse uploaded PDFs and overwrite form fields. Adapters **must** upload the track-appropriate resume PDF first, wait `2–4 seconds` for DOM network/parser activity to settle, and *then* run the field extractor to verify or correct every auto-filled field.
2. **Custom Combobox Protocol:** Native `select_option()` fails on React-Select, Ashby, Greenhouse, and SmartRecruiters dropdowns. The widget driver must:
   * Click the combobox trigger → type the target value (or prefix) → wait for `[role="option"]` / listbox items → fuzzy-match the best visible option → click or press `Enter` → verify the selected value stuck.
3. **Conditional Field Re-Scan Loop:** Answering one question (e.g., *"Are you currently serving a notice period?"* → `"No"`) often reveals new required inputs. After filling all visible fields, the engine re-extracts the DOM up to **3 passes** until zero newly revealed unfilled fields remain.

---

## 5. Solving Unseen Fields: 3-Tier Answer Resolver

When an employer asks a brand-new question, the resolver evaluates it through a strict 3-tier waterfall:

| Tier | Source | Confidence | What It Handles |
| :--- | :--- | :---: | :--- |
| **Tier 1** | `candidate_profile.yaml` (Deterministic rules) | `1.00` | Name, email, phone, GitHub/LinkedIn, city, notice period, CTC, degree, CGPA, graduation year, work authorization, EEO decline |
| **Tier 2** | `answer_bank` (SQLite learned memory) | `1.00` | Any previously encountered custom question approved by the user (e.g., *"How did you hear about us?"* → `"Company Career Page"`) |
| **Tier 3** | **Local Ollama** (`temperature: 0`, strict Pydantic JSON) | `0.00–1.00` | Mapping profile facts to unseen dropdown wording (e.g., `"0-1 yrs"` vs `"Fresher"`) and drafting concise, grounded open-ended responses (*"Why this role?"*) |

### Anti-Hallucination & Mandatory Escalation Policy
Tier 3 (Ollama) is **strictly grounded** in `candidate_profile.yaml` + resume text + job description. It returns `{value, matched_option, confidence, needs_human, reasoning}` and **must** set `needs_human = true` (blocking auto-submit) whenever:
* `confidence < 0.85`
* The field asks for unconfigured personal/sensitive credentials (PAN, Aadhaar, passport number, reference phone numbers, exact bank/salary proofs, or unfamiliar legal/non-compete clauses).
* No dropdown option cleanly matches the candidate's profile.

---

## 6. Execution Modes & The 5 Pre-Flight Safety Gates

### 6.1 Four-Stage Execution Modes

| Mode | Browser | Fills Form? | Clicks Submit? | Visual & Audit Output |
| :--- | :---: | :---: | :---: | :--- |
| **`inspect`** | Headed/Headless | No | **Hard-blocked** | Prints `FormField[]` JSON schema + proposed answers |
| **`dry-run`** *(Default)* | **Headed** | **Yes** | **Hard-blocked** | Draws a colored highlight box around Submit, captures full-page PNG + interactive HTML/JSON **Fill Audit Report** (field, value, tier, confidence) |
| **`assisted`** | **Headed** | **Yes** | Waits for user confirmation | User reviews/fixes fields or solves CAPTCHA/OTP; saves new answers to `answer_bank` |
| **`auto-submit`** | Headed/Headless | **Yes** | **Yes** (if all 5 gates pass) | Submits, verifies confirmation receipt, logs to `apply_state.db`, appends URL to `data/applied_jobs.txt` |

### 6.2 Hard Code-Level Safety Guard
`BaseApplyAdapter.click_submit()` **must** assert:
```python
if context.mode != RunMode.AUTO_SUBMIT or not context.allow_live_submit:
    raise SubmitBlockedError("Live submission blocked outside --mode auto-submit --confirm-live-submit")
```
This guarantees automated `pytest` suites, `inspect`, and `dry-run` runs can never fire a live submission even if an adapter bug occurs.

### 6.3 The 5 Mandatory Pre-Flight Gates (Required for `auto-submit`)
1. **Zero unfilled required fields** remaining after the conditional-field re-scan loop.
2. **Zero `needs_human` flags** and every Tier-3 LLM answer meets `confidence >= 0.85`.
3. **Resume PDF verified attached** in the DOM.
4. **Duplicate guard cleared:** `(normalized_company, normalized_title)` and `job_url` are absent from both `apply_state.db` (`status = 'submitted'`) and `data/applied_jobs.txt`.
5. **No active CAPTCHA / bot wall** blocking submission.

---

## 7. Nine-ATS Platform Playbook

| Priority | ATS Platform | Form Architecture | Key Implementation Notes |
| :---: | :--- | :--- | :--- |
| **1** | **Keka** | Angular SPA (`/careers/jobdetails/{id}`) | Highest India yield. Upload resume first; watch for CTC, notice period, and location dropdowns. |
| **2** | **Zoho Recruit** | Embedded portal (`/jobs/Careers/{id}`) | High India yield. CV auto-parse overwrites fields—re-verify all fields after upload. Occasional CAPTCHA. |
| **3** | **Ashby** | React single-page (`/application`) | Clean ARIA attributes; custom company form templates with radio cards & comboboxes. |
| **4** | **Lever** | Single-page HTML/JS (`/apply`) | Resume auto-parse + custom `cards[]` screening questions. Watch for hCaptcha on rapid bursts. |
| **5** | **Greenhouse** | React SPA or custom `?gh_jid=` iframe | Heavy React-Select comboboxes, Invisible reCAPTCHA, and post-submit **8-char email security code** (`no-reply@us.greenhouse-mail.io`). |
| **6** | **SmartRecruiters** | Multi-step wizard (`?oga=true`) | Multi-page (`Personal` → `Resume` → `Questions` → `Review`); shadow DOM / custom web components. |
| **7** | **Workable** | Single-page React (`/j/{code}/apply`) | Clean sections with custom dropdowns and drag-drop file upload. |
| **8** | **Rippling** | Multi-step React SPA (`ats.rippling.com`) | Multi-step navigation, strict country-code phone inputs, custom React dropdowns. |
| **9** | **Recruitee** | Single-page HTML (`/o/{slug}/c/new`) | Simplest DOM structure; lightest anti-bot friction among all 9 platforms. |

---

## 8. Independent Review & Feasibility Assessment (Agent 2 Critique)

> **Reviewer Mandate:** Critically evaluate the specification above for real-world 2026 feasibility, hidden failure modes, anti-bot friction, and operational risk before a single line of code is written.

### 8.1 Overall Feasibility Verdict: **High Feasibility (85–90% End-to-End Automation), With Realistic Human-in-the-Loop Fallbacks**
Building a `$0` Playwright applier across 9 known ATS platforms is **substantially more feasible** than building a generic web applier, because 9 standardized DOM families cover 100% of OpenHire Discovery's verified leads. However, **100% unattended auto-submit across all 9 platforms is unrealistic** due to intentional 2026 anti-bot gates. Designing for **graceful parking (`paused_needs_verification`)** is what makes the system production-ready.

### 8.2 Critical Feasibility Findings & Risks

| Risk Area | Severity | Real-World 2026 Reality | Required Mitigation in Build |
| :--- | :---: | :--- | :--- |
| **Greenhouse 8-Char Email OTP** | **High** | Greenhouse routinely intercepts automated/new-device submissions with an 8-character security code emailed from `no-reply@us.greenhouse-mail.io`. The application is **not submitted** until the code is entered and Submit is clicked a second time. | Treat as a first-class state (`paused_needs_verification`) with terminal prompt to paste the code—or add an optional read-only IMAP/Gmail watcher in Phase 3 for fully unattended Greenhouse completion. |
| **Headless Chrome Bot Detection** | **High** | Standard headless Playwright triggers Invisible reCAPTCHA (Greenhouse), hCaptcha (Lever), and Cloudflare/bot scores (SmartRecruiters/Workable) rapidly. | Run **headed Chromium** with `launch_persistent_context`, realistic typing/hover jitter (`80–250 ms`), strict sequential execution (`1` tab at a time), and `20–45 s` cooldowns between applications. Never use paid CAPTCHA-solving farms. |
| **Shadow DOM & Cross-Origin Iframes** | **Medium** | SmartRecruiters uses Web Components / Shadow DOM; custom-domain Greenhouse (`rubrik.com/...?gh_jid=...`) embeds the form inside a cross-origin iframe. | Playwright's `locator()` pierces open Shadow DOM automatically, but adapters **must** explicitly detect and switch into `frame_locator("iframe[src*='greenhouse']")` when an employer wraps Greenhouse on a custom domain. |
| **Local LLM Speed & Accuracy (`qwen3.5:2b` vs `7b/8b`)** | **Medium** | A 2B model is fast (~1–2 s/field) for simple dropdown mapping, but can misread nuanced screening questions (*"Have you been convicted..."* or complex sponsorship wording). | Keep Tier 1 (Profile) + Tier 2 (Answer Bank) handling `>=85%` of fields deterministically. Use a `7B–8B` local model (if VRAM allows) for Tier 3, enforce `confidence >= 0.85`, and **always** park sensitive/legal/unconfigured questions for human approval. |
| **Post-Submit False Positives** | **Medium** | Clicking Submit can silently fail client-side validation (e.g., an invalid phone format or hidden required checkbox) without throwing a Playwright error. | Never mark `submitted` just because `click_submit()` returned. Require an explicit confirmation signal (confirmation text, URL redirect, or HTTP `200/201` POST response) AND check for visible `.error` / `[aria-invalid="true"]` elements after clicking. |
| **Employer / Platform ToS & Account Hygiene** | **Medium** | Mass-blasting 100 applications/day risks IP throttling or employer blacklisting. | Enforce `max_applications_per_run: 5–10`, target only high-scoring verified leads (`strong_match` / top `possible_match`), and graduate each ATS through `dry-run` → `assisted` → `auto-submit`. |

### 8.3 Reviewer Sign-Off Recommendations
1. **Build `keka` + `zohorecruit` first (Phase 2):** Together they represent **63%+ of your verified India matches** and have far lower anti-bot friction than Greenhouse or SmartRecruiters.
2. **Make the HTML Fill Audit Report your primary debugging UI:** During `dry-run`, generating a self-contained HTML report with an embedded screenshot + color-coded table of every filled field lets you visually verify 10 applications in 60 seconds before ever enabling `--mode auto-submit`.
3. **Keep `openhire-apply` as a sibling folder or separate repo** with its own `pyproject.toml` and virtual environment so `openhire` (Discovery) stays lightweight and 100% Playwright-free.

---

## 9. Phased Implementation Roadmap

| Phase | Deliverables | Exit Criteria |
| :--- | :--- | :--- |
| **Phase 1: Core Engine & Dry-Run Harness** | Scaffold `openhire-apply/`, `candidate_profile.yaml`, `apply_state.db`, Queue Loader (reads `openhire.db`/`.xlsx`), Universal Field Extractor, Widget Driver, 3-Tier Answer Resolver (Ollama), HTML/PNG Fill Audit Report, and `SubmitBlockedError` guard | `pytest` passes against local HTML mock forms covering all widget types; `dry-run` proves zero Submit clicks |
| **Phase 2: Tier-1 India ATS (`keka`, `zohorecruit`, `ashby`, `lever`)** | Implement 4 thin ATS adapters with resume-first upload, custom combobox support, and confirmation detectors | 5 live `dry-run` audits per ATS manually verified via screenshots & Fill Audit Reports (`>=95%` field accuracy) |
| **Phase 3: Tier-2 Global ATS (`greenhouse`, `smartrecruiters`, `workable`, `rippling`, `recruitee`)** | Multi-step wizard support, Greenhouse `?gh_jid=` iframe handling + 8-char email OTP pause/resume (plus optional IMAP watcher), and SmartRecruiters Shadow DOM support | 3–5 live `dry-run` audits per ATS passing cleanly |
| **Phase 4: Supervised Graduation to `auto-submit`** | Graduate one ATS at a time: `dry-run` → `assisted` (first 5 live submissions supervised) → `auto-submit` with `max_applications_per_run`, pacing jitter, and automatic `data/applied_jobs.txt` sync | Zero misfires in `assisted` mode; verified confirmation receipts and duplicate prevention working end-to-end |

---

## 10. Proposed Companion Project Layout

```text
openhire-apply/                  # Sibling repo or standalone top-level folder
├── AUTO_APPLY_SPEC.md           # This master specification
├── pyproject.toml               # playwright, pydantic, pyyaml, httpx, pytest
├── config/
│   ├── candidate_profile.example.yaml
│   └── candidate_profile.yaml   # Git-ignored personal facts & resume PDFs
├── src/openhire_apply/
│   ├── cli.py                   # inspect / dry-run / assisted / auto-submit
│   ├── models.py                # FormField, FieldResolution, AttemptAudit
│   ├── state_db.py              # apply_state.db + applied_jobs.txt sync
│   ├── queue_loader.py          # Reads OpenHire openhire.db or .xlsx
│   ├── field_extractor.py       # Universal DOM + ARIA field extractor
│   ├── widget_driver.py         # Native select, React combobox, radio, upload
│   ├── answer_resolver.py       # 3-Tier resolver (Profile → Bank → Ollama)
│   ├── audit_report.py          # Screenshots + HTML/JSON visual audit reports
│   ├── safety_gates.py          # 5 Pre-flight gates + SubmitBlockedError
│   └── ats/                     # base.py + 9 thin ATS adapters
├── tests/                       # Local HTML form fixtures + pytest suite
└── artifacts/                   # Dry-run screenshots, HTML audits, receipts
```