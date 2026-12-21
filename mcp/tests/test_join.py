"""Joining with one URL (RT-6.51, RT-6.57; ADR-028 points 1, 3 and 4, ADR-038 point 1): the join
URL's form, CB_JOIN_URL alone (the host's join file is no longer read), its ?owner= as the
responsible and a trusted human, the home, the console the settings follow (no command at the host
from 0.130.0, ADR-038), and the tests per
right the rule against remote control asks (ADR-020): with a post, the console or its manage
page in hand, nobody sets a host's join URL or logs in as another person."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import httpx
import pytest

from choirbus import (config, dnsfp, entry, hookapi, hostjoin, hostsettings, joinfile, keystore, login, release, served, server, stats)

URL = "https://console.example.org/join/payments-dev?owner=alice"
SIX = {
    "CB_LOGIN_ISSUER": "https://id.example.org/realms/bus",
    "CB_LOGIN_CLIENT_ID": "agent-bus",
    "CB_NATS_URL": "tls://nats.example.org:4222",
    "CB_RECORDS_URL": "https://bridge.example.org",
    "MM_REGISTRAR_KEYS": "kid1:" + "A" * 43,
    "CB_MM_CHAT_URL": "https://chat.example.org",
}
ALL = {**SIX, "CB_AGENT_HOMES": "served-default", "CB_MM_TEAM": "agents"}
FP = served.fingerprint(SIX)


def answering(seen: list[str] | None = None) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(str(request.url))
        return httpx.Response(200, content=json.dumps({
            "form": 1, "settings": ALL,
            "pin": {"tag": f"v{release.VERSION}", "commit": "a" * 40}}).encode())
    return httpx.MockTransport(handle)


def zone(*values: str) -> dnsfp.Resolve:
    def resolve(name: str, timeout: float) -> list[bytes]:
        return [v.encode() for v in values]
    return resolve


def joined(url: str = URL, owner: str = "alice") -> Path:
    """A join file as an older host's command left it (form 1); from 0.130.0 nothing reads it."""
    path = joinfile.file_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps({"form": 1, "url": url, "owner": owner, "fingerprint": ""}))
    path.chmod(0o600)
    return path


def boot(env: dict[str, str], tmp_path: Path, resolve: dnsfp.Resolve | None = None,
         transport: httpx.BaseTransport | None = None) -> hostsettings.State:
    """entry.main's order: the join, then the console's settings."""
    hostjoin.start(env)
    return hostsettings.start(env, store=keystore.HostFile(tmp_path / "store"),
                              transport=transport or answering(),
                              resolve=resolve or zone(f"v=cb1 fp={FP}"))


# --- the join URL's form --------------------------------------------------------------------

@pytest.mark.parametrize("url,console,home,owner", [
    ("https://Console.Example.org/join", "https://console.example.org", "", ""),
    ("https://example.org:8443/bus/join/payments-dev", "https://example.org:8443/bus", "payments-dev", ""),
    ("https://example.org/join/web_app?owner=a.b-c@x", "https://example.org", "web_app", "a.b-c@x"),
    # a last segment "join" is always the /join itself, never a home
    ("  https://example.org/join/join  ", "https://example.org/join", "", ""),
])
def test_the_console_is_everything_before_join(url, console, home, owner):
    got = joinfile.parse_url(url)
    assert (got.console, got.home, got.owner) == (console, home, owner)
    assert served.settings_url(got.console) == f"{console}/settings/v1"


@pytest.mark.parametrize("url,match", [
    ("https://example.org/join#fp=" + "a" * 64, "no fragment"),
    ("https://example.org/join/x#", "no fragment"),
    ("http://example.org/join", "https://"),
    ("https://alice@example.org/join", "no user"),
    ("https://example.org/", "ends in /join"),
    ("https://example.org/join/a/b", "ends in /join"),
    ("https://example.org/join/", "ends in /join"),
    ("https://example.org/join/payments/", "ends in /join"),
    ("https://example.org/join/Payments", "a home's name"),
    ("https://example.org//join", "empty or odd segment"),
    ("https://example.org/b%2fus/join", "no percent sign"),
    ("https://example.org/join?owner=alice&owner=bob", "?owner=<username> alone"),
    ("https://example.org/join?home=x", "?owner=<username> alone"),
    ("https://example.org/join?owner=", "a login username"),
    ("https://example.org/join?owner=al%2Cice", "a login username"),
    ("https://example.org/join‮", "no blank, backslash or control"),
    # what the person reads is what is fetched (the build's cross-review)
    ("https://\u0441onsole.example.org/join", "ASCII"),           # a Cyrillic letter
    ("https://console\uff0eexample.org/join", "ASCII"),           # a full-width dot
    ("https://b\u00fccher.example/join", "ASCII"),                # IDN: give its xn-- form
    ("https://example.org/../join", "empty or odd segment"),
    ("https://example.org/./join", "empty or odd segment"),
    ("https://example.org:/join", "no empty port"),
    ("https://example.org./join", "no trailing dot"),
    ("https://exa_mple.org/join", "letters, digits, dots and hyphens"),
])
def test_a_join_url_of_another_form_is_refused(url, match):
    with pytest.raises(served.Refused, match=re.escape(match)):
        joinfile.parse_url(url)


# --- CB_JOIN_URL, the owner, the join file that is no longer read ---------------------------------------------

