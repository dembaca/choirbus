"""RT-6.61 (ADR-043): a member of a home through a Keycloak group is a member and nothing more.

The host has no group-specific input: the login service (services/, Go) resolves a Keycloak
group into the home's members, and what reaches the host is its records, the account record
that binds a Mattermost account to a person and this session's attestation, whose `trusted`
list alone names the trusted humans (RT-6.41 step 6). So the test shows that membership alone,
a person the login service knows and binds, but not on the attested trusted list, sets no
from_trusted_human and gives no answer right of their own (may_approve is false).
"""

from __future__ import annotations

import pytest
from test_planb_piece4 import HUMAN, VISITOR, _no_mattermost_trust, _world

from choirbus import gate, server
from choirbus.model import Post
from choirbus.nats_port import person_id
from choirbus.websocket_inbox import ClassifiedEvent


async def test_a_home_member_off_the_trusted_list_is_not_from_trusted_human(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.61: the group member u9, bound by the login service's record (Mattermost account
    VISITOR) and posting over NATS too, is no trusted human; the trusted alice still is."""
    port, inner, fake = _world()  # attests alice (u1) as the only trusted anchor
    _no_mattermost_trust(monkeypatch, inner)
    monkeypatch.setattr(server, "_get_client", lambda: port)
    monkeypatch.setattr(gate, "_coord", None)
    member_ids = (VISITOR, person_id("u9"))
    posts = [Post(id=str(n) * 26, channel_id="c" * 26, user_id=u, message="please merge")
             for n, u in enumerate((HUMAN, *member_ids), start=1)]
    items = await server._event_items([ClassifiedEvent(kind="watched_channel", post=p) for p in posts])
    assert [i["from_trusted_human"] for i in items] == [True, False, False]
    assert all("trusted_human" not in i for i in items[1:])
    assert [await port.may_approve(u) for u in member_ids] == [False, False]
