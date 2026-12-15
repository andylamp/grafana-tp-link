# Copyright (c) 2026 grafana-tp-link contributors
# SPDX-License-Identifier: GPL-3.0-only

"""Validate optional UniFi selection, credential references, and read-only CA mounts."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from grafana_tp_link import configuration
from tests.integration import support
from tests.integration.support import mapping, prepare_checkout

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """Create sanitized settings using only documentation addresses.

    Returns
    -------
    Path
        Disposable checkout with both backend configurations available.
    """
    settings = prepare_checkout(tmp_path)
    tapo = mapping(mapping(mapping(settings["exporter"])["exporters"])["tapo"])
    tapo["devices"] = ["192.0.2.10"]
    backends = mapping(mapping(settings["exporter"])["exporters"])
    backends["unifi_air"] = {"enabled": True, "host": "protect.example"}
    (tmp_path / "config/stack.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    return tmp_path


def update_backend(checkout: Path, name: str, **values: object) -> None:
    """Change only a selected fixture backend."""
    path = checkout / "config/stack.yaml"
    settings = yaml.safe_load(path.read_text())
    settings["exporter"]["exporters"][name].update(values)
    path.write_text(yaml.safe_dump(settings), encoding="utf-8")


@pytest.mark.parametrize(("tapo", "unifi"), [(True, False), (False, True), (True, True)])
def test_only_enabled_backend_jobs_are_rendered(checkout: Path, *, tapo: bool, unifi: bool) -> None:
    """Separate paths preserve Tapo job/target identity and permit UniFi-only installations."""
    update_backend(checkout, "tapo", enabled=tapo, devices=["192.0.2.10"] if tapo else [])
    update_backend(checkout, "unifi_air", enabled=unifi)
    effective = configuration.load_configuration(checkout, {})
    runtime = configuration.render_configuration(checkout, effective)
    jobs = yaml.safe_load((runtime / "prometheus.yml").read_text())["scrape_configs"]
    exporters = {job["job_name"]: job for job in jobs if job["job_name"] != "prometheus"}
    assert ("pyprom-exporters" in exporters) is tapo
    assert (configuration.UNIFI_JOB in exporters) is unifi
    for name, path in (("pyprom-exporters", "/metrics/tapo"), (configuration.UNIFI_JOB, "/metrics/unifi-air-quality")):
        if name in exporters:
            assert exporters[name]["metrics_path"] == path
            assert exporters[name]["static_configs"] == [{"targets": ["exporter:8090"]}]


def test_no_enabled_backend_is_rejected(checkout: Path) -> None:
    """Normal startup cannot publish an exporter with no selected routes."""
    update_backend(checkout, "tapo", enabled=False)
    update_backend(checkout, "unifi_air", enabled=False)
    with pytest.raises(ValueError, match="At least one"):
        configuration.load_configuration(checkout, {})


@pytest.mark.parametrize("name", ["tapo", "unifi_air"])
@pytest.mark.parametrize("value", [None, "false", 0, 1])
def test_enabled_flags_require_yaml_booleans(checkout: Path, name: str, value: object) -> None:
    """Strings or numbers cannot silently select a backend."""
    update_backend(checkout, name, enabled=value)
    with pytest.raises(ValueError, match="enabled must be a boolean"):
        configuration.load_configuration(checkout, {})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("host", ""),
        ("host", "https://protect.example"),
        ("host", "user@protect.example"),
        ("host", "protect_invalid.example"),
        ("host", "fe80::1%eth0"),
        ("port", True),
        ("port", 0),
        ("port", 65536),
        ("port", "443"),
        ("refresh_interval", 0),
        ("refresh_interval", 0.5),
        ("refresh_interval", True),
        ("request_timeout", 0),
        ("request_timeout", -1),
        ("request_timeout", True),
        ("request_timeout", float("inf")),
        ("request_timeout", float("nan")),
        ("username_env_key", ""),
        ("password_env_key", "PRIVATE ${VALUE}"),
        ("ca_file", ""),
        ("ca_file", "PRIVATE\0VALUE"),
        ("ca_file", False),
        ("verify_ssl", False),
    ],
)
def test_invalid_unifi_settings_fail_privately_before_rendering(checkout: Path, key: str, value: object) -> None:
    """Endpoint, deadline, credential-key and TLS errors cannot create runtime files."""
    update_backend(checkout, "unifi_air", **{key: value})
    with pytest.raises(ValueError, match=r"must|positive|finite|settings") as error:
        configuration.load_configuration(checkout, {})
    assert "PRIVATE" not in str(error.value)
    assert not (checkout / ".runtime").exists()


def test_disabled_unifi_needs_no_controller_or_credentials(checkout: Path) -> None:
    """Legacy Tapo installations do not gain controller connections or secret references."""
    update_backend(checkout, "unifi_air", enabled=False, host="")
    effective = configuration.load_configuration(checkout, {})
    runtime = configuration.render_configuration(checkout, effective)
    compose = yaml.safe_load((runtime / "compose.storage.yaml").read_text())
    assert "exporter" not in compose["services"]


def test_unifi_credentials_are_references_only(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Custom environment identifiers are forwarded without resolving or persisting secrets."""
    keys = {"username_env_key": "AIR_USER", "password_env_key": "AIR_PASSWORD"}  # pragma: allowlist secret
    update_backend(checkout, "unifi_air", **keys)
    monkeypatch.setenv("AIR_USER", "PRIVATE_TEST_USER")
    monkeypatch.setenv("AIR_PASSWORD", "PRIVATE_TEST_SECRET")
    effective = configuration.load_configuration(checkout, {})
    runtime = configuration.render_configuration(checkout, effective)
    compose = yaml.safe_load((runtime / "compose.storage.yaml").read_text())
    assert compose["services"]["exporter"]["environment"] == {
        "AIR_USER": "${AIR_USER:-}",
        "AIR_PASSWORD": "${AIR_PASSWORD:-}",
    }
    assert "PRIVATE_TEST" not in json.dumps(effective)
    assert all("PRIVATE_TEST" not in path.read_text() for path in runtime.iterdir())


