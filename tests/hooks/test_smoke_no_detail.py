"""A failed smoke check on a public runner names itself and keeps its detail (#1810): the detail is a tail of the
server's own log or an object a row was given, and ci.sh sets CB_SMOKE_NO_DETAIL so that none of it is printed.
A row also says when it starts and how long it took, so a part stopped at its limit names the row it died in.
On a machine, without the variable, the detail stays and no row line is added. No stack, no browser.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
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


ID = "k3j9x7w5k3j9x7w5k3j9x7w5q1"
GATED = "no NATS login starts: the console's served settings are not confirmed"


def test_a_public_run_prints_a_mattermost_id_as_id(
        public: None, capsys: pytest.CaptureFixture[str]) -> None:
    """An id and a token have the same form: the public run prints neither, the machine keeps its line as it was."""
    smoke_common.say(f"posts that name the session, {ID}")
    assert capsys.readouterr().out == "posts that name the session, <id>\n"


def test_a_machine_keeps_the_id(machine: None, capsys: pytest.CaptureFixture[str]) -> None:
    smoke_common.say(f"posts that name the session, {ID}")
    assert capsys.readouterr().out == f"posts that name the session, {ID}\n"


class _Answered(smoke_common.Agent):
    """A server that answers `bus_info` with `answer`, or raises it."""

    def __init__(self, answer: object) -> None:
        super().__init__("probe", approver=None)
        self.answer = answer

    async def call(self, name: str, **kw: object) -> object:
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def test_the_login_state_is_one_fixed_word_with_the_seconds() -> None:
    """`bus_info.login` carries the link and the code of a waiting login: of it, only the state is printed."""
    server = _Answered({"login": {"state": "waiting", "link": f"https://bus.example/device?code={ID}",
                                  "code": "ABCD-EFGH", "note": "why"}})
    said = asyncio.run(server.login_words())
    assert said.startswith("login state waiting, bus_info answered after ")
    assert "bus.example" not in said and "ABCD" not in said and "why" not in said


def test_the_settings_of_a_gated_login_are_named_in_their_own_words() -> None:
    """The gate that stops a login says only that the console's settings are not confirmed: these two words are why."""
    server = _Answered({"login": {"state": "none", "reason": GATED},
                        "settings": {"source": "cache", "fingerprint_source": "tls-only",
                                     "console": "https://console.example/x", "pin": "abcdef"}})
    said = asyncio.run(server.login_words())
    assert said.endswith(", settings source cache, fingerprint tls-only, settings reason none, join reason none")
    assert "console.example" not in said and "abcdef" not in said
    assert smoke_common._settings_words({"source": "surprise"}) == \
        "settings source other, fingerprint other, settings reason none, join reason none"
    assert smoke_common._settings_words(None) == "settings unknown"


def test_a_reason_is_said_as_its_kind_and_never_as_its_text() -> None:
    """Each kind the start gives, by its own words or by the exception type it names."""
    cases = {
        "HTTP 503": "fetch",
        "the console at https://console.example/ did not answer (not read (URLError)) and no cache holds its "
        "settings": "fetch",
        "the console at https://console.example/ did not answer (not read (SSLCertVerificationError: certificate "
        "verify failed)) and no cache holds its settings": "tls",
        "the console's settings were not read (URLError)": "fetch",
        "the answer is not JSON": "fetch",
        "the console's settings were not read (SSLCertVerificationError)": "tls",
        "the certificate is for another host": "tls",
        "the lookup of _choirbus.console.example failed (no answer)": "dns",
        "the console's settings were not read (gaierror)": "dns",
        "no fingerprint is given: none is set by hand (CB_SETTINGS_FINGERPRINT) and _choirbus.console.example holds no "
        "v=cb1 record, so nothing https://console.example/ serves is used: computed ab, given none":
            "fingerprint missing",
        "the settings https://console.example/ serves do not match the fingerprint given in "
        "CB_SETTINGS_FINGERPRINT: computed ab, given cd": "fingerprint differs",
        "CB_SETTINGS_URL: the console's address must be an https:// URL with a host": "join url",
        "CB_JOIN_URL: a join URL is https:// with a host": "join url",
        "CB_JOIN_URL is set without an owner: use the join URL from the console's Homes page, which names you "
        "(?owner=), or set CB_RESPONSIBLE_HUMAN beside it in this project's environment": "owner",
        "CB_JOIN_URL's ?owner= is alice, but CB_RESPONSIBLE_HUMAN is set by hand to bob: remove "
        "CB_RESPONSIBLE_HUMAN or set CB_JOIN_URL with the right owner": "owner",
        "CB_JOIN_URL's ?owner= names the owner only where the login's link and code stay out of the model, and a "
        "client that names no harness hands them to the model: set CB_RESPONSIBLE_HUMAN=bob": "harness",
        "": "none",
        "something else entirely": "other",
    }
    kinds = set()
    for reason, kind in cases.items():
        said = smoke_common._reason_kind(reason)
        assert said == kind, (reason, said)
        kinds.add(said)
    assert kinds == set(smoke_common.REASON_KINDS)
    assert smoke_common._reason_kind(None) == "none" and smoke_common._reason_kind(7) == "none"


