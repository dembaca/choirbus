"""RT-6.35 step 3a, RT-6.36 step 4: an agent's post that is missing on its lane, what comes after it, a restart of the
session on the same state, and the bridge's copy of it. Each server process of the session is a process of its own
(missing_post_host.py); nats-server, streams and consumers are real."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from bridge_rig import Bridge, Refused
from fakes import WORK
from test_leave_rejoin_live import HOME, AuthService, _records
from test_natsbus import Rig, rig  # noqa: F401 — the fixture

from choirbus import a2a

HERE = Path(__file__).parent
BOTS = {"alice": "a" * 26, "bob": "u" * 26}


class Proc:
    def __init__(self, p: asyncio.subprocess.Process) -> None:
        self.p = p

    async def line(self, key: str, timeout: float = 60) -> Any:
        assert self.p.stdout is not None
        while True:
            raw = await asyncio.wait_for(self.p.stdout.readline(), timeout)
            assert raw, "the session's process ended"
            if not raw.startswith(b"{"):
                continue
            got = json.loads(raw)
            assert "error" not in got, got["error"] + "\n" + got["trace"]
            if key in got:
                return got[key]

    def send(self, do: str, **kw: Any) -> None:
        assert self.p.stdin is not None
        self.p.stdin.write(json.dumps({"do": do, **kw}).encode() + b"\n")

    async def __call__(self, do: str, **kw: Any) -> Any:
        self.send(do, **kw)
        return await self.line("ok")

    async def end(self, how: str) -> None:
        if how == "killed":
            self.p.kill()
        elif self.p.returncode is None:
            await self("quit")
        await asyncio.wait_for(self.p.wait(), 15)


class Home:
    """bob's posts, the bridge's copies of all agents' posts, a person's, and alice's processes on one state."""

    def __init__(self, rig: Rig, tmp: Path) -> None:  # noqa: F811
        self.rig, self.tmp, self.me = rig, tmp, rig.names["alice"]
        self.rows: list[dict[str, Any]] = []
        self.procs: list[Proc] = []
        self.auth = AuthService(rig, self.me, lambda: None)

    async def begin(self) -> None:
        await self.auth.watch()
        await _records(self.rig)
        now = int(time.time())
        await self.rig.admin.publish(f"presence.bridge.{HOME}.v1", json.dumps(
            {"v": 1, "home": HOME, "people": True, "iat": now, "exp": now + 180, "bot_prefix": "bb-",
             "pieces": [5, 6, 13]}).encode())
        for who, bot in BOTS.items():
            name = self.rig.names[who]
            await self.rig.admin.publish(f"presence.bot.{name}.v1", json.dumps(
                {"v": 1, "agent": name, "bot": bot, "username": "bb-" + name, "owner_account": "o" * 26,
                 "iat": now, "exp": now + 600}).encode())
        await self.rig.admin.flush()
        self.bob, _ = await self.rig.agent("bob")

    async def session(self) -> Proc:
        (self.tmp / "home").mkdir(exist_ok=True)
        cfg = {"url": self.rig.url, "password": self.rig.admin.options["password"], "names": self.rig.names,
               "seed": bytes(self.rig.logins["alice"].kp.seed).decode(), "state": str(self.tmp / "state"),
               "home": str(self.tmp / "home"), "bot": BOTS["bob"]}
        with (self.tmp / "stderr.log").open("ab") as err:
            p = await asyncio.create_subprocess_exec(sys.executable, str(HERE / "missing_post_host.py"), json.dumps(cfg),
                                                     stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                     stderr=err, limit=2**22,
                                                     env=os.environ | {"PYTHONPATH": os.pathsep.join(filter(None, sys.path))})
        self.procs.append(Proc(p))
        await self.procs[-1].line("ready")
        return self.procs[-1]

    async def stored(self, who: str, text: str) -> tuple[int, int]:
        """The place and the time (ms) of the newest post of `who` with `text`."""
        end = time.monotonic() + 5
        while time.monotonic() < end:
            got = json.loads((await self.rig.admin.request(
                "$JS.API.STREAM.MSG.GET.BUS", json.dumps({"last_by_subj": f"bus.ch.{HOME}.{self.rig.names[who]}"}).encode(),
                timeout=5)).data).get("message")
            if got is not None:
                if text in json.loads(base64.b64decode(got["data"])).get("text", ""):
                    return int(got["seq"]), int(time.time() * 1000)
            await asyncio.sleep(0.02)
        raise AssertionError(f"{text} was not stored")

    def mirror(self, who: str, seq: int, text: str, root: int = 0) -> str:
        """The bridge's copy (mirror.go): under the agent's bot, its mentions defused, the NATS id in its props."""
        prefix, now = a2a.user_prefix(), int(time.time() * 1000)
        self.rows.append({"id": f"mm{seq:d}".ljust(26, "x"), "user_id": BOTS[who], "channel_id": WORK,
                          "root_id": f"mm{root:d}".ljust(26, "x") if root else "", "type": "",
                          "message": text.replace("@", "@\u200b"),
                          "props": {f"{prefix}nats_id": f"n1:{HOME}:{seq}", f"{prefix}shown_as": "bb-" + self.rig.names[who]},
                          "create_at": now, "update_at": now, "edit_at": 0, "anchor": "", "bot": True})
        return str(self.rows[-1]["id"])

    async def says(self, text: str, root: int = 0) -> tuple[int, str]:
        await self.bob.post(HOME, text, root=root or None)
        seq, _ = await self.stored("bob", text)
        return seq, self.mirror("bob", seq, text, root)

    def history(self, asked: dict[str, Any]) -> Any:
        """The bridge's answer, by requests.py's history payload."""
        head = {"v": 1, "channel": HOME, "channel_id": WORK}
        want = asked.get("thread") or asked.get("nats_thread")
        if want:
            row = next((r for r in self.rows if want in (r["id"], *(r["props"].values()))), None)
            if row is None:
                return Refused("the thread is not in ~home", code="not_found" if "nats_thread" in asked else "not_this_channel")
            root = row["root_id"] or row["id"]
            return head | {"thread": root, "posts": [r for r in self.rows if root in (r["id"], r["root_id"])]}
        rows = [r for r in self.rows if r["create_at"] >= asked.get("since", 0)]
        return head | {"posts": rows[::-1] if asked.get("newest") else rows}


