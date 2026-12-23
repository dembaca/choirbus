"""Every stage of a session start that fails says so to the person, with the next step (#825):
the name check (RT-6.20 step 1), the console's settings (RT-6.48), the login (RT-6.34), the NATS
bus and the home's grant (RT-6.10 step 8, RT-6.50). Shown in bus_info's `for_person`, in the
session-start notes and by /choirbus:join; the same refusal three times in 5 minutes stops the login."""

from __future__ import annotations

import json
import logging
import os
import stat
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_homestate import ClosedHome
from test_nats_port import ME, make
from test_planb_piece14 import Bus, _clean, _port  # noqa: F401 — _clean is autouse there

from choirbus import config, dnsfp, entry, hostsettings, hookapi, keystore, login, pins, session_file, startstage

URL = "https://console.example.org"


def _file() -> Path:
    return startstage.path()


def _rows() -> list[dict[str, Any]]:
    return json.loads(_file().read_text())


# --- the module ------------------------------------------------------------------------------

def test_the_file_holds_exactly_seven_keys_mode_0600_and_nothing_else() -> None:
    startstage.report("settings", "the lookup failed", "restart the session", key="k")
    row = _rows()[0]
    assert set(row) == {"stage", "why", "step", "at", "count", "key", "of"}
    assert stat.S_IMODE(os.stat(_file()).st_mode) == 0o600
    assert row["stage"] == "settings" and row["count"] == 1


def test_a_text_is_one_line_cut_at_300_and_report_takes_no_object() -> None:
    startstage.report("login", "a\x1b[31m\nb" + " x" * 200, "go\x00on")
    row = _rows()[0]
    assert "\x1b" not in row["why"] and "\n" not in row["why"] and len(row["why"]) == 300
    assert row["step"] == "goon"
    with pytest.raises(ValueError):
        startstage.report("bogus", "x", "y")
    startstage.report("nats", {"token": "eyJabc"}, ["secret"])  # type: ignore[arg-type]
    row = [r for r in _rows() if r["stage"] == "nats"][0]
    assert row["why"] == "" and row["step"] == "" and "eyJ" not in _file().read_text()


def test_the_line_and_the_note_are_one_plain_sentence() -> None:
    assert startstage.line() == "" and startstage.note() == ""
    startstage.report("name", "two names differ", "remove one")
    startstage.report("login", "none set", "join a console")
    assert startstage.line() == ("Choirbus start: name: two names differ. Next: remove one. | "
                                 "Choirbus start: login: none set. Next: join a console.")
    assert startstage.note() == startstage.line()
    assert [e["stage"] for e in startstage.current()] == ["name", "login"]


def test_a_success_removes_the_entry_and_the_file_when_none_is_left() -> None:
    startstage.report("nats", "down", "restart")
    startstage.clear("nats")
    assert startstage.current() == [] and not _file().exists()


def test_a_write_that_fails_is_never_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", "/proc/none/x")
    startstage.report("nats", "down", "restart")
    assert startstage.line().endswith("Next: restart.")


# --- the stop --------------------------------------------------------------------------------

