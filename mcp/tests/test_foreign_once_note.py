"""RT-6.63 step 6: "Yes, and here" from Mattermost counts as "Once" (ADR-045 point 4), and the host says so in the
ask's thread with the link to the console's Manage page, from this host's own settings, never from a post; the ask
names a person by the name the host's records show, with the id that alone is checked."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import Client, _answer, _held_with_ask, gatehost  # noqa: F401
from test_foreignrequests_judge import host  # noqa: F401

from choirbus import foreignask, hostsettings


@pytest.mark.parametrize("console,note", [
    ("https://console.example.org/join?x=1", "Released once. To approve this person for good: Manage "
                                             "https://console.example.org/?view=homes"),
    ("", "Released once.")])
def test_yes_and_here_from_mattermost_says_once_with_the_manage_link(
        monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace, console: str, note: str) -> None:
    monkeypatch.setattr(hostsettings, "console_address", lambda environ=None: console)
    client = Client()
    _original, held = _held_with_ask(client)
    assert len(_answer(client, held, "one")) == 1             # "Yes, and here" with no newer record: "Once"
    notes = [(text, kw) for text, kw in client.sent if text.startswith("Released once")]
    assert notes == [(note, {"root_id": held.ask, "props": notes[0][1]["props"]})]


def test_once_itself_says_nothing_more(monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace) -> None:
    monkeypatch.setattr(hostsettings, "console_address", lambda environ=None: "https://console.example.org")
    client = Client()
    _original, held = _held_with_ask(client)
    assert len(_answer(client, held, "two")) == 1
    assert not [t for t, _kw in client.sent if t.startswith("Released once")]


def test_the_ask_names_a_person_by_name_and_id(gatehost: SimpleNamespace) -> None:
    _held_with_ask(Client())                                   # the test's records name everyone "someone"
    assert gatehost.asked[0][1] == "May I answer a request from someone (stranger)?"
    assert foreignask._named("stranger", "") == "stranger" and foreignask._named("Stranger", "stranger") == "Stranger"
    assert foreignask._named("ann", " Ann\nB. ") == "Ann B. (ann)"
