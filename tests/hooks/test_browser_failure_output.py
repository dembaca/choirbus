"""What a failed browser test of the console shows in public beside pytest's own output (#1810):
dev/compose/browser/logfields.py cuts the services' JSON logs down to time, level and event, and pictures.py says
which page may be in a picture. No stack, no browser."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

BROWSER = Path(__file__).resolve().parents[2] / "dev" / "compose" / "browser"


def _module(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, BROWSER / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pictures(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.setitem(sys.modules, "logcheck", _module("logcheck"))
    return _module("pictures")


logfields = _module("logfields")
TIME = "2026-12-30T22:29:34.779143Z"
FREE = "some free text"


def _line(**more: object) -> str:
    return json.dumps({"time": TIME, "level": "WARN", "msg": FREE, "error": FREE, "url": "http://127.0.0.1/x",
                       "reason": FREE, "new_field": FREE, **more})


def test_only_the_login_service_shows_its_event() -> None:
    line = _line(event="request refused")
    assert logfields.fields_of("authd", line) == f"time={TIME} level=WARN event=request refused"
    for service in ("bridge", "console", "keycloak", "mattermost"):
        assert logfields.fields_of(service, line) == f"time={TIME} level=WARN"


def test_no_field_beside_the_three_is_ever_taken() -> None:
    assert {name for fields in logfields.FIELDS.values() for name in fields} == {"time", "level", "event"}
    for service in logfields.FIELDS:
        assert FREE not in logfields.cut(service, _line(event="issued"))


def test_mattermost_s_name_for_the_time_is_known() -> None:
    line = json.dumps({"timestamp": "2026-12-30 22:29:34.779 Z", "level": "info", "msg": FREE})
    assert logfields.fields_of("mattermost", line) == "time=2026-12-30 22:29:34.779 Z level=info"


@pytest.mark.parametrize("event", [
    "refused for agent-1", "see http://127.0.0.1/login", "k3j9x7", "a=b", "two\nlines", "", 7, None, ["issued"],
    " ".join(["word"] * 17)])
def test_an_event_that_is_no_plain_phrase_is_dropped(event: object) -> None:
    assert logfields.fields_of("authd", _line(event=event)) == f"time={TIME} level=WARN"


def test_a_time_or_level_of_another_form_is_dropped() -> None:
    assert logfields.fields_of("bridge", _line(time=FREE)) == "level=WARN"
    assert logfields.fields_of("bridge", _line(level=FREE)) == f"time={TIME}"


@pytest.mark.parametrize("line", ["plain text level=info", '{"level": "info"', "[1]", '"info"', "{}", ""])
def test_a_line_that_is_no_json_object_with_a_field_to_show_is_dropped(line: str) -> None:
    assert logfields.fields_of("authd", line) is None


def test_the_dropped_lines_are_counted_and_not_shown() -> None:
    assert logfields.cut("console", f"{FREE}\n{_line()}\n{FREE}\n") == (
        f"time={TIME} level=WARN\n(2 of 3 lines dropped: no JSON, or no field to show)\n")


def test_the_file_is_written_and_an_unknown_service_is_not(tmp_path: Path) -> None:
    log, short = tmp_path / "log", tmp_path / "short"
    log.write_text(_line(event="issued"))
    assert logfields.main(["nats", str(log), str(short)]) == 2 and not short.exists()
    assert logfields.main(["authd", str(log), str(short)]) == 0
    assert short.read_text().startswith(f"time={TIME} level=WARN event=issued\n")


# --- the picture -------------------------------------------------------------------

CONSOLE = "http://127.0.0.1:8747"
OWN = "made-up-value-of-this-stack"


def test_a_page_of_the_console_may_be_shown(pictures: ModuleType) -> None:
    assert pictures.why_not(f"{CONSOLE}/?view=homes", CONSOLE, ["Manage", "Home browser-1798669753107"], {OWN}) is None


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8081/realms/bus/login", f"{CONSOLE}1/", "about:blank", "http://evil.example/?x=http://127.0.0.1:8747/",
    f"{CONSOLE}/login/callback?code=abcdefgh", f"{CONSOLE}/?state=abcdefgh"])
def test_no_picture_of_another_page_or_an_address_with_a_code(pictures: ModuleType, url: str) -> None:
    assert pictures.why_not(url, CONSOLE, [], {OWN})


@pytest.mark.parametrize("text", [
    f"it says {OWN} here", "open https://bus.example/device to go on", "http://127.0.0.1:8081/auth/x",
    "your code: ABCD-EFGH", "nats://bus.example/join"])
def test_no_picture_of_a_login_link_a_code_or_a_secret(pictures: ModuleType, text: str) -> None:
    assert pictures.why_not(f"{CONSOLE}/", CONSOLE, ["Manage", text], {OWN})


def test_no_picture_with_another_page_in_it(pictures: ModuleType) -> None:
    assert pictures.why_not(f"{CONSOLE}/", CONSOLE, [], {OWN}, frames=2)


def test_the_script_cuts_each_json_log_before_it_shows_it() -> None:
    run = (BROWSER / "run.sh").read_text()
    assert f"{' | '.join(('keycloak', 'console', 'authd', 'bridge', 'mattermost'))})" in run
    assert set(logfields.FIELDS) == {"keycloak", "console", "authd", "bridge", "mattermost"}
    assert 'show "log of $s, only time, level and event" "$LOGS/fields-$s"' in run


scrub = _module("scrub")


@pytest.mark.parametrize("word", ["login_stale", "refused", "owner", "keys_unread"])
def test_a_refusal_shows_its_state_word(word: str) -> None:
    assert scrub.state_word(json.dumps({"state": word, "login": "/login?x=1", "error": FREE})) == word


@pytest.mark.parametrize("body", [
    None, "", b"", FREE, "[]", "null", "{}", json.dumps({"state": FREE}), json.dumps({"state": 7}), json.dumps({"state": "a" * 21}),
    json.dumps({"state": "refused\n"}), json.dumps({"state": "/login"}), b"\xff\xfe\x00",
])
def test_a_refusal_shows_nothing_else(body: str | bytes | None) -> None:
    assert scrub.state_word(body) == "no plain word"


def test_refused_settings_are_counted_and_no_home_is_named() -> None:
    bodies = [json.dumps({"home": home, "envelope": FREE}) for home in ("one", "browser-1", "one", "two")]
    said = scrub.homes_sent_to(bodies)
    assert said.startswith("4 requests for 3 different homes, 1 of them made by these tests")
    assert "browser-1" not in said