def test_the_join_url_gives_the_console_the_home_and_the_owner(tmp_path):
    env = {"CB_JOIN_URL": URL}
    seen: list[str] = []
    state = boot(env, tmp_path, transport=answering(seen))
    assert state.reason == "" and seen == ["https://console.example.org/settings/v1"]
    assert env["CB_RESPONSIBLE_HUMAN"] == "alice" and env["CB_TRUSTED_HUMANS"] == "alice"
    assert env["CB_AGENT_HOMES"] == "payments-dev"   # ahead of the served default home
    info = hostsettings.info()
    assert info["fingerprint_source"] == "dns" and info["join"]["source"] == "env"
    want = {"owner": "alice", "owner_from": "url", "home": "payments-dev", "home_used": True,
            "console": "https://console.example.org"}
    assert {k: info["join"][k] for k in want} == want


def test_hand_set_trusted_humans_add_to_the_owner_never_replace_it(tmp_path):
    env = {"CB_JOIN_URL": URL, "CB_TRUSTED_HUMANS": "bob, @carol"}
    boot(env, tmp_path)
    assert env["CB_TRUSTED_HUMANS"] == "alice,bob,carol"
    env = {"CB_JOIN_URL": URL, "CB_TRUSTED_HUMANS": "bob,ALICE"}
    boot(env, tmp_path)
    assert env["CB_TRUSTED_HUMANS"] == "bob,ALICE"  # already there, ignoring case


@pytest.mark.parametrize("name", ["CB_RESPONSIBLE_HUMAN", "CB_OWNER"])
def test_a_hand_set_responsible_human_or_owner_that_differs_keeps_the_session_off(tmp_path, name):
    env = {"CB_JOIN_URL": URL, name: "bob"}
    state = boot(env, tmp_path)
    assert f"CB_JOIN_URL's ?owner= is alice, but {name} is set by hand to bob" in state.reason
    assert hostsettings.gate() == state.reason and "CB_NATS_URL" not in env
    env = {"CB_JOIN_URL": URL, name: "@Alice"}
    assert boot(env, tmp_path).reason == ""  # the same person, as the login compares


def test_a_hand_set_home_wins_over_the_urls(tmp_path):
    env = {"CB_JOIN_URL": URL, "CB_AGENT_HOMES": "mine"}
    boot(env, tmp_path)
    assert env["CB_AGENT_HOMES"] == "mine" and hostjoin.info()["home_used"] is False


def test_the_urls_home_is_only_a_default_a_project_names_its_own(tmp_path):
    """RT-6.51 step 6 (#814): a project's CB_AGENT_HOMES wins over the URL's home; the join's
    console, owner and fingerprint are not the project's to change, and the gate stays open."""
    env = {"CB_JOIN_URL": URL, "CB_AGENT_HOMES": "proj", "CB_NATS_HOMES": "lobby"}
    assert boot(env, tmp_path).reason == "" and env["CB_AGENT_HOMES"] == "proj"
    assert hostjoin.info()["home_used"] is False and hostjoin.state().owner == "alice"
    assert "payments-dev" not in env["CB_NATS_HOMES"] and "proj" in env["CB_NATS_HOMES"]
    assert hostjoin.info()["home"] == "payments-dev"   # recorded as the default only


def test_a_url_without_a_home_stays_valid_and_sets_no_default(tmp_path):
    """RT-6.51 step 6 (#814): no home in the URL, no default; the project's home runs."""
    env = {"CB_JOIN_URL": "https://console.example.org/join?owner=alice",
           "CB_AGENT_HOMES": "proj", "CB_NATS_HOMES": "lobby"}
    assert boot(env, tmp_path).reason == "" and env["CB_AGENT_HOMES"] == "proj"
    assert hostjoin.info()["home_used"] is False


def serving(**extra: str) -> httpx.MockTransport:
    """The console's answer with more served values (not fingerprinted: CB_NATS_HOMES)."""
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=json.dumps({
            "form": 1, "settings": {**ALL, **extra},
            "pin": {"tag": f"v{release.VERSION}", "commit": "a" * 40}}).encode())
    return httpx.MockTransport(handle)


@pytest.mark.parametrize("served_homes,want", [
    ("web-app,agents", "web-app,agents,payments-dev"),   # a home made on the Homes page
    ("", "payments-dev"),                                 # none served
    ("agents,~Payments-Dev", "agents,~Payments-Dev"),     # already listed, as compose reads it
])
def test_the_joins_home_runs_over_nats(tmp_path, served_homes, want):
    """#318's walk: the console serves a fixed CB_NATS_HOMES, which a home made on the Homes
    page is not in; the join's home is added after the served values (RT-6.51 step 6)."""
    env = {"CB_JOIN_URL": URL}
    extra = {"CB_NATS_HOMES": served_homes} if served_homes else {}
    assert boot(env, tmp_path, transport=serving(**extra)).reason == ""
    assert env["CB_NATS_HOMES"] == want
    assert hostjoin.info()["home_added_to_nats"] is (want != served_homes)


def test_the_environment_paths_home_runs_over_nats_too(tmp_path):
    env = {"CB_JOIN_URL": URL, "CB_RESPONSIBLE_HUMAN": "alice"}
    boot(env, tmp_path, transport=serving(CB_NATS_HOMES="agents"))
    assert env["CB_NATS_HOMES"] == "agents,payments-dev"


