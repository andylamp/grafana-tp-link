# Copyright (c) 2026 grafana-tp-link contributors
# SPDX-License-Identifier: GPL-3.0-only

"""Exercise real independent backend routes with a refused loopback controller only."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest
import yaml

from tests.integration.support import create_stack, mapping, wait_for

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_STACK_INTEGRATION") != "1", reason="Set RUN_STACK_INTEGRATION=1 to start Docker"
    ),
]

PROBE = """
import json
import urllib.error
import urllib.request
from prometheus_client.parser import text_string_to_metric_families
report = {}
for path in ('/metrics', '/metrics/tapo', '/metrics/unifi-air-quality'):
    try:
        with urllib.request.urlopen('http://127.0.0.1:PORT' + path, timeout=5) as response:
            report[path] = {'status': response.status, 'body': response.read().decode()}
    except urllib.error.HTTPError as error:
        report[path] = {'status': error.code, 'body': ''}
body = report['/metrics/unifi-air-quality']['body']
report['unifi'] = {
    sample.name: sample.value for family in text_string_to_metric_families(body) for sample in family.samples
}
print(json.dumps(report))
"""


@pytest.mark.parametrize("tapo_enabled", [True, False], ids=["mixed", "unifi-only"])
def test_refused_controller_does_not_block_enabled_routes(tmp_path: Path, *, tapo_enabled: bool) -> None:
    """A real candidate serves failure diagnostics independently and never probes a real controller."""
    stack = create_stack(tmp_path)
    native = mapping(yaml.safe_load(stack.exporter_config.read_text()))
    backends = mapping(native["exporters"])
    mapping(backends["tapo"])["enabled"] = tapo_enabled
    backends["unifi_air"] = {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 9,
        "refresh_interval": 1,
        "request_timeout": 0.2,
    }
    selected = tmp_path / "refused-controller.yaml"
    selected.write_text(yaml.safe_dump(native))
    model = mapping(json.loads(stack.compose_file.read_text()))
    exporter = mapping(mapping(model["services"])["exporter"])
    environment = mapping(exporter["environment"])
    environment.update(
        {
            "UNIFI_PROTECT_USERNAME": "isolated-test-user",
            "UNIFI_PROTECT_PASSWORD": "isolated-test-password",  # pragma: allowlist secret
        }
    )
    mounts = exporter["volumes"]
    assert isinstance(mounts, list)
    for value in mounts:
        mount = mapping(value)
        if mount["target"] == "/etc/pyprom-exporters/config.yaml":
            mount["source"] = str(selected)
    stack.compose_file.write_text(json.dumps(model))
    try:
        stack.compose("up", "-d", "--wait", "--wait-timeout", "120", "exporter")

        def probe() -> dict[str, object]:
            """Read only this exporter's loopback endpoints after a failed controller poll.

            Returns
            -------
            dict[str, object]
                A report once the real controller failure counter has increased.
            """
            report = mapping(
                json.loads(
                    stack.compose(
                        "exec",
                        "-T",
                        "exporter",
                        "python",
                        "-",
                        input_text=PROBE.replace("PORT", str(stack.exporter_port)),
                    )
                )
            )
            metrics = mapping(report["unifi"])
            return report if float(str(metrics.get("unifi_air_refresh_failures_total", 0))) >= 1 else {}

        report = mapping(wait_for(probe))
        assert mapping(report["/metrics"])["status"] == 404
        assert mapping(report["/metrics/tapo"])["status"] == (200 if tapo_enabled else 404)
        assert mapping(report["/metrics/unifi-air-quality"])["status"] == 200
        assert mapping(report["unifi"])["unifi_air_controller_up"] == 0
        assert "unifi_air_co2_ppm" not in mapping(report["unifi"])
        assert "unifi_air_" not in str(mapping(report["/metrics/tapo"])["body"])
        assert "tapo_" not in str(mapping(report["/metrics/unifi-air-quality"])["body"])
    finally:
        stack.compose("down", "--volumes", "--remove-orphans", "--timeout", "10")
