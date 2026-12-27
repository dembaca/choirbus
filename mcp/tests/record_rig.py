"""The channel directory record a login service writes with a credential, as the tests of the NATS paths publish it (RT-6.39 step 6)."""

import json

from test_natsbus import Rig


async def _record(rig: Rig, who: str, channels: dict[str, str]) -> None:
    """What the login service writes with a credential: the record, as the admin user here."""
    name = rig.names[who]
    body = json.dumps({"v": 1, "agent": name, "channels": channels, "iat": 1, "exp": 2 ** 40}).encode()
    await rig.admin.publish(f"presence.directory.{name}.v1", body)
    await rig.admin.flush()
