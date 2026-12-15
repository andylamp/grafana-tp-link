# Copyright (c) 2026 grafana-tp-link contributors
# SPDX-License-Identifier: GPL-3.0-only

"""Check portable UniFi dashboard identity, native units, and honest missing-data behavior."""

from __future__ import annotations

import json
from itertools import combinations
from pathlib import Path

from tests.test_dashboard import DATASOURCE

ROOT = Path(__file__).parents[1]


def test_unifi_dashboard_is_portable_and_preserves_missing_data() -> None:
    """Independent identity and explicit selectors keep controller/sensor series separate."""
    dashboard = json.loads((ROOT / "unifi-air-quality.json").read_text())
    assert dashboard["id"] is None
    assert dashboard["uid"] == "unifi-air-quality"
    variables = {item["name"]: item for item in dashboard["templating"]["list"]}
    assert variables["DS_PROMETHEUS"]["type"] == "datasource"
    for name in ("job", "exporter", "host", "sensor"):
        assert variables[name]["multi"] is True
        assert variables[name]["includeAll"] is True
        assert variables[name]["allValue"] == ".*"
        assert variables[name]["datasource"] == DATASOURCE
    assert "unifi_air_controller_up" in variables["job"]["definition"]
    panels = dashboard["panels"]
    assert len({panel["id"] for panel in panels}) == len(panels)
    for panel in panels:
        assert panel["type"] in {"timeseries", "text"}
        for target in panel.get("targets", []):
            assert target["datasource"] == DATASOURCE
            query = target["expr"]
            assert 'job=~"${job}"' in query
            assert 'instance=~"${exporter}"' in query
            assert 'host=~"${host}"' in query
            assert ":regex}" not in query
            assert "or vector(0)" not in query
            assert panel["fieldConfig"]["defaults"]["custom"]["spanNulls"] is False
            if "group_left(name)" in query:
                assert 'sensor_id=~"${sensor}"' in query
                assert "on (job, instance, host, sensor_id)" in query
    for first, second in combinations(panels, 2):
        left, right = first["gridPos"], second["gridPos"]
        horizontal = left["x"] < right["x"] + right["w"] and right["x"] < left["x"] + left["w"]
        vertical = left["y"] < right["y"] + right["h"] and right["y"] < left["y"] + left["h"]
        assert not (horizontal and vertical)
    by_title = {panel["title"]: panel for panel in panels}
    for title, unit in {
        "CO₂": "ppm",
        "Temperature": "celsius",
        "Relative humidity": "percent",
        "VOC index": "short",
        "PM2.5": "suffix: \u00b5g/m³",
    }.items():
        assert by_title[title]["fieldConfig"]["defaults"]["unit"] == unit
    age = by_title["Time since successful API response"]["targets"][0]["expr"]
    assert " > 0)" in age
    assert "time() -" in age
    text = by_title["Reading this dashboard"]["options"]["content"]
    assert "physical" in text
    assert "TVOC" in text
