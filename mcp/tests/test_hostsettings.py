"""The console's served settings on the host's side (RT-6.48 steps 8 onward; ADR-015,
the addition of 2026-12-03, points 1, 2 and 4): the fetch at the start, the
fingerprint over the six as served, the one or two given, the cache and the
confirmed set, the gate that keeps every bus path shut, and bus_info's `settings`."""
from __future__ import annotations

import asyncio
import json
import os
import ssl
import stat
import time
from pathlib import Path

import httpx
import pytest

from choirbus import compose, config, dnsfp, entry, hookapi, hostsettings, keystore, login, release, served, server, startstage

URL = "https://console.example.org"
FETCHED = "https://console.example.org/settings/v1"
KEY = "kid1:" + "A" * 43
SIX = {
    "CB_LOGIN_ISSUER": "https://id.example.org/realms/bus",
    "CB_LOGIN_CLIENT_ID": "agent-bus",
    "CB_NATS_URL": "tls://nats.example.org:4222",
    "CB_RECORDS_URL": "https://bridge.example.org",
    "MM_REGISTRAR_KEYS": KEY,
    "CB_MM_CHAT_URL": "https://chat.example.org",
}
FIVE = {
    "CB_MM_TEAM": "agents",
    "CB_AGENT_LOBBY": "lobby",
    "CB_AGENT_HOMES": "web-app",
    "CB_NATS_HOMES": "web-app,lobby",
    "CB_MM_BRIDGE_BOT": "agent-bus-bridge",
}
ALL = {**SIX, **FIVE}
FP = served.fingerprint(ALL)
ANSWER, CONFIRMED = hostsettings.entries(FETCHED)  # this console's own entries (RT-6.57)


def body(settings: dict[str, str] | None = None, **over: object) -> bytes:
    data: dict[str, object] = {"form": 1, "settings": ALL if settings is None else settings,
                               "pin": {"tag": f"v{release.VERSION}", "commit": "a" * 40}}
    data.update(over)
    return json.dumps(data).encode()


def answering(content: bytes = b"", status: int = 200) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(status, content=content or body()))


def silent() -> httpx.MockTransport:
    """No console: the connection fails."""
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)
    return httpx.MockTransport(handle)


def never() -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        raise AssertionError("fetched")
    return httpx.MockTransport(handle)


@pytest.fixture
def store(tmp_path: Path) -> keystore.HostFile:
    return keystore.HostFile(tmp_path / "store")


def run(env: dict[str, str], store: keystore.HostFile, transport: httpx.BaseTransport,
        ) -> hostsettings.State:
    return hostsettings.start(env, store=store, transport=transport)


def given(fp: str = FP, **more: str) -> dict[str, str]:
    return {"CB_SETTINGS_URL": URL, "CB_SETTINGS_FINGERPRINT": fp, **more}


# --- the settings ---------------------------------------------------------------------

def test_without_the_address_everything_is_as_today(store):
    env: dict[str, str] = {"CB_SETTINGS_FINGERPRINT": FP}
    state = run(env, store, never())
    assert state == hostsettings.State() and hostsettings.gate() == ""
    assert env == {"CB_SETTINGS_FINGERPRINT": FP}
    info = hostsettings.info()
    assert info["source"] == "hand" and info["fingerprint_source"] == "none"
    assert info["join"]["source"] == "none" and info["join"]["note"].startswith("no join URL is set")
    assert not store.directory.exists()


def test_the_two_names_are_known_settings_without_an_old_spelling():
    assert config.RENAMED["CB_SETTINGS_URL"] == () and config.RENAMED["CB_SETTINGS_FINGERPRINT"] == ()


@pytest.mark.parametrize("address", ["http://console.example.org", "console.example.org",
                                     "https://u@console.example.org", "https://c.example.org/?x=1"])
def test_an_address_other_than_https_is_refused_at_the_start(store, address):
    state = run(given(CB_SETTINGS_URL=address), store, never())
    assert state.reason.startswith("CB_SETTINGS_URL: ") and "https://" in state.reason or "user" in state.reason
    assert hostsettings.gate() == state.reason


def test_with_no_fingerprint_given_nothing_served_is_used(store):
    env = {"CB_SETTINGS_URL": URL}

    def no_record(name: str, timeout: float) -> list[bytes]:
        raise dnsfp.NoRecord
    state = hostsettings.start(env, store=store, transport=answering(), resolve=no_record)
    assert state.computed == FP and state.given == ()
    assert "no fingerprint is given" in state.reason and f"computed {FP}, given none" in state.reason
    assert env == {"CB_SETTINGS_URL": URL}  # none of the eleven
    assert not store.directory.exists()  # nothing cached, nothing confirmed


@pytest.mark.parametrize("text", ["a" * 63, ",".join([FP] * 3), "g" * 64, f"{FP},", f"{FP} {FP}"])
def test_a_fingerprint_not_of_64_hex_or_more_than_two_is_refused(store, text):
    state = run(given(text), store, never())
    assert state.reason.startswith("CB_SETTINGS_FINGERPRINT: ") and hostsettings.gate()


def test_a_match_fills_the_names_not_set_by_hand(store):
    env = given(" " + FP.upper() + " ")  # trimmed and lowercased, as a person pastes it
    state = run(env, store, answering())
    assert state.reason == "" and hostsettings.gate() == "" and state.source == "console"
    assert {n: env[served.HOST_NAME.get(n, n)] for n in ALL} == ALL
    assert state.differs == () and state.moved is None and state.changed == ()  # nothing overridden; nothing confirmed before
    for name in (ANSWER, CONFIRMED):
        mode = stat.S_IMODE(os.stat(store.directory / name).st_mode)
        assert mode == 0o600, name
    confirmed = json.loads(store.load(CONFIRMED) or "")
    assert confirmed["fingerprint"] == FP and confirmed["settings"] == SIX and confirmed["others"] == FIVE


def test_the_second_given_fingerprint_matches_during_a_rotation(store):
    state = run(given(f"{'0' * 64}, {FP}"), store, answering())
    assert state.reason == "" and state.given == ("0" * 64, FP)


def test_one_of_the_six_changed_keeps_the_session_off_and_names_it(store):
    assert run(given(), store, answering()).reason == ""
    moved = dict(ALL, CB_NATS_URL="tls://elsewhere.example.org:4222")
    env = given()
    state = run(env, store, answering(body(moved)))
    assert state.reason and state.moved == ("CB_NATS_URL",)
    assert "differs from the last confirmed set: CB_NATS_URL" in state.reason  # the refusal says what moved
    assert state.differs == ()  # a console that moved one is no override (#867)
    assert "CB_NATS_URL" not in env  # none of the served values is used
    assert hostsettings.info()["differs"] == []
    # the cache is not read on a mismatch either: the console answered
    assert json.loads(store.load(CONFIRMED) or "")["fingerprint"] == FP


