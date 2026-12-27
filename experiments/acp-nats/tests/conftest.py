"""A private nats-server on 127.0.0.1 (through bus_testrig.natsproc.popen), a test client,
the host in this process or as its own process, and signed words in ADR-022's envelope form,
by a P-256 key made at runtime (no key file in the repo).

Puts src/ on sys.path itself (it replaces 3syn's conftest, which only did that)."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
for path in (SRC, ROOT.parents[1] / "testrig" / "src"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import acpx  # noqa: E402
import nats  # noqa: E402
from acpx.frames import (CLIENT_TO_HOST_MAX, EPOCH, HOST_TO_CLIENT_MAX, Frame,  # noqa: E402
                         Outgoing, Reassembler)
from acpx.host import Host, Options  # noqa: E402
from acpx.natsconf import server_conf  # noqa: E402
from acpx.nonces import ENTRY, NonceStore  # noqa: E402
from acpx.resume import GAP, InOrder, parse_gap  # noqa: E402
from acpx.signed import load_signers  # noqa: E402
from acpx.signer import Signer as KeySigner  # noqa: E402
from bus_testrig import natsproc  # noqa: E402

#: where this run imported acpx from, for the host process to import the same
ACPX_HOME = Path(acpx.__file__).parent.parent
MACHINE = "m1"
SESSION = "sess-0001"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class NatsServer:
    """One nats-server on a fixed loopback port, which a test may stop and start again.
    `conf`: the configuration for a port (default: no users, anyone may do anything)."""

    def __init__(self, tmp: Path, server_bin: str, conf: Callable[[int], str] | None = None) -> None:
        self.server_bin = server_bin
        self.port = _free_port()
        self.url = f"nats://127.0.0.1:{self.port}"
        self.conf = tmp / "nats.conf"
        self.conf.write_text(conf(self.port) if conf else f"port: {self.port}\nhost: 127.0.0.1\n")
        self.conf.chmod(0o600)
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        self.proc = natsproc.popen([self.server_bin, "-c", str(self.conf)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(0.05)
        raise RuntimeError("nats-server did not start")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


def _server_bin() -> str:
    if os.environ.get("CB_TEST_NATS") != "1":
        pytest.skip("CB_TEST_NATS=1 runs the tests against a real nats-server")
    server_bin = os.environ.get("CB_NATS_SERVER") or shutil.which("nats-server")
    if not server_bin or not Path(server_bin).exists():
        pytest.fail("nats-server 2.15.3 not found: set CB_NATS_SERVER=<path> or put it on PATH")
    return server_bin


@pytest.fixture
def nats_server(tmp_path: Path) -> Any:
    server = NatsServer(tmp_path, _server_bin())
    server.start()
    try:
        yield server
    finally:
        server.stop()


def password_file(path: Path) -> tuple[Path, str]:
    """A new random password in `path` (0600, with a trailing newline as `openssl rand` writes it)."""
    password = secrets.token_hex(24)
    path.write_text(password + "\n")
    path.chmod(0o600)
    return path, password


@pytest.fixture
def secured_nats(tmp_path: Path) -> Any:
    """A nats-server with `natsconf`'s two users for MACHINE; `.files` and `.passwords` by user."""
    server_bin = _server_bin()
    files, passwords = {}, {}
    for user in ("client", "host"):
        files[user], passwords[user] = password_file(tmp_path / f"nats-{user}.pass")
    server = NatsServer(tmp_path, server_bin,
                        lambda port: server_conf(port, MACHINE, passwords["client"], passwords["host"]))
    server.files, server.passwords = files, passwords  # type: ignore[attr-defined]
    server.start()
    try:
        yield server
    finally:
        server.stop()


async def connect(url: str, on_reconnect: Callable[[], Awaitable[None]] | None = None) -> Any:
    kwargs: dict[str, Any] = {"reconnected_cb": on_reconnect} if on_reconnect else {}
    return await nats.connect(url, max_reconnect_attempts=-1, reconnect_time_wait=0.1, **kwargs)


# -- signed words -----------------------------------------------------------------------------

class Signer:
    """A P-256 test key, made at runtime (`acpx.signer.Signer`, which the client uses too); its
    public half goes into a 0600 signer file. Words are signed for MACHINE."""

    def __init__(self, anchor: str = "owner") -> None:
        self.anchor = anchor
        self.key = KeySigner(anchor)
        self.spki = self.key.spki

    def write(self, path: Path) -> Path:
        path.write_text(self.key.pin_line())
        path.chmod(0o600)
        return path

    def envelope(self, obj: dict[str, Any]) -> str:
        return self.key.envelope(obj)

    def start(self, cwd: Path, session: str = SESSION, nonce: str | None = None,
              template: str = "fake") -> tuple[str, str]:
        """(envelope, its nonce) of a start of `template` in `cwd`."""
        return self.key.start(MACHINE, session, template, str(cwd), nonce)

    def prompt(self, params: dict[str, Any], start: str, seq: int, session: str = SESSION,
               nonce: str | None = None) -> dict[str, Any]:
        """`params` with the signed acp-prompt in `_meta`."""
        return self.key.prompt(params, MACHINE, session, start, seq, nonce)


