# Security & Privacy Policy

## Local-Only Data & Credentials

OpenHire Discovery and OpenHire Apply are designed to keep candidate data strictly on your local machine:

- **Personal profiles & resumes** (`config/candidate_profile.yaml`, `resumes/*.pdf`) are git-ignored and read only locally.
- **Runtime state & answer bank** (`data/openhire.db`, `data/apply_state.db`, `data/applied_jobs.txt`, `data/browser_profile/`) stay local and are never uploaded to third-party servers.
- **Local LLM inference** uses a local Ollama instance (`http://localhost:11434` by default, configurable via `OPENHIRE_OLLAMA_ENDPOINT` / `OPENHIRE_OLLAMA_MODEL` or YAML config). No paid external LLM APIs are required.

## Safety Controls & Responsible Automation

- **No CAPTCHA Bypassing**: OpenHire never integrates CAPTCHA solvers or anti-bot bypass services. When a verification widget or email code is encountered, execution pauses cleanly for human review (`paused_needs_verification` or `assisted` mode).
- **Mandatory Dry-Run Default**: OpenHire Apply defaults to `dry-run` mode with code-level enforcement (`SubmitBlockedError`) preventing form submission outside explicit `auto-submit --confirm-live-submit` after passing all 5 Pre-Flight Gates.
- **Responsible Rate Limiting**: Respect per-host concurrency limits, bounded timeouts, exponential backoff with jitter, HTTP `429` handling, and inter-application submit delays (`min_delay_between_submits_sec`) to avoid overloading public ATS endpoints.
- **Sensitive Field Escalation**: Requests for government IDs (PAN, Aadhaar, SSN, passport), reference contacts, pay slips, or unapproved legal waivers automatically escalate to `needs_human = True` and are never fabricated.

## Reporting a Vulnerability

If you discover a security or privacy issue (for example, accidental PII leakage in logs/exports or a safety-gate bypass), please open a private security advisory on GitHub or contact the repository maintainers directly before publishing exploit details.
