"""Deployment-marker recording: typed marker assembly plus the store write.

The deployed/<env>.json marker is the artifact GC's liveness signal, so
main() writes through the real store client seam (faked here) and any
write failure propagates — a deploy that cannot record itself goes red.
"""

from datetime import datetime

import pytest
from policyengine_simulation_executor.precompute_models import DeployedMarker
from src.modal.utils import record_deployment


def _github_env():
    return {
        "POLICYENGINE_VERSION": "4.22.0",
        "POLICYENGINE_US_VERSION": "1.3.0",
        "POLICYENGINE_UK_VERSION": "2.9.0",
        "US_DATA_VERSION": "1.2.3",
        "UK_DATA_VERSION": "3.4.5",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "PolicyEngine/policyengine-sim-api",
        "GITHUB_RUN_ID": "12345",
        "GITHUB_SHA": "abc123",
    }


class TestBuildMarker:
    def test_records_the_deploy_identity(self):
        assert "uk_manifest_digest" in DeployedMarker.model_fields
        marker = record_deployment.build_marker(
            "beta", "digest-1", _github_env(), uk_manifest_digest="uk-digest-1"
        )

        assert marker.environment == "beta"
        assert marker.manifest_digest == "digest-1"
        assert marker.uk_manifest_digest == "uk-digest-1"
        assert marker.policyengine_version == "4.22.0"
        assert marker.us_version == "1.3.0"
        assert marker.uk_version == "2.9.0"
        assert marker.us_data_version == "1.2.3"
        assert marker.uk_data_version == "3.4.5"
        assert marker.github_run_id == "12345"
        assert marker.github_run_url == (
            "https://github.com/PolicyEngine/policyengine-sim-api/actions/runs/12345"
        )
        assert marker.github_sha == "abc123"

    def test_timestamp_is_utc_iso8601(self):
        marker = record_deployment.build_marker("beta", "d", {})
        parsed = datetime.fromisoformat(marker.deployed_at)
        assert parsed.utcoffset() is not None
        assert parsed.utcoffset().total_seconds() == 0

    def test_missing_env_yields_empty_fields_not_errors(self):
        marker = record_deployment.build_marker("prod", "d", {})
        assert marker.github_run_url == ""
        assert marker.policyengine_version == ""


class TestMain:
    def test_writes_the_marker_through_the_store(self, monkeypatch):
        assert "uk_manifest_digest" in DeployedMarker.model_fields
        writes = []

        class FakeStore:
            def __init__(self, bucket_name=None, **kwargs):
                pass

            def write_deployed_marker(self, environment, payload):
                writes.append((environment, payload))

        monkeypatch.setattr(record_deployment, "ArtifactStore", FakeStore)
        monkeypatch.setattr(
            "sys.argv",
            [
                "record_deployment",
                "--environment",
                "beta",
                "--manifest-digest",
                "digest-9",
                "--uk-manifest-digest",
                "uk-digest-9",
            ],
        )

        record_deployment.main()

        assert len(writes) == 1
        environment, payload = writes[0]
        assert environment == "beta"
        # The persisted payload is exactly the model's dump — the wire
        # shape GC will read back.
        assert set(payload) == set(DeployedMarker.model_fields)
        assert payload["manifest_digest"] == "digest-9"
        assert payload["uk_manifest_digest"] == "uk-digest-9"
        assert DeployedMarker.model_validate(payload).environment == "beta"

    def test_requires_both_arguments(self, monkeypatch):
        monkeypatch.setattr("sys.argv", ["record_deployment", "--environment", "beta"])
        with pytest.raises(SystemExit):
            record_deployment.main()

    def test_requires_the_uk_manifest_digest(self, monkeypatch, capsys):
        writes = []

        class FakeStore:
            def __init__(self, bucket_name=None, **kwargs):
                pass

            def write_deployed_marker(self, environment, payload):
                writes.append((environment, payload))

        monkeypatch.setattr(record_deployment, "ArtifactStore", FakeStore)
        monkeypatch.setattr(
            "sys.argv",
            [
                "record_deployment",
                "--environment",
                "beta",
                "--manifest-digest",
                "digest-9",
            ],
        )
        with pytest.raises(SystemExit):
            record_deployment.main()
        assert "--uk-manifest-digest" in capsys.readouterr().err
        assert writes == []


class TestMarkerModel:
    def test_a_marker_written_before_the_uk_digest_still_reads(self):
        """Markers already in the store have no UK digest; they still validate."""
        marker = DeployedMarker.model_validate(
            {
                "environment": "prod",
                "manifest_digest": "digest-1",
                "policyengine_version": "4.22.0",
                "us_version": "1.3.0",
                "uk_version": "2.9.0",
                "us_data_version": "1.2.3",
                "uk_data_version": "3.4.5",
                "github_run_id": "12345",
                "github_run_url": "",
                "github_sha": "abc123",
                "deployed_at": "2026-12-09T00:00:00+00:00",
            }
        )

        assert marker.model_dump().get("uk_manifest_digest") == ""