def test_a_session_with_a_join_runs_its_home_and_guests_over_nats(tmp_path):
    """RT-6.51 step 6 (#814): with a join, a hand-set or project CB_AGENT_HOMES (the home
    and the guests) joins CB_NATS_HOMES; the lobby does not."""
    env = {"CB_JOIN_URL": URL, "CB_AGENT_HOMES": "proj,~guest", "CB_NATS_HOMES": "lobby",
           "CB_AGENT_LOBBY": "other"}
    assert boot(env, tmp_path).reason == ""
    assert env["CB_NATS_HOMES"] == "lobby,proj,guest" and hostjoin.state().nats_home is True


def test_a_home_already_listed_is_not_added_again(tmp_path):
    """RT-6.51 step 6: listed in another case or with a ~, nothing changes."""
    env = {"CB_JOIN_URL": URL, "CB_AGENT_HOMES": "~Proj,guest", "CB_NATS_HOMES": "PROJ, ~Guest"}
    boot(env, tmp_path)
    assert env["CB_NATS_HOMES"] == "PROJ, ~Guest" and hostjoin.state().nats_home is False


def test_a_repeated_or_no_channel_name_is_added_once_or_never(tmp_path):
    """RT-6.51 step 6: a name twice (case, ~) is added once; one that is no channel name never."""
    env = {"CB_JOIN_URL": URL, "CB_AGENT_HOMES": "a,~A, my home ,b", "CB_NATS_HOMES": "lobby"}
    boot(env, tmp_path)
    assert env["CB_NATS_HOMES"] == "lobby,a,b"


def test_a_closed_join_adds_no_project_home(tmp_path):
    """RT-6.51 step 6: a closed gate adds nothing, a hand-set home neither."""
    env = {"CB_JOIN_URL": URL, "CB_RESPONSIBLE_HUMAN": "bob", "CB_NATS_URL": "tls://nats.example.org:4222",
           "CB_AGENT_HOMES": "proj"}
    boot(env, tmp_path)
    assert hostjoin.state().reason and "CB_NATS_HOMES" not in env


@pytest.mark.parametrize("hand", [{"CB_AGENT_HOMES": "mine"},
                                  {"CB_AGENT_HOMES": "mine", "CB_NATS_HOMES": "agents"}])
def test_without_a_join_no_home_is_added(tmp_path, hand):
    """RT-6.51 step 6: no CB_JOIN_URL, nothing is added."""
    env = {**hand, "CB_NATS_URL": "tls://nats.example.org:4222"}
    boot(env, tmp_path)
    hostjoin.nats_home(env)
    assert env.get("CB_NATS_HOMES") == hand.get("CB_NATS_HOMES") and hostjoin.state().nats_home is False


def test_a_join_without_a_nats_address_adds_nothing(tmp_path):
    """RT-6.51 step 6: a join but no CB_NATS_URL."""
    env = {"CB_JOIN_URL": URL, "CB_AGENT_HOMES": "mine"}
    hostjoin.start(env)
    hostjoin.nats_home(env)
    assert "CB_NATS_HOMES" not in env and hostjoin.state().nats_home is False


def test_without_a_nats_address_no_home_is_added(tmp_path):
    env = {"CB_JOIN_URL": URL, "CB_NATS_URL": " "}
    hostjoin.start(env)
    env.pop("CB_NATS_URL")
    hostjoin.nats_home(env)  # no served settings read: no NATS address at all
    assert "CB_NATS_HOMES" not in env and hostjoin.state().nats_home is False


def test_a_closed_join_adds_no_home(tmp_path):
    env = {"CB_JOIN_URL": URL, "CB_RESPONSIBLE_HUMAN": "bob", "CB_NATS_URL": "tls://nats.example.org:4222"}
    boot(env, tmp_path)
    assert hostjoin.state().reason and "CB_NATS_HOMES" not in env


def test_a_bad_join_url_keeps_the_session_off_also_with_a_join_file(tmp_path):
    """RT-6.57: the join file that is there changes nothing about it."""
    joined()
    state = boot({"CB_JOIN_URL": "https://console.example.org/join#fp"}, tmp_path)
    assert state.reason.startswith("CB_JOIN_URL: ")


def test_the_environment_path_needs_a_responsible_human_set_by_hand(tmp_path):
    bare = "https://console.example.org/join/payments-dev"
    state = boot({"CB_JOIN_URL": bare}, tmp_path)
    assert "is set without an owner" in state.reason
    for hand in ({"CB_RESPONSIBLE_HUMAN": "bob"}, {"CB_OWNER": "bob"}, {"CB_TRUSTED_HUMANS": "bob"}):
        env = {"CB_JOIN_URL": bare, **hand}
        state = boot(env, tmp_path)
        assert state.reason == "" and env["CB_AGENT_HOMES"] == "payments-dev"
        assert "CB_RESPONSIBLE_HUMAN" not in env or env["CB_RESPONSIBLE_HUMAN"] == "bob"
        assert "alice" not in env.get("CB_TRUSTED_HUMANS", "")
    assert hostjoin.info()["source"] == "env" and hostjoin.info()["owner"] is None


def test_the_urls_owner_is_the_expected_owner_on_the_environment_path(tmp_path):
    env = {"CB_JOIN_URL": URL}
    state = boot(env, tmp_path)
    assert state.reason == ""
    assert env["CB_RESPONSIBLE_HUMAN"] == "alice" and env["CB_TRUSTED_HUMANS"] == "alice"
    assert (hostjoin.state().owner, hostjoin.state().owner_from) == ("alice", "url")
    assert hostjoin.info(env)["owner"] == "alice" and hostjoin.info(env)["owner_from"] == "url"