def test_a_hand_set_value_never_hides_a_mismatch_and_wins_on_a_match(store):
    hand = "tls://own.example.org:4222"
    served_otherwise = dict(ALL, CB_NATS_URL="tls://served.example.org:4222")
    # the fingerprint of the values as they would be with the hand-set one: no match,
    # since the comparison is over what the console serves
    env = given(served.fingerprint(dict(served_otherwise, CB_NATS_URL=hand)), CB_NATS_URL=hand)
    assert run(env, store, answering(body(served_otherwise))).reason
    # the fingerprint over the served values: a match, and the value set by hand stays
    env = given(served.fingerprint(served_otherwise), CB_NATS_URL=hand, CB_MM_TEAM="mine")
    assert run(env, store, answering(body(served_otherwise))).reason == ""
    # a value set by hand stays, except CB_NATS_URL (#1280): it only selects among the console's addresses
    assert env["CB_NATS_URL"] == "tls://served.example.org:4222" and env["CB_MM_TEAM"] == "mine"


@pytest.mark.parametrize("value", ["agents team", "web‮app", "a\\b", "zero​width", "tab\t"])
def test_a_served_value_with_a_blank_backslash_or_format_character_refuses_the_whole_answer(store, value):
    bad = dict(ALL, CB_MM_TEAM=value)
    env = given(served.fingerprint(bad))
    state = run(env, store, answering(body(bad)))
    assert "the console's answer is refused: " in state.reason and hostsettings.gate()
    assert not set(ALL) & set(env)


def test_a_malformed_answer_is_no_missing_answer_the_cache_is_not_read(store):
    assert run(given(), store, answering()).reason == ""
    for broken in (b"not json", body(form=2), json.dumps({"form": 1, "settings": {"CB_MM_TEAM": 1}}).encode()):
        env = given()
        state = run(env, store, answering(broken))
        assert "the console's answer is refused" in state.reason and state.source == "none"
        assert "CB_NATS_URL" not in env


@pytest.mark.parametrize("transport", [silent(), answering(b"x", 503), answering(b"y" * (served.ANSWER_MAX + 1))],
                         ids=["no-connection", "503", "over-the-size"])
def test_no_answer_and_a_cache_for_the_same_address_puts_the_session_on_from_the_cache(store, transport):
    assert run(given(), store, answering()).reason == ""
    env = given(CB_SETTINGS_URL="https://Console.Example.org//")  # the same address, normalised
    state = run(env, store, transport)
    assert state.reason == "" and state.source == "cache" and state.unanswered
    assert {n: env[served.HOST_NAME.get(n, n)] for n in ALL} == ALL  # outside corral the cache holds all eleven
    info = hostsettings.info()
    assert info["source"] == "cache" and info["cached_at"] > 0 and info["unanswered"]


def test_no_answer_and_no_cache_is_off_with_a_readable_reason(store):
    state = run(given(), store, silent())
    assert state.reason.startswith(f"the console at {FETCHED} did not answer (not read (ConnectError))")
    assert "no cache holds its settings" in state.reason


def test_a_cache_for_another_address_is_not_used(store):
    assert run(given(), store, answering()).reason == ""
    state = run(given(CB_SETTINGS_URL="https://other.example.org"), store, silent())
    assert "no cache holds its settings" in state.reason


def test_a_cache_never_outlives_a_changed_given_fingerprint(store):
    assert run(given(), store, answering()).reason == ""
    env = given("1" * 64)
    state = run(env, store, silent())
    assert state.source == "cache" and "do not match" in state.reason and "CB_NATS_URL" not in env


def test_under_corral_the_cache_holds_only_the_six(store):
    corral = {"CORRAL_SANDBOX": "1"}
    assert run(given(**corral), store, answering()).reason == ""
    cached = json.loads(store.load(ANSWER) or "")
    import base64
    assert set(served.parse_answer(base64.b64decode(cached["answer"])).settings) == set(SIX)
    # no fresh answer: the six from the cache, the five only by hand
    env = given(CB_MM_TEAM="by-hand", **corral)
    state = run(env, store, silent())
    assert state.reason == "" and state.source == "cache"
    assert {n: env[served.HOST_NAME.get(n, n)] for n in SIX} == SIX
    assert env["CB_MM_TEAM"] == "by-hand" and not {"CB_AGENT_LOBBY", "CB_NATS_HOMES", "CB_MM_BRIDGE_BOT",
                                                    "CB_AGENT_HOMES"} & set(env)
    assert state.changed == ()  # a cache without the five says nothing about them


def test_under_corral_the_stored_others_are_never_applied(store):
    """The owner's (a), RT-6.48: the confirmed set's record of the five (`others`) sits in
    the same store as the cache, which the agent's shell can write under corral; it is
    only compared for `changed`, never applied, so a rewritten record with the console
    silent puts none of the five into the environment."""
    corral = {"CORRAL_SANDBOX": "1"}
    assert run(given(**corral), store, answering()).reason == ""
    record = json.loads(store.load(CONFIRMED) or "")
    record["others"] = {n: "steered" for n in hostsettings.OTHERS}
    store.save(CONFIRMED, json.dumps(record))
    env = given(**corral)
    state = run(env, store, silent())
    assert state.reason == "" and state.source == "cache"
    assert not set(hostsettings.OTHERS) & set(env)
    assert "steered" not in json.dumps(dict(env))


def test_the_corral_policy_is_one_function():
    assert hostsettings._cacheable(True) == served.FINGERPRINTED
    assert hostsettings._cacheable(False) == served.SERVED


def test_outside_corral_a_cache_rewritten_to_hold_more_is_read_whole_but_under_corral_only_the_six(store):
    run(given(), store, answering())  # outside corral: all eleven cached
    env = given(CORRAL_SANDBOX="1")
    assert run(env, store, silent()).reason == ""
    assert "CB_MM_TEAM" not in env  # under corral only the six are restored


def test_the_default_store_under_corral_is_in_the_sandbox_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    env = given(CORRAL_SANDBOX="1", HOME=str(home))
    assert hostsettings.start(env, transport=answering()).reason == ""
    assert (home / ".local/state/choirbus/login" / CONFIRMED).is_file()


def test_a_store_owned_by_someone_else_is_refused(store, monkeypatch):
    """RT-6.48 step 12: a cache another user wrote (its directory or file not ours) is
    never read; the session stays off. Without root a file cannot be given away, so the
    store's owner check is shown another user id instead."""
    from choirbus import keystore
    assert run(given(), store, answering()).reason == ""
    real = os.geteuid()
    monkeypatch.setattr(keystore.os, "geteuid", lambda: real + 1)
    state = run(given(), store, silent())
    assert state.source == "none" and "not owned by this user" in state.reason
    assert "CB_NATS_URL" not in given()


