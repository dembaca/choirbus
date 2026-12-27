"""The audit of plan B gate 9: a fully switched session against a real nats-server with a scripted bridge, and the rows table of the open attempts."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import subprocess
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from bus_testrig import natsproc
from test_natsbus import _api, _consumer_specs, _free_port, _server_binary, live_nats, until, server_has_subs
from test_natsbus import Rig

from choirbus import attach, compose, files, hookapi, lease, server, stats
from choirbus.nats_port import NatsPort
from choirbus.natsbus import NatsSettings


HOME, GUEST, LOBBY = "home", "guest", "lobby"
CHANNELS = (HOME, GUEST, LOBBY)
HOME_ID, GUEST_ID, LOBBY_ID = "h" * 26, "g" * 26, "l" * 26
FILE_ID, OTHER_FILE_ID = "f" * 26, "z" * 26
STATS_CHANNEL = "agents-stats"
CHAT = "https://chat.invalid"
ROOT = Path(__file__).resolve().parents[2]  # the repo, for cli/'s shell clients


class AuditChat:
    """What the audit records of Mattermost: with the adapter gone (ADR-032) a session has no
    Mattermost client at all, so what is left to record is a request that leaves the process
    by any other path (a shell client, a stray httpx call): `attempts` names them (the wire
    guards below). A row fails when its work reaches Mattermost at all."""

    def __init__(self) -> None:
        self.attempts: list[str] = []


@pytest.fixture
async def rig(tmp_path: Path, request: pytest.FixtureRequest) -> Any:
    """test_natsbus's rig as test_planb_piece12 shapes it (a home, a guest, the lobby), with
    the STATS subject (RT-6.43) added to alice's publish rights: the audit's rows publish
    their own presence, crown and STATS on it. A test may ask for more agents (indirect
    parametrization, worker -> owner: test_planb_flip_nats.py), each with the same rights."""
    if not live_nats():
        pytest.skip("CB_TEST_NATS=1 runs the tests against a real nats-server")
    binary = _server_binary()
    if not binary or not Path(binary).exists():
        pytest.fail(
            "nats-server 2.15.3 not found: set CB_NATS_SERVER=<path> or put it on PATH"
        )
    from nats.aio.client import Client as NatsClient

    from choirbus.natsbus import agent_name
    from test_natsbus import BUS_STREAM, PRESENCE_STREAM
    from test_natsbus import FakeLogin

    owners: dict[str, str] = getattr(request, "param", None) or {"alice": "alice"}
    logins = {w: FakeLogin() for w in owners}
    names = {w: agent_name(owners[w], lg.nkey().public_key) for w, lg in logins.items()}
    admin_pw = os.urandom(8).hex()
    users = [f'{{user: admin, password: "{admin_pw}"}}']
    for w, lg in logins.items():
        n = names[w]
        pub = [f'"bus.ch.{c}.{n}", "presence.member.{c}.{n}"' for c in CHANNELS]
        users.append(
            f'{{nkey: "{lg.nkey().public_key}", permissions: {{publish: {{allow: [{", ".join(pub)}, '
            f'"presence.crown.home.{n}", "bus.dm.*.{n}", "req.*.{n}", "stats.{n}", '
            f'"presence.{owners[w]}.{n}"]}}, '
            f'subscribe: {{allow: ["deliver.{n}.>"]}}}}}}'
        )
    port = _free_port()
    conf = tmp_path / "nats.conf"
    conf.write_text(
        f'port: {port}\nhost: 127.0.0.1\njetstream {{ store_dir: "{tmp_path / "js"}" }}\n'
        f"accounts {{ BUS {{ jetstream: enabled\n users: [{', '.join(users)}] }} }}\n"
    )
    proc = natsproc.popen(
        [binary, "-c", str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    admin = NatsClient()
    try:
        url = f"nats://127.0.0.1:{port}"
        for _ in range(100):
            try:
                await admin.connect(
                    url, user="admin", password=admin_pw, allow_reconnect=False, reconnect_time_wait=0.1
                )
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


@dataclass
class Bridge:
    """Answers every request the agent's NATS paths send (req.<kind>.<agent>) with the
    smallest valid answer, and keeps what was asked. A row may replace one kind's answer."""

    admin: Any
    asked: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    answers: dict[str, Callable[[dict[str, Any]], Any]] = field(default_factory=dict)
    data: bytes = b"the audit\n"
    sub: Any = None

    async def start(self) -> None:
        self.sub = await self.admin.subscribe("req.>", cb=self._on)
        await server_has_subs(self.admin)

    async def stop(self) -> None:
        if self.sub is not None:
            await self.sub.unsubscribe()

    async def _send(
        self, agent: str, body: dict[str, Any], *answers: dict[str, Any]
    ) -> None:
        for i, result in enumerate(answers):
            part = {
                "v": 1,
                "request": body["request"],
                "kind": body["kind"],
                "result": result,
                "part": i + 1,
                "last": i == len(answers) - 1,
            }
            await self.admin.publish(
                f"deliver.{agent}.req.{body['request']}", json.dumps(part).encode()
            )

    async def _on(self, msg: Any) -> None:
        body = json.loads(msg.data)
        agent = msg.subject.split(".")[-1]
        payload = body.get("payload") or {}
        self.asked.append((body["kind"], dict(payload)))
        answer = self.answers.get(body["kind"], self._default)(payload)
        if isinstance(answer, dict):
            answer = [answer]
        await self._send(agent, body, *answer)

    def _default(self, payload: dict[str, Any]) -> Any:
        if payload.get("op") == "copy":  # the file kind: a post's files attached (#411)
            return {"post_id": "c" * 26, "attached": [FILE_ID], "refused": [], "pending": False}
        if payload.get("op") in ("put", "get"):  # the file kind: an upload or a fetch
            data = self.data
            if payload["op"] == "put":
                return (
                    {"ok": True, "part": payload["part"]}
                    if not payload.get("last")
                    else {
                        "file_id": FILE_ID,
                        "name": payload.get("name", "file"),
                        "size": payload.get("length", len(data)),
                    }
                )
            return [
                {
                    "v": 1,
                    "id": payload.get("id"),
                    "name": "note.txt",
                    "extension": "txt",
                    "size": len(data),
                    "mime_type": "text/plain",
                    "post_id": "p" * 26,
                    "author": "u-person",
                    "author_name": "person",
                    "length": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "kind": "text",
                },
                {"data": base64.b64encode(data).decode("ascii")},
            ]
        if (
            "thread" in payload or "since" in payload
        ):  # the history kind: nothing happened
            return {"v": 1, "channel": payload.get("channel", ""), "posts": []}
        if "line" in payload:  # the header kind: the bridge says it wrote the line
            return {"changed": True}
        if payload.get("op") == "prompt":  # the permission kind: the prompt's post id
            return {"post": "p" * 26}
        if set(payload) == {"to", "text", "props"}:
            # the dm kind, exactly {to, text, props} (#461): the post and the direct channel
            return {"v": 1, "post": "p" * 26, "channel": "d" * 26}
        return {}


