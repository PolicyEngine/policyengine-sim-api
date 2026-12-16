"""Tests for the self-contained API v2 image cache fetch."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from fixtures.v2_cache_uk_inputs import outcome_of
from policyengine_simulation_executor.prebuilt_cache import store
from src.modal import prebuilt_cache_image
from src.modal.prebuilt_cache_image import fetch_prebuilt_cache

# What the deploying machine passes for a US cache without state baselines
# (expected_cache_contents); the state baseline tests below expect them.
EXPECTED_CONTENTS = {
    "years": [2026, 2027, 2025],
    "artifact_counts": {"dataset": 3, "baseline": 60},
    "state_baselines": False,
}
WITH_STATE_BASELINES = {**EXPECTED_CONTENTS, "state_baselines": True}
# Where the national year files and the baselines computed on them land.
NATIONAL_FOLDER = "prebuilt/us/populace_us_2024/all"


class _Blob:
    def __init__(self, payload: bytes):
        self.payload = payload

    def download_to_filename(self, filename: str) -> None:
        Path(filename).write_bytes(self.payload)


class _Client:
    def __init__(self, payloads: dict[str, bytes]):
        self.payloads = payloads

    def bucket(self, _name: str):
        return SimpleNamespace(blob=lambda path: _Blob(self.payloads[path]))


def _manifest() -> tuple[dict, dict[str, bytes]]:
    artifacts = []
    payloads = {}
    for kind, count in (("dataset", 3), ("baseline", 60)):
        for index in range(count):
            filename = f"{kind}-{index}.h5"
            path = f"{kind}s/us/{index}/{filename}"
            payload = f"{kind}-{index}".encode()
            payloads[path] = payload
            artifacts.append(
                {
                    "type": kind,
                    "path": path,
                    "filename": filename,
                    "folder": NATIONAL_FOLDER,
                    "year": (2026, 2027, 2025)[index % 3],
                    "identity_digest": f"identity-{kind}-{index}",
                    "content_sha256": sha256(payload).hexdigest(),
                    "size_bytes": len(payload),
                }
            )
    return (
        {
            "schema": "stage12-mf1",
            "country": "us",
            "years": [2026, 2027, 2025],
            "partition_sha256": "p" * 64,
            "bundle": {
                "bundle_manifest_sha256": "b" * 64,
                "policyengine_version": "5.2.0",
                "core_package_version": "3.0.0",
                "country_package_version": "1.0.0",
                "data_package_version": "2.0.0",
                "data_artifact_revision": "revision",
                "default_dataset": "populace_us_2024",
            },
            "artifacts": artifacts,
        },
        payloads,
    )


def _digest(manifest: dict) -> str:
    return sha256(
        json.dumps(
            manifest,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode()
    ).hexdigest()


def test_fetches_and_verifies_all_cache_files(monkeypatch, tmp_path) -> None:
    manifest, payloads = _manifest()
    monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
    monkeypatch.setenv("STAGE12_BUNDLE_MANIFEST_SHA256", "b" * 64)
    monkeypatch.setenv("STAGE12_CACHE_MANIFEST_DIGEST", _digest(manifest))

    fetch_prebuilt_cache(
        "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
    )

    assert len(list((tmp_path / NATIONAL_FOLDER).glob("*.h5"))) == 63
    assert (tmp_path / ".stage12-cache-manifest.json").exists()


def test_rejects_foreign_or_corrupt_cache(monkeypatch, tmp_path) -> None:
    manifest, payloads = _manifest()
    monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
    monkeypatch.setenv("STAGE12_BUNDLE_MANIFEST_SHA256", "different")
    monkeypatch.setenv("STAGE12_CACHE_MANIFEST_DIGEST", _digest(manifest))
    with pytest.raises(RuntimeError, match="another installed bundle"):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
        )

    monkeypatch.setenv("STAGE12_BUNDLE_MANIFEST_SHA256", "b" * 64)
    corrupt_path = manifest["artifacts"][0]["path"]
    payloads[corrupt_path] = b"corrupt"
    with pytest.raises(RuntimeError, match=r"size differs|digest differs"):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
        )


def _use_deployment(monkeypatch, tmp_path, manifest: dict) -> None:
    monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
    monkeypatch.setenv("STAGE12_BUNDLE_MANIFEST_SHA256", "b" * 64)
    monkeypatch.setenv("STAGE12_CACHE_MANIFEST_DIGEST", _digest(manifest))


def _without_one_baseline(manifest: dict) -> None:
    manifest["artifacts"] = manifest["artifacts"][:-1]


@pytest.mark.parametrize(
    ("change", "error", "message"),
    [
        pytest.param(
            lambda manifest: manifest.update(schema="stage12-mf0"),
            RuntimeError,
            "^Prebuilt cache manifest schema is unsupported$",
            id="schema",
        ),
        pytest.param(
            lambda manifest: manifest.update(bundle=None),
            RuntimeError,
            "^Prebuilt cache manifest names another installed bundle$",
            id="no-bundle",
        ),
        pytest.param(
            lambda manifest: manifest.update(years=[2026, 2027]),
            RuntimeError,
            "^Prebuilt cache manifest has an unexpected year set$",
            id="years",
        ),
        pytest.param(
            lambda manifest: manifest.update(artifacts={}),
            TypeError,
            "^Prebuilt cache manifest has no artifact list$",
            id="no-artifact-list",
        ),
        pytest.param(
            _without_one_baseline,
            RuntimeError,
            "^Prebuilt cache manifest has an unexpected artifact count$",
            id="artifact-count",
        ),
    ],
)
def test_rejects_a_manifest_before_downloading_anything(
    monkeypatch, tmp_path, change, error, message
) -> None:
    manifest, payloads = _manifest()
    change(manifest)
    _use_deployment(monkeypatch, tmp_path, manifest)

    with pytest.raises(error, match=message):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
        )

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("bucket", "has_manifest"),
    [("", True), ("cache-bucket", False)],
    ids=["no-bucket", "no-manifest"],
)
def test_rejects_a_deployment_without_a_bucket_or_manifest(
    monkeypatch, tmp_path, bucket, *, has_manifest
) -> None:
    manifest, payloads = _manifest()
    _use_deployment(monkeypatch, tmp_path, manifest)

    with pytest.raises(
        RuntimeError, match=r"^Prebuilt cache deployment has no bucket or manifest$"
    ):
        fetch_prebuilt_cache(
            bucket,
            manifest if has_manifest else None,
            EXPECTED_CONTENTS,
            client=_Client(payloads),
        )


def test_rejects_a_manifest_whose_digest_differs_from_the_deployment(
    monkeypatch, tmp_path
) -> None:
    manifest, payloads = _manifest()
    _use_deployment(monkeypatch, tmp_path, manifest)
    monkeypatch.setenv("STAGE12_CACHE_MANIFEST_DIGEST", "0" * 64)

    with pytest.raises(
        RuntimeError, match=r"^Prebuilt cache manifest digest differs from deployment$"
    ):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
        )

    assert list(tmp_path.iterdir()) == []


def test_rejects_an_artifact_entry_that_is_not_an_object(monkeypatch, tmp_path) -> None:
    manifest, payloads = _manifest()
    manifest["artifacts"].append("not an artifact")
    _use_deployment(monkeypatch, tmp_path, manifest)

    with pytest.raises(TypeError, match=r"^Prebuilt cache artifact entry is invalid$"):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
        )

    assert not (tmp_path / ".stage12-cache-manifest.json").exists()


def _with_artifact(manifest: dict, index: int, **changes) -> None:
    manifest["artifacts"][index] = {**manifest["artifacts"][index], **changes}


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            lambda manifest: _with_artifact(manifest, 0, filename="sub/dataset-0.h5"),
            id="filename-with-a-directory",
        ),
        pytest.param(
            lambda manifest: _with_artifact(
                manifest, 1, filename=manifest["artifacts"][0]["filename"]
            ),
            id="duplicate-filename",
        ),
        pytest.param(
            lambda manifest: _with_artifact(manifest, 0, size_bytes="9"),
            id="size-not-an-integer",
        ),
    ],
)
def test_rejects_invalid_artifact_metadata(monkeypatch, tmp_path, change) -> None:
    manifest, payloads = _manifest()
    change(manifest)
    _use_deployment(monkeypatch, tmp_path, manifest)

    with pytest.raises(
        RuntimeError, match=r"^Prebuilt cache artifact metadata is invalid$"
    ):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
        )


def test_rejects_a_same_size_file_with_another_digest_and_leaves_no_partial(
    monkeypatch, tmp_path
) -> None:
    manifest, payloads = _manifest()
    first_path = manifest["artifacts"][0]["path"]
    payloads[first_path] = bytes(reversed(payloads[first_path]))
    _use_deployment(monkeypatch, tmp_path, manifest)

    with pytest.raises(RuntimeError, match=r"^Prebuilt cache artifact digest differs$"):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
        )

    # Only the empty folder the file would have landed in remains.
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == []


@pytest.mark.parametrize(
    "credentials_encoding",
    ["unset", "object", "string-encoded-object"],
)
def test_builds_its_storage_client_from_the_deployment_credentials(
    monkeypatch, tmp_path, credentials_encoding
) -> None:
    from google.cloud import storage
    from google.oauth2 import service_account

    manifest, payloads = _manifest()
    _use_deployment(monkeypatch, tmp_path, manifest)
    info = {"project_id": "cache-project", "type": "service_account"}
    if credentials_encoding == "object":
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS_JSON", json.dumps(info))
    elif credentials_encoding == "string-encoded-object":
        monkeypatch.setenv(
            "GOOGLE_APPLICATION_CREDENTIALS_JSON", json.dumps(json.dumps(info))
        )
    else:
        monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS_JSON", raising=False)
    credential_infos = []
    client_arguments = []

    def from_service_account_info(value):
        credential_infos.append(value)
        return "service-account-credentials"

    def build_client(**arguments):
        client_arguments.append(arguments)
        return _Client(payloads)

    monkeypatch.setattr(
        service_account.Credentials,
        "from_service_account_info",
        from_service_account_info,
    )
    monkeypatch.setattr(storage, "Client", build_client)

    fetch_prebuilt_cache("cache-bucket", manifest, EXPECTED_CONTENTS)

    if credentials_encoding == "unset":
        assert credential_infos == []
        assert client_arguments == [{}]
    else:
        assert credential_infos == [info]
        assert client_arguments == [
            {"credentials": "service-account-credentials", "project": "cache-project"}
        ]
    assert len(list((tmp_path / NATIONAL_FOLDER).glob("*.h5"))) == 63


REGIONAL_DATASET = "populace_us_2024_acs_local"


def _state_artifact(year: int, state_code: str, **changes) -> tuple[dict, bytes]:
    filename = f"{REGIONAL_DATASET}_year_{year}.h5"
    payload = f"state-{year}-{state_code}".encode()
    artifact = {
        "type": "state_dataset",
        "path": f"state-datasets/us/{year}-{state_code}/{filename}",
        "filename": filename,
        "folder": f"prebuilt/us/{REGIONAL_DATASET}/{state_code}",
        "state_code": state_code,
        "year": year,
        "identity_digest": f"identity-state-{year}-{state_code}",
        "content_sha256": sha256(payload).hexdigest(),
        "size_bytes": len(payload),
        **changes,
    }
    return artifact, payload


def _manifest_with_state_datasets(states=("UT", "WY")) -> tuple[dict, dict]:
    manifest, payloads = _manifest()
    for year in (2026, 2027, 2025):
        for state_code in states:
            artifact, payload = _state_artifact(year, state_code)
            manifest["artifacts"].append(artifact)
            payloads[artifact["path"]] = payload
    return manifest, payloads


def test_places_each_state_file_in_its_state_folder(monkeypatch, tmp_path) -> None:
    manifest, payloads = _manifest_with_state_datasets()
    _use_deployment(monkeypatch, tmp_path, manifest)

    fetch_prebuilt_cache(
        "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
    )

    state_folder = tmp_path / "prebuilt" / "us" / REGIONAL_DATASET
    for year in (2026, 2027, 2025):
        for state_code in ("UT", "WY"):
            stored = state_folder / state_code / f"{REGIONAL_DATASET}_year_{year}.h5"
            assert stored.read_bytes() == f"state-{year}-{state_code}".encode()
    assert len(list((tmp_path / NATIONAL_FOLDER).glob("*.h5"))) == 63


def _state_baseline_artifact(year: int, state_code: str) -> tuple[dict, bytes]:
    filename = f"stage12-bl1-{year}-{state_code}.h5"
    payload = f"state-baseline-{year}-{state_code}".encode()
    artifact = {
        "type": "state_baseline",
        "path": f"baselines/us/{year}-{state_code}/{filename}",
        "filename": filename,
        "folder": f"prebuilt/us/{REGIONAL_DATASET}/{state_code}",
        "state_code": state_code,
        "region": f"state/{state_code.lower()}",
        "year": year,
        "identity_digest": f"identity-state-baseline-{year}-{state_code}",
        "content_sha256": sha256(payload).hexdigest(),
        "size_bytes": len(payload),
    }
    return artifact, payload


def _manifest_with_state_baselines(states=("UT", "WY")) -> tuple[dict, dict]:
    manifest, payloads = _manifest_with_state_datasets(states)
    for year in (2026, 2027, 2025):
        for state_code in states:
            artifact, payload = _state_baseline_artifact(year, state_code)
            manifest["artifacts"].append(artifact)
            payloads[artifact["path"]] = payload
    return manifest, payloads


def test_places_each_state_baseline_beside_its_state_file(
    monkeypatch, tmp_path
) -> None:
    manifest, payloads = _manifest_with_state_baselines()
    _use_deployment(monkeypatch, tmp_path, manifest)

    fetch_prebuilt_cache(
        "cache-bucket", manifest, WITH_STATE_BASELINES, client=_Client(payloads)
    )

    state_folder = tmp_path / "prebuilt" / "us" / REGIONAL_DATASET
    for year in (2026, 2027, 2025):
        for state_code in ("UT", "WY"):
            folder = state_folder / state_code
            assert (folder / f"stage12-bl1-{year}-{state_code}.h5").read_bytes() == (
                f"state-baseline-{year}-{state_code}".encode()
            )
            assert (folder / f"{REGIONAL_DATASET}_year_{year}.h5").is_file()
    assert len(list((tmp_path / NATIONAL_FOLDER).glob("*.h5"))) == 63


def _drop_one_state_baseline(manifest: dict) -> None:
    manifest["artifacts"] = [
        item
        for item in manifest["artifacts"]
        if not (item["type"] == "state_baseline" and item["year"] == 2027)
        or item["state_code"] != "WY"
    ]


def _repeat_one_state_baseline(manifest: dict) -> None:
    first = next(
        item for item in manifest["artifacts"] if item["type"] == "state_baseline"
    )
    manifest["artifacts"] = [
        first
        if item["type"] == "state_baseline"
        and item["year"] == 2025
        and item["state_code"] == "WY"
        else item
        for item in manifest["artifacts"]
    ]


@pytest.mark.parametrize(
    ("change", "expected_contents"),
    [
        pytest.param(_drop_one_state_baseline, WITH_STATE_BASELINES, id="one-missing"),
        pytest.param(
            _repeat_one_state_baseline, WITH_STATE_BASELINES, id="one-listed-twice"
        ),
        pytest.param(lambda _manifest: None, EXPECTED_CONTENTS, id="none-expected"),
    ],
)
def test_rejects_state_baselines_unlike_the_state_files_before_downloading(
    monkeypatch, tmp_path, change, expected_contents
) -> None:
    manifest, payloads = _manifest_with_state_baselines()
    change(manifest)
    _use_deployment(monkeypatch, tmp_path, manifest)

    with pytest.raises(
        RuntimeError,
        match=(
            r"^Prebuilt cache manifest's state baselines differ from its state "
            r"datasets$"
        ),
    ):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, expected_contents, client=_Client(payloads)
        )

    assert list(tmp_path.iterdir()) == []


def test_rejects_missing_state_baselines_the_deployment_expects(
    monkeypatch, tmp_path
) -> None:
    manifest, payloads = _manifest_with_state_datasets()
    _use_deployment(monkeypatch, tmp_path, manifest)

    with pytest.raises(RuntimeError, match="state baselines differ"):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, WITH_STATE_BASELINES, client=_Client(payloads)
        )

    assert list(tmp_path.iterdir()) == []


def _drop_one_state_file(manifest: dict) -> None:
    manifest["artifacts"] = [
        item
        for item in manifest["artifacts"]
        if not (item["type"] == "state_dataset" and item["year"] == 2027)
        or item["state_code"] != "WY"
    ]


def _add_unknown_type(manifest: dict) -> None:
    manifest["artifacts"].append({**manifest["artifacts"][0], "type": "mystery"})


@pytest.mark.parametrize(
    ("change", "message"),
    [
        pytest.param(
            _drop_one_state_file,
            "^Prebuilt cache manifest's state datasets differ between years$",
            id="state-missing-in-one-year",
        ),
        pytest.param(
            _add_unknown_type,
            "^Prebuilt cache manifest has an unexpected artifact type$",
            id="unknown-type",
        ),
    ],
)
def test_rejects_inconsistent_state_datasets_before_downloading(
    monkeypatch, tmp_path, change, message
) -> None:
    manifest, payloads = _manifest_with_state_datasets()
    change(manifest)
    _use_deployment(monkeypatch, tmp_path, manifest)

    with pytest.raises(RuntimeError, match=message):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
        )

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "folder",
    [
        f"/prebuilt/us/{REGIONAL_DATASET}/UT",
        "prebuilt/us/../../escape",
        f"prebuilt/us/./{REGIONAL_DATASET}/UT",
        f"prebuilt/us//{REGIONAL_DATASET}/UT",
        f"prebuilt\\us\\{REGIONAL_DATASET}\\UT",
        f"state-datasets/{REGIONAL_DATASET}/UT",
        "prebuilt/us",
        f"prebuilt/uk/{REGIONAL_DATASET}/UT",
        "",
        None,
    ],
)
def test_rejects_an_unsafe_state_folder_before_downloading(
    monkeypatch, tmp_path, folder
) -> None:
    manifest, payloads = _manifest_with_state_datasets()
    manifest["artifacts"][-1]["folder"] = folder
    _use_deployment(monkeypatch, tmp_path, manifest)

    with pytest.raises(
        RuntimeError, match=r"^Prebuilt cache artifact metadata is invalid$"
    ):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
        )

    assert list(tmp_path.iterdir()) == []


def test_rejects_two_entries_for_one_state_file_before_downloading(
    monkeypatch, tmp_path
) -> None:
    manifest, payloads = _manifest_with_state_datasets()
    repeated = dict(manifest["artifacts"][-1])
    manifest["artifacts"].append({**repeated, "path": "state-datasets/us/other/x.h5"})
    payloads["state-datasets/us/other/x.h5"] = payloads[repeated["path"]]
    _use_deployment(monkeypatch, tmp_path, manifest)

    with pytest.raises(
        RuntimeError, match=r"^Prebuilt cache artifact metadata is invalid$"
    ):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, EXPECTED_CONTENTS, client=_Client(payloads)
        )

    assert list(tmp_path.iterdir()) == []


# The UK cache: the national and dense year files for each year, and the
# UK-wide baseline on each, in the two datasets' prebuilt folders.
UK_FOLDERS = (
    "prebuilt/uk/populace_uk_2024/all",
    "prebuilt/uk/populace_uk_2024_dense/all",
)
UK_EXPECTED_CONTENTS = {
    "years": [2026, 2027, 2028],
    "artifact_counts": {"dataset": 6, "baseline": 6},
    "state_baselines": False,
}


def _uk_manifest() -> tuple[dict, dict[str, bytes]]:
    manifest, _us_payloads = _manifest()
    artifacts = []
    payloads = {}
    for kind in ("dataset", "baseline"):
        for year in (2026, 2027, 2028):
            for folder in UK_FOLDERS:
                filename = f"{kind}-{year}-{folder.split('/')[2]}.h5"
                path = f"{kind}s/uk/{year}/{filename}"
                payload = path.encode()
                payloads[path] = payload
                artifacts.append(
                    {
                        "type": kind,
                        "path": path,
                        "filename": filename,
                        "folder": folder,
                        "year": year,
                        "identity_digest": f"identity-{path}",
                        "content_sha256": sha256(payload).hexdigest(),
                        "size_bytes": len(payload),
                    }
                )
    return (
        {
            **manifest,
            "country": "uk",
            "years": [2026, 2027, 2028],
            "bundle": {**manifest["bundle"], "default_dataset": "populace_uk_2024"},
            "artifacts": artifacts,
        },
        payloads,
    )


def test_a_uk_manifest_is_checked_against_the_uk_digest(monkeypatch, tmp_path) -> None:
    manifest, payloads = _uk_manifest()
    monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
    monkeypatch.setenv("STAGE12_BUNDLE_MANIFEST_SHA256", "b" * 64)
    monkeypatch.delenv("STAGE12_CACHE_MANIFEST_DIGEST", raising=False)
    monkeypatch.setenv("STAGE12_UK_CACHE_MANIFEST_DIGEST", _digest(manifest))

    installed = outcome_of(
        lambda: fetch_prebuilt_cache(
            "cache-bucket", manifest, UK_EXPECTED_CONTENTS, client=_Client(payloads)
        )
    )

    assert installed is None
    for folder in UK_FOLDERS:
        assert len(list((tmp_path / folder).glob("*.h5"))) == 6
    assert (tmp_path / ".stage12-cache-manifest.json").read_bytes() == json.dumps(
        manifest, sort_keys=True, separators=(",", ":")
    ).encode()

    # The US digest's variable never admits a UK manifest.
    monkeypatch.delenv("STAGE12_UK_CACHE_MANIFEST_DIGEST")
    monkeypatch.setenv("STAGE12_CACHE_MANIFEST_DIGEST", _digest(manifest))
    with pytest.raises(RuntimeError, match="digest differs from deployment"):
        fetch_prebuilt_cache(
            "cache-bucket", manifest, UK_EXPECTED_CONTENTS, client=_Client(payloads)
        )


def test_the_digest_variable_names_match_the_packages():
    # The download step keeps its own copy, since it imports nothing from
    # the package.
    assert (
        prebuilt_cache_image._CACHE_MANIFEST_DIGEST_ENV_NAMES
        == store.CACHE_MANIFEST_DIGEST_ENV_NAMES
    )