@pytest.fixture
async def home(rig: Rig, tmp_path: Path) -> Any:  # noqa: F811
    h = Home(rig, tmp_path)
    await h.begin()
    async with Bridge(rig, h.history):
        try:
            yield h
        finally:
            for p in h.procs:
                if p.p.returncode is None:
                    p.p.send_signal(signal.SIGKILL)
                    await p.p.wait()


def _of(events: list[dict[str, Any]], *words: str) -> list[tuple[str, str]]:
    """Of the posts with one of `words`, in order: which, and whether the post itself or its copy."""
    return [(w, "post" if str(e["id"]).startswith("n1:") else "copy")
            for e in events for w in words if w in str(e["text"])]


@pytest.mark.parametrize("misses", [1, 2], ids=["the new try brings it", "the new try does not"])
async def test_a_missing_post_and_what_follows_it(home: Home, misses: int) -> None:
    words = ("FIRST", "MISSING", "LATER-1", "LATER-2", "LATER-3")
    one = await home.session()
    await one("start")
    await one("poll", sec=0.2)
    await home.says("FIRST hello")
    await one("poll", sec=15, text="FIRST")
    one.send("drop", misses=misses)
    await one.line("at_login")
    seq, _ = await home.says("MISSING the build is green")
    await one("go")
    await home.says("LATER-1 news")
    if misses == 2:
        await one("logins", number=3)
    await home.says("LATER-2 news")
    got = (await one("poll", sec=20, text="LATER-2"))["events"]
    found = _of(got, *words)
    was = await one("state")
    missing = misses == 2
    assert [w for w, how in found if how == "post"] == [w for w in words[1:4] if w != "MISSING" or not missing]
    assert (seq in was["memory"]) is not missing and was["logins"] == 3
    assert bool(was["notes"]) is missing and any("MISSING" in m for m in was["since"])
    await one("quit")
    if missing:  # a process that has it back and ends before anyone asks for a post
        early = await home.session()
        await early("start")
        end = time.monotonic() + 20
        while seq not in (await early("state"))["memory"]:
            assert time.monotonic() < end, "the post did not come again"
            await asyncio.sleep(0.05)
        await early.end("killed")
    two = await home.session()
    await two("start")
    now = await two("state")
    assert now["notes"] == was["notes"] and any("MISSING" in m for m in now["since"]) is missing
    await home.says("LATER-3 news")
    again = _of((await two("poll", sec=15, text="LATER-3"))["events"], *words)
    # once in all, itself or its copy, whichever comes first
    assert sorted(w for w, _ in again) == ["LATER-3", *(["MISSING"] if missing and "MISSING" not in dict(found) else [])]
    await two("quit")