def test_three_same_refusals_within_5_minutes_stop_and_a_change_or_success_resets(
        monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(3):
        monkeypatch.setattr(startstage, "_entries", {})  # a new process each time
        startstage.report("settings", "mismatch", "ask your operator")
    assert startstage.refusals("settings", "mismatch") == 3
    assert startstage.stopped("settings") == (
        f"stopped after 3 refused starts in 5 minutes; after fixing: restart the session "
        f"(or delete {_file()})")
    monkeypatch.setattr(startstage, "_entries", {})
    startstage.report("settings", "another text", "ask your operator")  # a changed setting: a new key
    assert startstage.stopped("settings") == "" and startstage.refusals("settings", "mismatch") == 0
    startstage.clear("settings")
    assert startstage.refusals("settings", "another text") == 0


def test_an_entry_older_than_300_s_counts_for_nothing() -> None:
    old = int(time.time()) - 301
    _file().parent.mkdir(parents=True)
    _file().write_text(json.dumps([{"stage": "login", "why": "w", "step": "s", "at": old, "count": 5, "key": ""}]))
    assert startstage.stopped("login") == "" and startstage.refusals("login", "w") == 0
    startstage.report("login", "w", "s")
    assert _rows()[0]["count"] == 1


def test_the_login_does_not_start_after_a_stop(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("CB_LOGIN_ISSUER", "https://id.example.org/realms/bus")
    monkeypatch.setenv("CB_LOGIN_CLIENT_ID", "agent-bus")
    _file().parent.mkdir(parents=True)
    _file().write_text(json.dumps([{"stage": "settings", "why": "w", "step": "s", "at": int(time.time()),
                                    "count": 3, "key": startstage.inputs_key()}]))
    monkeypatch.setattr(login, "_current", None)
    with caplog.at_level(logging.WARNING):
        assert login.start(lambda: None) is None  # type: ignore[arg-type, return-value]
    assert "stopped after 3 refused starts" in caplog.text


# --- several installations (#1335) -----------------------------------------------------------

def _start_at(monkeypatch: pytest.MonkeyPatch, console: str) -> None:
    """A new process for the installation of `console`."""
    monkeypatch.setenv("CB_JOIN_URL", console + "/join/h?owner=me")
    monkeypatch.setattr(startstage, "_entries", {})


def test_each_installation_counts_clears_and_resets_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = "https://a.example.org", "https://b.example.org"
    for _ in range(3):
        _start_at(monkeypatch, a)
        startstage.report("login", "w", "s")
    assert startstage.stopped("login") and startstage.refusals("login", "w") == 3
    _start_at(monkeypatch, b)
    assert not startstage.stopped("login") and startstage.refusals("login", "w") == 0
    startstage.report("login", "w", "s")
    assert startstage.refusals("login", "w") == 1
    assert sorted((r["of"], r["count"]) for r in _rows()) == [(a + ":443", 3), (b + ":443", 1)]
    startstage.reset_stops()
    startstage.clear("login")
    assert [(r["of"], r["count"]) for r in _rows()] == [(a + ":443", 3)]


def test_an_entry_without_an_installation_counts_as_ones_own(monkeypatch: pytest.MonkeyPatch) -> None:
    _start_at(monkeypatch, "https://a.example.org")
    _file().parent.mkdir(parents=True)
    _file().write_text(json.dumps([{"stage": "login", "why": "w", "step": "s", "at": int(time.time()),
                                    "count": 3, "key": startstage.inputs_key()}]))
    assert startstage.stopped("login") and startstage.refusals("login", "w") == 3
    startstage.clear("login")
    assert not _file().exists()


def test_without_a_console_the_login_names_the_installation(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CB_JOIN_URL", "CB_SETTINGS_URL", "CB_LOGIN_ISSUER", "CB_LOGIN_CLIENT_ID"):
        monkeypatch.delenv(name, raising=False)
    assert startstage.identity() == ""
    monkeypatch.setenv("CB_LOGIN_ISSUER", "https://id.example.org/realms/bus/")
    monkeypatch.setenv("CB_LOGIN_CLIENT_ID", "agent-bus")
    assert startstage.identity() == session_file.install() != ""


# --- one test per stage ----------------------------------------------------------------------

def test_name_an_env_conflict_writes_the_file_and_still_exits_1(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.20 step 1. The refusal line is the report: the stage logs nothing of its own, so
    the start prints exactly one line on stderr (#856, smoke row 11)."""
    monkeypatch.setattr(pins, "check", lambda: "")

    def refuse() -> None:
        raise config.EnvConflict("A and B are set to different values; set only B")

    monkeypatch.setattr(config, "check", refuse)
    with pytest.raises(SystemExit) as exc:
        entry.main([])
    assert exc.value.code == 1
    row = _rows()[0]
    assert row["stage"] == "name" and "set only B" in row["why"] and "restart the session" in row["step"]
    assert not [r for r in caplog.records if "start stage name" in r.getMessage()]


async def test_nats_a_final_start_failure_reaches_the_person_in_bus_info(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.10, #825: a start the bus refuses for good (a credential naming another agent) is
    reported as the stage `nats`, with its step, and shows in bus_info's `for_person`; a start
    that works clears it."""
    from test_natsbus import FakeLogin

    from choirbus import nats_port, server
    from choirbus.natsbus import NameMismatch

    class Refused:
        def __init__(self, *a: Any, **kw: Any) -> None:
            self.name, self.connected, self.synced = ME, True, True

        def link_bot(self, bot_id: str, username: str = "") -> None: ...

        async def member(self, channel: str) -> None: ...

        async def wait_channel_ids(self, timeout: float) -> dict[str, str]:
            return {"home": "h" * 26}

        async def start(self) -> None:
            raise NameMismatch("the credential's agent name is not the computed one")

        async def stop(self) -> None: ...

    monkeypatch.setattr(nats_port, "NatsBus", Refused)
    port, _, _ = make(bus=False)
    with pytest.raises(NameMismatch):
        await port.start(FakeLogin(), owner="alice")
    row = _rows()[0]
    assert row["stage"] == "nats" and "the bus did not start: NameMismatch" in row["why"]
    assert "restart the session" in row["step"]
    shown = server._person_line()["for_person"]
    assert shown.startswith("Choirbus start: nats:") and "restart the session" in shown
    startstage.clear("nats")  # what a start that works does (nats_port.start)
    assert server._person_line() == {}


def test_nats_a_late_channel_record_is_told_while_the_start_tries_again() -> None:
    """RT-6.39 step 6, #880, #825: a start that waits for the channel record is not a final failure, yet
    the person is told (`nats`, 'the session keeps trying'); other retries are the log's alone."""
    from choirbus import nats_port

    nats_port._tell_retry(RuntimeError("the login service is not there yet"))
    assert startstage.line() == ""
    nats_port._tell_retry(nats_port._RecordLate("no channel record yet"))
    row = _rows()[0]
    assert row["stage"] == "nats" and "the session keeps trying" in row["step"]


def test_nats_a_refused_login_is_named_as_the_cause_until_a_connect_succeeds() -> None:
    """#1316: with the connect refused by NATS the late record is not the cause; without, it is told again."""
    from choirbus import nats_port

    late = nats_port._RecordLate("the channel record has not come")
    nats_port._tell_retry(late, refused=True)
    row = _rows()[0]
    assert "NATS refused this session's login" in row["why"] and "channel record" not in row["why"]
    assert "30 min by default" in row["step"] and "new approval does not help" in row["step"]
    assert "you have no access yet" in row["step"] and "or your operator" in row["step"]
    assert len(row["step"]) < startstage.MAX_TEXT  # nothing cut off
    startstage.clear("nats")
    nats_port._tell_retry(late, refused=False)
    assert "has not come" in _rows()[0]["why"]


def test_nats_a_connect_over_the_control_line_is_named_and_waits_long() -> None:
    """#1447, RT-6.48 step 20, RT-6.36 step 2: a CONNECT the server refused as longer than its
    max_control_line is the cause the person reads (bus_info's for_person, the start line,
    /choirbus:join), with what helps; the start then waits about five minutes, not 30 s."""
    from choirbus import natsbus, nats_port

    late = nats_port._RecordLate("the channel record has not come")
    nats_port._tell_retry(late, refused=False, too_large=True)
    row = _rows()[0]
    assert row["why"] == f"the bus did not start: {natsbus.CONTROL_LINE_WHY}"
    assert "max_control_line" in row["step"] and "Full scope allowed" in row["step"]
    assert "every 5 minutes" in row["step"] and len(row["step"]) < startstage.MAX_TEXT
    assert nats_port._start_wait(4.0, True) == natsbus.CONTROL_LINE_RETRY_SEC
    assert nats_port._start_wait(4.0, False) == 4.0


def test_the_served_settings_are_in_the_process_before_the_login_reads_them(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.48 step 8, #825 (the suspicion: the login read its settings before the console's served
    ones were applied and was never started again): entry.main runs hostsettings.start before the
    server is served, and what it applies is what login.settings_from_env reads then."""
    from choirbus import hostjoin, sandbox

    for name in ("CB_LOGIN_ISSUER", "CB_LOGIN_CLIENT_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(pins, "check", lambda: "")
    monkeypatch.setattr(config, "check", lambda: None)
    monkeypatch.setattr(sandbox, "guard_old_host", lambda *a, **kw: "")
    order: list[str] = []

    class Joined:
        notices: tuple[str, ...] = ()
        unreadable = ""

    def served_start() -> hostsettings.State:
        order.append("settings")
        monkeypatch.setenv("CB_LOGIN_ISSUER", "https://id.example.org/realms/bus")  # what a served answer applies
        monkeypatch.setenv("CB_LOGIN_CLIENT_ID", "agent-bus")
        return hostsettings.State()

    seen: list[object] = []

    def serve() -> None:
        order.append("serve")
        seen.append(login.settings_from_env())

    monkeypatch.setattr(hostjoin, "start", lambda *a, **kw: Joined())
    monkeypatch.setattr(hostsettings, "start", served_start)
    monkeypatch.setattr(entry, "serve", serve)
    entry.main([])
    assert order == ["settings", "serve"]
    assert seen[0] is not None and seen[0].issuer == "https://id.example.org/realms/bus"  # type: ignore[attr-defined]


class _Resolver:
    def __init__(self, *answers: Any) -> None:
        self.answers, self.calls = list(answers), 0

    def __call__(self, name: str, timeout: float) -> list[bytes]:
        self.calls += 1
        answer = self.answers[min(self.calls, len(self.answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _silent() -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)
    return httpx.MockTransport(handle)


def test_settings_a_failed_lookup_is_tried_3_times_and_never_names_the_fingerprint_setting(tmp_path: Path) -> None:
    """RT-6.48 step 10."""
    resolve = _Resolver(dnsfp.LookupFailed("no answer within 3 s"))
    state = hostsettings.start({"CB_SETTINGS_URL": URL}, store=keystore.HostFile(tmp_path / "s"),
                               transport=_silent(), resolve=resolve)
    assert resolve.calls == 3 and state.reason
    row = _rows()[0]
    assert row["stage"] == "settings" and row["why"] == state.reason[:300]
    assert row["step"] == hostsettings.LOOKUP_STEP and "CB_SETTINGS_FINGERPRINT" not in row["step"]


def test_settings_a_lookup_that_answers_on_the_2nd_try_is_not_tried_again(tmp_path: Path) -> None:
    """RT-6.48 step 10: even a record that says 'no record' is an answer."""
    resolve = _Resolver(dnsfp.LookupFailed("x"), dnsfp.NoRecord())
    hostsettings.start({"CB_SETTINGS_URL": URL}, store=keystore.HostFile(tmp_path / "s"),
                       transport=_silent(), resolve=resolve)
    assert resolve.calls == 2
    assert _rows()[0]["step"] == hostsettings.HOW[:300]  # cut at 300; a real "no record": the existing text


def test_settings_no_reason_clears_the_stage(tmp_path: Path) -> None:
    """RT-6.48 step 8."""
    startstage.report("settings", "old", "old")
    hostsettings.start({}, store=keystore.HostFile(tmp_path / "s"))
    assert startstage.current() == [] and not _file().exists()


def test_login_both_unset_warns_and_reports(caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.34."""
    with caplog.at_level(logging.WARNING):
        assert login.settings_from_env() is None
    assert "login is off: CB_LOGIN_ISSUER and CB_LOGIN_CLIENT_ID are not set" in caplog.text
    row = _rows()[0]
    assert row["stage"] == "login" and "/choirbus:join" in row["step"]


def test_login_one_without_the_other_reports_its_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CB_LOGIN_ISSUER", "https://id.example.org/realms/bus")
    assert login.settings_from_env() is None
    assert "must both be set" in _rows()[0]["why"]


async def test_nats_a_final_start_failure_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38."""
    from choirbus import nats_port
    from choirbus.natsbus import NameMismatch
    from test_nats_port import FakeLogin

    class Wrong:
        def __init__(self, *a: Any, **kw: Any) -> None:
            self.name, self.connected, self.synced = ME, True, True


        async def start(self) -> None:
            raise NameMismatch("the credential's agent name is not the computed one")

        async def stop(self) -> None: ...

    monkeypatch.setattr(nats_port, "NatsBus", Wrong)
    port, _, _ = make(bus=False)
    with pytest.raises(NameMismatch):
        await port.start(FakeLogin(), owner="alice")
    row = _rows()[0]
    assert row["stage"] == "nats" and "NameMismatch" in row["why"]
    assert row["step"] == "check the bus URL and your network, then restart the session"


def _away() -> Any:
    """A port whose credential grants the guest and the lobby, not the own home (RT-6.10 step 8)."""
    bus = Bus()
    bus.granted = {"guest": "g" * 26, "lobby": "l" * 26}
    bus.home_grant = "missing"  # type: ignore[attr-defined]
    return _port(bus)[0]


def test_home_the_own_home_not_granted_reports_reason_and_step() -> None:
    """RT-6.10 step 8: no failure of the session (until 0.131.0 it was a final one)."""
    port = _away()
    assert [(u["channel"], u["own"]) for u in port.ungranted()] == [("home", True)]
    port.check_homes()
    row = _rows()[0]
    assert row["stage"] == "home" and row["why"] == "access to your home ~home is missing"
    assert "Homes page" in row["step"] and "CB_AGENT_HOMES" in row["step"] and "granted channels" in row["step"]
    assert port.failure is None
    port.check_homes()
    assert _rows()[0]["count"] == 1  # told once, not at every look


async def test_home_the_own_home_not_granted_leaves_the_session_on_the_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.10 step 8: bus_info says what is missing and does not say `on_bus` false."""
    from choirbus import compose, server

    port = _away()
    monkeypatch.setattr(compose, "nats_port_of", lambda client: port)
    out = server._own_home_reason(object())  # type: ignore[arg-type]
    assert "on_bus" not in out and out["reason"].startswith("access to your home ~home is missing")
    assert "owner can add your person" in out["reason"]


async def test_home_the_grant_is_checked_when_the_record_is_read_without_a_bus_info_call() -> None:
    """RT-6.10 step 8: the start itself runs the check once the channel record is read, so the
    own home not granted shows in the start line before any bus_info call."""
    port = _away()
    bus = port._live()

    async def wait_channel_ids(timeout: float) -> dict[str, str]:
        return dict(bus.granted)

    bus.wait_channel_ids = wait_channel_ids
    await port._check_homes_when_read(bus)
    assert "access to your home ~home is missing" in startstage.line()


def test_home_a_guest_not_granted_keeps_the_session_on_the_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    from choirbus import compose, server

    bus = Bus()
    bus.granted = {"home": "h" * 26, "lobby": "l" * 26}
    port, _, _ = _port(bus)
    monkeypatch.setattr(compose, "nats_port_of", lambda client: port)
    assert server._own_home_reason(object()) == {}  # type: ignore[arg-type]
    assert port.failure is None and "~guest was not granted" in startstage.line()
    bus.granted = {c: c * 3 for c in ("home", "guest", "lobby")}
    port._ungranted_told = None
    port.check_homes()
    assert startstage.current() == []


def test_home_a_guest_not_granted_is_named_and_the_session_goes_on() -> None:
    """RT-6.10 step 8, RT-6.22."""
    bus = Bus()
    bus.granted = {"home": "h" * 26, "lobby": "l" * 26}
    port, _, _ = _port(bus)
    assert [(u["channel"], u["own"]) for u in port.ungranted()] == [("guest", False)]
    port.check_homes()
    assert "~guest was not granted" in startstage.line() and "keeps running" in startstage.line()


def test_home_a_closed_home_and_an_unread_record_are_not_ungranted() -> None:
    """RT-6.50 step 8."""
    bus = Bus()
    bus.granted = {"guest": "g" * 26, "lobby": "l" * 26}
    bus.closed_homes = lambda: (ClosedHome("home", "halted", "admin", "", 0),)  # type: ignore[attr-defined]
    port, _, _ = _port(bus)
    assert port.ungranted() == []
    bus.granted = None
    port.check_homes()
    assert startstage.current() == []


# --- where it is shown -----------------------------------------------------------------------

def test_the_start_notes_hold_the_line() -> None:
    startstage.report("login", "no login is set up", "join a console")
    assert startstage.line() in hookapi.start_notes()


def test_bus_info_has_for_person_first(monkeypatch: pytest.MonkeyPatch) -> None:
    from choirbus import server

    startstage.report("login", "no login is set up", "join a console")
    assert list(server._person_line()) == ["for_person"]
    assert server._person_line()["for_person"].startswith("Choirbus start: login:")
    startstage.clear("login")
    assert server._person_line() == {}


# --- the stop sticks only while the inputs stay ----------------------------------------------

def _refuse_three_times(monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(3):
        monkeypatch.setattr(startstage, "_entries", {})  # a new process each time
        startstage.report("settings", "the lookup failed", "ask your operator")


def test_a_corrected_lobby_changes_the_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1326: a lobby put right lifts a stop, as a corrected home does."""
    monkeypatch.setenv("CB_AGENT_LOBBY", "wrong")
    before = startstage.inputs_key()
    monkeypatch.setenv("CB_AGENT_LOBBY", "right")
    assert startstage.inputs_key() != before


async def test_a_stop_ends_when_a_setting_changes_and_is_told(monkeypatch: pytest.MonkeyPatch,
                                                                caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.34, #825: the real login.start stops after 3 refusals, tells it in this process,
    and tries again once an input is another."""
    monkeypatch.setenv("CB_LOGIN_ISSUER", "https://id.example.org/realms/bus")
    monkeypatch.setenv("CB_LOGIN_CLIENT_ID", "agent-bus")
    _refuse_three_times(monkeypatch)
    assert _rows()[0]["count"] == 3 and _rows()[0]["key"] == startstage.inputs_key()
    monkeypatch.setattr(startstage, "_entries", {})
    monkeypatch.setattr(login, "_current", None)
    with caplog.at_level(logging.WARNING):
        assert login.start(lambda: None) is None  # type: ignore[arg-type, return-value]
    row = _rows()[0]
    assert row["count"] == 3  # the stop's own entry is no counted row
    assert "login not started: stopped after 3 refused starts" in startstage.line()
    assert startstage.note() == startstage.line() and startstage.line() in hookapi.start_notes()
    ran: list[object] = []

    async def run(self: object) -> None:
        ran.append(self)

    monkeypatch.setattr(login.Login, "run", run)
    monkeypatch.setenv("CB_LOGIN_ISSUER", "https://id2.example.org/realms/bus")  # a changed input
    try:
        task = login.start(lambda: None)  # type: ignore[arg-type, return-value]
        assert task is not None
        await task
        assert len(ran) == 1
    finally:
        login.stop()


async def test_bus_info_carries_the_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    from choirbus import server

    startstage.note_stop("login", "login not started: stopped after 3 refused starts in 5 minutes; "
                                  "after fixing: restart the session (or delete x)")
    monkeypatch.setattr(server, "_client", None)
    monkeypatch.setattr(server, "_get_client", lambda: (_ for _ in ()).throw(RuntimeError("no bus")))
    out = json.loads(await server.bus_info())
    assert "login not started: stopped after 3 refused starts" in out["for_person"]


async def test_login_again_clears_every_stop() -> None:
    """RT-6.34 step 10: /choirbus:join again lifts a stop (the rows stay)."""
    for _ in range(3):
        startstage._entries.clear()
        startstage.report("settings", "mismatch", "ask")
    assert startstage.stopped("settings")
    startstage.note_stop("login", "login not started: stopped")
    status, _ = await hookapi.login_again(None, {}, {})  # type: ignore[arg-type]
    assert status == 503 and startstage.stopped("settings") == ""
    assert _rows()[0]["stage"] == "settings" and _rows()[0]["count"] == 0
    assert "stopped" not in startstage.line()


# --- one file per session ---------------------------------------------------------------------

def test_two_sessions_do_not_see_clear_or_count_each_other(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "one")
    first = _file()
    startstage.report("login", "from one", "x")
    startstage.report("nats", "down", "x")
    monkeypatch.setattr(startstage, "_entries", {})
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "two")
    assert _file() != first and startstage.refusals("login", "from one") == 0
    startstage.report("login", "from two", "y")
    startstage.clear("nats")  # not two's row: one's nats row stays
    assert [r["why"] for r in _rows()] == ["from two"]
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "one")
    assert sorted(r["stage"] for r in json.loads(first.read_text())) == ["login", "nats"]
    assert first.name.startswith("start-stage-sid-") and len(first.stem) == len("start-stage-sid-") + 16


def test_without_a_session_id_the_file_is_keyed_on_the_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import hashlib

    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    key = hashlib.sha1(os.path.realpath(tmp_path).encode()).hexdigest()[:16]
    assert _file().name == f"start-stage-{key}.json"


def test_one_stage_clearing_keeps_the_other_rows() -> None:
    startstage.report("login", "a", "x")
    startstage.report("nats", "b", "x")
    startstage._entries.clear()  # another process's view
    startstage.clear("login")
    assert [r["stage"] for r in _rows()] == ["nats"]


# --- secrets stay out ------------------------------------------------------------------------

@pytest.mark.parametrize("secret, text", [
    ("ABCD-EFGH", "the device code: ABCD-EFGH was refused"),
    ("user_code=WXYZ-1234", "went to https://kc.example/device?user_code=WXYZ-1234#frag"),
    ("code=123456", "the redirect https://x.example/y?code=123456 failed"),
    ("eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl", "the answer eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl was not valid"),
    ("secret: hunter2", "client secret: hunter2 rejected"),
    ("A" * 40, "key " + "A" * 40 + " seen"),
])
def test_secrets_never_reach_the_file_or_the_line(secret: str, text: str) -> None:
    needles = [secret, secret.split("=")[-1], secret.split(": ")[-1]]
    startstage.report("login", text, text)
    body = _file().read_text() + startstage.line()
    for needle in needles:
        assert needle not in body
    assert startstage.sanitise("see https://x/y?code=1#f now") == "see https://x/y now"


async def test_a_refused_login_leaves_the_nats_report_and_the_session_off_the_bus(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.48 step 20, #880: a login the service refuses (the person is no member of the bus's
    group) still connects, but the channel record never comes. While the record is awaited the
    bus has its name yet the session is not on the bus (a reader that stops at the first
    `on_bus: true`, the smoke's row 5, must not stop there); then the start says so in
    `for_person` and tries again."""
    import asyncio

    from choirbus import compose, identity, nats_port, server
    from test_nats_port import FakeLogin

    release = asyncio.Event()

    class NoRecord:
        def __init__(self, *a: Any, **kw: Any) -> None:
            self.name, self.connected, self.synced = ME, True, True
            self.channels: tuple[str, ...] = ()


        async def start(self) -> None: ...

        async def stop(self) -> None: ...

        async def wait_channel_ids(self, timeout: float) -> None:
            await release.wait()
            return None  # the record does not come

    monkeypatch.setattr(nats_port, "NatsBus", NoRecord)
    monkeypatch.setattr(nats_port, "START_RETRY_SEC", 5.0)
    port, _, _ = make(bus=False)
    monkeypatch.setenv("CB_NATS_HOMES", "home")
    client = compose.Remembered(port)  # type: ignore[arg-type]
    task = asyncio.create_task(port.start(FakeLogin(), owner="alice"))
    try:
        for _ in range(200):  # the record is awaited: the bus has its name
            if identity.key_now(client):
                break
            await asyncio.sleep(0.01)
        assert identity.key_now(client) and not port.started
        assert not server._on_the_bus(client)  # type: ignore[arg-type]
        release.set()
        for _ in range(200):
            if any(r["stage"] == "nats" for r in startstage.current()):
                break
            await asyncio.sleep(0.01)
        assert not server._on_the_bus(client)  # type: ignore[arg-type]
        assert "did not start" in startstage.line() and "did not start" in server._person_line()["for_person"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_a_nats_url_of_the_environment_that_differs_from_the_console_is_named_as_the_likely_cause(monkeypatch) -> None:
    """#1280, RT-6.48 step 13: a failed start of the stages `nats` and `home` leads its next step with the hint
    when CB_NATS_URL in the environment overrides the console's, so `for_person`, the session-start notes and
    /choirbus:join say it; without an override the step stays as it was."""
    from choirbus import nats_port

    late = nats_port._RecordLate("the login service did not deliver the channel record for ~home")
    monkeypatch.setattr(hostsettings._state, "nats", None)
    nats_port._tell_retry(late)
    assert hostsettings.NATS_HINT not in startstage.line() and "keeps trying" in startstage.line()
    startstage.clear("nats")
    monkeypatch.setattr(hostsettings._state, "nats", {"selected": "internal", "dropped": "tls://x:4222"})
    nats_port._tell_retry(late)
    said = startstage.line()
    assert "names neither of the console's NATS addresses" in said
    assert "take it out of the environment" in said and "the session keeps trying" in said
    assert "channel record" in said  # the cause the start gave stays