def test_the_urls_owner_goes_first_among_the_trusted_humans(tmp_path):
    env = {"CB_JOIN_URL": URL, "CB_TRUSTED_HUMANS": "bob"}
    assert boot(env, tmp_path).reason == ""
    assert env["CB_RESPONSIBLE_HUMAN"] == "alice" and env["CB_TRUSTED_HUMANS"] == "alice,bob"


def test_a_responsible_human_set_by_hand_beside_the_urls_owner_is_a_preset(tmp_path):
    env = {"CB_JOIN_URL": URL, "CB_RESPONSIBLE_HUMAN": "alice"}
    assert boot(env, tmp_path).reason == ""
    assert hostjoin.state().owner_from == "preset"
    assert hostjoin.info(env)["owner_from"] == "preset"


@pytest.mark.parametrize("hand", ["CB_RESPONSIBLE_HUMAN", "CB_OWNER"])
def test_a_hand_set_human_other_than_the_urls_owner_names_both(tmp_path, hand):
    state = boot({"CB_JOIN_URL": URL, hand: "bob"}, tmp_path)
    assert state.reason.startswith("CB_JOIN_URL's ?owner= is alice")
    assert "bob" in state.reason and hostsettings.gate() == state.reason


@pytest.mark.parametrize("name,remote,expected", [
    ("claude-code", None, True), ("claude-code/2.1", None, True), ("opencode", None, False),
    ("pi", None, False), ("", None, False), ("  ", None, False), ("cursor", None, False),
    ("codex", None, False), ("vibe", None, False), ("something-else", None, False),
    ("claude-code", "true", False), ("claude-code", "TRUE", False),
    ("claude-code", "false", True),
])
def test_only_some_harnesses_show_the_code_outside_the_model(name, remote, expected):
    environ = {} if remote is None else {"CLAUDE_CODE_REMOTE": remote}
    assert hostjoin.keeps_code_out(name, environ) is expected


@pytest.mark.parametrize("name,remote,closed", [
    ("cursor", None, True), ("", None, True), ("claude-code", "true", True),
    ("claude-code", None, False), ("opencode", None, True), ("pi", None, True),
])
def test_a_client_that_hands_the_code_to_the_model_closes_the_gate(tmp_path, name, remote, closed):
    boot({"CB_JOIN_URL": URL}, tmp_path)
    environ = {} if remote is None else {"CLAUDE_CODE_REMOTE": remote}
    reason = hostjoin.client_named(name, environ)
    assert bool(reason) is closed
    assert hostjoin.state().reason == reason and hostsettings.gate() == reason


def test_a_client_is_not_asked_when_the_owner_came_from_a_preset(tmp_path):
    boot({"CB_JOIN_URL": URL, "CB_RESPONSIBLE_HUMAN": "alice"}, tmp_path)
    assert hostjoin.client_named("cursor", {}) == "" and hostsettings.gate() == ""


def test_a_bad_environment_value_keeps_the_session_off(tmp_path):
    state = boot({"CB_JOIN_URL": URL + "#x", "CB_RESPONSIBLE_HUMAN": "alice"}, tmp_path)
    assert state.reason == "CB_JOIN_URL: a join URL carries no fragment: a fingerprint never comes with it"


def test_the_join_url_comes_before_cb_settings_url_which_is_ignored(tmp_path):
    seen: list[str] = []
    boot({"CB_JOIN_URL": URL, "CB_SETTINGS_URL": "https://old.example.org"}, tmp_path, transport=answering(seen))
    assert seen == ["https://console.example.org/settings/v1"]
    assert "CB_SETTINGS_URL is ignored: the join URL names the console" in hookapi.start_notes()


def test_a_tls_only_from_dns_is_taken_beside_an_old_join_file_and_mark(tmp_path):
    """ADR-038 point 3, RISK-50: the mark "fingerprint required" is no longer read."""
    joined()
    (joinfile.directory() / "join.fingerprint-required").write_text("")
    state = boot({"CB_JOIN_URL": URL}, tmp_path, resolve=zone("v=cb1 tls-only"))
    assert state.reason == "" and hostsettings.info()["fingerprint_source"] == "tls-only"


def test_a_failed_lookup_on_a_joined_host_is_no_fingerprint(tmp_path):
    env = {"CB_JOIN_URL": URL}
    hostjoin.start(env)
    state = hostsettings.start(env, store=keystore.HostFile(tmp_path / "s2"), transport=answering())
    assert "the lookup of _choirbus.console.example.org failed (no DNS in tests)" in state.reason


# --- the join file that is no longer read (RT-6.57; ADR-038 point 1) ------------------------

def test_a_join_file_that_is_there_is_not_read_and_earns_one_notice(tmp_path):
    """RT-6.57: the file's console, home and owner are not used; CB_JOIN_URL serves."""
    joined("https://elsewhere.example.org/join/lab?owner=carol", owner="carol")
    env = {"CB_JOIN_URL": URL}
    seen: list[str] = []
    state = boot(env, tmp_path, transport=answering(seen))
    assert state.reason == "" and seen == ["https://console.example.org/settings/v1"]
    info = hostjoin.info()
    assert info["source"] == "env" and info["owner"] == "alice" and info["owner_from"] == "url"
    assert env["CB_RESPONSIBLE_HUMAN"] == "alice" and "carol" not in env["CB_TRUSTED_HUMANS"]
    assert hostjoin.state().notices == (hostjoin.FILE_NOTE,) and info["notices"] == [hostjoin.FILE_NOTE]
    assert [n for n in hookapi.start_notes() if "join.json" in n] == [
        "join.json is no longer read (0.130.0): set CB_JOIN_URL in this project"]
    assert not [n for n in hookapi.start_notes() if "no join URL" in n]


