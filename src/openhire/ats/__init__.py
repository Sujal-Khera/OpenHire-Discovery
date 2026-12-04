"""V1 ATS adapters: Lever, Greenhouse, and Ashby.

Only the three platforms required by ``masterplan.md`` Section 6 are exported.
Workday and other providers are intentionally absent from V1.
"""

from .ashby import AshbyAdapter
from .base import (
    ATSAdapterError,
    BaseATSAdapter,
    FetchJobsResult,
)
from .greenhouse import GreenhouseAdapter
from .lever import LeverAdapter

#: Adapter classes keyed by the platform identifier used in ``company_boards``.
ADAPTER_CLASSES: dict[str, type[BaseATSAdapter]] = {
    LeverAdapter.platform: LeverAdapter,
    GreenhouseAdapter.platform: GreenhouseAdapter,
    AshbyAdapter.platform: AshbyAdapter,
}

__all__ = [
    "ADAPTER_CLASSES",
    "ATSAdapterError",
    "AshbyAdapter",
    "BaseATSAdapter",
    "FetchJobsResult",
    "GreenhouseAdapter",
    "LeverAdapter",
]
