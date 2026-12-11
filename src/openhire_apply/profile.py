"""Profile loader for ``config/candidate_profile.yaml``."""

from __future__ import annotations

import os
from pathlib import Path

import yaml

from .models import CandidateProfile

DEFAULT_PROFILE_PATH = Path("config/candidate_profile.yaml")
EXAMPLE_PROFILE_PATH = Path("config/candidate_profile.example.yaml")
PRESETS_DIR = Path("config/presets")


def load_candidate_profile(path: str | Path | None = None) -> CandidateProfile:
    """Load and validate a candidate profile YAML file into ``CandidateProfile``."""
    if path is not None:
        target = Path(path).expanduser()
    else:
        env_path = os.environ.get("OPENHIRE_APPLY_PROFILE", "").strip()
        target = Path(env_path).expanduser() if env_path else DEFAULT_PROFILE_PATH
    if not target.exists():
        raise FileNotFoundError(
            f"Candidate profile not found at {target}. "
            f"Copy {EXAMPLE_PROFILE_PATH} (or a preset from {PRESETS_DIR}) to {DEFAULT_PROFILE_PATH} "
            "and fill in your details."
        )
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Expected mapping in candidate profile YAML: {target}")
    return CandidateProfile.model_validate(raw)
