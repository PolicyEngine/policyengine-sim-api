"""A job's policyengine_bundle names the dataset its region loads.

A US state or congressional-district run loads the ACS-local dataset, and a
UK constituency, local-authority or local-area breakdown run the local-area
dataset, so the bundle the submission returns, and the job records, names
that dataset with its digest. API v1 stores this bundle as the result's
provenance. Its data version is the one the run's result reports: the
dataset's own revision, except for a single UK constituency or local
authority, which reports the release's data version as the worker and Stage
12 do (#1161). Every other request names the default dataset.
"""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from fixtures.gateway_endpoints import (
    UK_LOCAL_DATASET_SHA256,
    US_DEFAULT_DATASET_SHA256,
    US_LOCAL_DATASET_SHA256,
)
from fixtures.gateway_responses import expected_bundle
from policyengine_simulation_contract.local_area_breakdown import (
    LOCAL_AREA_BREAKDOWN_CAPABILITY_KEY,
    LOCAL_AREA_BREAKDOWN_CAPABILITY_VERSION,
)

ROUTING_STATE_DICT_NAME = "simulation-api-routing-state"
US_LOCAL_DATASET_URI = (
    "hf://policyengine/populace-us/populace_us_2024_acs_local.h5@us-local-revision"
)
UK_LOCAL_DATASET_URI = (
    "hf://policyengine/populace-uk-private/"
    "populace_uk_2023_local_areas.h5@uk-local-revision"
)
US_LOCAL_BUNDLE = {
    "model_version": "1.500.0",
    "policyengine_version": "4.10.0",
    "data_version": "us-local-revision",
    "dataset": US_LOCAL_DATASET_URI,
    "dataset_sha256": US_LOCAL_DATASET_SHA256,
}
UK_LOCAL_BUNDLE = {
    "model_version": "2.66.0",
    "policyengine_version": "4.10.0",
    "data_version": "uk-local-revision",
    "dataset": UK_LOCAL_DATASET_URI,
    "dataset_sha256": UK_LOCAL_DATASET_SHA256,
}


def _comparison(client: TestClient, **fields: object) -> dict:
    response = client.post(
        "/simulate/economy/comparison",
        json={"scope": "macro", "reform": {}, **fields},
    )
    assert response.status_code == 200, response.json()
    return response.json()


def _budget_window(client: TestClient, region: str) -> dict:
    response = client.post(
        "/simulate/economy/budget-window",
        json={
            "country": "us",
            "region": region,
            "scope": "macro",
            "reform": {},
            "start_year": "2026",
            "window_size": 2,
        },
    )
    assert response.status_code == 200, response.json()
    return response.json()


def _us_bundle(mock_modal) -> dict:
    """Return the latest routing bundle's US entry, for a test to change."""
    state = mock_modal["dicts"][ROUTING_STATE_DICT_NAME]["active"]
    return state["bundles"]["4.10.0"]["us"]


@pytest.mark.parametrize(
    "region",
    [
        "state/ca",
        "state/CA",
        "ca",
        "congressional_district/CA-01",
        " congressional_district/ca-01 ",
    ],
)
def test_a_us_state_or_district_names_the_acs_local_dataset(
    mock_modal, client: TestClient, region: str
):
    submitted = _comparison(client, country="us", region=region)

    assert submitted["policyengine_bundle"] == US_LOCAL_BUNDLE
    # The job records the same bundle, which every status poll returns.
    status = client.get(f"/jobs/{submitted['job_id']}").json()
    assert status["policyengine_bundle"] == US_LOCAL_BUNDLE
    # Only the label changes: the worker still resolves the region itself.
    assert mock_modal["func"].last_payload["region"] == region


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"region": "us"},
        {"region": "US"},
        {"region_group": ["state/ca", "state/ny"]},
    ],
)
def test_a_us_national_request_names_the_default_dataset(
    mock_modal, client: TestClient, fields: dict
):
    _us_bundle(mock_modal)["default_dataset_sha256"] = US_DEFAULT_DATASET_SHA256

    submitted = _comparison(client, country="us", **fields)

    assert submitted["policyengine_bundle"] == {
        **expected_bundle("us", "1.500.0"),
        "dataset_sha256": US_DEFAULT_DATASET_SHA256,
    }


@pytest.mark.parametrize(
    "region",
    [None, "uk", "country/scotland", "scotland"],
)
def test_a_uk_wide_or_nation_request_is_unchanged(
    mock_modal, client: TestClient, region: str | None
):
    fields = {} if region is None else {"region": region}

    submitted = _comparison(client, country="uk", **fields)

    assert submitted["policyengine_bundle"] == expected_bundle("uk", "2.66.0")


