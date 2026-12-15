"""Start the deployed v2 worker classes' containers (stub: not built yet)."""

from __future__ import annotations

import argparse
from time import monotonic

import modal
from policyengine_simulation_executor.stage12_bundle import load_stage12_bundle

__all__ = ["DEADLINE_SECONDS", "load_stage12_bundle", "main", "modal", "monotonic"]

DEADLINE_SECONDS = 0


def take_worker_snapshots(environment: str, application_name: str) -> bool:
    """Not built yet: calls nothing."""
    del environment, application_name
    return True


def main() -> None:
    """Not built yet: reads the arguments only."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment", required=True)
    parser.add_argument("--application-name", required=True)
    arguments = parser.parse_args()
    take_worker_snapshots(arguments.environment, arguments.application_name)


if __name__ == "__main__":
    main()
