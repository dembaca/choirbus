"""RT-6.8: the profile the registrar writes, read for its owner and its trusted names."""

from __future__ import annotations

from choirbus import profile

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


def test_an_owner_is_a_username_or_none():
    """ADR-016: only what a chat username can be names an owner; a NUL, a
    control character or a symbol names none."""
    assert profile.owner("for @Alice.B-c_d · via agent-registrar") == "alice.b-c_d"
    for bad in ("\x00unresolved", "al\x07ice", "al*ce", ".alice", "a" * 65):
        assert profile.owner(f"for @{bad} · via agent-registrar") == "", bad
