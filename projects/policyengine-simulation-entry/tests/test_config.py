from __future__ import annotations

import pytest
from conftest import make_settings
from policyengine_simulation_entry.config import ConfigurationError


def test_production_refuses_disabled_auth():
    with pytest.raises(ConfigurationError, match="cannot be disabled"):
        make_settings(environment="production", auth_required=False).validate()


def test_partial_caller_auth_is_rejected():
    with pytest.raises(ConfigurationError, match="Set both"):
        make_settings(auth_audience="").validate()


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("auth_issuer", "http://caller-auth.example/"),
        ("auth_issuer", "https://caller-auth.example/?tenant=wrong"),
        ("old_gateway_auth_issuer", "http://backend-auth.example/"),
        ("old_gateway_auth_issuer", "https://client:secret@backend-auth.example/"),
    ],
)
def test_auth_issuers_must_be_safe_https_urls(setting, value):
    with pytest.raises(ConfigurationError, match="must"):
        make_settings(**{setting: value}).validate()


@pytest.mark.parametrize(
    "old_gateway_url",
    [
        "https://policyengine-simulation-entry-abc-uc.a.run.app",
        "http://policyengine--policyengine-simulation-gateway-web-app.modal.run",
        "not-a-url",
        (
            "https://policyengine--policyengine-simulation-gateway-web-app.modal.run"
            "/unexpected-path"
        ),
        (
            "https://policyengine--policyengine-simulation-gateway-web-app.modal.run"
            "?wrong=path"
        ),
        (
            "https://policyengine--policyengine-simulation-gateway-web-app.modal.run"
            "#wrong-path"
        ),
    ],
)
def test_old_gateway_must_be_the_https_modal_service(old_gateway_url):
    with pytest.raises(ConfigurationError, match="OLD_GATEWAY_URL must"):
        make_settings(old_gateway_url=old_gateway_url).validate()


def test_complete_configuration_is_valid():
    make_settings().validate()


# The variables the deleted comparison read. A revision still deployed with
# them starts, since the service no longer reads them (E7 · 1).
COMPARISON_VARIABLES = {
    "STAGE12_ENABLED": "2",
    "STAGE12_V2_MANIFEST_NAME": "simulation-api-routing-state",
    "STAGE12_V2_MANIFEST_ENVIRONMENT": "staging",
    "STAGE12_V2_WORKER_VERSION": "not-a-version",
    "STAGE12_DATABASE_URL": "mysql://db.example/stage12",
    "STAGE12_ARTIFACT_BUCKET": "bucket",
    "STAGE12_RETENTION_DAYS": "31",
}


def test_the_settings_read_no_comparison_variable(monkeypatch):
    from dataclasses import fields

    from policyengine_simulation_entry.config import Settings

    assert not [field.name for field in fields(Settings) if "stage12" in field.name]
    assert not hasattr(Settings, "stage12_resources_configured")
    for name, value in COMPARISON_VARIABLES.items():
        monkeypatch.setenv(name, value)

    # STAGE12_ENABLED=2 failed here while the service read it.
    Settings.from_env()


def test_permission_enforcement_defaults_to_log_only(monkeypatch):
    from policyengine_simulation_entry.config import Settings

    monkeypatch.delenv("SIMULATION_ENTRYPOINT_ENFORCE_PERMISSIONS", raising=False)
    assert Settings.from_env().enforce_permissions is False


@pytest.mark.parametrize(("value", "expected"), [("0", False), ("1", True)])
def test_permission_enforcement_accepts_zero_or_one(monkeypatch, value, expected):
    from policyengine_simulation_entry.config import Settings

    monkeypatch.setenv("SIMULATION_ENTRYPOINT_ENFORCE_PERMISSIONS", value)
    assert Settings.from_env().enforce_permissions is expected


@pytest.mark.parametrize("value", ["", "true", "yes", "2", " 1"])
def test_permission_enforcement_rejects_every_value_other_than_zero_or_one(
    monkeypatch,
    value,
):
    from policyengine_simulation_entry.config import Settings

    monkeypatch.setenv("SIMULATION_ENTRYPOINT_ENFORCE_PERMISSIONS", value)
    with pytest.raises(
        ConfigurationError,
        match="SIMULATION_ENTRYPOINT_ENFORCE_PERMISSIONS must be exactly 0 or 1",
    ):
        Settings.from_env()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        pytest.param(
            {
                "environment": "prod",
                "auth_required": False,
                "auth_audience": "",
                "old_gateway_url": "",
            },
            "Caller authentication cannot be disabled in production.",
            id="production-auth-first",
        ),
        pytest.param(
            {"auth_issuer": "", "old_gateway_url": ""},
            "Set both SIMULATION_ENTRYPOINT_AUTH_ISSUER and "
            "SIMULATION_ENTRYPOINT_AUTH_AUDIENCE.",
            id="issuer-without-audience",
        ),
        pytest.param(
            {"auth_issuer": "", "auth_audience": "", "old_gateway_url": ""},
            "Caller authentication is required but issuer/audience are missing.",
            id="required-auth-without-issuer",
        ),
        pytest.param(
            {"auth_issuer": "https://issuer.example/?x=1", "old_gateway_url": ""},
            "SIMULATION_ENTRYPOINT_AUTH_ISSUER must not contain parameters, a "
            "query string, or a fragment.",
            id="caller-issuer-before-backend",
        ),
        pytest.param(
            {
                "old_gateway_url": "",
                "old_gateway_auth_client_id": "",
                "old_gateway_auth_client_secret": "",
            },
            "Missing old-gateway configuration: OLD_GATEWAY_URL, "
            "OLD_GATEWAY_AUTH_CLIENT_ID, OLD_GATEWAY_AUTH_CLIENT_SECRET.",
            id="missing-backend",
        ),
        pytest.param(
            {
                "old_gateway_auth_issuer": "http://issuer.example/",
                "connect_timeout_seconds": 0,
            },
            "OLD_GATEWAY_AUTH_ISSUER must be an absolute HTTPS URL.",
            id="backend-issuer-before-timeouts",
        ),
        pytest.param(
            {"connect_timeout_seconds": 0, "old_gateway_url": "http://x.modal.run"},
            "Old-gateway timeouts must be positive.",
            id="zero-connect-timeout",
        ),
        pytest.param(
            {"request_timeout_seconds": -1.0},
            "Old-gateway timeouts must be positive.",
            id="negative-request-timeout",
        ),
        pytest.param(
            {
                "old_gateway_url": "https://gateway.example",
                "v2_manifest_name": "simulation-api-routing-state",
            },
            "OLD_GATEWAY_URL must point to the existing Modal gateway.",
            id="gateway-host-before-v2-manifest",
        ),
    ],
)
def test_validation_reports_the_first_failed_check(overrides, message):
    with pytest.raises(ConfigurationError) as error:
        make_settings(**overrides).validate()

    assert str(error.value) == message


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({}, id="complete"),
        pytest.param(
            {"auth_required": False, "auth_issuer": "", "auth_audience": ""},
            id="local-without-caller-auth",
        ),
    ],
)
def test_consistent_configuration_validates(overrides):
    make_settings(**overrides).validate()