def test_a_join_file_without_a_join_url_is_no_join_and_says_so(tmp_path):
    """RT-6.57: the join file alone joins nothing: source none, the file's notice and the line
    that says where a join URL is set."""
    joined()
    env: dict[str, str] = {}
    state = boot(env, tmp_path)
    assert state.reason == "" and hostjoin.state().url is None and hostjoin.state().notices == (hostjoin.FILE_NOTE,)
    info = hostjoin.info()
    assert info["source"] == "none" and info["notices"] == [hostjoin.FILE_NOTE]
    assert info["note"] == f"no join URL is set: {hostjoin.WHERE}"
    assert "CB_RESPONSIBLE_HUMAN" not in env and "CB_AGENT_HOMES" not in env
    notes = hookapi.start_notes()
    assert hostjoin.FILE_NOTE in notes and f"no join URL is set: {hostjoin.WHERE}" in notes


def test_no_join_file_no_notice(tmp_path):
    """RT-6.57: without a join file, no word of it."""
    assert boot({"CB_JOIN_URL": URL}, tmp_path).notices == ()
    assert "notices" not in hostjoin.info()


def test_a_broken_link_or_foreign_join_file_no_longer_closes_the_gate(tmp_path):
    """RT-6.57: what made the file refuse (a form, a link, others may write it) is not looked at."""
    env = {"CB_JOIN_URL": URL}
    path = joined()
    path.write_bytes(b"{")
    assert boot(dict(env), tmp_path).reason == ""
    path.chmod(0o622)
    path.parent.chmod(0o770)
    assert boot(dict(env), tmp_path).reason == "" and hostsettings.gate() == ""
    path.chmod(0o600)
    path.parent.chmod(0o700)
    real = path.with_name("real.json")
    path.rename(real)
    path.symlink_to(real)
    state = boot(dict(env), tmp_path)
    assert state.reason == "" and hostsettings.gate() == "" and hostjoin.state().notices == (hostjoin.FILE_NOTE,)
    assert hostjoin.info()["source"] == "env"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_a_join_file_nobody_can_open_closes_nothing(tmp_path):
    """RT-6.57: the file is not opened at all."""
    path = joined()
    path.chmod(0)
    try:
        state = boot({"CB_JOIN_URL": URL}, tmp_path)
    finally:
        path.chmod(0o600)
    assert state.reason == "" and hostjoin.state().notices == (hostjoin.FILE_NOTE,)
    assert "unreadable" not in hostjoin.info() and "file" not in hostjoin.info()

def test_without_a_join_url_the_start_line_says_where_to_get_one(tmp_path):
    boot({}, tmp_path)
    line = [n for n in hookapi.start_notes() if "no join URL" in n]
    assert line == [f"no join URL is set: {hostjoin.WHERE}"]
    assert "\"Add agent\"" in line[0] and "an agent never sets it" in line[0]
    # the plugin puts no `choirbus` on the PATH: the line needs uv and git, with this version
    assert "CB_SETTINGS_FINGERPRINT and CB_OWNER_PIN beside it" in line[0] and "RT-6.57" in line[0]
    assert hostsettings.info()["join"]["note"].startswith("no join URL is set")


def test_info_sends_no_join_line(tmp_path):
    """RT-6.51 step 9, ADR-038: no command runs at the host, so `bus_info` names none."""
    boot({}, tmp_path)
    assert hostjoin.info()["source"] == "none" and "line" not in hostjoin.info()
    boot({"CB_JOIN_URL": "https://console.example.org/join?owner=alice"}, tmp_path)
    assert hostjoin.info()["source"] == "env" and "line" not in hostjoin.info()
    assert "choirbus join" not in json.dumps(hostjoin.info())


def test_bus_info_says_when_no_sandbox_stands_between_the_agent_and_the_file(monkeypatch):
    assert "the agent runs as the person and could change this project's environment itself" in hostjoin.info({})["sandbox"]
    assert "sandbox" not in hostjoin.info({"CORRAL_SANDBOX": "1"})


def test_the_entry_point_joins_before_it_reads_the_settings(monkeypatch, capsys):
    order: list[str] = []
    monkeypatch.setattr(hostjoin, "start", lambda: order.append("join") or hostjoin.State(notices=("n",)))
    monkeypatch.setattr(hostsettings, "start", lambda: order.append("settings") or hostsettings.State())
    monkeypatch.setattr(entry, "serve", lambda: order.append("serve"))
    entry.main([])
    assert order == ["join", "settings", "serve"] and "choirbus: join: n" in capsys.readouterr().err


# --- no right gained (ADR-020): nobody but the person sets the join URL ----------------------

MCP_SRC = Path(__file__).resolve().parents[1] / "src" / "choirbus"


def test_nothing_writes_the_join_file():
    """No tool, hook route or module writes a join file from 0.130.0 (RT-6.51, ADR-038)."""
    writers = sorted(p.name for p in MCP_SRC.glob("*.py")
                     if re.search(r"joinfile\.(write|record)\(", p.read_text()))
    assert writers == [] and not (MCP_SRC / "joincmd.py").exists()


