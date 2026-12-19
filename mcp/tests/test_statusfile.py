"""The status line's file the MCP server writes (RT-6.10 step 3, statusfile.py)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from choirbus import session_file, statusfile


class Clock:
    def __init__(self, now: float = 1_900_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _file(tmp_path: Path, clock: Clock, writer: Any = session_file.write_private) -> tuple[statusfile.StatusFile, Path]:
    target = tmp_path / "state" / "choirbus" / "status-sid-0123456789abcdef.json"
    return statusfile.StatusFile(where=lambda: target, clock=clock, writer=writer), target


def test_the_path_is_keyed_like_the_endpoint_file(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-1")
    key = hashlib.sha1(b"sess-1").hexdigest()[:16]
    assert statusfile.path() == session_file.state_dir() / f"status-sid-{key}.json"


def test_schema_v1_exactly(tmp_path):
    clock = Clock()
    sf, target = _file(tmp_path, clock)
    assert sf.update(name="xkop", conn="online", home="~choirbus", crown=True, agents=4, unread=2, asks=1,
                     last_home_at=1_899_999_800, release="0.131.0", stray="dropped")
    body = json.loads(target.read_text())
    assert list(body) == ["v", "written_at", "name", "conn", "why", "home", "crown", "agents", "unread",
                          "asks", "last_home_at", "release"]
    assert body == {"v": 1, "written_at": 1_900_000_000, "name": "xkop", "conn": "online", "why": None,
                    "home": "~choirbus", "crown": True, "agents": 4, "unread": 2, "asks": 1,
                    "last_home_at": 1_899_999_800, "release": "0.131.0"}


def test_written_atomically_and_private(tmp_path):
    clock = Clock()
    sf, target = _file(tmp_path, clock)
    sf.update(name="xkop")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert [p.name for p in target.parent.iterdir()] == [target.name]  # no temp file left
    inode = target.stat().st_ino
    clock.now += 31
    sf.flush()
    assert target.stat().st_ino != inode  # replaced by a rename, never written in place


def test_written_only_on_change_and_at_most_every_five_seconds(tmp_path):
    clock = Clock()
    writes: list[str] = []
    sf, _ = _file(tmp_path, clock, writer=lambda _p, text: writes.append(text))
    assert sf.update(name="xkop", unread=1)
    clock.now += 1
    assert not sf.update(name="xkop", unread=1)  # nothing changed
    assert not sf.update(unread=2)  # changed, but within 5 s
    clock.now += 4
    assert sf.update()  # 5 s after the last write: the change goes out
    assert json.loads(writes[-1])["unread"] == 2 and len(writes) == 2
    clock.now += 10
    assert not sf.update(unread=2)


def test_the_heartbeat_rewrites_an_unchanged_file(tmp_path):
    clock = Clock()
    writes: list[str] = []
    sf, _ = _file(tmp_path, clock, writer=lambda _p, text: writes.append(text))
    sf.update(name="xkop")
    clock.now += 29
    assert not sf.flush()
    clock.now += 1
    assert sf.flush()
    assert [json.loads(w)["written_at"] for w in writes] == [1_900_000_000, 1_900_000_030]


def test_a_write_that_fails_does_not_raise_and_is_tried_again(tmp_path, caplog):
    clock = Clock()
    calls: list[int] = []

    def broken(_path: Path, _text: str) -> None:
        calls.append(1)
        raise OSError("disk full")

    sf, _ = _file(tmp_path, clock, writer=broken)
    with caplog.at_level("DEBUG", logger="choirbus.statusfile"):
        assert not sf.update(name="xkop")
        assert not sf.flush()
    assert len(calls) == 2 and "status file not written" in caplog.text


def test_a_symlink_in_its_place_is_not_followed(tmp_path):
    clock = Clock()
    sf, target = _file(tmp_path, clock)
    target.parent.mkdir(parents=True)
    os.chmod(target.parent, 0o700)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("keep")
    target.symlink_to(elsewhere)
    sf.update(name="xkop")
    assert elsewhere.read_text() == "keep"


@pytest.mark.asyncio
async def test_the_loop_collects_and_survives_a_failed_collect(tmp_path):
    clock = Clock()
    writes: list[str] = []
    sf, _ = _file(tmp_path, clock, writer=lambda _p, text: writes.append(text))
    rounds = iter([{"name": "xkop", "conn": "online"}, RuntimeError("no bus"), {"agents": 3}])

    async def collect() -> dict[str, Any]:
        item = next(rounds)
        if isinstance(item, Exception):
            raise item
        clock.now += 5
        return item

    task = asyncio.create_task(statusfile.run(collect, sf, every=0))
    for _ in range(20):
        await asyncio.sleep(0)
        if len(writes) == 2:
            break
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert [json.loads(w)["agents"] for w in writes] == [0, 3]
    assert json.loads(writes[-1])["name"] == "xkop"


# --- where the facts come from (server._status_fields, WebSocketInbox.last_home_at) ---


async def test_a_session_without_a_client_is_off_and_says_why(monkeypatch):
    from choirbus import hostsettings, server

    def no_client() -> Any:
        raise RuntimeError("no bus configured")

    monkeypatch.setattr(server, "_get_client", no_client)
    monkeypatch.setattr(server, "STALE", "")
    monkeypatch.setattr(hostsettings, "gate", lambda: "")
    out = await server._status_fields()
    assert {k: out[k] for k in ("conn", "why", "crown", "agents", "home")} == {
        "conn": "off", "why": "setup", "crown": False, "agents": 0, "home": None}
    monkeypatch.setattr(hostsettings, "gate", lambda: "the served fingerprint does not match")
    assert (await server._status_fields())["why"] == "fingerprint"
    monkeypatch.setattr(server, "STALE", "stale: this server is 0.1.0")
    assert (await server._status_fields())["why"] == "stale"
    assert set(out) <= set(statusfile.DEFAULTS)


@pytest.mark.parametrize(("state", "conn", "why"), [
    ("waiting", "connecting", "login"), ("error", "off", "login"), ("starting", "connecting", None)])
def test_the_connection_by_the_login(monkeypatch, state, conn, why):
    from choirbus import lease, server

    monkeypatch.setattr(server, "_on_the_bus", lambda _c: False)
    monkeypatch.setattr(lease, "left_out_note", lambda: "")
    monkeypatch.setattr(server, "login_info", lambda *a, **k: {"state": state})
    assert server._status_conn(object()) == (conn, why)  # type: ignore[arg-type]
    monkeypatch.setattr(server, "_on_the_bus", lambda _c: True)
    assert server._status_conn(object()) == ("online", None)  # type: ignore[arg-type]


def test_the_inbox_keeps_the_time_of_the_homes_last_post():
    from choirbus.events import PostEvent
    from choirbus.model import Post
    from choirbus.websocket_inbox import WebSocketInbox

    inbox = WebSocketInbox(client=None, watched_channel_ids={"home", "guest"})  # type: ignore[arg-type]
    inbox.guest_channel_ids = {"guest"}

    def saw(cid: str, at_ms: int, edited: bool = False) -> None:
        inbox._saw(PostEvent(post=Post(id="p", channel_id=cid, create_at=at_ms), channel_type="O", edited=edited))

    saw("guest", 1_900_000_000_000)
    saw("elsewhere", 1_900_000_000_000)
    assert inbox.last_home_at is None
    saw("home", 1_899_000_000_000)
    saw("home", 1_900_000_000_000, edited=True)  # an edit is no new post
    saw("home", 1_898_000_000_000)  # an older one, backfilled late
    assert inbox.last_home_at == 1_899_000_000


def test_the_release_shown_is_only_a_newer_one(monkeypatch):
    from choirbus import release

    class State:
        newest = "0.131.0"

    monkeypatch.setattr(release, "records_configured", lambda *a: True)
    monkeypatch.setattr(release, "cached_record", lambda *a: (State(), ""))
    assert release.newer("0.130.0") == "0.131.0"
    assert release.newer("0.131.0") == ""
    monkeypatch.setattr(release, "records_configured", lambda *a: False)
    assert release.newer("0.130.0") == ""


def test_a_stopped_server_says_so_at_once(tmp_path):
    """The server's end writes off/stopped without waiting for the 5 s throttle, so the status
    line never shows a stopped server as on the bus (RT-6.10 step 3)."""
    clock = Clock()
    writes: list[str] = []
    sf, _ = _file(tmp_path, clock, writer=lambda _p, text: writes.append(text))
    sf.update(name="xkop", conn="online", crown=True, agents=3)
    clock.now += 1
    assert sf.stopped()
    last = json.loads(writes[-1])
    assert (last["conn"], last["why"], last["crown"], last["agents"], last["name"]) == ("off", "stopped", False, 0, "xkop")


def test_a_failed_last_write_does_not_raise(tmp_path):
    def broken(_path: Path, _text: str) -> None:
        raise OSError("gone")

    sf, _ = _file(tmp_path, Clock(), writer=broken)
    assert not sf.stopped()


def test_the_agents_are_counted_from_the_rows_alone(monkeypatch):
    """No roster read, no prime of the trusted humans, no crown mapping every 5 s: only the
    NATS rows in memory, without this agent, guests and the unreachable."""
    from choirbus import lease

    async def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("no roster read for the status line")

    class Source:
        def own_name(self) -> str:
            return "me"

        def roster_rows(self, home: str) -> list[dict[str, Any]]:
            assert home == "dev"
            return [{"id": "me", "home": "dev", "reachable": True},
                    {"id": "a", "home": "dev", "reachable": True},
                    {"id": "b", "home": "dev", "reachable": True},
                    {"id": "away", "home": "dev", "reachable": False},
                    {"id": "guest", "home": "", "reachable": True}]

    monkeypatch.setattr(lease, "roster", never)
    monkeypatch.setattr(lease, "_prime", never)
    monkeypatch.setattr(lease, "_nats_crowned", never)
    monkeypatch.setattr(lease, "_nats_source", Source())
    monkeypatch.setattr(lease, "_nats_home", "dev")
    monkeypatch.setattr(lease, "nats_roster_on", lambda name: name == "dev")
    assert lease.nats_agents_here("dev") == 2
    assert lease.nats_agents_here("other") == 0
    monkeypatch.setattr(lease, "_nats_source", None)
    assert lease.nats_agents_here("dev") == 0
