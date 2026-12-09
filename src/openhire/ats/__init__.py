"""ATS adapters supported by OpenHire Discovery."""

from .ashby import AshbyAdapter
from .base import (
    ATSAdapterError,
    BaseATSAdapter,
    FetchJobsResult,
)
from .direct_feeds import StartupJobsFeedAdapter
from .greenhouse import GreenhouseAdapter
from .keka import KekaAdapter
from .lever import LeverAdapter
from .recruitee import RecruiteeAdapter
from .rippling import RipplingAdapter
from .smartrecruiters import SmartRecruitersAdapter
from .workable import WorkableAdapter
from .zohorecruit import ZohoRecruitAdapter

#: Adapter classes keyed by the platform identifier used in ``company_boards``.
ADAPTER_CLASSES: dict[str, type[BaseATSAdapter]] = {
    LeverAdapter.platform: LeverAdapter,
    GreenhouseAdapter.platform: GreenhouseAdapter,
    AshbyAdapter.platform: AshbyAdapter,
    WorkableAdapter.platform: WorkableAdapter,
    SmartRecruitersAdapter.platform: SmartRecruitersAdapter,
    RipplingAdapter.platform: RipplingAdapter,
    RecruiteeAdapter.platform: RecruiteeAdapter,
    ZohoRecruitAdapter.platform: ZohoRecruitAdapter,
    KekaAdapter.platform: KekaAdapter,
    StartupJobsFeedAdapter.platform: StartupJobsFeedAdapter,
}

__all__ = [
    "ADAPTER_CLASSES",
    "ATSAdapterError",
    "AshbyAdapter",
    "BaseATSAdapter",
    "FetchJobsResult",
    "GreenhouseAdapter",
    "KekaAdapter",
    "LeverAdapter",
    "RecruiteeAdapter",
    "RipplingAdapter",
    "SmartRecruitersAdapter",
    "StartupJobsFeedAdapter",
    "WorkableAdapter",
    "ZohoRecruitAdapter",
]