@dataclass
class Audit:
    """One fully switched session: the strict chat inside a NatsPort, the server wired to it,
    its hook API served on loopback, the lab's bridge, and the recording chat server the shell
    clients' own processes would talk to (`direct` names what reached it)."""

    port: NatsPort
    chat: AuditChat
    bridge: Bridge
    api: hookapi.HookAPI
    http: httpx.AsyncClient
    direct: list[str]
    started: list[str]  # the attempts the start itself made (piece 14c-2b's row)

    @property
    def client(self) -> Any:
        return server._client

    async def call(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        body: Any = None,
        raw: bytes | None = None,
    ) -> httpx.Response:
        content = (
            raw
            if raw is not None
            else (json.dumps(body).encode() if body is not None else b"")
        )
        r = await self.http.request(method, path, params=query or {}, content=content)
        return r

    def shell(self, script: str, args: list[str]) -> subprocess.CompletedProcess[bytes]:
        """Run a shell client of this session in a process of its own: the hook API on
        loopback answers (the row's event loop stays live), and every request to the chat -
        the hook API's 503 makes some clients try Mattermost directly - lands on the
        recording server and fails the row."""
        env = dict(os.environ)
        env.update(CB_BUS_ENDPOINT=self.api.endpoint, CB_BUS_KEY=self.api.key)
        return subprocess.run(
            ["bash", str(ROOT / "cli" / script), *args],
            env=env,
            capture_output=True,
            timeout=60,
            check=False,
        )


