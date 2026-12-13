"""RT-6.8: the profile the registrar writes against the trusted list the bus holds."""

from __future__ import annotations

import httpx

from choirbus import profile

NAMES = [f"user{i}" for i in range(12)]


def _desc(*names):
    return f"for @{names[0]} · trusts @{', @'.join(names)} · via agent-registrar"


def test_a_profile_with_every_name_needs_no_warning():
    assert profile.warning("agent-x", NAMES[:3], _desc(*NAMES[:3])) == ""
    assert profile.warning("agent-x", ["Alice"], _desc("alice")) == ""


def test_names_the_profile_lacks_are_listed():
    text = profile.warning("agent-x", NAMES, _desc(*NAMES[:10]))
    assert "lacks 2 of 12" in text and "user10, user11" in text and "maxTrusted" in text
    assert "lacks 1 of 1" in profile.warning("agent-x", ["bob"], "Registered via agent-registrar")


def test_an_unreadable_profile_is_not_compared():
    assert profile.warning("agent-x", NAMES, None) == ""


def _handler(user=None, bot=None):
    """The registrar, and a server whose user object / bots endpoint answer as given."""
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v4/users/uid90000000000000000000000":
            return httpx.Response(200, json=user) if user is not None else httpx.Response(403)
        if req.url.path == "/api/v4/bots/uid90000000000000000000000":
            return httpx.Response(200, json=bot) if bot is not None else httpx.Response(403)
        return httpx.Response(200, json={"username": "agent-x", "user_id": "uid90000000000000000000000", "bot_token": "t"})
    return handler


# WP3: the registrar's bound and unbound descriptions, as it writes them.
BOUND = "for @alice · autonomous · trusts @alice, @bob +2 · via agent-registrar"
UNBOUND = "unbound · claims @alice · autonomous · trusts @alice, @bob · via agent-registrar"
BARE = "unbound · via agent-registrar"
NONE_WRITTEN = "for @alice · trusts @ +3 · via agent-registrar"


def test_a_bound_description():
    """`autonomous` is no name; `+2` marks a cut list."""
    assert profile.owner(BOUND) == "alice" and not profile.unbound(BOUND)
    assert profile.listed(BOUND) == {"alice", "bob"} and profile.cut(BOUND)


def test_an_unbound_description_names_no_owner():
    """RT-6.16 step 1: `claims @alice` is unchecked and never the owner."""
    assert profile.unbound(UNBOUND) and profile.owner(UNBOUND) == ""
    assert profile.listed(UNBOUND) == {"alice", "bob"} and not profile.cut(UNBOUND)
    assert profile.unbound(BARE) and profile.owner(BARE) == "" and profile.listed(BARE) == set()
    assert not profile.unbound("for @unbound · via agent-registrar")


def test_a_cut_list_with_no_name_written():
    assert profile.listed(NONE_WRITTEN) == set() and profile.cut(NONE_WRITTEN)
    assert profile.owner(NONE_WRITTEN) == "alice"


UID, OWNER = "uid90000000000000000000000", "own90000000000000000000000"


def test_the_owner_warning_only_on_a_known_mismatch():
    """ADR-003: the own bot's owner against the responsible human."""
    assert profile.owner_warning("agent-x", "alice", "Alice") == ""
    assert profile.owner_warning("agent-x", "", "alice") == ""
    assert profile.owner_warning("agent-x", "alice", "") == ""
    text = profile.owner_warning("agent-x", "bob", "alice")
    assert "@agent-x is owned by @bob, not by the responsible human @alice" in text


def test_an_owner_is_a_username_or_none():
    """ADR-016: only what a chat username can be names an owner; a NUL, a
    control character or a symbol names none."""
    assert profile.owner("for @Alice.B-c_d · via agent-registrar") == "alice.b-c_d"
    for bad in ("\x00unresolved", "al\x07ice", "al*ce", ".alice", "a" * 65):
        assert profile.owner(f"for @{bad} · via agent-registrar") == "", bad