def test_no_module_but_the_start_puts_the_join_url_or_its_owner_into_the_environment():
    """The join's values reach the environment only in hostjoin, at the start: no tool or
    hook route sets CB_JOIN_URL or writes the join file."""
    for path in MCP_SRC.glob("*.py"):
        text = path.read_text()
        assert not re.search(r"""(put|setenv|environ\[)\W*['"]CB_JOIN_URL""", text), path.name
        if path.name not in ("hostjoin.py", "joinfile.py"):
            assert "joinfile.write" not in text and "joinfile.record" not in text, path.name


def test_the_instructions_tell_the_agent_never_to_set_a_join_url(tmp_path):
    from choirbus import server

    assert "join URL" not in server._instructions()  # no console followed: nothing to say
    boot({"CB_JOIN_URL": URL}, tmp_path)
    text = server._instructions()
    assert "never set or change a join URL or CB_JOIN_URL" in text
    assert "tell your human (RT-6.48, RT-6.51)" in text


def test_the_join_url_is_a_known_setting_without_an_old_spelling():
    assert config.RENAMED["CB_JOIN_URL"] == ()


def test_an_xn_host_is_fetched_as_shown():
    got = joinfile.parse_url("https://xn--bcher-kva.example/join")
    assert got.console == "https://xn--bcher-kva.example"
    assert dnsfp.record_name(got.console) == "_choirbus.xn--bcher-kva.example"


def test_an_environment_tls_only_holds(tmp_path):
    state = boot({"CB_SETTINGS_URL": "https://console.example.org", "CB_SETTINGS_FINGERPRINT": "tls-only"},
                 tmp_path, resolve=zone())
    assert state.reason == "" and hostsettings.info()["fingerprint_source"] == "tls-only"


def test_a_hand_set_owner_list_is_compared_by_its_first_name(tmp_path):
    assert boot({"CB_JOIN_URL": URL, "CB_OWNER": "alice,bob"}, tmp_path).reason == ""
    assert "CB_OWNER is set by hand to bob" in boot({"CB_JOIN_URL": URL, "CB_OWNER": "bob,alice"}, tmp_path).reason


# --- the single host name, removed (RT-6.49; ADR-028 point 1) --------------------------------

@pytest.mark.parametrize("value", ["bus.example.org", "", "https://bus.example.org"])
def test_cb_host_set_refuses_the_start_in_one_line_naming_the_join(monkeypatch, capsys, value):
    """RT-6.49: CB_HOST is removed in 0.114.0; set, also empty, it refuses the start, as other
    removed names are refused, and names what replaces it. Never its value."""
    monkeypatch.setenv("CB_HOST", value)
    monkeypatch.setattr(entry, "serve", lambda: pytest.fail("served"))
    with pytest.raises(SystemExit) as stop:
        entry.main([])
    err = capsys.readouterr().err
    assert stop.value.code == 1 and err.count("\n") == 1
    assert "CB_HOST is removed since 0.114.0" in err and "CB_JOIN_URL" in err and "choirbus join" not in err
    assert (value or "bus.example.org") not in err.replace("CB_HOST", "")


def test_cb_host_is_still_known_so_it_is_refused_not_warned_as_a_typo(monkeypatch):
    monkeypatch.setenv("CB_HOST", "bus.example.org")
    assert config.known("CB_HOST") and config.unknown_names() == []
    with pytest.raises(config.EnvRefused, match="CB_HOST is removed"):
        config.check()


def test_cb_settings_url_alone_is_still_read_with_a_notice(tmp_path):
    seen: list[str] = []
    state = boot({"CB_SETTINGS_URL": "https://console.example.org"}, tmp_path, transport=answering(seen))
    assert state.reason == "" and seen == ["https://console.example.org/settings/v1"]
    line = ("CB_SETTINGS_URL is still read and a later release removes it: set CB_JOIN_URL in this "
            "project's environment instead (ADR-028)")
    assert line in hookapi.start_notes()
    assert not [n for n in hookapi.start_notes() if "no join URL" in n]


# --- the cross-review of #734 -----------------------------------------------------------------