def test_a_reason_that_holds_an_address_says_only_its_kind() -> None:
    reason = ("no fingerprint is given: none is set by hand (CB_SETTINGS_FINGERPRINT) and the lookup of "
              "_choirbus.console.example failed, so nothing https://localhost:8747/me?code=ABCD-1234 serves is used")
    said = smoke_common._reason_kind(reason)
    assert said == "fingerprint missing"
    for word in ("localhost", "8747", "ABCD", "console.example", "CB_SETTINGS_FINGERPRINT", "computed"):
        assert word not in said


def test_an_answer_is_said_by_its_status_and_one_of_the_console_s_words() -> None:
    """Row 21's red: the HTTP status, a number, and the state as a word the console's own code gives. The document also
    carries the path of a fresh login, and that must not appear."""
    for word in ("confirmed", "sent", "login_stale", "no_right", "unavailable", "unknown", "expired", "ambiguous",
                 "cut", "agent_gone", "agent_release", "choice", "card", "proof", "class_unknown", "not_operator",
                 "cross_site", "media_type", "body", "rate"):
        assert word in smoke_common.ANSWER_STATES
        assert smoke_common._answer_words(403, {"state": word}) == f"answer 403 {word}"
    assert smoke_common._answer_words(503, {"state": "unavailable", "login": "/login?fresh=1"}) == \
        "answer 503 unavailable"
    assert smoke_common._answer_words(200, {"state": "surprise"}) == "answer 200 other"
    assert smoke_common._answer_words(None, "not a document") == "answer no status other"
    said = smoke_common._answer_words(403, {"state": "login_stale", "login": "/login?fresh=1"})
    assert "/login" not in said and "fresh" not in said


def test_the_answer_waits_for_the_card_the_way_the_page_does() -> None:
    """Asks.tsx keeps its yes disabled while the card says `class_pending`, and only the card states an ask's class: the
    row reads the same field, so it waits as a person's page does."""
    import smoke_rows_quickstart

    assert smoke_rows_quickstart._class_pending({"card": {"class_pending": True}}) is True
    assert smoke_rows_quickstart._class_pending({"card": {"class_pending": None}}) is False
    assert smoke_rows_quickstart._class_pending({"card": {"sha256": "ab"}}) is False
    assert smoke_rows_quickstart._class_pending({"card": "not a card"}) is False
    assert smoke_rows_quickstart._class_pending(None) is False