def test_a_cache_readable_by_others_or_a_symlink_is_refused(store, tmp_path):
    assert run(given(), store, answering()).reason == ""
    entry_path = store.directory / ANSWER
    os.chmod(entry_path, 0o644)
    state = run(given(), store, silent())
    assert f"the store's {ANSWER} is refused: {ANSWER}: readable by group or world" in state.reason
    os.chmod(entry_path, 0o600)
    planted = tmp_path / "planted"
    planted.write_text(entry_path.read_text())
    os.chmod(planted, 0o600)
    entry_path.unlink()
    entry_path.symlink_to(planted)
    state = run(given(), store, silent())
    assert f"the store's {ANSWER} is refused" in state.reason and "symlink" in state.reason


def test_a_confirmed_set_readable_by_others_is_refused(store):
    assert run(given(), store, answering()).reason == ""
    os.chmod(store.directory / CONFIRMED, 0o644)
    assert f"the store's {CONFIRMED} is refused" in run(given(), store, answering()).reason


def test_a_cache_that_is_no_answer_is_refused(store):
    store.save(ANSWER, json.dumps({"console": FETCHED, "at": 1, "answer": "!!"}))
    assert f"{ANSWER} is not readable" in run(given(), store, silent()).reason
    store.save(ANSWER, "[1]")
    assert f"{ANSWER} is not readable" in run(given(), store, silent()).reason


def test_the_reason_shows_both_and_says_where_a_fingerprint_comes_from(store):
    other = "b" * 64
    state = run(given(other), store, answering())
    assert f"computed {FP}, given {other}" in state.reason
    assert "only from your operator: the TXT record they publish at _choirbus." in state.reason
    assert "or by another way than the console" in state.reason
    assert "must never be copied into CB_SETTINGS_FINGERPRINT" in state.reason
    assert "RT-6.48" in state.reason
    assert "tells its human" in hostsettings.HOW and "never the computed value" in hostsettings.HOW


def test_what_a_console_sends_reaches_a_reason_escaped(store):
    dup = b'{"form": 1, "settings": {}, "settings": {}, "pin": null, "pin_status": "no pin"}'
    state = run(given(), store, answering(dup))
    assert "twice" in state.reason
    shown = served.shown("x‮y\\z")
    assert shown == "x\\u202ey\\\\z"


def test_the_pin_informs_and_blocks_nothing(store):
    state = run(given(), store, answering(body(pin={"tag": "v9.9.9", "commit": "b" * 40})))
    assert state.reason == ""
    assert state.pin == {"tag": "v9.9.9", "commit": "b" * 40, "running": f"v{release.VERSION}",
                         "differs": True, "compared": "tag"}
    state = run(given(), store, answering())
    assert state.pin["differs"] is False
    state = run(given(), store, answering(body(pin=None, pin_status="bad signature")))
    assert state.reason == "" and state.pin == {"status": "bad signature", "running": f"v{release.VERSION}"}


def test_a_key_the_console_serves_for_the_first_time_is_no_override(store):
    """#867: the console began to serve the record keys after a set was confirmed without them.
    The host sets nothing, so `differs` stays empty; it named MM_REGISTRAR_KEYS before."""
    before = {**ALL, served.KEYS: ""}
    assert run(given(served.fingerprint(before)), store, answering(body(before))).reason == ""
    state = run(given(), store, answering())  # now with the keys
    assert state.reason == "" and state.moved == (served.KEYS,)
    assert state.differs == () and hostsettings.info()["differs"] == []


def test_a_value_set_in_the_environment_that_the_console_serves_otherwise_is_an_override(store):
    """#867, RT-6.48 step 13: `differs` names the host's setting with where it is set; the hand-set
    value stays, an empty hand-set value or a console that serves none is no override. A foreign
    CB_NATS_URL is no override but dropped (#1280): the console's internal address is used."""
    env = given(CB_RECORDS_URL="https://other.example.org/records")
    state = run(env, store, answering())
    assert state.differs == ("CB_RECORDS_URL (set in the environment)",)
    env = given(CB_NATS_URL="tls://mine.example.org:4222", CB_RECORDS_URL=SIX["CB_RECORDS_URL"])
    state = run(env, store, answering())
    assert state.reason == "" and state.differs == ()
    assert env["CB_NATS_URL"] == SIX["CB_NATS_URL"]
    assert hostsettings.info()["differs"] == []
    assert hostsettings.info()["nats"] == {"selected": "internal", "dropped": "tls://mine.example.org:4222",
                                           "reason": hostsettings.NATS_DROPPED}
    assert hostsettings.info()["hint"] == hostsettings.NATS_HINT  # #1280: shown with the fix
    assert hostsettings.NATS_HINT in hostsettings.notices()  # the session start's note and /choirbus:join
    assert hostsettings.with_nats_hint("restart").startswith(hostsettings.NATS_HINT) and "restart" in hostsettings.with_nats_hint("restart")
    quiet = run(given(CB_NATS_URL="tls://mine.example.org:4222"), store, answering(body({**ALL, "CB_NATS_URL": ""})))
    assert quiet.differs == ()  # the console serves none for it: nothing is overridden
    assert "hint" not in hostsettings.info() and hostsettings.with_nats_hint("restart") == "restart"


def test_the_nats_hint_is_no_false_alarm(store):
    """#1280: the same NATS written otherwise, another override and a refused fingerprint get no hint."""
    same = run(given(CB_NATS_URL="TLS://Mine.example.org:4222/"), store, answering(body({**ALL, "CB_NATS_URL": "tls://mine.example.org:4222"})))
    assert same.differs == () and hostsettings.nats_hint() == ""  # case and a closing slash are no other NATS
    both = run(given(CB_NATS_URL="tls://b:4222 tls://a:4222"), store, answering(body({**ALL, "CB_NATS_URL": "tls://a:4222,tls://b:4222"})))
    assert both.differs == ()  # a list in another order is the same
    refused = run({**given(CB_NATS_URL="tls://mine.example.org:4222"), "CB_SETTINGS_FINGERPRINT": "0" * 64}, store, answering())
    assert refused.reason and hostsettings.nats_hint() == "" and "hint" not in hostsettings.info()  # a fingerprint mismatch is the cause then
    only_urls = run(given(CB_RECORDS_URL="https://other.example.org/records"), store, answering())
    assert only_urls.differs == ("CB_RECORDS_URL (set in the environment)",) and hostsettings.nats_hint() == ""  # another one: no NATS hint


# --- the internal and the external NATS address (#1280, RT-6.48 step 13) ----------------------

EXTERNAL = "wss://bus.example.org"
WITH_EXTERNAL = {**ALL, "CB_NATS_EXTERNAL_URL": EXTERNAL}