def test_under_corral_an_environment_tls_only_needs_no_grant_of_the_settings_directory(tmp_path, monkeypatch):
    """ADR-038: no mark is read, so corral needs no read grant of ~/.config/choirbus (RISK-50)."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    state = boot({"CB_SETTINGS_URL": "https://console.example.org", "CB_SETTINGS_FINGERPRINT": "tls-only",
                  "CORRAL_SANDBOX": "1"}, tmp_path, resolve=zone())
    assert state.reason == ""


def test_a_hand_set_owner_list_alone_stays_trusted_beside_the_joined_owner(tmp_path):
    env = {"CB_JOIN_URL": URL, "CB_OWNER": "alice,bob"}
    boot(env, tmp_path)
    assert env["CB_TRUSTED_HUMANS"] == "alice,bob"  # read as owners.py reads it, nobody lost


class _Running:
    def state(self) -> login.LoginState:
        return login.LoginState("waiting", by="link", left=300,
                                link="https://id.example.org/device", code="WXYZ-ABCD")


@pytest.fixture
def waiting(monkeypatch):
    monkeypatch.setattr(login, "current", lambda: _Running())
    monkeypatch.setattr(stats, "_client_name", "")
    monkeypatch.delenv("CLAUDE_CODE_REMOTE", raising=False)


def test_bus_info_keeps_the_code_from_the_model_where_the_harness_shows_it(waiting):
    stats.set_client("claude-code")
    out = server.login_info(for_model=True)
    assert not {"link", "code", "tell_human"} & out.keys()
    assert out["shown"] == server.SHOWN_ELSEWHERE
    full = server.login_info()
    assert full["link"] and full["code"] == "WXYZ-ABCD"


@pytest.mark.parametrize("name", ["cursor", ""])
def test_bus_info_keeps_the_code_for_a_harness_that_has_no_other_way(waiting, name):
    stats.set_client(name)
    out = server.login_info(for_model=True)
    assert out["link"] and out["code"] == "WXYZ-ABCD" and out["tell_human"]
    assert "shown" not in out


def test_the_handshake_closes_the_gate_and_ends_a_waiting_login(tmp_path, monkeypatch):
    """RT-6.51 step 5: server._join_client runs at the MCP handshake (_note_client)."""
    stopped: list[bool] = []
    monkeypatch.setattr(login, "stop", lambda: stopped.append(True))
    boot({"CB_JOIN_URL": URL}, tmp_path)
    server._join_client("claude-code")
    assert hostsettings.gate() == "" and stopped == []
    server._join_client("cursor")
    assert "cursor hands them to the model" in hostsettings.gate() and stopped == [True]


@pytest.mark.parametrize("name,closed", [("claude-code", False), ("cursor", True)])
def test_a_join_by_the_urls_owner_starts_its_login_only_once_the_client_named_itself(
        tmp_path, monkeypatch, name, closed):
    """iykn's read of #784: no grant waits, and no hook hands its code on, before the handshake
    says whether the client keeps the code from the model."""
    import asyncio
    seen: list[str] = []
    monkeypatch.setattr(login, "start", lambda get_client: seen.append(hostsettings.gate()) or None)
    monkeypatch.setattr(server, "_client_named", False)
    monkeypatch.setattr(server, "_deferred_login", None)
    boot({"CB_JOIN_URL": URL}, tmp_path)

    async def run() -> None:
        task = server._start_login()
        assert task is not None
        await asyncio.sleep(0.2)
        assert seen == []  # not before the client named itself
        monkeypatch.setattr(server, "_client_named", True)  # as _name_client sets it
        monkeypatch.setattr(stats, "_client_name", name)
        server._join_client(name)
        await asyncio.wait_for(task, 2)
    asyncio.run(run())
    assert len(seen) == 1 and bool(seen[0]) is closed  # login.start reads a closed gate there


def test_a_join_with_a_preset_starts_its_login_at_once(tmp_path, monkeypatch):
    seen: list[bool] = []
    monkeypatch.setattr(login, "start", lambda get_client: seen.append(True) or None)
    boot({"CB_JOIN_URL": URL, "CB_RESPONSIBLE_HUMAN": "alice"}, tmp_path)
    assert server._start_login() is None and seen == [True]


@pytest.mark.parametrize("name", ["opencode", "pi"])
@pytest.mark.parametrize("report,shows", [(None, False), (True, True), (False, False)])
def test_opencode_and_pi_show_the_login_only_where_their_plugin_reports_a_ui(name, report, shows):
    """#788: `opencode run`, the desktop app, a cloud session and pi in print or RPC mode have no UI
    that shows the login; the plugin's report (POST /v1/client/ui) says which it is."""
    hostjoin.start({})
    if report is not None:
        hostjoin.ui_reported(report)
    assert hostjoin.keeps_code_out(name, {}) is shows


def test_the_handshake_leaves_opencode_undecided_until_its_plugin_reports(tmp_path):
    boot({"CB_JOIN_URL": URL}, tmp_path)
    assert hostjoin.awaits_ui("opencode")
    assert hostjoin.client_named("opencode", {}, final=False) == "" and hostsettings.gate() == ""
    hostjoin.ui_reported(True)
    assert not hostjoin.awaits_ui("opencode") and hostjoin.client_named("opencode", {}) == ""
    assert hostsettings.gate() == ""


def test_without_a_report_opencode_fails_closed_and_names_the_missing_ui(tmp_path):
    boot({"CB_JOIN_URL": URL}, tmp_path)
    reason = hostjoin.client_named("pi", {})
    assert "pi without a UI that shows the login (none reported)" in reason and hostsettings.gate() == reason


@pytest.mark.parametrize("report,closed", [(True, False), (None, True), (False, True)])
def test_the_deferred_login_waits_for_the_plugins_report(tmp_path, monkeypatch, report, closed):
    import asyncio
    seen: list[str] = []
    monkeypatch.setattr(login, "start", lambda get_client: seen.append(hostsettings.gate()) or None)
    monkeypatch.setattr(server, "_client_named", False)
    monkeypatch.setattr(server, "_deferred_login", None)
    monkeypatch.setattr(server, "UI_WAIT_SEC", 0.5)
    boot({"CB_JOIN_URL": URL}, tmp_path)

    async def run() -> None:
        task = server._start_login()
        monkeypatch.setattr(stats, "_client_name", "opencode")
        monkeypatch.setattr(server, "_client_named", True)
        server._join_client("opencode")
        assert hostsettings.gate() == ""  # undecided at the handshake
        await asyncio.sleep(0.2)
        assert seen == []  # still waiting for the report
        if report is not None:
            hostjoin.ui_reported(report)
        await asyncio.wait_for(task, 2)
    asyncio.run(run())
    assert len(seen) == 1 and bool(seen[0]) is closed


