"""One server process of alice's session, driven over stdin (a JSON object per line, answered by one on stdout).

Real: server._nats_start with the port, the bus, its login, its durable consumers and marks files, the inbox,
wait_for_events and the read tools. Stood in: the token (FakeLogin) and the login service's consumers (`consumers`, by the
hello as it was sent, the rules of test_leave_rejoin_live.AuthService). `misses`: at that many of the next logins the
first events of the consumers made anew are missing."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

CFG = json.loads(sys.argv[1])
for name in [n for n in os.environ if n.startswith(("CB_", "MM_", "CLAUDE", "CORRAL"))]:
    os.environ.pop(name)
os.environ |= {"XDG_STATE_HOME": CFG["state"], "HOME": CFG["home"], "CB_TEST_NATS": "1"}

import pytest  # noqa: E402
from nats.aio.client import Client as NatsClient  # noqa: E402
import nkeys  # noqa: E402
import test_leave_rejoin_live as live  # noqa: E402
from test_natsbus import FakeLogin, _api, until  # noqa: E402

from choirbus import compose, dnsfp, hookapi, keystore, lease, natsbus, server, watermark  # noqa: E402
from choirbus.natsbus import HU_SINCE, UNHANDLED_KEY, NatsBus  # noqa: E402

HOME = live.HOME
LANES = {HOME: f"ch.{HOME}", HU_SINCE + HOME: f"hu.{HOME}", "@dm": "dm"}


def say(**out: Any) -> None:
    print(json.dumps(out), flush=True)


class Host:
    def __init__(self, admin: Any, mp: pytest.MonkeyPatch) -> None:
        self.admin, self.mp = admin, mp
        login = FakeLogin()
        login.kp = nkeys.from_seed(CFG["seed"].encode())
        rig = SimpleNamespace(url=CFG["url"], admin=admin, names=CFG["names"], logins={"alice": login}, buses=[])
        live._session(mp, CFG["url"])
        self.w = live.World(rig)  # type: ignore[arg-type]
        live._login(self.w, mp)
        login.hook = None  # the consumers are made by the hello itself (_dial)
        self.me = self.w.me
        self.misses = 0
        self.hold: asyncio.Event | None = None
        self.hellos: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        host, real_dial, real_items = self, NatsBus._dial, server._event_items

        async def dial(bus: NatsBus, servers: Any, window: Any, hooks: Any) -> Any:
            hello = json.loads(hooks.hello)
            host.hellos.append(hello)
            if host.hold is not None:
                say(at_login=len(host.hellos))
                await host.hold.wait()
                host.hold = None
            await host.consumers(hello)
            return await real_dial(bus, servers, window, hooks)

        async def items(events: list[Any], raw: bool = False) -> list[dict[str, Any]]:
            out = await real_items(events, raw)
            for plain in out:
                post = plain.get("post") or {}
                host.events.append({"id": post.get("id"), "text": post.get("message"), "answer": plain.get("answer")})
            return out

        mp.setattr(NatsBus, "_dial", dial)
        mp.setattr(server, "_event_items", items)
        mp.setattr(natsbus, "reconnect_waits", lambda jitter=None, cap=0.0: iter(lambda: 0.05, None))

    async def consumers(self, hello: dict[str, Any]) -> None:
        since, first = hello.get("since", {}), len(self.hellos) == 1
        subs = [await self.admin.subscribe(f"deliver.{self.me}.{x}") for x in LANES.values()] if self.misses else []
        await self.admin.flush()
        for stream, name, cfg, key in self.w.auth._specs():
            if not key and not first:
                continue  # the presence consumer stays
            if key:
                start = since.get(key)
                if start is None and UNHANDLED_KEY in since:
                    start = await self._start_before(stream, name)
                start = start or await self.w.auth._delivered(stream, name) or await self.w.auth._last()
                cfg |= {"deliver_policy": "by_start_sequence", "opt_start_seq": start + 1}
            await self.w.auth._delete(stream, name)
            await _api(self.admin, f"$JS.API.CONSUMER.CREATE.{stream}.{name}", {"stream_name": stream, "config": cfg})
        if subs:
            await asyncio.sleep(0.4)
            for s in subs:
                await s.unsubscribe()
            self.misses -= 1
        cut = {"for": hello["cuts"], "channels": []} if hello.get("cuts") else None
        await live._channel_record(self.admin, self.me, cut)

    async def _start_before(self, stream: str, name: str) -> int | None:
        got = json.loads((await self.admin.request(f"$JS.API.CONSUMER.INFO.{stream}.{name}", b"", timeout=5)).data)
        return int(got["config"]["opt_start_seq"]) - 1 if "opt_start_seq" in got.get("config", {}) else None

    # --- the commands
    async def start(self) -> dict[str, Any]:
        await self.w.start()
        bus = self.bus
        await until(lambda: bus._presence_read and bus.bridge_prefix(HOME) and bus.recorded_agent(CFG["bot"]) is not None,
                    timeout=20, what="the records")
        return {}

    @property
    def bus(self) -> Any:
        return self.w.port._bus

    async def drop(self, misses: int = 0) -> dict[str, Any]:
        self.misses, self.hold, was = misses, asyncio.Event(), self.bus._nc
        was._transport.close()
        self.was = was
        return {}

    async def go(self) -> dict[str, Any]:
        assert self.hold is not None
        self.hold.set()
        await until(lambda: self.bus._nc not in (None, self.was) and self.bus._connected, timeout=20, what="the next connection")
        return {}

    async def logins(self, number: int) -> dict[str, Any]:
        await until(lambda: len(self.hellos) == number and self.bus._connected, timeout=20, what="the new try")
        return {}

    async def poll(self, sec: float = 1.0, text: str = "") -> dict[str, Any]:
        """wait_for_events for `sec`, or until a post with `text` came."""
        end, first = time.monotonic() + sec, len(self.events)
        while (left := end - time.monotonic()) > 0 and not (text and any(text in str(e["text"]) for e in self.events)):
            await server.wait_for_events(timeout_sec=min(left, 0.5))
        if text:
            assert any(text in str(e["text"]) for e in self.events), (text, self.events)
        return {"events": self.events[first:]}

    async def state(self) -> dict[str, Any]:
        port = self.w.port
        since = (await hookapi.posts(server._get_client(), {"since": str(int((time.time() - 3600) * 1000))}, {}))[1]
        return {"memory": sorted(port._posts.get(HOME, {})), "logins": len(self.hellos),
                "since": [p.get("message", "") for p in since["posts"]],  # GET /v1/posts?since=
                "notes": lease.backlog_notes()}

    async def ask(self, need: str) -> dict[str, Any]:
        """ask_human, and the ask's place in the stream."""
        got = json.loads(await server.ask_human(need=need, decision=need, human="dembaca", answers=["go", "no-go"]))
        return {"seq": int(got["ask"].rpartition(":")[2])}

    async def answer(self, sec: float = 15.0) -> dict[str, Any]:
        """wait_for_events until an answer came."""
        end = time.monotonic() + sec
        while not (got := [e["answer"] for e in self.events if e["answer"]]):
            assert time.monotonic() < end, self.events
            await server.wait_for_events(timeout_sec=0.5)
        return {"answers": got}

    async def resolve(self, seq: int) -> dict[str, Any]:
        out: dict[str, Any] = json.loads(await server.resolve_ask(f"n1:{HOME}:{seq}"))
        return out

    async def marks(self) -> dict[str, Any]:
        return {"handed": watermark.handed(self.me, live.WORK, HOME), "lines": sorted(watermark.read(self.me)),
                "queued": [e.post.id for e in server._get_inbox()._waiting()]}

    async def quit(self) -> dict[str, Any]:
        await server._get_inbox().close()
        await server._stop_nats_start()
        await compose.stop_nats(server._client)
        return {}


async def main() -> None:
    mp = pytest.MonkeyPatch()
    mp.setattr(keystore, "_chosen", keystore.HostFile(Path(CFG["state"]) / "login-store"))

    def no_dns(name: str, timeout: float) -> list[bytes]:
        raise dnsfp.LookupFailed("no DNS in tests")
    mp.setattr(dnsfp, "_resolve", no_dns)
    admin = NatsClient()
    await admin.connect(CFG["url"], user="admin", password=CFG["password"], allow_reconnect=False)
    host, loop = Host(admin, mp), asyncio.get_running_loop()
    say(ready=True)
    while line := await loop.run_in_executor(None, sys.stdin.readline):
        cmd = json.loads(line)
        what = cmd.pop("do")
        try:
            say(ok=await getattr(host, what)(**cmd))
        except Exception as exc:  # noqa: BLE001
            import traceback
            say(error=f"{type(exc).__name__}: {exc}", trace=traceback.format_exc()[-1500:])
        if what == "quit":
            break
    await admin.close()
    sys.stdout.flush()
    os._exit(0)


logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
asyncio.run(main())