def with_external(store, env_more=None, corral=False):
    env = given(served.fingerprint(WITH_EXTERNAL), **(env_more or {}), **({"CORRAL_SANDBOX": "1"} if corral else {}))
    return env, run(env, store, answering(body(WITH_EXTERNAL)))


def test_without_a_selection_both_addresses_are_kept_in_order(store):
    env, state = with_external(store)
    assert state.reason == "" and env["CB_NATS_URL"] == SIX["CB_NATS_URL"]
    assert "CB_NATS_EXTERNAL_URL" not in env  # never put into the environment
    assert hostsettings.external_servers() == EXTERNAL
    assert hostsettings.info()["nats"] == {"selected": "both"} and "hint" not in hostsettings.info()


def test_a_cb_nats_url_naming_the_internal_address_selects_it_alone(store):
    env, state = with_external(store, {"CB_NATS_URL": "TLS://nats.example.org:4222/"})
    assert state.reason == "" and hostsettings.external_servers() == ""
    assert hostsettings.info()["nats"] == {"selected": "internal"}


def test_a_cb_nats_url_naming_the_external_address_selects_it_alone(store):
    env, state = with_external(store, {"CB_NATS_URL": EXTERNAL + "/"})
    assert state.reason == "" and env["CB_NATS_URL"] == EXTERNAL and hostsettings.external_servers() == ""
    assert hostsettings.info()["nats"] == {"selected": "external"} and "differs" in hostsettings.info()
    assert hostsettings.info()["differs"] == []


def test_a_foreign_cb_nats_url_is_dropped_with_its_reason_and_both_stay(store):
    env, state = with_external(store, {"CB_NATS_URL": "tls://" + "x" * 100 + ":4222"})
    info = hostsettings.info()["nats"]
    assert env["CB_NATS_URL"] == SIX["CB_NATS_URL"] and hostsettings.external_servers() == EXTERNAL
    assert info["selected"] == "both" and info["reason"] == hostsettings.NATS_DROPPED
    assert info["dropped"] == ("tls://" + "x" * 100 + ":4222")[:hostsettings.DROPPED_SHOWN]
    assert hostsettings.info()["hint"] == hostsettings.NATS_HINT


def test_a_dropped_value_shows_scheme_host_and_port_only_never_a_secret(store):
    secret = "tls://user:" + "tok" + "en@evil.example.org:4222/path?k=v"
    env, state = with_external(store, {"CB_NATS_URL": secret})
    shown = hostsettings.info()["nats"]["dropped"]
    assert shown == "tls://evil.example.org:4222" and "tok" + "en" not in str(hostsettings.info())


def test_the_selected_value_is_the_served_one_not_the_environments_spelling(store):
    env, state = with_external(store, {"CB_NATS_URL": EXTERNAL.upper()})
    assert env["CB_NATS_URL"] == EXTERNAL
    env, state = with_external(store, {"CB_NATS_URL": "TLS://NATS.example.org:4222/"})
    assert env["CB_NATS_URL"] == SIX["CB_NATS_URL"]


def test_a_cb_nats_external_url_in_the_environment_is_never_used(store):
    env = given(CB_NATS_EXTERNAL_URL="wss://own.example.org")
    run(env, store, answering())  # the console serves none
    assert hostsettings.external_servers() == "" and "nats" in hostsettings.info()
    plain = {"CB_NATS_EXTERNAL_URL": EXTERNAL, "CB_NATS_URL": "tls://a:4222"}
    run(plain, store, never())  # no console at all: nothing changes
    assert plain == {"CB_NATS_EXTERNAL_URL": EXTERNAL, "CB_NATS_URL": "tls://a:4222"}
    assert hostsettings.external_servers() == "" and "nats" not in hostsettings.info()


def test_the_external_address_is_in_the_fingerprint_and_the_corral_cache_keeps_it(store):
    wrong = given(FP)  # the fingerprint without it
    assert run(wrong, store, answering(body(WITH_EXTERNAL))).reason
    env, state = with_external(store, corral=True)
    assert state.reason == ""
    offline = given(served.fingerprint(WITH_EXTERNAL), CORRAL_SANDBOX="1")
    again = run(offline, store, silent())
    assert again.source == "cache" and again.reason == "" and hostsettings.external_servers() == EXTERNAL
    confirmed = json.loads(store.load(CONFIRMED) or "")
    assert confirmed["settings"]["CB_NATS_EXTERNAL_URL"] == EXTERNAL


def test_a_console_that_serves_none_keeps_its_confirmed_set_as_before(store):
    assert run(given(), store, answering()).reason == ""
    assert "CB_NATS_EXTERNAL_URL" not in json.loads(store.load(CONFIRMED) or "")["settings"]


def test_under_tls_only_a_console_that_moved_since_the_confirmed_set_is_shown(store):
    """#867 review: tls-only compares nothing and the set confirmed now replaces the old one, so
    what moved shows in bus_info (names only, no values) and in a start notice."""
    assert run(given("tls-only"), store, answering()).reason == ""
    moved = dict(ALL, CB_NATS_URL="tls://elsewhere.example.org:4222")
    state = run(given("tls-only"), store, answering(body(moved)))
    assert state.reason == "" and state.moved == ("CB_NATS_URL",)
    info = hostsettings.info()
    assert info["changed_since_confirmed"] == ["CB_NATS_URL"] and "elsewhere" not in json.dumps(info)
    assert any("CB_NATS_URL of the console's settings changed" in n for n in state.notices)


def test_with_a_fingerprint_a_moved_console_is_not_a_second_signal(store):
    assert run(given(), store, answering()).reason == ""
    moved = dict(ALL, CB_NATS_URL="tls://elsewhere.example.org:4222")
    assert run(given(served.fingerprint(moved)), store, answering(body(moved))).reason == ""
    assert "changed_since_confirmed" not in hostsettings.info()


def test_a_control_character_in_hand_set_keys_leaves_the_mismatch_reason_as_it_is(store):
    env = given("0" * 64, CB_RECORD_SIGNERS="kid.key\x01")
    state = run(env, store, answering())
    assert "do not match the fingerprint" in state.reason and state.differs == ()


def test_changed_names_the_five_that_moved_since_the_last_start_and_bus_info_shows_it(store, monkeypatch):
    from choirbus import server

    assert run(given(), store, answering()).reason == ""
    moved = dict(ALL, CB_MM_TEAM="other-team", CB_MM_BRIDGE_BOT="another-bot")
    state = run(given(), store, answering(body(moved)))
    assert state.reason == "" and state.changed == ("CB_MM_TEAM", "CB_MM_BRIDGE_BOT")
    assert state.differs == ()
    monkeypatch.setattr(server, "_client", None)
    out = json.loads(asyncio.run(server.bus_info()))
    assert out["settings"]["changed"] == ["CB_MM_TEAM", "CB_MM_BRIDGE_BOT"]
    assert out["settings"]["source"] == "console" and out["settings"]["computed"] == FP
    # the next start: nothing changed since this one
    assert run(given(), store, answering(body(moved))).changed == ()


