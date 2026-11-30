"""The runtime estimates app's Modal image, which its pre-merge smoke builds too.

It installs only the locked ``modal-runtime-estimates-image`` group and the
sources the estimates modules import: they need no simulation package.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import modal

if TYPE_CHECKING:
    from collections.abc import Mapping

ESTIMATES_IMAGE_GROUP = "modal-runtime-estimates-image"
_UV_PROJECT_DIR = str(Path(__file__).resolve().parents[2]) if modal.is_local() else "."


def build_estimates_image(environment: Mapping[str, str]) -> modal.Image:
    """Return the estimates image, with ``environment`` baked in as its last layer.

    The smoke passes no environment, so it builds every earlier layer of the
    deployed image and nothing else.
    """
    image = (
        modal.Image.debian_slim(python_version="3.13")
        .uv_sync(
            uv_project_dir=_UV_PROJECT_DIR,
            frozen=True,
            extra_options=f"--only-group {ESTIMATES_IMAGE_GROUP}",
            # The repository's uv release, from .uv-version.
            uv_version="0.13.6",
        )
        # No OpenTelemetry SDK is installed and no collector receives this
        # app's traces or metrics; without this, starting the observability
        # runtime writes two ERROR records saying so on every run.
        .env({"OTEL_SDK_DISABLED": "true"})
        .add_local_python_source(
            # The estimates modules live in src.modal; they import only the
            # contract and observability libraries.
            "src.modal",
            "policyengine_simulation_contract",
            "policyengine_simulation_observability",
            copy=True,
        )
    )
    return image.env(dict(environment)) if environment else image
