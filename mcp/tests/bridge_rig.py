"""The scripted bridge of plan B piece 5b (RT-6.42 step 11) and the rig of piece 12: a real nats-server with a home, a guest channel and the lobby."""

import asyncio
import inspect
import json
import os
import subprocess
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from bus_testrig import natsproc
from fakes import WORK, FakeBus, FakeRegistrar
from nats.aio.client import Client as NatsClient
from test_natsbus import (
    BUS_STREAM,
    PRESENCE_STREAM,
    FakeLogin,
    Rig,
    _api,
    _free_port,
    _server_binary,
    live_nats,
    _login_service,
)

from choirbus.model import ChannelUser
from choirbus.nats_port import NatsPort
from choirbus.natsbus import agent_name, NatsBus, NatsSettings


GUEST_ID = "g" * 26  # what the directory binds ~guest to
LOBBY_ID = "l" * 26  # ... and the lobby
CHANNELS = ("home", "guest", "lobby")


@pytest.fixture
async def rig(tmp_path: Path) -> AsyncIterator[Rig]:
    """test_natsbus's rig, with the rights callout/perms.go grants for a home, a guest and the lobby."""
    if not live_nats():
        pytest.skip("CB_TEST_NATS=1 runs the tests against a real nats-server")
    binary = _server_binary()
    if not binary or not Path(binary).exists():
        pytest.fail("nats-server 2.15.3 not found: set CB_NATS_SERVER=<path> or put it on PATH")
    logins = {"alice": FakeLogin(), "bob": FakeLogin(), "carol": FakeLogin()}
    names = {w: agent_name(w, lg.nkey().public_key) for w, lg in logins.items()}
    admin_pw = os.urandom(8).hex()
    users = [f'{{user: admin, password: "{admin_pw}"}}']
    for w, lg in logins.items():
        n = names[w]
        pub = [f'"bus.ch.{c}.{n}", "presence.member.{c}.{n}"' for c in CHANNELS]
        users.append(f'{{nkey: "{lg.nkey().public_key}", permissions: {{publish: {{allow: [{", ".join(pub)}, '
                     f'"presence.crown.home.{n}", "bus.dm.*.{n}", "req.*.{n}", "presence.{w}.{n}"]}}, '
                     f'subscribe: {{allow: ["deliver.{n}.>"]}}}}}}')
    port = _free_port()
    conf = tmp_path / "nats.conf"
    conf.write_text(f'port: {port}\nhost: 127.0.0.1\njetstream {{ store_dir: "{tmp_path / "js"}" }}\n'
                    f'accounts {{ BUS {{ jetstream: enabled\n users: [{", ".join(users)}] }} }}\n')
    proc = natsproc.popen([binary, "-c", str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    admin = NatsClient()
    try:
        url = f"nats://127.0.0.1:{port}"
        for _ in range(100):
            try:
                await admin.connect(url, user="admin", password=admin_pw, allow_reconnect=False,
                                    reconnect_time_wait=0.1)
                break
            except Exception:
                await asyncio.sleep(0.1)
        else:
            pytest.fail("nats-server did not start")
        for name, cfg in (("BUS", BUS_STREAM), ("PRESENCE", PRESENCE_STREAM)):
            await _api(admin, f"$JS.API.STREAM.CREATE.{name}", cfg)
        r = Rig(url, admin, names, logins)
        yield r
        for b in r.buses:
            await b.stop()
        await admin.close()
    finally:
        proc.terminate()
        proc.wait(10)


IDS = {"home": WORK, "guest": GUEST_ID, "lobby": LOBBY_ID}


def _history(payload: dict[str, Any]) -> Any:
    """The bridge's history (plan B piece 5, always on): no Mattermost post in any channel, and
    a thread it does not hold is "not this channel"."""
    if "thread" in payload:
        return Refused("the thread is not in ~" + payload["channel"], code="not_this_channel")
    return {"v": 1, "channel": payload["channel"], "channel_id": IDS[payload["channel"]], "posts": []}


HOME = "home"
P2 = "q" * 26
BOT = "u" * 26  # the bridge's bot, a copy's author
ALICE = "a" * 26  # a Mattermost account bound to alice-anchor
UNBOUND = "d" * 26  # an account no record binds
TRACKED = ("channel_posts", "list_recent", "posts_after", "thread", "reactions")


class Watched(FakeBus):
    """The chat, logging every read the port could have made on Mattermost."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.log: list[str] = []
        for name in TRACKED:
            orig = getattr(self, name)

            async def wrapped(*args: Any, _n: str = name, _o: Any = orig, **kwargs: Any) -> Any:
                self.log.append(_n)
                return await _o(*args, **kwargs)

            setattr(self, name, wrapped)


def _now() -> int:
    return int(time.time())


def _account(anchor: str, account: str = ALICE, *, approver: bool = True,
             name: str = "", iat: int | None = None, exp: int | None = None) -> dict[str, Any]:
    iat = _now() if iat is None else iat
    exp = iat + 600 if exp is None else exp
    return {"v": 1, "account": account, "anchor": anchor, "name": name or anchor,
            "approver": approver, "token_iat": iat, "iat": iat, "exp": exp}


def _post(pid: str, *, message: str = "hello", anchor: str = "", account: dict[str, Any] | None = None,
          bot: bool = False, create_at: int = 0, root: str = "", props: dict[str, Any] | None = None,
          reactions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": pid, "user_id": account["account"] if account else (BOT if bot else UNBOUND),
        "channel_id": WORK, "root_id": root, "type": "", "message": message,
        "props": dict(props or {}), "create_at": create_at, "update_at": create_at, "edit_at": 0,
        "anchor": anchor, "bot": bot,
    }
    if account is not None:
        row["account"] = account
    if reactions:
        row["metadata"] = {"reactions": reactions}
    return row


def _result(posts: list[dict[str, Any]], *, thread: str = "", more: bool = False,
            next_ms: int = 0) -> dict[str, Any]:
    out: dict[str, Any] = {"v": 1, "channel": HOME, "channel_id": WORK, "posts": posts}
    if thread:
        out["thread"] = thread
    if more:
        out["more"] = True
        out["next"] = next_ms
    return out


class Refused:
    """The bridge's error answer: its words, and the code naming the case when it has one
    (requests.py's `RequestError.code`, RT-6.42 step 11)."""

    def __init__(self, text: str, code: str = "") -> None:
        self.text, self.code = text, code


class Bridge:
    """The bridge's side of the history request, on the rig's admin connection."""

    def __init__(self, rig: Rig, handler: Callable[[dict[str, Any]], Any]) -> None:
        self.rig, self.handler = rig, handler
        self.asked: list[dict[str, Any]] = []
        self.sub: Any = None

    async def __aenter__(self) -> "Bridge":
        async def answer(msg: Any) -> None:
            body = json.loads(msg.data)
            self.asked.append(body["payload"])
            out = self.handler(body["payload"])
            if inspect.isawaitable(out):
                out = await out
            envelope: dict[str, Any] = {"v": 1, "request": body["request"], "kind": "history"}
            if isinstance(out, Refused):  # an error with its code, in the bridge's words
                envelope["error"] = out.text
                if out.code:
                    envelope["code"] = out.code
            elif isinstance(out, str):  # an error, in the bridge's words
                envelope["error"] = out
            else:
                envelope["result"] = out
            await self.rig.admin.publish(f"deliver.{self.rig.names['alice']}.req.{body['request']}",
                                         json.dumps(envelope).encode())

        self.sub = await self.rig.admin.subscribe("req.history.>", cb=answer)
        # The port asks on another connection: a request that gets to the server before this
        # subscription is lost (a 35 s wait in CI). One flush does not rule that out, its PING
        # goes ahead of the pending SUB; `_sync`'s second PING follows it (#1699).
        await NatsBus._sync(self.rig.admin)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self.sub is not None:
            await self.sub.unsubscribe()


async def _setup(rig: Rig, monkeypatch: pytest.MonkeyPatch, *,
                 bridge_bot: str = "") -> tuple[NatsPort, Watched]:
    name = rig.names["alice"]
    await rig.admin.publish(f"presence.directory.{name}.v1", json.dumps(
        {"v": 1, "agent": name, "channels": {HOME: WORK}, "iat": 1, "exp": 2 ** 40}).encode())
    await rig.admin.flush()
    await _login_service(rig.admin, name, [HOME], {})
    inner = Watched(FakeRegistrar())
    inner.registrar.session = inner.registrar.info
    inner.work_channel_name = HOME
    if bridge_bot:
        inner.bots[bridge_bot] = ChannelUser(id=BOT, username=bridge_bot)
    port = NatsPort(NatsSettings(servers=(rig.url,), home=HOME), (HOME,),
                    bridge_bot=bridge_bot,
                    bus_options={"heartbeat_sec": 0.2})  # type: ignore[arg-type]
    await asyncio.wait_for(port.start(rig.logins["alice"], owner="alice"), 15)
    return port, inner


async def _own_bot(rig: Rig, port: NatsPort, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge's bot of this session (RT-6.44 step 3): the bridge's record
    `<presence>.bot.<agent>.v1` names BOT under the prefix of the bridge's signal (RT-6.36 step
    4), and the bridge copies the session's NATS posts under it. No session holds a bot of its own
    or reads one on Mattermost (ADR-032): this record is how a copy is told."""
    name = rig.names["alice"]
    now = _now()
    await rig.admin.publish(f"presence.bot.{name}.v1", json.dumps(
        {"v": 1, "agent": name, "bot": BOT, "username": "bb-" + name, "owner_account": ALICE,
         "iat": now, "exp": now + 600}).encode())
    await rig.admin.flush()
    monkeypatch.setattr(port, "_bot_prefix", lambda _home: "bb-")
    loop = asyncio.get_running_loop()
    end = loop.time() + 10
    while port._bus is None or port._bus.recorded_agent(BOT) is None:
        assert loop.time() < end, "the bridge's bot record did not arrive"
        await asyncio.sleep(0.05)