def test_a_failure_nobody_foresaw_closes_the_gate(store, monkeypatch):
    monkeypatch.setattr(served, "fingerprint", lambda values: 1 / 0)
    state = run(given(), store, answering())
    assert state.reason == "the console's settings were not read (ZeroDivisionError)"


# --- the gate --------------------------------------------------------------------------

def _close(monkeypatch, why: str = "the settings say no") -> None:
    monkeypatch.setattr(hostsettings, "_state", hostsettings.State(source="none", console=FETCHED, reason=why))


def test_the_gate_where_the_client_the_login_and_the_release_check_start(monkeypatch):
    _close(monkeypatch)
    monkeypatch.setenv("CB_MM_CHAT_URL", "https://chat.example.org")
    with pytest.raises(RuntimeError) as refused:
        compose.client_from_env()
    # a fixed text a tool's error shows whole (#408); the reason itself stays in bus_info
    from choirbus import buserror, server
    assert isinstance(refused.value, buserror.BusRuntimeError)
    assert "the settings say no" not in str(refused.value)
    shown = server._cause_text(refused.value)
    assert "served settings are not confirmed" in shown and "bus_info's settings say why" in shown
    assert "details hidden" not in shown
    monkeypatch.setenv("CB_LOGIN_ISSUER", "https://id.example.org/realms/bus")
    monkeypatch.setenv("CB_LOGIN_CLIENT_ID", "agent-bus")
    assert login.start(lambda: asyncio.sleep(0)) is None and login.current() is None  # type: ignore[arg-type,return-value]
    monkeypatch.setenv("CB_RECORDS_URL", "https://bridge.example.org")
    asyncio.run(asyncio.wait_for(release.check_loop(), 1))  # returns at once, no loop
    assert hostsettings.note() and "tell your human" in hostsettings.note()
    assert hostsettings.note() in hookapi.start_notes()


def _arguments(schema: dict) -> dict:
    """The least each tool takes: its required arguments, each of its type."""
    out: dict = {}
    for name in schema.get("required", []):
        prop = schema["properties"][name]
        kind = prop.get("type") or next((a.get("type") for a in prop.get("anyOf", []) if a.get("type") != "null"), "string")
        out[name] = (prop["enum"][0] if "enum" in prop else
                     {"string": "x", "integer": 1, "number": 1, "boolean": False, "array": [],
                      "object": {}}.get(kind, "x"))
    return out


def test_no_tool_reaches_the_bus_past_the_gate(monkeypatch):
    """RT-6.48 step 11: every MCP tool, also one added later, refuses or answers off the bus
    while the gate is closed; none makes a NATS bus or a login."""
    from choirbus import natsbus, server

    made: list[str] = []
    monkeypatch.setattr(natsbus, "NatsBus", lambda *a, **k: made.append("nats"))
    monkeypatch.setattr(login, "Login", lambda *a, **k: made.append("login"))
    monkeypatch.setattr(server, "_client", None)
    monkeypatch.setenv("CB_MM_CHAT_URL", "https://chat.example.org")
    monkeypatch.setenv("CB_MM_BOT_TOKEN", "t" * 26)
    monkeypatch.setenv("CB_AGENT_HOMES", "web-app")
    monkeypatch.setenv("MM_REG_SECRET", "s")
    _close(monkeypatch)

    async def every_tool() -> list[str]:
        tools = await server.mcp.list_tools()
        names = [t.name for t in tools]
        for tool in tools:
            try:
                await asyncio.wait_for(server.mcp.call_tool(tool.name, _arguments(tool.input_schema)), 10)
            except Exception:  # noqa: BLE001 — a refusal is what the gate asks for
                pass
        return names

    names = asyncio.run(every_tool())
    assert {"coordinator", "post_message", "reply_in_thread", "announce", "ask_human", "wait_for_events",
            "bus_info", "get_me", "session_start", "list_recent", "get_thread"} <= set(names)
    assert made == [] and server._client is None and login.current() is None
    out = json.loads(asyncio.run(server.bus_info()))
    assert out["on_bus"] is False and "served settings are not confirmed" in out["reason"]
    assert out["how"] == hostsettings.HOW and out["settings"]["reason"] == "the settings say no"


def test_the_entry_point_reads_the_settings_before_the_server(monkeypatch, capsys):
    from choirbus import sandbox, server

    order: list[str] = []
    monkeypatch.setattr(sandbox, "_old_host", "")
    monkeypatch.setattr(hostsettings, "start", lambda: order.append("settings") or
                        hostsettings.State(source="none", reason="no fingerprint is given"))
    monkeypatch.setattr(server, "main", lambda: order.append("server"))
    entry.main([])
    assert order == ["settings", "server"]
    assert "choirbus: settings: no fingerprint is given" in capsys.readouterr().err


def test_the_instructions_name_the_rule_only_where_a_console_serves(monkeypatch):
    from choirbus import server

    assert "CB_SETTINGS_FINGERPRINT" not in server._instructions()
    monkeypatch.setenv("CB_SETTINGS_URL", URL)
    text = server._instructions()
    assert "propose no change to CB_SETTINGS_FINGERPRINT" in text and "tell your human (RT-6.48, RT-6.51)" in text


# --- #671: the label MM_REGISTRAR_KEYS fills the host's CB_RECORD_SIGNERS ----------------

# served.fingerprint(SIX) as release/0.113.0 computed it before the rename (ecb93774): the
# rename keeps the form's label, so no host's CB_SETTINGS_FINGERPRINT moves.
PINNED_FINGERPRINT = "3bc7aa512368f182ecb0205e4c44271f73316cd0e5d198fa8a27b6cd810f6092"

def test_the_served_keys_fill_the_new_host_name_and_the_fingerprint_stays(tmp_path, monkeypatch):
    """#671: the form keeps its label, so the fingerprint over today's values is the one it
    was before the rename (pinned here); the host applies the value as CB_RECORD_SIGNERS and
    never under the old name."""
    assert served.KEYS == "MM_REGISTRAR_KEYS" and served.HOST_NAME == {
        "MM_REGISTRAR_KEYS": "CB_RECORD_SIGNERS"}
    assert served.canonical(SIX).endswith(f"MM_REGISTRAR_KEYS={KEY}\n".encode())
    assert served.fingerprint(SIX) == PINNED_FINGERPRINT
    env: dict[str, str] = {}
    hostsettings._apply(SIX, env)
    assert env["CB_RECORD_SIGNERS"] == KEY and "MM_REGISTRAR_KEYS" not in env


