"""A crown claim's withdrawal (#1573, RT-6.38 step 1) beside a host before 0.133.0.

A host of 0.131.0 takes no JSON text for a claim that is not an object (`_obj`: "body is not an
object"): it drops the withdrawal with a warning, without a crash, and counts it as no claim; the
claim before it stays in its view until it ages out (24 h). That is why coordinator("release") does
not withdraw yet (#807). The older host is 0.131.0's own `natsbus`, loaded from its release tag
(older_hosts.py); 0.132.0 has no tag yet, and its row follows once it has. Without the tag PROVEN
(the digest of today's writer of the withdrawal) stands in: the older host's code never changes,
so the proof holds while the writer does, and CI fails once it changed until the row runs again with
the tag (`git fetch origin tag v0.131.0`).
"""

from __future__ import annotations

import logging

import pytest
from older_hosts import SRC, check_proven, older, reader_digest
from test_natsbus import FakeLogin, FakeMsg, _presence_reply

from choirbus import natsbus, ownerkeys

TEST = "mcp/tests/test_crown_withdraw_older_hosts.py"
HOST = "v0.131.0"  # the last release before the withdrawal; 0.132.0's row follows once it is tagged
WRITERS = ("encode_withdrawal",)
PROVEN = {"natsbus": "14cb347de977d2c3b10fc98aef93655a9a846ebc75ce60d1ca8af72f956d23e0"}


def _digests() -> dict[str, str]:
    return {"natsbus": reader_digest(SRC, "natsbus", WRITERS)}


async def test_an_older_host_drops_the_withdrawal_and_counts_no_claim(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    mods, from_tag = older(HOST, {"natsbus": natsbus}, PROVEN, _digests, monkeypatch, TEST)
    if not from_tag:  # proven with the tag while today's writer is as it was
        return
    old = mods["natsbus"]
    with pytest.raises(old.MessageError):
        old.decode_claim(natsbus.encode_withdrawal())
    # today's ownerkeys beside the tag's bus: its binding of the owner's key list is not this row's
    monkeypatch.setattr(ownerkeys, "bind", lambda *_a, **_k: None)
    bus = old.NatsBus(old.NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice",
                      lambda _e: None)
    caplog.set_level(logging.WARNING, logger=old.log.name)

    async def deliver(name: str, data: bytes, seq: int, at: float) -> None:
        await bus._on_presence_msg(FakeMsg(f"presence.crown.home.{name}", _presence_reply(bus, seq, seq, at), data))

    await deliver("a", natsbus.encode_claim(), 1, 1000.0)
    await deliver("b", natsbus.encode_withdrawal(), 2, 1010.0)  # a withdrawal without a claim
    await deliver("a", natsbus.encode_withdrawal(), 3, 1020.0)
    assert bus.claim_info("home") == {"a": (1, 1000.0)}  # the claim before it stays; no claim of b
    assert caplog.text.count("dropped a malformed presence message") == 2
    assert "body is not an object" in caplog.text
    check_proven(from_tag, _digests, PROVEN)
