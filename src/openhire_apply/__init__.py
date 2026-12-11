"""OpenHire Apply — Local-first Playwright application automation companion."""

from __future__ import annotations

__version__ = "0.1.0"

from .models import (
    ApplyContext,
    AttemptAudit,
    AttemptStatus,
    CandidateJob,
    CandidateProfile,
    FieldAuditEntry,
    FieldResolution,
    FieldResolutionLLM,
    FieldType,
    FormField,
    ResolutionTier,
    RunMode,
    SafetyGateReport,
    SafetyGateResult,
)
from .safety_gates import SubmitBlockedError

__all__ = [
    "__version__",
    "ApplyContext",
    "AttemptAudit",
    "AttemptStatus",
    "CandidateJob",
    "CandidateProfile",
    "FieldAuditEntry",
    "FieldResolution",
    "FieldResolutionLLM",
    "FieldType",
    "FormField",
    "ResolutionTier",
    "RunMode",
    "SafetyGateReport",
    "SafetyGateResult",
    "SubmitBlockedError",
]