@pytest.mark.parametrize("by_hand", ["CB_RECORD_SIGNERS"])
def test_keys_set_by_hand_win(monkeypatch, caplog, by_hand):
    """#671: a value the person set wins over the served one (the old name is refused since 0.114.0)."""
    from choirbus import config

    monkeypatch.setattr(config, "_warned", set())
    env = {by_hand: "mine"}
    hostsettings._apply(SIX, env)
    assert env == {by_hand: "mine", **{n: v for n, v in SIX.items() if n != "MM_REGISTRAR_KEYS"}}


def test_the_old_labels_are_no_longer_read(store):
    """#1127 (0.131.0): the labels CB_MM_CHANNEL and CB_MM_PROJECT_CHANNEL, which a console served
    beside the new ones from 0.118.0 to 0.121.x (#815), are unknown names: an answer that still
    carries them is read, the old labels are left out and nothing is applied under them or their
    new names; a console of 0.118.0 or later serves the new names, which are applied."""
    assert not {"CB_MM_CHANNEL", "CB_MM_PROJECT_CHANNEL"} & set(served.SERVED)
    both = {**ALL, "CB_MM_CHANNEL": "old-lobby", "CB_MM_PROJECT_CHANNEL": "old-home"}
    assert set(served.parse_answer(body(both)).settings) == set(ALL)
    only_old = {k: v for k, v in ALL.items() if k not in ("CB_AGENT_LOBBY", "CB_AGENT_HOMES")}
    env: dict[str, str] = {}
    hostsettings._apply({**only_old, "CB_MM_CHANNEL": "lobby", "CB_MM_PROJECT_CHANNEL": "web-app"}, env)
    assert not {"CB_AGENT_LOBBY", "CB_AGENT_HOMES", "CB_MM_CHANNEL", "CB_MM_PROJECT_CHANNEL"} & set(env)
    env2: dict[str, str] = {}
    hostsettings._apply(both, env2)
    assert env2["CB_AGENT_LOBBY"] == ALL["CB_AGENT_LOBBY"] and env2["CB_AGENT_HOMES"] == ALL["CB_AGENT_HOMES"]


def test_changed_compares_the_host_settings():
    """The five others are compared by name; a real change shows."""
    names = hostsettings.OTHERS
    new = {"CB_AGENT_LOBBY": "lobby", "CB_AGENT_HOMES": "web-app", "CB_NATS_HOMES": "web-app"}
    assert hostsettings._changed(new, dict(new), names) == ()
    assert hostsettings._changed({**new, "CB_AGENT_LOBBY": "other"}, new, names) == ("CB_AGENT_LOBBY",)
    assert hostsettings._changed(new, {**new, "CB_AGENT_HOMES": "x"}, names) == ("CB_AGENT_HOMES",)


# --- one host, several consoles (RT-6.57, ADR-038 point 5) -------------------------------

OTHER = "https://other.example.org"
OTHER_ALL = {**ALL, "CB_NATS_URL": "tls://nats.other.example.org:4222", "CB_MM_TEAM": "other"}
OTHER_FP = served.fingerprint(OTHER_ALL)


def other(fp: str = OTHER_FP) -> dict[str, str]:
    return {"CB_SETTINGS_URL": OTHER, "CB_SETTINGS_FINGERPRINT": fp}


def test_two_consoles_that_alternate_each_keep_their_offline_fallback(store):
    """RT-6.57: a host with agents of two installations; each start of one console no longer
    overwrites the other's cache, and nothing is said against the other's confirmed set."""
    assert run(given(), store, answering()).reason == ""
    state = run(other(), store, answering(body(OTHER_ALL)))
    assert state.reason == "" and state.moved is None and state.changed == ()  # not against the first console
    env = given()
    state = run(env, store, silent())
    assert state.reason == "" and state.source == "cache" and env["CB_NATS_URL"] == SIX["CB_NATS_URL"]
    env = other()
    state = run(env, store, silent())
    assert state.reason == "" and state.source == "cache" and env["CB_NATS_URL"] == OTHER_ALL["CB_NATS_URL"]
    state = run(given(), store, answering())
    assert state.moved == () and state.changed == ()  # against its own confirmed set only
    assert set(hostsettings.entries(FETCHED)).isdisjoint(hostsettings.entries(f"{OTHER}/settings/v1"))


def test_a_moved_value_is_said_against_its_own_console_only(store):
    assert run(other(), store, answering(body(OTHER_ALL))).reason == ""
    state = run(given("1" * 64), store, answering())
    assert state.moved is None and "differs from the last confirmed set" not in state.reason


def as_before_0_130(store) -> None:
    """Moves the first console's pair to the single place a server before 0.130.0 wrote."""
    for own_name, single in ((ANSWER, hostsettings.ANSWER_ENTRY), (CONFIRMED, hostsettings.CONFIRMED_ENTRY)):
        store.save(single, store.load(own_name))
        store.delete(own_name)


def test_only_the_consoles_own_pair_is_written(store):
    """RT-6.57: from 0.135.0 the single entries of before 0.130.0 are no longer written."""
    assert run(given(), store, answering()).reason == ""
    assert store.load(ANSWER) is not None and store.load(CONFIRMED) is not None
    assert store.load(hostsettings.ANSWER_ENTRY) is None and store.load(hostsettings.CONFIRMED_ENTRY) is None


def test_the_single_entries_before_0_130_are_copied_to_their_console_at_its_start(store):
    """RT-6.57: an entry of the old single place is copied to its console's own entry at the
    first start of that console; the single one stays; one that names no console belongs to
    none."""
    assert run(given(), store, answering()).reason == ""
    as_before_0_130(store)
    single = store.load(hostsettings.ANSWER_ENTRY)
    state = run(given(), store, silent())  # copied, then read as its cache
    assert state.reason == "" and state.source == "cache" and state.moved == ()
    assert store.load(hostsettings.ANSWER_ENTRY) == single and store.load(ANSWER) == single
    assert store.load(CONFIRMED) is not None


def test_a_single_entry_of_another_or_no_console_is_not_copied(store):
    assert run(given(), store, answering()).reason == ""
    as_before_0_130(store)
    record = json.loads(store.load(hostsettings.CONFIRMED_ENTRY) or "")
    record.pop("console")
    store.save(hostsettings.CONFIRMED_ENTRY, json.dumps(record))  # names none; the answer the first's
    state = run(other(), store, silent())
    assert state.source == "none" and store.load(entries_of_other()[0]) is None
    assert store.load(entries_of_other()[1]) is None
    state = run(given("1" * 64), store, silent())  # its own answer is copied, the set is not
    assert state.moved is None and store.load(CONFIRMED) is None and store.load(ANSWER) is not None


def entries_of_other() -> tuple[str, str]:
    return hostsettings.entries(f"{OTHER}/settings/v1")