def test_bus_info_hands_opencode_the_code_until_a_ui_is_reported(waiting):
    hostjoin.start({})
    stats.set_client("opencode")
    assert server.login_info(for_model=True)["code"] == "WXYZ-ABCD"
    hostjoin.ui_reported(True)
    assert "code" not in server.login_info(for_model=True)


@pytest.mark.parametrize("body,status", [({"login_shown": True}, 200), ({"login_shown": False}, 200),
                                         ({"login_shown": "yes"}, 400), ({}, 400)])
def test_the_hook_api_takes_the_plugins_report(body, status):
    import asyncio
    hostjoin.start({})
    got, _ = asyncio.run(hookapi.client_ui(None, {}, body))  # type: ignore[arg-type]
    assert got == status
    if status == 200:
        assert hostjoin.keeps_code_out("opencode", {}) is body["login_shown"]


def test_a_late_false_after_the_decision_changes_nothing(tmp_path):
    """iykn's read of #791: decided open on a UI, a later `false` must not hand the code to the model
    under the URL's owner, nor reopen anything."""
    boot({"CB_JOIN_URL": URL}, tmp_path)
    hostjoin.ui_reported(True)
    assert hostjoin.client_named("pi", {}) == "" and hostsettings.gate() == ""
    hostjoin.ui_reported(False)
    assert hostjoin.keeps_code_out("pi", {}) and hostsettings.gate() == ""


def test_a_late_true_after_a_closed_decision_reopens_nothing(tmp_path):
    boot({"CB_JOIN_URL": URL}, tmp_path)
    reason = hostjoin.client_named("opencode", {})
    hostjoin.ui_reported(True)
    assert hostsettings.gate() == reason and not hostjoin.keeps_code_out("opencode", {})


def test_a_late_name_still_starts_the_login_and_the_stage_says_why_meanwhile(tmp_path, monkeypatch):
    """#1275 (RT-6.51 step 5): a client that names itself after SETTLE_SEC (a /mcp reconnect) still
    gets its login; while it waits, the start stage `login` and bus_info's login say why, and once
    the name came the stage is gone."""
    import asyncio

    from choirbus import startstage
    seen: list[str] = []
    monkeypatch.setattr(login, "start", lambda get_client: seen.append(hostsettings.gate()) or None)
    monkeypatch.setattr(server, "_client_named", False)
    monkeypatch.setattr(server, "_deferred_login", None)
    monkeypatch.setattr(server, "NAME_POLL_SEC", 0.05)
    boot({"CB_JOIN_URL": URL}, tmp_path)

    async def run() -> None:
        server._deferred_login = asyncio.create_task(server._login_after_name(timeout=0.1))
        await asyncio.sleep(0.4)  # past the settle time: before #1275 the login gave up here
        assert seen == [] and not server._deferred_login.done()
        rows = [e for e in startstage.current() if e["stage"] == "login"]
        assert rows and rows[0]["why"] == server.NAME_WAIT_WHY and "reconnect" in rows[0]["step"]
        info = server.login_info()
        assert info == {"state": "none", "reason": server.NAME_WAIT_WHY}
        assert server._login_wait_reason() == server.NAME_WAIT_WHY
        monkeypatch.setattr(server, "_client_named", True)  # the name, late
        monkeypatch.setattr(stats, "_client_name", "claude-code")
        server._join_client("claude-code")
        await asyncio.wait_for(server._deferred_login, 2)
    asyncio.run(run())
    assert seen == [""]  # login.start ran, with the gate open for claude-code
    assert not [e for e in startstage.current() if e["stage"] == "login"]


def test_no_name_at_all_starts_no_login_and_names_the_wait(tmp_path, monkeypatch):
    """#1275: without the name the gate stays undecided and no login starts (fail closed); the
    stage and the off-bus reason name the wait, never "waiting for the NATS login"."""
    import asyncio

    from choirbus import startstage
    seen: list[bool] = []
    monkeypatch.setattr(login, "start", lambda get_client: seen.append(True) or None)
    monkeypatch.setattr(server, "_client_named", False)
    monkeypatch.setattr(server, "_deferred_login", None)
    monkeypatch.setattr(server, "NAME_POLL_SEC", 0.05)
    boot({"CB_JOIN_URL": URL}, tmp_path)

    async def run() -> None:
        server._deferred_login = asyncio.create_task(server._login_after_name(timeout=0.05))
        await asyncio.sleep(0.3)
        assert seen == []
        assert "client has not named itself" in startstage.line()
        assert not server._login_wait_reason().startswith("waiting for the NATS login")
        server._deferred_login.cancel()
    asyncio.run(run())


def test_with_no_login_running_the_reason_is_the_login_stage(monkeypatch):
    """#1275 point 3: no login runs and none waits: the login stage's refusal with its step,
    else that no login runs."""
    from choirbus import startstage
    monkeypatch.setattr(login, "current", lambda: None)
    monkeypatch.setattr(server, "_deferred_login", None)
    monkeypatch.setattr(startstage, "_entries", {})
    monkeypatch.setattr(startstage, "_notes", [])
    monkeypatch.setattr(hostsettings, "gate", lambda: "")
    assert server._login_wait_reason() == "no NATS login runs in this session"
    monkeypatch.setattr(startstage, "current", lambda: [
        {"stage": "login", "why": "the login is off: x", "step": "fix y", "at": 0, "count": 1}])
    assert server._login_wait_reason() == "the login is off: x; next: fix y"