def test_the_answer_sends_the_hash_the_session_shows_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_answer_now` called for real, its page fetch replaced: one GET of the ask's row, then the POST with that row's
    own hash. It is the case a stale hash made red (card, class_unknown), so the call itself has to run."""
    import smoke_rows_quickstart

    seen: list[tuple[str, str, dict | None]] = []
    rows = [{"id": "ask-1", "card": {"sha256": "stale", "class_pending": True}},
            {"id": "ask-1", "card": {"sha256": "fresh", "class_pending": None}}]

    def fake(browser: object, method: str, path: str, act: dict | None = None) -> tuple[int, object]:
        seen.append((method, path, act))
        if method == "GET":
            return 200, {"asks": rows[:1]}
        return 200, {"state": "confirmed"}

    monkeypatch.setattr(smoke_rows_quickstart, "console_fetch", fake)
    status, doc = asyncio.run(smoke_rows_quickstart._answer_now(None, "ask-1"))
    assert (status, doc) == (200, {"state": "confirmed"})
    assert seen[0][:2] == ("GET", "/v1/asks") and seen[1][:2] == ("POST", "/v1/asks/answer")
    assert seen[1][2] == {"ask": "ask-1", "choice": "go", "card": "stale"}

    seen.clear()
    rows.reverse()  # the card read now is the fresh one, as a retry sends it
    asyncio.run(smoke_rows_quickstart._answer_now(None, "ask-1"))
    assert seen[1][2] == {"ask": "ask-1", "choice": "go", "card": "fresh"}


def test_the_fingerprint_sources_are_the_four_the_start_can_name() -> None:
    """hostsettings.State.fingerprint_source: hand, dns, tls-only, none. A TXT record is a source of its own, and a run
    that printed it as "other" hid which half of the gate it stood at."""
    assert smoke_common.FINGERPRINT_SOURCES == {"hand", "dns", "tls-only", "none"}
    assert smoke_common._settings_words({"source": "none", "fingerprint_source": "dns"}).startswith(
        "settings source none, fingerprint dns, ")


def test_both_reasons_are_in_the_settings_words() -> None:
    said = smoke_common._settings_words({"source": "console", "fingerprint_source": "hand",
                                         "reason": "HTTP 404", "join": {"reason": ""}})
    assert said == "settings source console, fingerprint hand, settings reason fetch, join reason none"


def test_an_unknown_login_state_is_the_word_other() -> None:
    assert smoke_common._login_words("surprise", 3) == "login state other, bus_info answered after 3 s"
    assert smoke_common._login_words(None, 0) == "login state other, bus_info answered after 0 s"
    assert smoke_common._login_words("error", 1) == "login state error, bus_info answered after 1 s"


def test_a_server_that_does_not_answer_says_so() -> None:
    server = _Answered(RuntimeError("no bus session"))
    assert asyncio.run(server.login_words()) == "bus_info did not answer"


def test_a_red_names_the_field_and_never_says_a_value() -> None:
    """Row 17's red says where the text sits, in names the code knows: no address, code or home name from a value."""
    info = {"reason": "no access to your home ~core-infra: https://localhost:8747/me?code=ABCD-1234",
            "home": "core-infra", "warning": "the access to your home is missing"}
    said = smoke_common._names_holding(info, "access to your home")
    assert said == "reason, warning"
    assert "localhost" not in said and "ABCD" not in said and "core-infra" not in said


def test_a_nested_value_is_named_by_its_top_level_field() -> None:
    assert smoke_common._names_holding({"settings": {"why": "access to your home"}},
                                       "access to your home") == "settings"


def test_a_name_the_code_does_not_know_is_not_printed() -> None:
    assert smoke_common._names_holding({"something_new": "access to your home"},
                                       "access to your home") == "one field not in the list"
    assert smoke_common._names_holding({"reason": "nothing of the sort"}, "access to your home") == "no field"
    assert smoke_common._names_holding("a string", "access to your home") == "not an object"


def test_the_names_are_the_code_s_own_fields() -> None:
    """The list is the top-level names of the answer: names, not words, so each has to look like one."""
    for name in ("reason", "warning", "settings", "login", "closed_homes", "for_person", "guests", "nats_name"):
        assert name in smoke_common.BUS_INFO_FIELDS
    assert all(name.isidentifier() and len(name) <= 20 for name in smoke_common.BUS_INFO_FIELDS)


def test_row_17_says_the_field_names_outside_the_detail() -> None:
    """CB_SMOKE_NO_DETAIL drops a check's detail, so a red's names have to be said on a line of their own, and the red
    itself carries none of the value."""
    source = (COMPOSE / "smoke_rows_console.py").read_text()
    assert 'say(f"   named in: {_names_holding(info, MISSING)}")' in source
    assert '"bus_info names nothing missing", _names_holding(info, MISSING)' in source


def test_the_plain_rows_are_three_parts_and_the_workflow_offers_them() -> None:
    """30 minutes went by inside row 17 with 201 checks and none red: the rows are in three parts, and row 17 has one
    of its own, not one higher limit."""
    ci = (COMPOSE / "ci.sh").read_text()
    assert "plain-a | plain-b | plain-c)" in ci and "plain-a) ROWS=(1 2 3 4 5 6 7 8 9 10 11 12)" in ci
    assert "plain-b) ROWS=(15 16 18 19 20 25)" in ci and "plain-c) ROWS=(17)" in ci
    workflow = (COMPOSE.parents[1] / ".github" / "workflows" / "testrig.yml").read_text()
    assert "options: [all, plain-a, plain-b, plain-c, long" in workflow and '"plain-a", "plain-b", "plain-c"' in workflow


def test_the_old_release_is_fetched_when_the_clone_holds_no_tags(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A runner's checkout is one commit without tags: `git archive v0.132.0` fails there, and row 26 crashed on it."""
    import smoke_rows_persondm

    tag = smoke_rows_persondm.OLD_HOST
    origin = tmp_path / "origin"
    origin.mkdir()

    def git(*args: str, cwd: Path = origin) -> None:
        done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stderr

    git("init", "-q", "-b", "main")
    git("config", "user.email", "smoke@example.invalid")
    git("config", "user.name", "smoke")
    (origin / "marker.txt").write_text("a release\n")
    git("add", "marker.txt")
    git("commit", "-q", "-m", "a release")
    git("tag", tag)

    clone = tmp_path / "clone"
    git("clone", "-q", "--depth", "1", "--no-tags", f"file://{origin}", str(clone), cwd=tmp_path)
    assert subprocess.run(["git", "archive", tag], cwd=str(clone), capture_output=True, check=False).returncode != 0

    monkeypatch.setattr(smoke_rows_persondm, "REPO", clone)
    tree = smoke_rows_persondm._release_tree()
    assert b"a release" in tree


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