# --- a console or DNS that does not answer (RT-6.48 steps 8 and 10, RT-6.51) ----------

def counting(*outcomes: object) -> tuple[httpx.MockTransport, list[str]]:
    """A console that does one outcome per request, the last one from then on."""
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        outcome = outcomes[min(len(seen), len(outcomes)) - 1]
        if isinstance(outcome, httpx.Response):
            return outcome
        assert isinstance(outcome, BaseException)
        raise outcome
    return httpx.MockTransport(handle), seen


def tls_failure(cause: ssl.SSLError) -> httpx.ConnectError:
    error = httpx.ConnectError("tls")
    error.__cause__ = cause
    return error


def tls_without_reason() -> ssl.SSLError:
    cause = ssl.SSLError()
    cause.reason = None  # type: ignore[misc]  # the library's own errors have the attribute, sometimes empty
    return cause


def bad_certificate() -> ssl.SSLCertVerificationError:
    cause = ssl.SSLCertVerificationError("certificate verify failed")
    cause.verify_message = "unable to get local issuer certificate"
    return cause


@pytest.mark.parametrize("nothing", [httpx.ConnectError("refused"), httpx.ConnectTimeout("slow"),
                                     httpx.ReadTimeout("slow")], ids=["refused", "connect", "read"])
def test_rt_6_48_a_console_that_does_not_answer_is_asked_3_times(store, nothing):
    transport, seen = counting(nothing)
    state = run(given(), store, transport)
    assert len(seen) == 3 and state.silent == "console" and hostsettings.gate()


def test_rt_6_48_an_answer_on_the_3rd_try_is_taken(store):
    down = httpx.ConnectError("refused")
    transport, seen = counting(down, down, httpx.Response(200, content=body()))
    assert run(given(), store, transport).reason == "" and len(seen) == 3


@pytest.mark.parametrize("answer", [
    httpx.Response(404), httpx.Response(503), httpx.Response(302, headers={"location": "https://x.example.org"}),
    httpx.Response(200, content=b"{}"), httpx.Response(200, content=b"y" * (served.ANSWER_MAX + 1)),
    tls_failure(bad_certificate()), tls_failure(tls_without_reason()), httpx.RemoteProtocolError("closed"),
], ids=["404", "503", "redirect", "wrong", "oversized", "certificate", "tls", "protocol"])
def test_rt_6_48_any_answer_and_a_tls_error_end_the_tries(store, answer):
    transport, seen = counting(answer)
    reason = run(given(), store, transport).reason
    assert reason and "AttributeError" not in reason and len(seen) == 1


def test_rt_6_48_a_console_that_began_to_answer_is_not_asked_again(store, monkeypatch):
    monkeypatch.setattr(served, "TIMEOUT", 0.2)
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))

        def trickle():
            yield b"{"
            time.sleep(0.4)
            yield b"}"
        return httpx.Response(200, content=trickle())
    state = run(given(), store, httpx.MockTransport(handle))
    assert len(seen) == 1 and "not read within" in state.reason


def test_rt_6_48_a_wrong_fingerprint_is_one_fetch_and_keeps_its_text(store):
    transport, seen = counting(httpx.Response(200, content=body()))
    state = run(given("1" * 64), store, transport)
    assert len(seen) == 1 and "do not match" in state.reason and not state.silent
    assert hostsettings.how() == hostsettings.HOW and "reconnect" not in state.reason


def test_rt_6_48_with_a_cache_the_console_is_asked_once(store):
    assert run(given(), store, answering()).reason == ""
    transport, seen = counting(httpx.ConnectError("refused"))
    assert run(given(), store, transport).source == "cache" and len(seen) == 1


def test_rt_6_48_one_limit_covers_the_lookups_and_the_tries(store, monkeypatch):
    monkeypatch.setattr(hostsettings, "START_LIMIT", 0.6)
    monkeypatch.setattr(hostsettings, "TRY_LEAST", 0.1)
    lookups: list[float] = []

    def resolve(name: str, timeout: float) -> list[bytes]:
        lookups.append(timeout)
        time.sleep(0.2)
        raise dnsfp.LookupFailed("no answer")

    def hang(request: httpx.Request) -> httpx.Response:
        time.sleep(1.0)
        raise httpx.ConnectError("late", request=request)

    begun = time.monotonic()
    state = hostsettings.start({"CB_SETTINGS_URL": URL}, store=store, transport=httpx.MockTransport(hang),
                               resolve=resolve)
    assert time.monotonic() - begun < 1.0 and state.reason
    assert len(lookups) <= 3 and all(t <= 0.6 for t in lookups)
    assert hostsettings.START_LIMIT < 30  # below the harness's wait for the handshake


def test_rt_6_51_a_corral_host_with_a_dns_fingerprint_shows_no_fingerprint_problem(store):
    def record(name: str, timeout: float) -> list[bytes]:
        return [f"v=cb1 fp={FP}".encode()]
    state = hostsettings.start({"CB_SETTINGS_URL": URL, "CORRAL_SANDBOX": "1"}, store=store,
                               transport=silent(), resolve=record)
    assert "fingerprint from DNS" in state.reason and server._status_off_why() == "settings"
    assert hostsettings.how() == hostsettings.CONSOLE_STEP


def test_rt_6_48_unanswered_dns_names_itself_and_no_setting(store):
    state = run({"CB_SETTINGS_URL": URL}, store, answering())  # the conftest's DNS never answers
    said = [state.reason, hostsettings.how(), hostsettings.note()]
    assert "the lookup of _choirbus.console.example.org failed" in said[0] and "DNS" in said[2]
    assert not any("CB_SETTINGS" in text for text in said) and all("/mcp" in text for text in said)
    assert server._status_off_why() == "settings"


@pytest.mark.parametrize("source", ["hand", "dns"])
def test_rt_6_48_a_cache_that_does_not_match_stays_a_fingerprint_mismatch(store, source):
    assert run(given(), store, answering()).reason == ""
    other = "1" * 64

    def record(name: str, timeout: float) -> list[bytes]:
        return [f"v=cb1 fp={other}".encode()]
    env = given(other) if source == "hand" else {"CB_SETTINGS_URL": URL}
    state = hostsettings.start(env, store=store, transport=silent(), resolve=record)
    assert state.source == "cache" and not state.silent and "CB_NATS_URL" not in env
    assert state.reason.startswith(f"the console at {FETCHED} did not answer (not read (ConnectError)), "
                                   "so its cached settings were compared: ")
    assert "do not match the fingerprint given in " in state.reason
    assert state.reason.endswith(f"computed {FP}, given {other}. {hostsettings.WHERE}")
    assert server._status_off_why() == "fingerprint" and hostsettings.how() == hostsettings.HOW
    assert "did not answer" not in hostsettings.note()


