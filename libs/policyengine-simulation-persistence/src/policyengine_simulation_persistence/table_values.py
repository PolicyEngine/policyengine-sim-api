"""The values API v1's service tables store: column limits and run states.

``tables`` re-exports every name, so imports from it keep working.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

VERSION_LENGTH: Final = 128
# A report's budget window covers at most this many years.
MAX_BUDGET_WINDOW_YEARS: Final = 75
LATEST_YEAR: Final = 2200
MODAL_CALL_ID_LENGTH: Final = 255
OUTPUT_URI_LENGTH: Final = 2048
SHA256_LENGTH: Final = 64
# A definition key is a SHA-256 in lowercase hexadecimal.
DEFINITION_KEY_LENGTH: Final = 64


class SimulationType(StrEnum):
    """Whether a simulation runs on one household or on a population dataset."""

    HOUSEHOLD = "household"
    ECONOMY = "economy"


class SimulationStatus(StrEnum):
    """Lifecycle state of a simulation run."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ReportRunStatus(StrEnum):
    """Lifecycle state of a report run or a budget window's calculation."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class HouseholdJobStatus(StrEnum):
    """Lifecycle state of a household job."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
