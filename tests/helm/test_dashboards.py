"""The shipped Grafana dashboards, read as files (no helm needed)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

FILES = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "choirbus" / "files"


@pytest.mark.parametrize("name", ["dashboard.json", "dashboard-nats.json"])
def test_every_stat_tile_sets_its_own_color_or_thresholds(name):
    """A stat tile with neither gets Grafana's default, red from 80, so healthy numbers show red."""
    panels = json.loads((FILES / name).read_text())["panels"]
    panels += [inner for p in panels for inner in p.get("panels", [])]  # a collapsed row holds its own
    stats = [p for p in panels if p["type"] == "stat"]
    assert stats
    bare = []
    for p in stats:
        defaults = p.get("fieldConfig", {}).get("defaults", {})
        mode = defaults.get("color", {}).get("mode", "thresholds")
        if mode == "thresholds" and not defaults.get("thresholds", {}).get("steps"):
            bare.append(p["title"])
    assert not bare