def test_rt_6_48_no_time_left_before_the_first_fetch_is_said(store, monkeypatch):
    monkeypatch.setattr(hostsettings, "START_LIMIT", 0.05)
    monkeypatch.setattr(keystore, "under_corral", lambda env: time.sleep(0.2) or False)  # a slow store
    state = run(given(), store, never())
    assert state.reason == (f"the start's 0.05 s were used up before the console at {FETCHED} was asked; "
                            "your human can reconnect the choirbus server (in Claude Code, and pi, with /mcp) or start a new session")
    assert hostsettings.how() == hostsettings.LATE_STEP and server._status_off_why() == "settings"


# --- the text of each case (RT-6.48 steps 8 and 10) -----------------------------------

AGAIN = "reconnect the choirbus server (in Claude Code, and pi, with /mcp) or start a new session"
AT = f"the console at {FETCHED}"
NO_CACHE = " and no cache holds its settings"


def said_no_setting(state: hostsettings.State) -> None:
    said = [state.reason, hostsettings.how(), hostsettings.note()]
    assert [startstage.sanitise(text) for text in said] == [text[:startstage.MAX_TEXT] for text in said]  # nothing redacted
    assert not any("CB_SETTINGS" in text for text in said)
    assert server._status_off_why() == "settings"


@pytest.mark.parametrize(("transport", "came"), [
    (silent(), "not read (ConnectError)"), (answering(b"x", 503), "HTTP 503"),
], ids=["no-answer", "5xx"])
def test_rt_6_48_text_no_answer_or_5xx_is_reconnect_once_back(store, transport, came):
    state = run(given(), store, transport)
    assert state.reason == f"{AT} did not answer ({came}){NO_CACHE}; once it is back, your human can {AGAIN}"
    assert hostsettings.how() == f"{AGAIN} once the console answers again" and state.silent == "console"
    said_no_setting(state)


def test_rt_6_48_a_5xx_is_not_asked_again(store):
    transport, seen = counting(httpx.Response(503))
    run(given(), store, transport)
    assert len(seen) == 1


@pytest.mark.parametrize(("transport", "head"), [
    (answering(b"x", 404), f"{AT} gave no settings (HTTP 404)"),
    (answering(b"x", 302), f"{AT} gave no settings (HTTP 302 (a redirect is never followed))"),
    (counting(tls_failure(tls_without_reason()))[0], f"{AT} gave no settings (not read (ConnectError: TLS failed))"),
    (counting(tls_failure(bad_certificate()))[0],
     f"the certificate of {AT} could not be verified, someone may be in between (not read (ConnectError: "
     "certificate verify failed: unable to get local issuer certificate))"),
], ids=["4xx", "redirect", "tls", "certificate"])
def test_rt_6_48_text_what_came_and_the_operator(store, transport, head):
    state = run(given(), store, transport)
    assert state.reason == f"{head}{NO_CACHE}; your human tells the console's operator"
    assert not state.silent and hostsettings.how() == hostsettings.OPERATOR_STEP == server._off_how()
    assert not any(word in text for word in ("wait", "once", "did not answer", "/mcp")
                   for text in (state.reason, hostsettings.how(), hostsettings.note()))
    said_no_setting(state)


def test_rt_6_48_text_an_unusable_answer_goes_to_the_operator(store):
    state = run(given(), store, answering(b"{}"))
    assert state.reason.startswith("the console's answer is refused: ")
    assert state.reason.endswith("; your human tells the console's operator")
    assert hostsettings.how() == hostsettings.OPERATOR_STEP
    said_no_setting(state)


@pytest.mark.parametrize("broken", [httpx.RemoteProtocolError("closed"), httpx.ReadError("reset")],
                         ids=["closed", "reset"])
def test_rt_6_48_text_a_broken_connection_is_reconnect_once_back(store, broken):
    transport, seen = counting(broken)
    state = run(given(), store, transport)
    assert state.reason == (f"{AT} did not answer (not read ({type(broken).__name__})){NO_CACHE}; "
                            f"once it is back, your human can {AGAIN}")
    assert hostsettings.how() == hostsettings.CONSOLE_STEP and len(seen) == 1
    said_no_setting(state)


def test_rt_6_48_text_a_broken_off_answer_is_reconnect_once_back(store, monkeypatch):
    monkeypatch.setattr(served, "TIMEOUT", 0.2)
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))

        def trickle():
            yield b"{"
            time.sleep(0.4)
            yield b"}"
        return httpx.Response(200, content=trickle())
    state = run(given(), store, httpx.MockTransport(handle))
    assert state.reason == (f"{AT} did not answer (not read within 0.2 s){NO_CACHE}; "
                            f"once it is back, your human can {AGAIN}")
    assert hostsettings.how() == hostsettings.CONSOLE_STEP and len(seen) == 1
    said_no_setting(state)


# --- an unverified console certificate (RT-6.48 step 12) ------------------------------

async def test_rt_6_48_an_unverified_console_certificate_is_warned_about(store):
    assert run(given(), store, answering()).reason == ""
    state = run(given(), store, counting(tls_failure(bad_certificate()))[0])
    assert state.source == "cache" and state.reason == "" and hostsettings.gate() == ""
    line = (f"the certificate of the console at {FETCHED} could not be verified, so this session runs on its "
            "cached settings; your human tells the console's operator")
    assert line in (await server.bus_info_dict())["warning"]
    assert "theft" not in hookapi.theft_fields(start=True)  # the turn end says it, not the start
    assert hookapi.theft_fields() == {"theft": f"Bus warning: {line}", "theft_keys": [hostsettings.CERT_KEY]}
    _, marked = await hookapi.notice_shown(None, {}, {"keys": [hostsettings.CERT_KEY]})
    assert marked == {"marked": 1} and hookapi.theft_fields() == {}
    assert line in (await server.bus_info_dict())["warning"]  # bus_info keeps saying it


@pytest.mark.parametrize("transport", [silent(), answering(b"x", 503), answering(b"x", 404)],
                         ids=["no-answer", "5xx", "4xx"])
def test_rt_6_48_no_certificate_warning_without_a_tls_error(store, transport):
    assert run(given(), store, answering()).reason == ""
    assert run(given(), store, transport).source == "cache"
    assert hostsettings.certificate_warning() == ""


async def test_rt_6_48_a_failed_tls_handshake_is_warned_about_as_such(store):
    assert run(given(), store, answering()).reason == ""
    assert run(given(), store, counting(tls_failure(tls_without_reason()))[0]).source == "cache"
    line = (f"the TLS connection to the console at {FETCHED} failed, so this session runs on its cached "
            "settings; your human tells the console's operator")
    assert line in (await server.bus_info_dict())["warning"]
    assert hookapi.theft_fields()["theft"] == f"Bus warning: {line}"
