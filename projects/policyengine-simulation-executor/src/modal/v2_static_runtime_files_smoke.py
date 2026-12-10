# pyright: reportAttributeAccessIssue=false, reportFunctionMemberAccess=false
"""Pre-merge smoke for static files inside the UK Stage 12 worker image.

The image is the UK worker image without its last layer, the UK cache, which
only a deployment can fetch (as in ``v2_image_smoke``).
"""

from policyengine_simulation_contract.uk_geography import (
    UKLocalAuthorityBoundaryVersion,
)
from policyengine_simulation_executor.release_bundle import (
    resolve_local_bundle_dataset_path,
)
from policyengine_simulation_executor.uk_local_authority_metadata import (
    detect_uk_area_metadata_from_hdf,
    load_uk_local_authority_resources,
    uk_area_hdf_dataset_path,
)
from src.modal.v2_app import build_v2_image, hf_secret

import modal

app = modal.App("policyengine-stage12-v2-static-runtime-files-smoke")
uk_worker_image_without_cache = build_v2_image(("uk",))


def validate_installed_uk_local_authority_dataset() -> str:
    """Return the local authority boundary version of the UK area results' dataset.

    That is the installed UK dataset, unless it carries no area codes and the
    bundle routes area regions to another dataset; then the routed dataset is
    downloaded and checked instead (``uk_area_hdf_dataset_path``). Its
    household table must also have every column the area outputs read.
    Raises if the image has no installed certified UK dataset.
    """
    dataset_path = resolve_local_bundle_dataset_path("uk", None)
    if dataset_path is None:
        msg = "installed certified UK dataset is unavailable"
        raise RuntimeError(msg)
    return detect_uk_area_metadata_from_hdf(
        uk_area_hdf_dataset_path(dataset_path)
    ).boundary_version.value


# The memory covers reading a routed dataset's authority codes.
@app.function(
    image=uk_worker_image_without_cache, timeout=600, memory=2048, secrets=[hf_secret]
)
def smoke_stage12_static_runtime_files() -> dict[str, int | str]:
    """Count the UK local authority files inside the UK worker image."""
    resources = load_uk_local_authority_resources()
    return {
        "names": len(resources.names),
        "lad22_codes": len(resources.codes[UKLocalAuthorityBoundaryVersion.LAD22]),
        "lad23_codes": len(resources.codes[UKLocalAuthorityBoundaryVersion.LAD23]),
        "installed_dataset_boundary_version": (
            validate_installed_uk_local_authority_dataset()
        ),
    }


@app.local_entrypoint()
def main() -> None:
    """Run the smoke remotely and raise unless counts and boundary version match."""
    observed = smoke_stage12_static_runtime_files.remote()
    expected_counts = {
        "names": 378,
        "lad22_codes": 374,
        "lad23_codes": 361,
    }
    if {key: observed.get(key) for key in expected_counts} != expected_counts:
        msg = (
            f"Stage 12 static runtime file smoke returned invalid counts: {observed!r}"
        )
        raise RuntimeError(msg)
    supported_versions = {version.value for version in UKLocalAuthorityBoundaryVersion}
    if observed.get("installed_dataset_boundary_version") not in supported_versions:
        msg = (
            "Stage 12 static runtime file smoke could not identify the installed "
            f"UK dataset boundary version: {observed!r}"
        )
        raise RuntimeError(msg)
    print("Stage 12 static runtime file smoke OK")  # noqa: T201  # Modal local entrypoint: runs locally, and stdout is the smoke's report