def state_dir(tmp: Path) -> Path:
    """The used nonces' directory with an empty, unfenced store in it: a host that finds none fences
    itself for 660 s and refuses every word signed now (3syn's nonces.py)."""
    state = tmp / "state"
    if not (state / ENTRY).exists():
        NonceStore.create_empty(state)
    return state


def start_req(envelope: str, session: str = SESSION) -> dict[str, Any]:
    return {"op": "start", "session": session, "envelope": envelope}


async def ctl(nc: Any, req: dict[str, Any]) -> dict[str, Any]:
    reply = await nc.request(f"acpx.ctl.{MACHINE}", json.dumps(req).encode(), timeout=10)
    return json.loads(reply.data)


# -- the client -----------------------------------------------------------------------------

class Client:
    """Receives `.out` in order, acknowledges, asks for holes again, sends framed messages."""

    def __init__(self, nc: Any, session: str = SESSION, auto_ack: bool = True) -> None:
        self.nc = nc
        self.subject = f"acpx.{MACHINE}.{session}"
        self.session = session
        self.auto_ack = auto_ack
        self.out = Outgoing(time.time_ns())
        self.order = InOrder()
        self.asm = Reassembler(HOST_TO_CLIENT_MAX)
        self.inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.asked = 0
        self.next_id = 1
        self.seq = 0
        self.sub: Any = None

    async def attach(self, from_seq: int = 1) -> None:
        self.sub = await self.nc.subscribe(f"{self.subject}.out", cb=self._on_out)
        await self.resend(from_seq)

    async def resend(self, n: int) -> None:
        await self.nc.publish(f"{self.subject}.ack", json.dumps({"resend": n}).encode())

    async def reconnected(self) -> None:
        await self.resend(self.order.next)

    async def _on_out(self, msg: Any) -> None:
        h = msg.headers or {}
        if GAP in h:
            before = len(self.order.gaps)
            frames = self.order.gap(int(h[EPOCH]), *parse_gap(h[GAP]))
            if len(self.order.gaps) > before:
                self.inbox.put_nowait({"gap": list(self.order.gaps[-1])})
        else:
            frames = self.order.push(Frame.parse(h, msg.data))
        for frame in frames:
            payload = self.asm.add(frame)
            if payload is not None:
                self.inbox.put_nowait(json.loads(payload))
        if frames and self.auto_ack:
            await self.nc.publish(f"{self.subject}.ack",
                                  json.dumps({"ack": self.order.next - 1}).encode())
        missing = self.order.missing
        if missing and missing != self.asked:
            self.asked = missing
            await self.resend(missing)

    def frames(self, msg: dict[str, Any], limit: int = CLIENT_TO_HOST_MAX) -> list[Frame]:
        return self.out.split(json.dumps(msg).encode(), limit)

    async def publish(self, frame: Frame) -> None:
        await self.nc.publish(f"{self.subject}.in", frame.data, headers=frame.headers())

    async def send(self, msg: dict[str, Any]) -> None:
        for frame in self.frames(msg):
            await self.publish(frame)

    def request_msg(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        rid, self.next_id = self.next_id, self.next_id + 1
        return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}

    async def until(self, done: Callable[[dict[str, Any]], bool], timeout: float = 20,
                    poke: bool = True) -> list[dict[str, Any]]:
        """Everything received up to and including the first message `done` accepts; when
        nothing comes for a second, it asks again from the first frame it lacks."""
        got: list[dict[str, Any]] = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                msg = await asyncio.wait_for(self.inbox.get(), 1.0)
            except TimeoutError:
                if poke:
                    await self.resend(self.order.next)
                continue
            got.append(msg)
            if done(msg):
                return got
        raise AssertionError(f"timed out; got {len(got)} messages, last {str(got[-1:])[:300]}")

    async def call(self, method: str, params: dict[str, Any], timeout: float = 20) -> list[dict[str, Any]]:
        msg = self.request_msg(method, params)
        await self.send(msg)
        return await self.until(lambda m: m.get("id") == msg["id"] and "method" not in m, timeout)

    async def open_acp(self, cwd: Path) -> str:
        await self.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        got = await self.call("session/new", {"cwd": str(cwd), "mcpServers": []})
        return str(got[-1]["result"]["sessionId"])

    def prompt_msg(self, signer: Signer, text: str, start: str, acp_session: str,
                   nonce: str | None = None) -> dict[str, Any]:
        """A signed prompt under the start `start`; `seq` counts up per client."""
        self.seq += 1
        params = {"sessionId": acp_session, "prompt": [{"type": "text", "text": text}]}
        return self.request_msg("session/prompt", signer.prompt(params, start, self.seq, self.session, nonce))


