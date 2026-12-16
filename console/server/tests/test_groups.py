"""The shared group vectors (tests/vectors/groups.json): the login service's
twin (services/auth/internal/token/groups_test.go, InGroup and CheckGroup) reads
the same file, so the console and the login service match the operator group
alike. The start refuses a group that can never match."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from console_server import config

VECTORS = json.loads((Path(__file__).resolve().parents[3] / "tests" / "vectors"
                      / "groups.json").read_text())


@pytest.mark.parametrize("row", VECTORS["match"], ids=lambda r: f"{r['group']}~{r['claims']}")
def test_in_group(row: dict) -> None:
    assert config.in_group(row["claims"], row["group"]) is row["in"]


@pytest.mark.parametrize("name", VECTORS["accepted"])
def test_check_group_accepts(name: str) -> None:
    assert config.check_group(name) is None


@pytest.mark.parametrize("name", VECTORS["refused"])
def test_check_group_refuses(name: str) -> None:
    assert config.check_group(name)


@pytest.mark.parametrize("group,ok", [("ops", True), ("/ops", True), ("/a/b", True),
                                      ("/", False), ("ops/", False), ("a b", False)])
def test_the_start_checks_the_operators_group(monkeypatch: pytest.MonkeyPatch,
                                              group: str, ok: bool) -> None:
    for k, v in {"CB_CONSOLE_PUBLIC_URL": "https://console.example",
                 "CB_CONSOLE_ISSUER": "https://kc", "CB_CONSOLE_CLIENT_ID": "console",
                 "CB_CONSOLE_NATS_URL": "nats://127.0.0.1:4222",
                 "CB_CONSOLE_OPERATOR_GROUP": group}.items():
        monkeypatch.setenv(k, v)
    if ok:
        assert config.find().operator_group == group
    else:
        with pytest.raises(config.ConfigError, match="CB_CONSOLE_OPERATOR_GROUP"):
            config.find()
