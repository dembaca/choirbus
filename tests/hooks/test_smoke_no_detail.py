"""A failed smoke check on a public runner names itself and keeps its detail (#1810): the detail is a tail of the
server's own log or an object a row was given, and ci.sh sets CB_SMOKE_NO_DETAIL so that none of it is printed.
On a machine, without the variable, the detail stays. No stack, no browser.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

COMPOSE = Path(__file__).resolve().parents[2] / "dev" / "compose"
sys.path.insert(0, str(COMPOSE))

import smoke_common  # noqa: E402 - after the path, the module is one of the stack's own

DETAIL = "http://127.0.0.1:8747/me?code=ABCD-1234 and a tail of server.log"


@pytest.fixture
def results() -> list[tuple[str, str, str]]:
    before = list(smoke_common.results)
    yield smoke_common.results
    smoke_common.results[:] = before


def test_a_public_run_keeps_the_words_and_drops_the_detail(
        monkeypatch: pytest.MonkeyPatch, results: list[tuple[str, str, str]],
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv(smoke_common.NO_DETAIL, "1")
    assert smoke_common.check("13", False, "the row is fine", DETAIL) is False
    row, verdict, said = results[-1]
    assert (row, verdict, said) == ("13", "FAIL", "the row is fine")
    out = capsys.readouterr().out
    assert "FAIL the row is fine" in out and "code=" not in out and "server.log" not in out


def test_a_machine_keeps_the_detail(
        monkeypatch: pytest.MonkeyPatch, results: list[tuple[str, str, str]]) -> None:
    monkeypatch.delenv(smoke_common.NO_DETAIL, raising=False)
    smoke_common.check("13", False, "the row is fine", DETAIL)
    assert results[-1][2] == f"the row is fine: {DETAIL}"


def test_a_green_check_is_the_same_either_way(
        monkeypatch: pytest.MonkeyPatch, results: list[tuple[str, str, str]]) -> None:
    monkeypatch.setenv(smoke_common.NO_DETAIL, "1")
    assert smoke_common.check("13", True, "the row is fine", DETAIL) is True
    assert results[-1] == ("13", "PASS", "the row is fine")
