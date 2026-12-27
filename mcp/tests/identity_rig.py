"""The identity without a bot of plan B piece 14c-2a: the bus fake and the names the tests use."""

from __future__ import annotations

from choirbus.natsbus import BotRecord


NAME = "a2c4e6g7" * 3 + "h"  # 25 base32 characters, as natsbus.agent_name makes them
HOME = "home"
HOME_ID = "h" * 26
PREFIX = "nats-"


class Bus:
    """What identity and the port read of a natsbus.NatsBus: its own name, the bridge's bot
    record of a name and what owned_link checks it against, the channel directory."""

    def __init__(self, record: BotRecord | None = None) -> None:
        self.name = NAME
        self.record = record
        self.connected = True
        self.synced = True

    def bot_record(self, name: str) -> BotRecord | None:
        return self.record if name == NAME else None

    def bridge_prefix(self, home: str) -> str:
        return PREFIX

    def anchor_of(self, name: str) -> str:
        return "anchor"

    def accounts_of(self, anchor: str) -> list[str]:
        return ["acct"]

    async def wait_channel_ids(self, timeout: float) -> dict[str, str]:
        return {HOME: HOME_ID}
