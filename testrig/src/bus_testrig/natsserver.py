"""`python -m bus_testrig.natsserver`: the MCP server of a NATS home, with a stand-in login.

Runs under the **bus's** interpreter (`bus.interpreter`, with `mcp/src` and
`testrig/src` on `PYTHONPATH`), never under the rig's own: it imports only the
standard library and the bus's package.

The real login is a Keycloak device flow, and the login service turns its token
into a NATS credential (auth callout). The rig has neither: its nats-server knows
each agent's nkey as a static user (`natsrig.user_entry`). So this shim does what
`mcp/tests/test_natsbus.py`'s `FakeLogin` does for the bus's own NATS tests: it
answers `access_token` with an unsigned token that only names the owner (what
`nats_port._owner_of` reads, `preferred_username`) and signs the server's nonce
with the agent's nkey. It installs that login where `login.start` would put the
real one, and then runs the server's **normal** entry point (`entry.main`): the
compose path, the NATS port, the heartbeat and the tools are the product's, only
the login is not. Product code is not changed by this.

Environment (set by `natsrig.session_env`):
  TESTRIG_NKEY_SEED   the agent's nkey seed (removed from the environment at once)
  TESTRIG_OWNER       the owner the token names
  CB_NATS_URL, CB_LOGIN_ISSUER, CB_LOGIN_CLIENT_ID
                      the bus's own settings for a home over NATS; the issuer is
                      a loopback URL nobody serves, the login never calls it

Set by `scripted.LocalLab` alone:
  TESTRIG_PEOPLE_SEEN a file the process notes each person's event in once the
                      NATS port has handled it (`observe_people`; removed from the
                      environment at once)
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import sys
from typing import Any

#: the environment variable that names the file `observe_people` notes in
PEOPLE_SEEN = "TESTRIG_PEOPLE_SEEN"


def _token(owner: str) -> str:
    """An unsigned JWT that names the owner: the nats-server here checks the nkey,
    not the token, and the bus reads only `preferred_username` from it."""
    def part(obj: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    return f"{part({'alg': 'none', 'typ': 'JWT'})}.{part({'preferred_username': owner})}.x"


class FakeLogin:
    """The `login.Running` the server needs: a token and the nkey for the NATS port,
    and the approval members the server and the hook API call on the running login
    (`login.current()`). As `mcp/tests/test_natsbus.py` `FakeLogin` for the token
    and the nkey, with a seed given rather than made.

    Its token needs no approval, so in the rig's runs nothing waits: `grant` is
    None, the state is `token`, `carries` is false. A test may set `grant` to a
    waiting approval; then the fake answers as `login.Login` does for it, and
    `carries` is the real check (`login.grant_in`): the outbound refusal of
    RT-6.34 step 11 is the product's, not a stub that says no to everything.
    `tests/test_natsserver.py` keeps it in step with `login.Running`."""

    def __init__(self, seed: str, owner: str) -> None:
        import nkeys

        from choirbus import login

        self.settings = login.settings_from_env()
        self._kp = nkeys.from_seed(seed.encode())
        self._token = _token(owner)
        self.calls = 0
        self.grant: Any = None  # a login.DeviceGrant that waits, or None
        self._shown = False

    async def access_token(self) -> str:
        self.calls += 1
        return self._token

    def nkey(self) -> Any:
        from choirbus.login import NKey

        kp = self._kp
        return NKey(public_key=bytes(kp.public_key).decode(), sign=lambda n: bytes(kp.sign(n)))

    async def run(self) -> None:
        await asyncio.Event().wait()  # nothing to renew: it lives as long as the server

    def pending(self) -> Any:
        return None if self._shown else self.grant

    def pending_line(self) -> tuple[str, str, int] | None:
        g = self.pending()
        return None if g is None else (g.verification_uri, g.user_code, g.expires_in)

    def shown(self) -> None:
        self._shown = True

    def elsewhere(self) -> str:
        return self.grant.notice if self.grant is not None else ""  # as `Login.elsewhere` (#1400)

    def notice(self) -> str:
        return ""

    async def ask_if_capped(self) -> str:
        return ""

    def state(self) -> Any:
        from choirbus.login import LoginState

        g = self.grant
        if g is None:
            return LoginState("token")
        return LoginState("waiting", by="link", left=g.expires_in,
                          link=g.verification_uri, code=g.user_code)

    def again(self) -> str:
        return ""  # as `Login.again` while a grant waits or a token is held: refused by the state

    async def rotate(self) -> str:
        from choirbus.login import ROTATE_EPHEMERAL

        return ROTATE_EPHEMERAL  # the rig's seed is given, never stored: nothing to rotate (RT-6.34 step 10)

    def carries(self, text: str) -> bool:
        from choirbus.login import grant_in

        return bool(text) and self.grant is not None and grant_in(self.grant, text)


def install() -> FakeLogin:
    """Put a `FakeLogin` where `login.start` (and the host's `start_relayed`) would
    put the real one. Returns it."""
    from choirbus import login

    seed = os.environ.pop("TESTRIG_NKEY_SEED", "")
    if not seed:
        raise SystemExit("bus_testrig.natsserver: TESTRIG_NKEY_SEED is not set")
    fake = FakeLogin(seed, os.environ.get("TESTRIG_OWNER", "testrig"))

    def start(_get_client: Any) -> None:
        login._current = fake  # type: ignore[assignment]  # noqa: SLF001
        return None

    login.start = start  # type: ignore[assignment]
    login.start_relayed = start  # type: ignore[assignment]
    return fake


def observe_people() -> None:
    """With TESTRIG_PEOPLE_SEEN set, each person's event the NATS port has handled (`NatsPort._on_person` returned)
    adds its Mattermost id (`PersonMessage.mm`: the person's post, or the post reacted to) as a line to that file,
    so a row can wait until the process holds a person's post before its first `wait_for_events`
    (`ScriptedAgent.person_handled`). No tool says that. Observing only: the port's method runs as it is, before
    the note, and its result and exceptions pass through unchanged; a note that cannot be written is left out.
    Patched on the class before the server makes its port, which binds the method at its construction."""
    path = os.environ.pop(PEOPLE_SEEN, "")
    if not path:
        return
    from choirbus.nats_port import NatsPort

    handle = NatsPort._on_person  # noqa: SLF001

    async def noted(self: Any, ev: Any) -> Any:
        result = await handle(self, ev)
        _note(path, str(getattr(ev.message, "mm", "") or ""))
        return result

    NatsPort._on_person = noted  # type: ignore[method-assign]  # noqa: SLF001


def _note(path: str, line: str) -> None:
    """`line` and a newline appended to `path` in one write, so a reader never takes half a line for one."""
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, (line + "\n").encode())
        finally:
            os.close(fd)


def main() -> None:
    install()
    observe_people()
    from choirbus.entry import main as serve

    serve(sys.argv[1:])


if __name__ == "__main__":
    main()