async def _record_chat(
    audit_direct: list[str], reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """One request of a shell client to the recording chat server: the path is kept (the
    row fails on it), the answer is a bare 401."""
    try:
        line = await asyncio.wait_for(reader.readline(), 10)
        method, path = line.decode("latin1").split(" ")[0:2]
        audit_direct.append(f"{method} {path}")
        while await asyncio.wait_for(reader.readline(), 10) not in (
            b"\r\n",
            b"\n",
            b"",
        ):
            pass
        body = b'{"error": "the audit refuses every Mattermost request"}'
        writer.write(
            f"HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()
    except (OSError, asyncio.TimeoutError, ValueError):
        pass
    finally:
        try:
            writer.close()
        except OSError:
            pass


@contextlib.asynccontextmanager
async def switched(
    rig: Any,
    monkeypatch: pytest.MonkeyPatch,
    who: str = "alice",
    owner: str = "alice",
    before_start: Callable[[str], Awaitable[None]] | None = None,
    filters: tuple[str, ...] = (),
) -> AsyncIterator[Audit]:
    """`audit`'s session, as `who` (a login of the rig) of `owner`: `filters` are added to its
    presence consumer, and `before_start` runs with the agent's name once its consumers exist,
    before its bus starts (test_planb_flip_nats.py adds what its rows read). One at a time:
    the server's module state is the session's."""
    for name, value in (
        ("CB_NATS_HOMES", " ".join(CHANNELS)),
        ("CB_MM_CHAT_URL", CHAT),
        ("CB_AGENT_LOBBY", LOBBY),
        ("CB_MM_TEAM", "agents"),
        ("CB_RESPONSIBLE_HUMAN", "dembaca"),
        ("CB_TRUSTED_HUMANS", "dembaca"),
        ("CB_MM_TRUSTED_HUMAN_USER_IDS", "u" * 26),
        ("CB_MM_STATS_CHANNEL", STATS_CHANNEL),
    ):
        monkeypatch.setenv(name, value)
    # The audit session is its own, not this harness's: the hook API's OpenCode session
    # check (hosted.client_session_refusal, RT-6.18 step 6) must not refuse its calls.
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    for name, value in (
        ("STALE", ""),
        ("_client", None),
        ("_inbox", None),
        ("_client_named", True),
        ("_adopt_tried", False),
        ("_roots_pending", False),
        ("_exit_handled", False),
    ):
        monkeypatch.setattr(server, name, value)
    monkeypatch.setattr(stats, "_uid", "")
    monkeypatch.setattr(stats, "final_nats", None)
    stats._unpublished.clear()
    server._hello.clear()
    # Module state no other fixture resets: the file ids a seen post named and the uploads
    # still owed (the unknown-id row would take the NATS path on another row's id else).
    files._seen.clear()
    attach._pending.clear()

    # the lab's records: the directory's channel ids (piece 1),
    # and the bridge's signal naming piece 6 (asks, RT-6.42 step 7) - published once the
    # consumers exist, as consumers/manager.go shapes them, so the bus reads them at its start
    name = rig.names[who]
    for stream, cname, cfg in _consumer_specs(name, list(CHANNELS), {}):
        if cname.endswith("_presence"):
            cfg = {
                **cfg,
                "filter_subjects": [
                    *cfg["filter_subjects"],
                    *(f"presence.bridge.{c}.v1" for c in CHANNELS),
                    *filters,
                ],
            }
        await _api(
            rig.admin,
            f"$JS.API.CONSUMER.CREATE.{stream}.{cname}",
            {"stream_name": stream, "config": cfg},
        )
    await rig.admin.publish(
        f"presence.directory.{name}.v1",
        json.dumps(
            {
                "v": 1,
                "agent": name,
                "channels": {HOME: HOME_ID, GUEST: GUEST_ID, LOBBY: LOBBY_ID},
                "iat": 1,
                "exp": 2**40,
            }
        ).encode(),
    )
    now = int(time.time())
    for ch in CHANNELS:
        await rig.admin.publish(
            f"presence.bridge.{ch}.v1",
            json.dumps(
                {
                    "v": 1,
                    "home": ch,
                    "people": True,
                    "iat": now,
                    "exp": now + 3600,
                    "pieces": [6, 8],  # asks, and files (#411: a post with files)
                }
            ).encode(),
        )
    await rig.admin.flush()
    if before_start is not None:
        await before_start(name)
    bridge = Bridge(rig.admin)
    await bridge.start()

    chat = AuditChat()
    direct: list[str] = []
    rec_server = await asyncio.start_server(
        lambda r, w: _record_chat(direct, r, w), "127.0.0.1", 0
    )
    rec_port = rec_server.sockets[0].getsockname()[1]

    # The wire guards: every httpx request to the chat (the adapter's own client, the sync
    # clients of adopt_sync and the stale-session reap, a shell client that ran in-process)
    # and the WebSocket dial are recorded and refused, whatever path built them.
    refused_urls = (CHAT, f"http://127.0.0.1:{rec_port}")
    sync_send, asend_send = httpx.Client.send, httpx.AsyncClient.send

    def _wire(request: Any) -> bool:
        return any(str(request.url).startswith(u) for u in refused_urls)

    def send(self: httpx.Client, request: Any, *args: Any, **kwargs: Any) -> Any:
        if _wire(request):
            chat.attempts.append(f"wire:{request.method} {request.url.path}")
            raise httpx.ConnectError("the audit refuses every Mattermost request")
        return sync_send(self, request, *args, **kwargs)

    async def async_send(
        self: httpx.AsyncClient, request: Any, *args: Any, **kwargs: Any
    ) -> Any:
        if _wire(request):
            chat.attempts.append(f"wire:{request.method} {request.url.path}")
            raise httpx.ConnectError("the audit refuses every Mattermost request")
        return await asend_send(self, request, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", send)
    monkeypatch.setattr(httpx.AsyncClient, "send", async_send)

    # A shell client's own process cannot be patched: its chat URL is the recording server.
    monkeypatch.setenv("CB_MM_CHAT_URL", f"http://127.0.0.1:{rec_port}")

    settings = NatsSettings(
        servers=(rig.url,), home=HOME, guests=(GUEST,), lobby=True, lobby_channel=LOBBY
    )
    port = NatsPort(settings, (HOME,), bus_options={"heartbeat_sec": 0.2})  # type: ignore[arg-type]
    lease.use_nats(HOME, port)
    server.wire_nats(port)
    # the decision of a fully switched session, before the start: no moment
    # of it runs with a bot's identity, and the channel reads take the directory's ids
    try:
        await asyncio.wait_for(port.start(rig.logins[who], owner=owner), 20)
    except Exception:
        await bridge.stop()
        rec_server.close()
        raise
    bus = port._bus
    assert bus is not None
    await until(lambda: bool(bus.synced), what="the presence replay")
    await until(lambda: 6 in bus.bridge_pieces(HOME), what="the bridge's signal")
    # The session's own membership announcements run in the bus's background task
    # (natsbus._announce_members) and come back through its presence consumer. A row that
    # ticks the crown (the inbox's connect: lease._command_nats claims only as a member)
    # before that echo stands as no member: no claim, no crown, no header and so none of
    # the mandate's pinned-post read the wait_for_events row expects. Every row starts
    # with the memberships read back, as a session a moment after its start has them.
    await until(
        lambda: all(bus.is_member(ch, bus.name) for ch in CHANNELS),
        what="the session's own memberships read back",
    )
    client = compose.Remembered(port)  # type: ignore[arg-type]
    monkeypatch.setattr(server, "_client", client)
    compose._keep_state_key(
        client, port
    )  # piece 2: the kept state keyed by the NATS name
    api = hookapi.HookAPI(server._bus_client)
    await api.start(write_file=False)
    http = httpx.AsyncClient(
        base_url=api.endpoint,
        headers={
            "Authorization": f"Bearer {api.key}",
            hookapi.CLIENT_HEADER: "audit-test",
        },
    )
    started = list(chat.attempts)
    chat.attempts.clear()
    try:
        yield Audit(
            port=port,
            chat=chat,
            bridge=bridge,
            api=api,
            http=http,
            direct=direct,
            started=started,
        )
    finally:
        await http.aclose()
        await api.close()
        await port.stop()
        await bridge.stop()
        rec_server.close()


# Every row is green, or asserts the exact attempts its work still reaches today, each naming
# the gate or piece that removes them. A landing gate fails exactly its rows (the attempts
# differ), a new site fails its row at once, and the positive checks run in every row.
# #342 took the users/me reads, the BYE (over NATS, ownpost.bye) and the hook API's serving
# off the list, #350 (gate 7) the STATS reads, gate 6's PR 2a (#371) the home's channel-id
# resolution, gate 6 PR 2b the mandate's pinned posts (records only: the signed record
# alone, RT-6.26 step 10) and #382 (gate 3) a file id no seen post named: no row is open.
KNOWN: dict[str, tuple[str, tuple[str, ...]]] = {}
