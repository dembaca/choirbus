"""A presence record that does not decode leaves nothing behind (0.135.0).

`_take_presence` noted the record's number before it decoded the body: a broken record left its
number in `_presence_seq`, and a good record with a lower number — an older stream position that
comes late — was refused from then on, so the agent stayed without a presence. The bot and the
attestation records decode before their number is compared (RT-6.44 step 3); presence does too now.
"""

from __future__ import annotations

from test_natsbus import T0, FakeMsg, _presence_reply, _unit_bus

from choirbus.natsbus import encode_presence

#: An unknown status: `decode_presence` raises, the whole record is dropped.
BROKEN = b'{"v": 1, "status": "nope"}'


async def test_a_broken_presence_blocks_no_later_lower_record() -> None:
    bus, _ = _unit_bus()
    await bus._on_presence_msg(FakeMsg("presence.alice.agent-them", _presence_reply(bus, 9, 9, T0 + 90),
                                       BROKEN))
    assert "agent-them" not in bus._presence_seq and "agent-them" not in bus._presence
    await bus._on_presence_msg(FakeMsg("presence.alice.agent-them", _presence_reply(bus, 1, 1, T0),
                                       encode_presence("online")))
    assert bus._presence.get("agent-them") == (T0, "online")