def texts(msgs: list[dict[str, Any]]) -> list[str]:
    return [m["params"]["update"]["content"]["text"] for m in msgs
            if m.get("method") == "session/update"]


def group_gone(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


async def wait_group_gone(pgid: int, timeout: float = 10) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if group_gone(pgid):
            return True
        await asyncio.sleep(0.05)
    return False


# -- the host -------------------------------------------------------------------------------

@pytest.fixture
def signer(tmp_path: Path) -> Signer:
    who = Signer()
    who.write(tmp_path / "signers")
    return who


@pytest.fixture
def work(tmp_path: Path) -> Path:
    """The template `fake`'s root and the agent's cwd."""
    path = tmp_path / "work"
    path.mkdir()
    return path


@pytest.fixture
async def make_host(nats_server: NatsServer, tmp_path: Path, signer: Signer,
                    work: Path) -> AsyncIterator[Callable[..., Awaitable[Host]]]:
    """Hosts in this process, each on its own connection; closed (agents ended) at the end."""
    made: list[tuple[Host, Any]] = []

    async def make(opts: Options | None = None, roots: dict[str, str] | None = None, **kw: Any) -> Host:
        """`roots` (default: `fake` in `work`) and `kw` (`commands`, `log_dir`) go to the Host."""
        nc = await connect(nats_server.url)
        host = Host(nc, MACHINE, NonceStore(state_dir(tmp_path)), roots or {"fake": str(work)},
                    load_signers(tmp_path / "signers"), opts, **kw)
        await host.start()
        made.append((host, nc))
        return host

    try:
        yield make
    finally:
        for host, nc in made:
            await host.close()
            await nc.close()


@pytest.fixture
async def client_for(nats_server: NatsServer) -> AsyncIterator[Callable[..., Awaitable[Client]]]:
    """Clients, each on its own connection that asks again for what it lacks after a reconnect."""
    made: list[Client] = []

    async def make(session: str = SESSION, auto_ack: bool = True, attach: bool = True) -> Client:
        holder: list[Client] = []

        async def again() -> None:
            if holder:
                await holder[0].reconnected()

        client = Client(await connect(nats_server.url, again), session, auto_ack)
        holder.append(client)
        made.append(client)
        if attach:
            await client.attach()
        return client

    try:
        yield make
    finally:
        for client in made:
            if not client.nc.is_closed:
                await client.nc.close()


class HostProcess:
    """`python -m acpx.host`, killed with SIGKILL. It stays in the test's process group, so an
    outer timeout that ends the group ends it too; its agents end at end of file on stdin."""

    def __init__(self, url: str, tmp: Path, work: Path | None, state: Path | None = None,
                 extra: list[str] | None = None) -> None:
        """`work`: `--fake-root`, None for none. `state`: the used nonces' directory as it is; by
        default one with an empty store. `extra`: more switches (the `claude` template's, a NATS user's)."""
        self.url, self.tmp, self.work, self.state = url, tmp, work, state
        self.extra = extra or []
        self.proc: subprocess.Popen[bytes] | None = None

    async def start(self) -> int:
        argv = [sys.executable, "-m", "acpx.host", "--nats", self.url, "--machine", MACHINE,
                "--state-dir", str(self.state or state_dir(self.tmp)), "--signer-file", str(self.tmp / "signers"),
                *(["--fake-root", str(self.work)] if self.work else []), *self.extra]
        with (self.tmp / "host.log").open("ab") as err:
            self.proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=err,
                                         env={**os.environ, "PYTHONPATH": str(ACPX_HOME)})
        assert self.proc.stdout is not None
        line = await asyncio.wait_for(asyncio.to_thread(self.proc.stdout.readline), 20)
        assert line.startswith(b"ready"), line
        return int(line.split()[1])

    def kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
        if self.proc:
            self.proc.wait(timeout=10)
            if self.proc.stdout:
                self.proc.stdout.close()


@pytest.fixture
def host_process(nats_server: NatsServer, tmp_path: Path, signer: Signer, work: Path) -> Any:
    procs: list[HostProcess] = []

    def make(state: Path | None = None, extra: list[str] | None = None) -> HostProcess:
        procs.append(HostProcess(nats_server.url, tmp_path, work, state, extra))
        return procs[-1]

    try:
        yield make
    finally:
        for p in procs:
            p.kill()
