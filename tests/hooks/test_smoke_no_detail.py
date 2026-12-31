"""A failed smoke check on a public runner names itself and keeps its detail (#1810): the detail is a tail of the
server's own log or an object a row was given, and ci.sh sets CB_SMOKE_NO_DETAIL so that none of it is printed.
A row also says when it starts and how long it took, so a part stopped at its limit names the row it died in.
On a machine, without the variable, the detail stays and no row line is added. No stack, no browser.
"""

from __future__ import annotations

import json
import re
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


@pytest.fixture
def public(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(smoke_common.NO_DETAIL, "1")


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(smoke_common.NO_DETAIL, raising=False)


def test_a_public_run_keeps_the_words_and_drops_the_detail(
        public: None, results: list[tuple[str, str, str]], capsys: pytest.CaptureFixture[str]) -> None:
    assert smoke_common.check("13", False, "the row is fine", DETAIL) is False
    row, verdict, said = results[-1]
    assert (row, verdict, said) == ("13", "FAIL", "the row is fine")
    out = capsys.readouterr().out
    assert "FAIL the row is fine" in out and "code=" not in out and "server.log" not in out


def test_a_machine_keeps_the_detail(
        machine: None, results: list[tuple[str, str, str]]) -> None:
    smoke_common.check("13", False, "the row is fine", DETAIL)
    assert results[-1][2] == f"the row is fine: {DETAIL}"


def test_a_green_check_is_the_same_either_way(
        public: None, results: list[tuple[str, str, str]]) -> None:
    assert smoke_common.check("13", True, "the row is fine", DETAIL) is True
    assert results[-1] == ("13", "PASS", "the row is fine")


def test_a_crash_on_a_public_run_names_its_type_only(public: None) -> None:
    """The text of an exception can carry a login link, a code or an object a row was given."""
    said = smoke_common.crash(RuntimeError(f"bus_info said {DETAIL}"))
    assert said == "row crashed: RuntimeError"


def test_a_crash_on_a_machine_keeps_its_text(machine: None) -> None:
    said = smoke_common.crash(RuntimeError("bus_info said nothing"))
    assert said == "row crashed: RuntimeError: bus_info said nothing"


def test_a_public_run_names_each_row_as_it_starts_and_ends(
        public: None, capsys: pytest.CaptureFixture[str]) -> None:
    smoke_common.progress("13", "start")
    smoke_common.progress("13", "412 s")
    assert capsys.readouterr().out.splitlines() == ["row 13 start", "row 13 412 s"]


def test_a_machine_says_nothing_of_its_rows(
        machine: None, capsys: pytest.CaptureFixture[str]) -> None:
    smoke_common.progress("13", "start")
    assert capsys.readouterr().out == ""


def test_the_record_of_a_run_holds_numbers_and_a_boolean_only(
        public: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A part prints this record whatever its log holds: the row, the check's place and ok or not, no text - and
    where each row stands with its seconds, which names a slow row even when the log stays withheld."""
    record = tmp_path / "results"
    monkeypatch.setenv(smoke_common.RECORD, str(record))
    smoke_common.progress("13", "start")
    smoke_common.check("13", True, "a check whose words must not stand in the record", DETAIL)
    smoke_common.check("13", False, "another one", DETAIL)
    smoke_common.progress("13", "412 s")
    said = [json.loads(line) for line in record.read_text().splitlines()]
    assert [line for line in said if "check" in line] == [
        {"row": 13, "check": 1, "ok": True}, {"row": 13, "check": 2, "ok": False}]
    marks = [line for line in said if "start" in line]
    assert [mark["start"] for mark in marks] == [True, False]
    assert all(mark["row"] == 13 and isinstance(mark["at"], int) for mark in marks)
    assert set().union(*(line.keys() for line in said)) == {"row", "check", "ok", "at", "start"}
    assert not any(isinstance(value, str) for line in said for value in line.values())


def test_a_crash_is_in_the_record_though_no_check_failed(
        public: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A row can end in a crash the rows call `bad` with, and `long` then read 902 results and not one red."""
    record = tmp_path / "results"
    monkeypatch.setenv(smoke_common.RECORD, str(record))
    smoke_common.progress("22", "start")
    smoke_common.check("22", True, "the row is fine")
    smoke_common.bad("22", smoke_common.crash(RuntimeError("boom")))
    said = [json.loads(line) for line in record.read_text().splitlines() if "check" in line]
    assert said == [{"row": 22, "check": 1, "ok": True}, {"row": 22, "check": 2, "ok": False}]


def test_a_run_without_a_record_writes_nothing(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(smoke_common.RECORD, raising=False)
    smoke_common.check("13", True, "the row is fine")
    assert list(tmp_path.iterdir()) == []


def test_a_login_that_does_not_happen_says_why_in_fixed_words(
        capsys: pytest.CaptureFixture[str]) -> None:
    """A quick start logs an agent in over TLS and the approval can fail twice over: no link, or the approver's no.
    Which of the two is one line of fixed words - never the approver's output, which carries link, code and password."""
    assert smoke_common._why_login(False, None) == "no link on the stderr"
    assert smoke_common._why_login(True, 1) == "approve.py exit 1"
    assert smoke_common._why_login(True, None) == "no link on the stderr"


def test_the_run_loop_uses_both_lines_and_the_old_host_is_out_of_secrets() -> None:
    """The row lines come from the loop `smoke.py` runs, and a checkout copy under `secrets/` would withhold the
    whole log of `long`: both are the wiring that no unit test of the two functions can see."""
    smoke = (COMPOSE / "smoke.py").read_text()
    assert 'progress(key, "start")' in smoke and "progress(key, f\"{time.monotonic() - from_:.0f} s\")" in smoke
    assert "crash(exc)" in smoke and "row crashed: {type(exc).__name__}: {exc}" not in smoke
    ci = (COMPOSE / "ci.sh").read_text()
    assert 'export CB_SMOKE_RESULTS="$LOGS/results"' in ci and 'results "$CB_SMOKE_RESULTS"' in ci
    persondm = (COMPOSE / "smoke_rows_persondm.py").read_text()
    assert not re.search(r"secrets.*host-", persondm) and "tempfile.mkdtemp(" in persondm
    assert "tempfile.gettempdir()" not in persondm   # a name another user of /tmp can guess is not run here