def test_ca_bind_is_literal_read_only_and_does_not_create_source(checkout: Path) -> None:
    """CA paths resolve from the checkout without copying secrets or changing source YAML."""
    source = checkout / "certificates $cache/controller.pem"
    update_backend(checkout, "unifi_air", ca_file="certificates $cache/controller.pem")
    config = checkout / "config/stack.yaml"
    original = config.read_bytes()
    effective = configuration.load_configuration(checkout, {})
    runtime = configuration.render_configuration(checkout, effective)
    native: dict[str, Any] = yaml.safe_load((runtime / "exporter.yaml").read_text())
    compose = yaml.safe_load((runtime / "compose.storage.yaml").read_text())
    assert native["exporters"]["unifi_air"]["ca_file"] == configuration.UNIFI_CA_TARGET
    assert compose["services"]["exporter"]["volumes"] == [
        {
            "type": "bind",
            "source": str(source).replace("$", "$$"),
            "target": configuration.UNIFI_CA_TARGET,
            "read_only": True,
            "bind": {"create_host_path": False},
        }
    ]
    assert not source.parent.exists()
    assert config.read_bytes() == original
    assert configuration.backend_options(effective, "unifi_air")["ca_file"] == "certificates $cache/controller.pem"


def test_fixture_sanitizer_discards_real_unifi_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No copied user controller, custom credential key, or CA path can reach integration Docker."""
    source = tmp_path / "source"
    prepare_checkout(source)
    keys = {"username_env_key": "REAL_USER", "password_env_key": "REAL_PASSWORD"}  # pragma: allowlist secret
    update_backend(
        source,
        "unifi_air",
        enabled=True,
        host="private-controller.example",
        ca_file="private-ca.pem",
        **keys,
    )
    monkeypatch.setattr(support, "ROOT", source)
    result = prepare_checkout(tmp_path / "isolated")
    assert configuration.backend_options(result, "unifi_air") == {"enabled": False}


def test_disabled_tapo_does_not_forward_its_secret_references(checkout: Path) -> None:
    """UniFi-only operation does not inherit credentials for its inactive peer."""
    update_backend(
        checkout,
        "tapo",
        enabled=False,
        discovery_options={
            "tapo_username_env_key": "UNUSED_USER",
            "tapo_password_env_key": "UNUSED_PASSWORD",  # pragma: allowlist secret
        },
    )
    runtime = configuration.render_configuration(checkout, configuration.load_configuration(checkout, {}))
    environment = yaml.safe_load((runtime / "compose.storage.yaml").read_text())["services"]["exporter"]["environment"]
    assert "UNUSED_USER" not in environment
    assert "UNUSED_PASSWORD" not in environment
    assert not environment["TP_LINK_USERNAME"]
    assert not environment["TP_LINK_PASSWORD"]
    assert environment["UNIFI_PROTECT_USERNAME"] == "${UNIFI_PROTECT_USERNAME:-}"