@pytest.mark.parametrize(
    "region",
    [
        "constituency/E14001063",
        "constituency/Aldershot",
        "local_authority/E06000001",
        " Local_Authority/E06000001 ",
    ],
)
def test_a_uk_area_region_names_the_local_area_dataset_at_the_release_version(
    mock_modal, client: TestClient, region: str
):
    submitted = _comparison(client, country="uk", region=region)

    # The dataset and digest are the local-area dataset's, but the data
    # version is the release's: the worker's result for one constituency or
    # local authority reports it, and so does Stage 12 since #1161.
    assert submitted["policyengine_bundle"] == {
        **UK_LOCAL_BUNDLE,
        "data_version": expected_bundle("uk", "2.66.0")["data_version"],
    }
    assert (
        submitted["policyengine_bundle"]["data_version"]
        != (UK_LOCAL_BUNDLE["data_version"])
    )


@pytest.mark.parametrize("region", ["uk", "country/wales"])
def test_a_local_area_breakdown_names_the_local_area_dataset(
    mock_modal, client: TestClient, region: str
):
    bundles = mock_modal["dicts"][ROUTING_STATE_DICT_NAME]["active"]["bundles"]
    bundles["4.10.0"][LOCAL_AREA_BREAKDOWN_CAPABILITY_KEY] = (
        LOCAL_AREA_BREAKDOWN_CAPABILITY_VERSION
    )

    submitted = _comparison(
        client,
        country="uk",
        region=region,
        time_period="2026",
        include_cliffs=False,
        breakdown="local_areas",
    )

    # A breakdown's result reports the local-area dataset's revision.
    assert submitted["policyengine_bundle"] == UK_LOCAL_BUNDLE


def test_a_us_state_budget_window_names_the_acs_local_dataset(
    mock_modal, client: TestClient
):
    submitted = _budget_window(client, "state/ca")

    assert submitted["policyengine_bundle"] == US_LOCAL_BUNDLE
    # The batch and its seed state, which status polls read, carry it too.
    assert mock_modal["func"].last_payload["_metadata"]["policyengine_bundle"] == (
        US_LOCAL_BUNDLE
    )
    status = client.get(f"/budget-window-jobs/{submitted['batch_job_id']}")
    assert status.json()["policyengine_bundle"] == US_LOCAL_BUNDLE


def test_a_us_national_budget_window_names_the_default_dataset(
    mock_modal, client: TestClient
):
    submitted = _budget_window(client, "us")

    assert submitted["policyengine_bundle"] == expected_bundle("us", "1.500.0")


def test_the_default_digest_never_describes_a_region_dataset(
    mock_modal, client: TestClient
):
    us = _us_bundle(mock_modal)
    us["default_dataset_sha256"] = US_DEFAULT_DATASET_SHA256
    del us["region_datasets"]["state"]["sha256"]

    submitted = _comparison(client, country="us", region="state/ca")

    assert submitted["policyengine_bundle"] == {
        key: value for key, value in US_LOCAL_BUNDLE.items() if key != "dataset_sha256"
    }


def test_a_region_dataset_without_a_revision_reports_its_uri_revision(
    mock_modal, client: TestClient
):
    _us_bundle(mock_modal)["region_datasets"]["state"]["revision"] = None

    submitted = _comparison(client, country="us", region="state/ca")

    assert submitted["policyengine_bundle"]["dataset"] == US_LOCAL_DATASET_URI
    assert submitted["policyengine_bundle"]["data_version"] == "us-local-revision"


def test_a_region_dataset_the_bundle_has_no_uri_for_names_the_default(
    mock_modal, client: TestClient
):
    del _us_bundle(mock_modal)["dataset_uris"]["populace_us_2024_acs_local"]

    submitted = _comparison(client, country="us", region="state/ca")

    assert submitted["policyengine_bundle"] == expected_bundle("us", "1.500.0")


def test_an_older_pinned_bundle_without_region_datasets_names_the_default(
    mock_modal, client: TestClient
):
    state = mock_modal["dicts"][ROUTING_STATE_DICT_NAME]["active"]
    older = deepcopy(state["bundles"]["3.9.0"])
    del older["us"]["region_datasets"]
    state["bundles"]["3.9.0"] = older

    submitted = _comparison(
        client, country="us", region="state/ca", policyengine_version="3.9.0"
    )

    assert submitted["policyengine_bundle"] == {
        **expected_bundle("us", "1.459.0"),
        "policyengine_version": "3.9.0",
    }
