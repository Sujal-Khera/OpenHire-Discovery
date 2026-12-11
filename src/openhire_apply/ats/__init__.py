"""ATS application adapters package and 9-platform router."""

from __future__ import annotations

from .ashby import AshbyApplyAdapter
from .base import BaseApplyAdapter
from .generic import GenericFormAdapter
from .greenhouse import GreenhouseApplyAdapter
from .keka import KekaApplyAdapter
from .lever import LeverApplyAdapter
from .recruitee import RecruiteeApplyAdapter
from .rippling import RipplingApplyAdapter
from .smartrecruiters import SmartRecruitersApplyAdapter
from .workable import WorkableApplyAdapter
from .zohorecruit import ZohoRecruitApplyAdapter

_ADAPTERS: dict[str, type[BaseApplyAdapter]] = {
    "keka": KekaApplyAdapter,
    "zohorecruit": ZohoRecruitApplyAdapter,
    "zoho": ZohoRecruitApplyAdapter,
    "zoho_recruit": ZohoRecruitApplyAdapter,
    "ashby": AshbyApplyAdapter,
    "ashbyhq": AshbyApplyAdapter,
    "lever": LeverApplyAdapter,
    "greenhouse": GreenhouseApplyAdapter,
    "smartrecruiters": SmartRecruitersApplyAdapter,
    "workable": WorkableApplyAdapter,
    "rippling": RipplingApplyAdapter,
    "recruitee": RecruiteeApplyAdapter,
    "generic": GenericFormAdapter,
}


def _infer_platform_from_url(url: str) -> str:
    lowered = (url or "").casefold()
    if "keka.com" in lowered:
        return "keka"
    if "zohorecruit." in lowered:
        return "zohorecruit"
    if "ashbyhq.com" in lowered:
        return "ashby"
    if "lever.co" in lowered:
        return "lever"
    if "greenhouse.io" in lowered or "gh_jid=" in lowered:
        return "greenhouse"
    if "smartrecruiters.com" in lowered:
        return "smartrecruiters"
    if "workable.com" in lowered:
        return "workable"
    if "rippling.com" in lowered:
        return "rippling"
    if "recruitee.com" in lowered:
        return "recruitee"
    return "generic"


def get_adapter(ats_platform: str | None = None, url: str = "") -> BaseApplyAdapter:
    """Route ``ats_platform`` (or URL domain fallback) to the matching ATS adapter."""
    key = (ats_platform or "").strip().casefold()
    if key in _ADAPTERS and key != "generic":
        return _ADAPTERS[key]()
    if url:
        inferred = _infer_platform_from_url(url)
        if inferred in _ADAPTERS:
            return _ADAPTERS[inferred]()
    return _ADAPTERS.get(key, GenericFormAdapter)()


__all__ = [
    "AshbyApplyAdapter",
    "BaseApplyAdapter",
    "GenericFormAdapter",
    "GreenhouseApplyAdapter",
    "KekaApplyAdapter",
    "LeverApplyAdapter",
    "RecruiteeApplyAdapter",
    "RipplingApplyAdapter",
    "SmartRecruitersApplyAdapter",
    "WorkableApplyAdapter",
    "ZohoRecruitApplyAdapter",
    "get_adapter",
]
