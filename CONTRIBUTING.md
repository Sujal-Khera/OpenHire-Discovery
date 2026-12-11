# Contributing to OpenHire Discovery & OpenHire Apply

Thank you for helping improve OpenHire! Please review these guidelines before opening a pull request.

## Architecture & Scope

- **OpenHire Discovery (`src/openhire/`)**: Board-first discovery and job matching backed by a 3-table SQLite database (`company_boards`, `jobs`, `search_runs`).
- **OpenHire Apply (`src/openhire_apply/`)**: Companion form-inspection, dry-run, and human-in-the-loop co-pilot apply workflow backed by its own 3-table SQLite database (`application_attempts`, `field_audit_log`, `answer_bank`).
- **Local-First & Zero Paid APIs**: Both components must work completely locally without mandatory paid APIs, cloud backends, or CAPTCHA-bypass services.

## Local Setup

```bash
python -m venv venv
# Windows: venv\Scripts\activate
# macOS / Linux: source venv/bin/activate

pip install -e ".[apply]"
playwright install chromium
```

Copy example configs (never commit your personal values):

```bash
cp config/settings.example.yaml config/settings.yaml
cp config/user_profile.example.yaml config/user_profile.yaml
cp config/candidate_profile.example.yaml config/candidate_profile.yaml
# Or start from config/presets/{india,us,eu,global_remote}.yaml
```

## Coding & Testing Standards

- Target **Python 3.11+** with **Pydantic v2** models, standard **`sqlite3`**, async **`httpx`**, and **`pathlib.Path`** for cross-platform paths.
- Preserve existing safety guarantees (`SubmitBlockedError`, all 5 pre-flight gates, human-confirmed assisted submission, and zero CAPTCHA bypassing).
- Every new module, ATS adapter, or rule must include automated `pytest` coverage using mocked HTTP responses (`respx`) or local HTML fixtures (`tests/apply/fixtures/`). Never hit live ATS portals inside `pytest`.
- Run the full suite before opening a PR:

```bash
pytest -q
```

## Privacy Check Before Committing

Ensure `git status` and `git diff` contain **no**:
- Personal profiles (`config/candidate_profile.yaml`)
- Resumes (`resumes/*.pdf`, `resumes/*.docx`)
- Local SQLite databases (`data/*.db`), `data/applied_jobs.txt`, or `data/browser_profile/`
- Dry-run artifacts (`artifacts/`), Excel exports (`output/*.xlsx`), or `logs/`
