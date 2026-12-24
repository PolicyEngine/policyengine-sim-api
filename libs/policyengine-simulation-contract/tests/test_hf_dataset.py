"""Tests for Hugging Face dataset revision validation helpers."""

from __future__ import annotations

import json

import pytest
from policyengine_simulation_contract import hf_dataset
from policyengine_simulation_contract.hf_dataset import (
    HuggingFaceDatasetReferenceError,
    parse_hf_dataset_uri,
    validate_hf_dataset_uri,
    with_hf_revision,
)

RUNTIME_TOKEN = "runtime-token"


class _FakeResponse:
    def __init__(self, payload: dict):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


def test_parse_hf_dataset_uri_ignores_other_schemes():
    assert parse_hf_dataset_uri("gs://bucket/populace_us_2024.h5") is None


@pytest.mark.parametrize(
    "dataset_uri",
    [
        "hf://policyengine/populace-us",
        "hf://policyengine//populace_us_2024.h5",
        "hf:///populace-us/populace_us_2024.h5@v1",
        "hf://policyengine/populace-us/@v1",
    ],
)
def test_parse_hf_dataset_uri_rejects_uris_without_org_repo_and_path(dataset_uri):
    with pytest.raises(HuggingFaceDatasetReferenceError) as error:
        parse_hf_dataset_uri(dataset_uri)

    assert str(error.value) == f"Invalid Hugging Face dataset URI: {dataset_uri!r}"


def test_parse_hf_dataset_uri_keeps_nested_paths_and_the_last_revision():
    parsed = parse_hf_dataset_uri("hf://org/repo/nested/file@name.h5@rev")

    assert parsed is not None
    assert parsed.repo_id == "org/repo"
    assert parsed.path == "nested/file@name.h5"
    assert parsed.revision == "rev"


def test_parse_hf_dataset_uri_extracts_repo_path_and_revision():
    parsed = parse_hf_dataset_uri(
        "hf://policyengine/populace-us/populace_us_2024.h5@custom-v1"
    )

    assert parsed is not None
    assert parsed.repo_id == "policyengine/populace-us"
    assert parsed.path == "populace_us_2024.h5"
    assert parsed.revision == "custom-v1"


def test_fetch_hf_dataset_revision_uses_dataset_revision_api(monkeypatch):
    hf_dataset._fetch_hf_dataset_revision.cache_clear()
    seen = {}

    def fake_urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["headers"] = dict(request.header_items())
        seen["timeout"] = timeout
        return _FakeResponse({"sha": "abc123", "siblings": []})

    monkeypatch.setattr(hf_dataset, "urlopen", fake_urlopen)

    payload = hf_dataset._fetch_hf_dataset_revision(
        "policyengine/populace-us",
        "custom-v1",
        "hf-token",
    )

    assert payload == {"sha": "abc123", "siblings": []}
    assert seen["url"] == (
        "https://huggingface.co/api/datasets/"
        "policyengine/populace-us/revision/custom-v1"
    )
    assert seen["headers"]["Authorization"] == "Bearer hf-token"
    assert seen["timeout"] == hf_dataset.HF_REQUEST_TIMEOUT_SECONDS


def test_validate_hf_dataset_uri_uses_runtime_credential(monkeypatch):
    dataset_uri = "hf://policyengine/private-data/dataset.h5@release"
    seen = {}

    def fake_fetch(_repo_id, _revision, token):
        seen["token"] = token
        return {"siblings": [{"rfilename": "dataset.h5"}]}

    monkeypatch.setattr(hf_dataset, "_fetch_hf_dataset_revision", fake_fetch)
    monkeypatch.setenv("HUGGING_FACE_TOKEN", RUNTIME_TOKEN)
    monkeypatch.setenv("PE_UK_PRIVATE_HF_READ_TOKEN", "deployment-token")
    monkeypatch.setenv("HF_TOKEN", "legacy-token")

    assert validate_hf_dataset_uri(dataset_uri) == dataset_uri
    assert seen["token"] == RUNTIME_TOKEN


def test_validate_hf_dataset_uri_ignores_non_runtime_credential_names(monkeypatch):
    dataset_uri = "hf://policyengine/private-data/dataset.h5@release"
    seen = {}

    def fake_fetch(_repo_id, _revision, token):
        seen["token"] = token
        return {"siblings": [{"rfilename": "dataset.h5"}]}

    monkeypatch.setattr(hf_dataset, "_fetch_hf_dataset_revision", fake_fetch)
    monkeypatch.delenv("HUGGING_FACE_TOKEN", raising=False)
    monkeypatch.setenv("PE_UK_PRIVATE_HF_READ_TOKEN", "deployment-token")
    monkeypatch.setenv("HF_TOKEN", "legacy-token")

    assert validate_hf_dataset_uri(dataset_uri) == dataset_uri
    assert seen["token"] is None


def test_validate_hf_dataset_uri_rejects_revision_missing_artifact(monkeypatch):
    monkeypatch.setattr(
        hf_dataset,
        "_fetch_hf_dataset_revision",
        lambda _repo_id, _revision, _token: {
            "siblings": [{"rfilename": "other_file.h5"}]
        },
    )

    with pytest.raises(
        HuggingFaceDatasetReferenceError,
        match="does not contain artifact",
    ):
        validate_hf_dataset_uri(
            "hf://policyengine/populace-us/populace_us_2024.h5@custom-v1"
        )


def test_with_hf_revision_validates_and_preserves_requested_revision(monkeypatch):
    calls = []

    def fake_validate(dataset_uri):
        calls.append(dataset_uri)
        return dataset_uri

    monkeypatch.setattr(hf_dataset, "validate_hf_dataset_uri", fake_validate)

    assert (
        with_hf_revision(
            "hf://policyengine/populace-us/populace_us_2024.h5@old",
            "custom-v1",
        )
        == "hf://policyengine/populace-us/populace_us_2024.h5@custom-v1"
    )
    assert calls == ["hf://policyengine/populace-us/populace_us_2024.h5@custom-v1"]


@pytest.mark.parametrize(
    "uri",
    [
        "hf://org/repo/file.h5@",
        "hf://org/repo//file.h5",
        "hf://org/repo/dir//file.h5",
        "hf://org/repo/file.h5/",
        "hf://org/ repo/file.h5",
        "hf://org/repo/ /file.h5",
        " hf://org/repo/file.h5",
        "hf://org/repo/file.h5@release ",
    ],
)
def test_parse_hf_dataset_uri_rejects_malformed_components(uri):
    with pytest.raises(HuggingFaceDatasetReferenceError, match="Invalid Hugging Face"):
        parse_hf_dataset_uri(uri)


def test_parse_hf_dataset_uri_accepts_spaces_in_filenames_and_slashes_in_refs():
    parsed = parse_hf_dataset_uri("hf://org/repo/sub/file name.h5@refs/pr/42")

    assert parsed == hf_dataset.HFDatasetReference(
        repo_id="org/repo", path="sub/file name.h5", revision="refs/pr/42"
    )


def test_with_hf_revision_rejects_an_empty_input_pin(monkeypatch):
    monkeypatch.setattr(hf_dataset, "validate_hf_dataset_uri", lambda uri: uri)
    with pytest.raises(HuggingFaceDatasetReferenceError, match="Invalid Hugging Face"):
        with_hf_revision("hf://org/repo/file.h5@", "replacement")