def test_the_simulation_database_is_optional(monkeypatch):
    from policyengine_simulation_entry.config import Settings

    monkeypatch.delenv("SIMULATION_SERVICE_DATABASE_URL", raising=False)
    settings = Settings.from_env()

    assert settings.simulation_database_url == ""
    make_settings(simulation_database_url="").validate()


def test_the_old_variable_name_no_longer_configures_the_database(monkeypatch):
    """The setting was renamed; a value under the old name is ignored."""
    from policyengine_simulation_entry.config import Settings

    monkeypatch.delenv("SIMULATION_SERVICE_DATABASE_URL", raising=False)
    monkeypatch.setenv(
        "SIMULATION_DATABASE_URL",
        "postgresql://simulation_service:secret@db.example:5432/postgres",
    )

    assert Settings.from_env().simulation_database_url == ""


def test_the_simulation_database_url_is_read_from_the_environment(monkeypatch):
    from policyengine_simulation_entry.config import Settings

    monkeypatch.setenv(
        "SIMULATION_SERVICE_DATABASE_URL",
        "postgresql://simulation_service:secret@db.example:5432/postgres",
    )

    assert Settings.from_env().simulation_database_url == (
        "postgresql://simulation_service:secret@db.example:5432/postgres"
    )


@pytest.mark.parametrize(
    "database_url",
    [
        "postgres://simulation_service:secret@db.example/postgres",
        "postgresql+psycopg://simulation_service:secret@db.example/postgres",
        "mysql://simulation_service:secret@db.example/postgres",
        # The engine refuses these too, so the settings must.
        "postgresql://db.example/postgres",
        "postgresql://simulation_service:secret@db.example",
        " postgresql://simulation_service:secret@db.example/postgres",
    ],
)
def test_the_simulation_database_url_must_be_canonical(database_url):
    with pytest.raises(
        ConfigurationError, match="SIMULATION_SERVICE_DATABASE_URL"
    ) as error:
        make_settings(simulation_database_url=database_url).validate()

    assert "secret" not in str(error.value)


DATABASE_URL = "postgresql://simulation_service:secret@db.example:5432/postgres"


def test_the_v2_manifest_settings_are_read_from_the_environment(monkeypatch):
    from policyengine_simulation_entry.config import Settings

    monkeypatch.setenv("SIMULATION_V2_MODAL_ENVIRONMENT", "staging")
    monkeypatch.setenv("SIMULATION_V2_MANIFEST_NAME", "another-v2-manifest")
    settings = Settings.from_env()

    assert settings.v2_modal_environment == "staging"
    assert settings.v2_manifest_name == "another-v2-manifest"


def test_the_v2_manifest_is_the_published_one_unless_named(monkeypatch):
    from policyengine_simulation_contract.stage12_manifest import (
        V2_VERSION_MANIFEST_NAME,
    )
    from policyengine_simulation_entry.config import Settings

    monkeypatch.delenv("SIMULATION_V2_MODAL_ENVIRONMENT", raising=False)
    monkeypatch.delenv("SIMULATION_V2_MANIFEST_NAME", raising=False)
    settings = Settings.from_env()

    assert settings.v2_modal_environment == ""
    assert settings.v2_manifest_name == V2_VERSION_MANIFEST_NAME


def test_household_calculations_need_the_database_and_the_v2_modal_environment():
    assert not make_settings().household_calculations_configured
    assert not make_settings(
        simulation_database_url=DATABASE_URL
    ).household_calculations_configured
    assert not make_settings(
        v2_modal_environment="staging"
    ).household_calculations_configured
    assert make_settings(
        simulation_database_url=DATABASE_URL, v2_modal_environment="staging"
    ).household_calculations_configured


def test_the_v2_manifest_must_not_reuse_the_v1_storage_name():
    with pytest.raises(ConfigurationError, match="different storage names"):
        make_settings(v2_manifest_name="simulation-api-routing-state").validate()


def test_economy_runs_need_the_database_and_the_v2_modal_environment():
    assert not make_settings().economy_runs_configured
    assert not make_settings(
        simulation_database_url=DATABASE_URL
    ).economy_runs_configured
    assert not make_settings(v2_modal_environment="staging").economy_runs_configured
    assert make_settings(
        simulation_database_url=DATABASE_URL, v2_modal_environment="staging"
    ).economy_runs_configured
