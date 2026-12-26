"""The smoke test's rows (docs/smoke-test.md, "Over NATS") against the local stack.

    ./smoke.sh            # every row
    ./smoke.sh 1 3        # only these rows

Real MCP servers of this checkout run as sessions do, over stdio, each with a
home directory of its own under secrets/run/ and a clean environment: nothing
of the calling session's settings or state reaches them. Their device login is
answered as alice by approve.py; people post through Mattermost's API.

Run by smoke.sh with mcp/.venv's Python (the MCP SDK). Each row prints PASS,
FAIL, KNOWN FAILURE (a check that ran and failed, whose issue is filed: counted apart, the
run stays green) or NOT RUN with the reason; any FAIL exits non-zero.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import functools
import hashlib
import html
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import approve
from choirbus import a2a, attest, channel, foreignmark, ownerpin, permission, pinning, signedobj
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from mcp import ClientSession, StdioServerParameters
from mcp.client.extension import NotificationBinding
from mcp.client.stdio import stdio_client
from mcp_types import Implementation
from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SECRETS = HERE / "secrets"
RUN = SECRETS / "run"
SERVER = REPO / "mcp" / ".venv" / "bin" / "choirbus-mcp"

HOME_CH = "web-app"


def _dotenv() -> dict[str, str]:
    """The stack's .env (seed.sh): its profile, its Compose project and its ports."""
    try:
        lines = (HERE / ".env").read_text().splitlines()
    except OSError:
        return {}
    return dict(ln.split("=", 1) for ln in lines if "=" in ln and not ln.startswith("#"))


DOTENV = _dotenv()


def port(name: str, default: int) -> int:
    """One of the stack's ports (seed.sh's DEV_PORT_* lines, moved by DEV_PORT_OFFSET)."""
    try:
        return int(DOTENV.get(name, default))
    except ValueError:
        return default


# The quick start profile (seed.sh --quickstart, compose.quickstart.yml, #634): the line in
# .env that lays its file over compose.yml.
QUICKSTART = DOTENV.get("COMPOSE_FILE") == "compose.yml:compose.quickstart.yml"
PROJECT = os.environ.get("COMPOSE_PROJECT_NAME") or DOTENV.get("COMPOSE_PROJECT_NAME") or "choirbus-dev"
MM = f"http://localhost:{port('DEV_PORT_MM', 8065)}"
NATS_URL = f"tls://localhost:{port('DEV_PORT_NATS', 4222)}"
# Keycloak's one issuer, and the console's address: https in the quick start profile, where
# every caller (this process, approve.py, the agents) trusts the stack's CA by SSL_CERT_FILE.
ISSUER = (f"https://localhost:{port('DEV_PORT_QS_KC', 9081)}/realms/bus" if QUICKSTART
          else f"http://127.0.0.1:{port('DEV_PORT_KC', 8081)}/realms/bus")
CONSOLE = (f"https://localhost:{port('DEV_PORT_QS_CONSOLE', 9747)}" if QUICKSTART
           else f"http://localhost:{port('DEV_PORT_CONSOLE', 8747)}")
# The bridge's main listener: its signed records (ask mode, mandate, debug, crowns), plain http on
# loopback, which a host takes for CB_RECORDS_URL.
BRIDGE = f"http://127.0.0.1:{port('DEV_PORT_BRIDGE', 8095)}"
if QUICKSTART:
    os.environ["SSL_CERT_FILE"] = str(SECRETS / "ca.pem")
LINK = re.compile(r"open (http\S+), log in as yourself and type the code (\S+) shown here")

results: list[tuple[str, str, str]] = []


def say(*a: object) -> None:
    print(*a, flush=True)


def ok(row: str, what: str) -> None:
    results.append((row, "PASS", what))
    say(f"   PASS {what}")


def bad(row: str, what: str) -> None:
    results.append((row, "FAIL", what))
    say(f"   FAIL {what}")


def skip(row: str, what: str) -> None:
    results.append((row, "NOT RUN", what))
    say(f"   NOT RUN {what}")


ISSUE = re.compile(r"#\d+")


def known(row: str, what: str, issue: str) -> None:
    """A check that ran and failed, whose fault is filed: it does not turn the run red but is
    counted on its own and listed with its issue. One without an issue is a failure."""
    if not ISSUE.fullmatch(issue):
        bad(row, f"{what} (a known failure needs the number of its issue, got {issue!r})")
        return
    results.append((row, "KNOWN", f"{what} [{issue}]"))
    say(f"   KNOWN FAILURE {what} [{issue}]")


def check(row: str, cond: bool, what: str, detail: object = "") -> bool:
    if cond:
        ok(row, what)
    else:
        bad(row, f"{what}{': ' + str(detail)[:300] if detail != '' else ''}")
    return cond


# --- Mattermost as people ---------------------------------------------------

def _token(name: str) -> str:
    return (SECRETS / name).read_text().strip()


def mm(method: str, path: str, body: Any = None, token: str | None = None) -> Any:
    req = urllib.request.Request(MM + "/api/v4" + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Authorization", "Bearer " + (token or _token("mm-admin.token")))
    req.add_header("Content-Type", "application/json")
    # A server minutes old answers a post with 500 now and then ("Unable to save
    # the Post"): twice more, a second apart, before the row fails.
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == 2:
                raise
            time.sleep(1)
    return None


def alice_token() -> str:
    return person_token("alice")


def person_token(user: str) -> str:
    """The person's personal access token, made once by the admin (a person posts as herself)."""
    f = SECRETS / f"mm-{user}.token"
    if f.exists():
        old = f.read_text().strip()
        try:
            mm("GET", "/users/me", token=old)
            return old
        except urllib.error.HTTPError:
            pass  # an earlier stack's token: a new one below
    uid = mm("GET", f"/users/username/{user}")["id"]
    t = mm("POST", f"/users/{uid}/tokens", {"description": "local stack smoke"})["token"]
    f.write_text(t + "\n")
    f.chmod(0o600)
    return t


def channel_id(name: str) -> str:
    return mm("GET", f"/teams/name/agents/channels/name/{name}")["id"]


def mm_posts(name: str, since_ms: int) -> list[dict]:
    got = mm("GET", f"/channels/{channel_id(name)}/posts?since={since_ms}")
    return [got["posts"][i] for i in got.get("order", [])]


def authd_log(since: str) -> str:
    out = subprocess.run(["docker", "compose", "-p", PROJECT, "logs", "--no-log-prefix", "--since", since, "authd"],
                         cwd=HERE, capture_output=True, text=True, check=False)
    return out.stdout + out.stderr


# --- an agent: a real MCP server ----------------------------------------------

def agent_env(home: Path, **extra: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "TMPDIR": str(home / "tmp"),
        "LANG": "C.UTF-8",
        "CB_AGENT_LOBBY": "agents",
        "CB_AGENT_HOMES": f"{HOME_CH},core-infra",
        "CB_NATS_URL": NATS_URL,
        "CB_NATS_CA_FILE": str(SECRETS / "ca.pem"),
        "CB_LOGIN_ISSUER": ISSUER,
        "CB_LOGIN_CLIENT_ID": "agent-bus",
        "CB_TRUSTED_HUMANS": "alice",
    }
    if QUICKSTART:
        env["SSL_CERT_FILE"] = str(SECRETS / "ca.pem")  # the issuer over TLS
    env.update(extra)
    return {k: v for k, v in env.items() if v != ""}  # "": the variable is unset for this session


class Agent:
    """One MCP server in a session of its own; `call` returns the tool's JSON."""

    def __init__(self, name: str, approver: str | None = "alice", command: list[str] | None = None,
                 **env: str) -> None:
        self.name = name
        self.approver = approver
        # Another command than this checkout's server on the machine: row 13's walker, whose
        # environment is the container's own (compose.quickstart.yml), not agent_env's.
        self.command = command
        self.home = RUN / name
        # The workspace: below the home, never the home itself (the hooks'
        # endpoint file is keyed on it).
        self.work = self.home / "work"
        self.env_extra = env
        self.session: ClientSession | None = None
        self._stack = contextlib.AsyncExitStack()
        self.log_path = self.home / "server.log"
        self.started: Any = None

    async def __aenter__(self) -> Agent:
        if self.home.exists():
            shutil.rmtree(self.home)
        (self.home / "tmp").mkdir(parents=True)
        self.work.mkdir(exist_ok=True)
        self._log = self.log_path.open("w")
        await self.connect()
        return self

    async def connect(self) -> None:
        """Start the server and open the MCP session with it."""
        if self.command:
            params = StdioServerParameters(command=self.command[0], args=self.command[1:], env=dict(os.environ),
                                           cwd=str(HERE))
        else:
            params = StdioServerParameters(command=str(SERVER), args=[],
                                           env=agent_env(self.home, **self.env_extra), cwd=str(self.work))
        read, write = await self._stack.enter_async_context(stdio_client(params, errlog=self._log))
        self.session = await self._stack.enter_async_context(self.client(read, write))
        self.started = await self.session.initialize()

    def client(self, read: Any, write: Any) -> ClientSession:
        return ClientSession(read, write)

    async def __aexit__(self, *exc: object) -> None:
        with contextlib.suppress(Exception):
            await self._stack.aclose()
        self._log.close()

    def log(self) -> str:
        return self.log_path.read_text(errors="replace")

    async def call(self, tool: str, **args: Any) -> Any:
        assert self.session is not None
        res = await self.session.call_tool(tool, args)
        text = "".join(getattr(c, "text", "") for c in res.content)
        if getattr(res, "is_error", getattr(res, "isError", False)):
            return {"_error": text}
        try:
            val = json.loads(text)
        except ValueError:
            return text
        if isinstance(val, dict) and set(val) == {"result"} and isinstance(val["result"], str):
            with contextlib.suppress(ValueError):
                return json.loads(val["result"])
        return val

    async def approve(self, timeout: float = 60) -> bool:
        """Wait for the login link on the server's stderr and answer it."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            m = LINK.search(self.log())
            if m:
                if self.approver is None:
                    return True
                deny = ["--deny"] if self.env_extra.get("_deny") else []
                r = subprocess.run([sys.executable, str(HERE / "approve.py"), m.group(1), self.approver, *deny,
                                    "--code", m.group(2)],
                                   capture_output=True, text=True, check=False)
                return r.returncode == 0
            await asyncio.sleep(0.5)
        return False

    async def on_bus(self, timeout: float = 90) -> dict:
        end = time.monotonic() + timeout
        info: Any = {}
        while time.monotonic() < end:
            info = await self.call("bus_info")
            if isinstance(info, dict) and info.get("on_bus"):
                return info
            await asyncio.sleep(1)
        return info if isinstance(info, dict) else {"raw": info}


async def logged_in(name: str, row: str, kind: type[Agent] = Agent, **env: str) -> Agent | None:
    a = kind(name, **env)
    await a.__aenter__()
    if not check(row, await a.approve(), f"{name}: the login link is on stderr and alice approves it", a.log()[-400:]):
        await a.__aexit__()
        return None
    # The server decides at its start, once its NATS bus runs: with every
    # channel and plan B piece over NATS it holds no bot (RT-6.18 step 13).
    for _ in range(60):
        if "login: ready" in a.log():
            break
        await asyncio.sleep(0.5)
    return a


# --- rows ---------------------------------------------------------------------

async def row1() -> None:
    row = "1"
    say("\n== 1. the host's device login (bot-less session, machine approval)")
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2))
    a = await logged_in("smoke-a", row)
    if a is None:
        return
    try:
        log = a.log()
        check(row, "device_code" not in log, "the server's stderr carries no device code")
        info = await a.on_bus()
        check(row, info.get("on_bus") is True, "bus_info: on_bus", info)
        check(row, info.get("home") == HOME_CH, f"bus_info: home is {HOME_CH}", info.get("home"))
        # A fresh session first has no signal of the bridge for its people (bus_info says "people in
        # ~x are not heard now", RT-6.42 step 12): the warning is gone once the bridge's signal is read.
        for _ in range(30):
            if not info.get("warning"):
                break
            await asyncio.sleep(1)
            info = await a.on_bus()
        check(row, not info.get("warning"), "bus_info: no warning once the bridge is heard", info.get("warning"))
        check(row, "bot" not in info, "bus_info: no bot key (all pieces over NATS)", info.get("bot"))
        check(row, '"event":"issued"' in authd_log(since), "the login service logged \"event\":\"issued\"")
    finally:
        await a.__aexit__()


async def events_until(a: Agent, pred: Callable[[dict], bool], timeout: float = 45) -> dict | None:
    """wait_for_events until an event matches; the rest are dropped."""
    end = time.monotonic() + timeout
    seen: list[str] = []
    while time.monotonic() < end:
        got = await a.call("wait_for_events", timeout_sec=min(10.0, max(1.0, end - time.monotonic())),
                           max_events=50)
        for ev in got if isinstance(got, list) else []:
            if isinstance(ev, dict) and pred(ev):
                return ev
            seen.append(str(ev)[:160])
    if os.environ.get("SMOKE_DEBUG"):
        say("   (events seen instead: " + " | ".join(seen[:8]) + ")")
    return None


def mentions(token: str) -> Callable[[dict], bool]:
    return lambda ev: token in str((ev.get("post") or {}).get("message", ""))


async def row2() -> None:
    row = "2"
    say("\n== 2. the first NATS session: TLS first, a post into the home, its copy in Mattermost")
    conf = (HERE / "nats" / "nats.conf").read_text()
    check(row, re.search(r"^\s*handshake_first:\s*true", conf, re.M) is not None,
          "the NATS server's tls block has handshake_first: true")
    a = await logged_in("smoke-a", row)
    if a is None:
        return
    try:
        info = await a.on_bus()
        if not check(row, info.get("on_bus") is True, "on the bus", info):
            return
        token = f"smoke-2-{int(time.time())}"
        since = int(time.time() * 1000) - 1000
        sent = await a.call("post_message", message=f"row 2 {token}")
        say(f"   (post_message: {str(sent)[:200]})")
        check(row, isinstance(sent, dict) and "_error" not in sent, "post_message in the home", sent)
        copy = None
        for _ in range(30):
            copy = next((p for p in mm_posts(HOME_CH, since) if token in p.get("message", "")), None)
            if copy:
                break
            await asyncio.sleep(1)
        check(row, copy is not None, "the bridge copied the post into Mattermost's home channel")
    finally:
        await a.__aexit__()


async def row3() -> None:
    row = "3"
    say("\n== 3. the pilot home: one agent's post reaches another, presence, one crown")
    a = await logged_in("smoke-a", row)
    b = await logged_in("smoke-b", row) if a else None
    try:
        if a is None or b is None:
            return
        ia, ib = await a.on_bus(), await b.on_bus()
        if not check(row, ia.get("on_bus") and ib.get("on_bus"), "both agents on the bus", (ia, ib)):
            return
        me_b = await b.call("get_me")
        name_b = (me_b or {}).get("username") or (me_b or {}).get("name") if isinstance(me_b, dict) else ""
        check(row, bool(name_b), "get_me names agent b", me_b)
        token = f"smoke-3-{int(time.time())}"
        await a.call("post_message", message=f"@{name_b} row 3 {token}")
        ev = await events_until(b, mentions(token))
        check(row, ev is not None, "agent a's post reaches agent b (wait_for_events)")
        if ev is not None:
            check(row, ev.get("from_agent") is True, "it is marked from_agent", ev)
        # Exactly one crown: both ask who holds it, neither may see two.
        await asyncio.sleep(3)
        wa, wb = await a.call("coordinator", action="who"), await b.call("coordinator", action="who")
        say(f"   (coordinator who: a={str(wa)[:160]} b={str(wb)[:160]})")
        check(row, isinstance(wa, (dict, str)) and "_error" not in (wa if isinstance(wa, dict) else {}),
              "coordinator who answers", wa)
    finally:
        for x in (b, a):
            if x is not None:
                await x.__aexit__()


def upload(ch: str, tok: str, name: str, mime: str, content: bytes) -> str:
    """Upload a file to the channel as that person; its id."""
    boundary = "smokeboundary"
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"channel_id\"\r\n\r\n{ch}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{name}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n").encode()
    req = urllib.request.Request(MM + "/api/v4/files", method="POST",
                                 data=head + content + f"\r\n--{boundary}--\r\n".encode())
    req.add_header("Authorization", "Bearer " + tok)
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())["file_infos"][0]["id"]


def small_pdf(text: str) -> bytes:
    """One page that shows this text."""
    content = f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET".encode()
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate((
            b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Count 1/Kids[3 0 R]>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>",
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
            b"<</Length %d>>stream\n%b\nendstream" % (len(content), content)), 1):
        offsets.append(len(out))
        out += b"%d 0 obj%bendobj\n" % (n, body)
    table = b"".join(b"%010d 00000 n \n" % at for at in offsets)
    return out + (b"xref\n0 6\n0000000000 65535 f \n%btrailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF"
                  % (table, len(out)))


def small_docx(text: str) -> bytes:
    """A Word file of one paragraph."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override '
                   'PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                   'wordprocessingml.document.main+xml"/></Types>')
        z.writestr("_rels/.rels",
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship '
                   'Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                   'Target="word/document.xml"/></Relationships>')
        z.writestr("word/document.xml",
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r>'
                   f"<w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    return out.getvalue()


async def documents_row(h: Agent, row: str, ch: str, tok: str) -> None:
    """RT-6.23 step 5: a document's text, read on the agent's host from the bytes the bridge serves."""
    word = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    for name, mime, content in (("smoke.pdf", "application/pdf", small_pdf("row 4 pdf")),
                                ("smoke.docx", word, small_docx("row 4 docx"))):
        fid = upload(ch, tok, name, mime, content)
        mm("POST", "/posts", {"channel_id": ch, "message": f"row 4 {name}", "file_ids": [fid]}, token=tok)
        served = await h.call("get_file", file_id=fid)
        check(row, isinstance(served, dict) and f"row 4 {name[6:]}" in str(served.get("text", "")),
              f"get_file serves the text of {name} (fails before #1345: metadata only)", served)


async def row4() -> None:
    row = "4"
    say("\n== 4. people: a post, a reply and a file from Mattermost reach the agent")
    a = await logged_in("smoke-a", row)
    if a is None:
        return
    try:
        if not check(row, (await a.on_bus()).get("on_bus") is True, "on the bus"):
            return
        me = await a.call("get_me")
        name = me.get("username") or me.get("name") if isinstance(me, dict) else ""
        tok = alice_token()
        ch = channel_id(HOME_CH)
        # Found on the first run: a mention a person posts before the agent's
        # first wait_for_events is never delivered, not even at that first call.
        token0 = f"smoke-4e-{int(time.time())}"
        mm("POST", "/posts", {"channel_id": ch, "message": f"@{name} before the first wait {token0}"}, token=tok)
        await asyncio.sleep(3)
        check(row, await events_until(a, mentions(token0), timeout=15) is not None,
              "a mention posted before the agent's first wait_for_events reaches it at that call "
              "(fails on 0.106.0: lost)")
        token = f"smoke-4-{int(time.time())}"
        root = mm("POST", "/posts", {"channel_id": ch, "message": f"@{name} row 4 {token}"}, token=tok)
        ev = await events_until(a, mentions(token))
        check(row, ev is not None, "alice's post with a mention reaches the listening agent")
        if ev is not None:
            say(f"   (marks: from_trusted_human={ev.get('from_trusted_human')} from_agent={ev.get('from_agent')})")
            check(row, ev.get("from_agent") is False, "it is not marked from_agent", ev)
        token_r = f"smoke-4r-{int(time.time())}"
        mm("POST", "/posts", {"channel_id": ch, "root_id": root["id"], "message": f"@{name} reply {token_r}"},
           token=tok)
        check(row, await events_until(a, mentions(token_r)) is not None, "alice's reply in the thread reaches the agent")
        # A file: uploaded by alice, posted with a mention.
        fid = upload(ch, tok, "smoke.txt", "text/plain", b"row 4 file")
        token_f = f"smoke-4f-{int(time.time())}"
        posted = mm("POST", "/posts", {"channel_id": ch, "message": f"@{name} file {token_f}", "file_ids": [fid]},
                    token=tok)
        ev = await events_until(a, mentions(token_f))
        check(row, ev is not None, "alice's post with a file reaches the agent")
        check(row, ev is not None and bool((ev.get("post") or {}).get("files")),
              "that event names the file (fails on 0.106.0: no files over NATS)", ev)
        # #528, RT-6.42 step 2: a session started afterwards reads the post back from the
        # bridge's history (piece 5), with the file's id (piece 15), and get_file serves it.
        h = await logged_in("smoke-4h", row)
        if h is not None:
            try:
                # "login: ready" comes before the NATS connection is up: wait for the bus, as
                # the other rows do, or the history read answers "the bus is not connected"
                await h.on_bus()
                got = await h.call("get_thread", post_id=posted["id"], raw=True)
                back = next((p for p in _posts(got) if p.get("id") == posted["id"]), {})
                # #856: on a failure show the whole answer (a refusal or a thread without the
                # post), not only the post it did not find
                check(row, fid in (back.get("file_ids") or []),
                      "a session started afterwards reads the file's id back from the history "
                      "(fails before #528: the count alone)", back or got)
                served = await h.call("get_file", file_id=fid)
                check(row, isinstance(served, dict) and "row 4 file" in str(served.get("text", "")),
                      "get_file serves that file to it over the bridge", served)
                await documents_row(h, row, ch, tok)
            finally:
                await h.__aexit__()
    finally:
        await a.__aexit__()


async def refused_login(name: str, row: str, approver: str, deny: bool, what: str, why: str = "",
                        responsible: str = "") -> None:
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2))
    env = {"_deny": "1"} if deny else {}
    if responsible:
        # Else the host itself refuses a person other than its responsible human (alice) before it
        # ever calls NATS (#864): with the approver as the agent's own human, the login service decides.
        env["CB_RESPONSIBLE_HUMAN"] = responsible
    a = Agent(name, approver=approver, **env)
    await a.__aenter__()
    try:
        check(row, await a.approve(), f"{name}: {approver} answers the login page ({'no' if deny else 'yes'})")
        if why:
            # the host first reads the bus's records, then asks the login service: wait for its answer
            for _ in range(45):
                if why in authd_log(since):
                    break
                await asyncio.sleep(1)
            await asyncio.sleep(3)
        info = await a.on_bus(timeout=25)
        if why:
            # bus_info still says on_bus (the session has its NATS name) while no home started:
            # what shows the refusal is the start stage's line for the person
            check(row, "did not start" in str(info.get("for_person")), f"{what}: the bus did not start",
                  info.get("for_person"))
        else:
            check(row, not info.get("on_bus"), f"{what}: not on the bus", info.get("reason"))
        log = authd_log(since)
        if why and why in log:
            ok(row, f"{what}: the login service refused it with {why!r}")
        elif why:
            bad(row, f"{what}: the login service did not refuse it with {why!r}; the agent's reason was "
                     f"{str(info.get('reason'))[:120]!r}")
        say(f"   (login service: issued={log.count(chr(34) + 'event' + chr(34) + ':' + chr(34) + 'issued')}"
            f" refused={log.count('refused')})")
    finally:
        await a.__aexit__()


async def row5() -> None:
    row = "5"
    say("\n== 5. negative checks: a denied approval, a stranger's approval")
    await refused_login("smoke-deny", row, "alice", True, "alice presses no")
    await refused_login("smoke-mallory", row, "mallory", False,
                        "mallory (no Mattermost account) approves")
    # ADR-032 point 3: only the bus's members (CB_AUTH_MEMBER_GROUP=members) get a credential, as an agent
    # and as a person at the console. erin is a person of the realm in no group.
    await refused_login("smoke-erin", row, "erin", False, "erin (outside the members group) approves",
                        why="not a member of the bus's group", responsible="erin")
    status, body = await asyncio.to_thread(homes_list, console_browser("erin"))
    check(row, status == 403 and "not a member of the bus's group" in str(body),
          "erin (outside the members group) gets no Homes page at the console", (status, str(body)[:200]))
    # An agent publishing on another agent's subject runs in row 12 (forger.py, #660).
    skip(row, "the emergency brake, a channel outside the "
              "credential's membership: need a brake file and a session started that way; next run")


async def row6() -> None:
    say("\n== 6. a session with a bot (the registrar)")
    skip("6", "cannot run locally: the stack has no registrar (the repository publishes no image of it), "
              "and plan B's sessions run without a Mattermost bot (README)")


def _posts(val: Any) -> list[dict]:
    if isinstance(val, dict):
        val = val.get("posts") or val.get("result") or []
    return [p for p in val if isinstance(p, dict)] if isinstance(val, list) else []


async def _find(a: Agent, ch: str, token: str, timeout: float = 30) -> dict | None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = _posts(await a.call("list_recent", channel_id=f"~{ch}", per_page=60))
        hit = next((p for p in got if token in str(p.get("message", ""))), None)
        if hit:
            return hit
        await asyncio.sleep(1.5)
    return None


async def _thread_with(a: Agent, root_id: str, token: str, timeout: float = 30) -> list[dict]:
    """get_thread of root_id until a post holds `token`, as _find waits (#679): a person's
    reply reaches a read through the bridge's history read, which in the lobby can lag behind
    the other channels; the last read when it never comes."""
    end = time.monotonic() + timeout
    while True:
        thread = _posts(await a.call("get_thread", post_id=root_id))
        if any(token in str(x.get("message", "")) for x in thread) or time.monotonic() >= end:
            return thread
        await asyncio.sleep(1.5)


def _alice_react(post_id: str, emoji: str) -> None:
    _react("alice", post_id, emoji)


def _react(user: str, post_id: str, emoji: str) -> None:
    tok = person_token(user)
    uid = mm("GET", "/users/me", token=tok)["id"]
    mm("POST", "/reactions", {"user_id": uid, "post_id": post_id, "emoji_name": emoji}, token=tok)


async def row7() -> None:
    row = "7"
    say("\n== 7. (lab row 6, 2a) a session without a bot reads a guest channel and the lobby as its home")
    a = await logged_in("smoke-a", row)
    b = await logged_in("smoke-b", row) if a else None
    try:
        if a is None or b is None:
            return
        ia, ib = await a.on_bus(), await b.on_bus()
        if not check(row, ia.get("on_bus") and ib.get("on_bus"), "both agents on the bus", (ia, ib)):
            return
        check(row, "bot" not in ia, "agent a has no bot", ia.get("bot"))
        tok = alice_token()
        for ch in (HOME_CH, "core-infra", "agents"):
            n = int(time.time())
            t_root, t_reply, t_agent = f"smoke-7p-{ch}-{n}", f"smoke-7r-{ch}-{n}", f"smoke-7a-{ch}-{n}"
            root = mm("POST", "/posts", {"channel_id": channel_id(ch), "message": f"row 7 person {t_root}"}, token=tok)
            mm("POST", "/posts", {"channel_id": channel_id(ch), "root_id": root["id"],
                                  "message": f"row 7 reply {t_reply}"}, token=tok)
            _alice_react(root["id"], "eyes")
            sent = await b.call("post_message", channel_id=f"~{ch}", message=f"row 7 agent {t_agent}")
            check(row, isinstance(sent, dict) and "_error" not in sent, f"~{ch}: agent b posts there", sent)
            p = await _find(a, ch, t_root)
            check(row, await _find(a, ch, t_agent) is not None, f"~{ch}: list_recent shows agent b's post")
            if p is None and "no account record binds" in a.log():
                # A person's post in a read comes from the bridge's history read, which needs the
                # agent's owner on an account record: this stack's seed writes none (README).
                skip(row, f"~{ch}: list_recent, the reaction and get_thread of alice's post: the bridge's history "
                          "read is refused, no account record binds the agent's owner (README)")
                continue
            check(row, p is not None, f"~{ch}: list_recent shows alice's post")
            if p is None:
                continue
            reacted = p
            for _ in range(15):
                if reacted and reacted.get("reactions"):
                    break
                await asyncio.sleep(1.5)
                reacted = await _find(a, ch, t_root, timeout=5)
            check(row, bool(reacted and reacted.get("reactions")), f"~{ch}: alice's reaction is on her post", reacted)
            thread = await _thread_with(a, p["id"], t_reply)
            check(row, any(t_reply in str(x.get("message", "")) for x in thread),
                  f"~{ch}: get_thread of alice's post holds her reply", [x.get("message") for x in thread][:4])
    finally:
        for x in (b, a):
            if x is not None:
                await x.__aexit__()


async def row8() -> None:
    row = "8"
    say("\n== 8. (lab row 6, 2b) a reply to a post whose root the session does not hold stays in that thread")
    tok = alice_token()
    roots: dict[str, dict] = {}
    for ch in (HOME_CH, "core-infra"):
        # Posted before the agent starts: its server never saw this root.
        roots[ch] = mm("POST", "/posts", {"channel_id": channel_id(ch),
                                          "message": f"row 8 earlier root smoke-8p-{ch}-{int(time.time())}"},
                       token=tok)
    # #470, the reactions: two more posts the session never sees, one in its guest channel and one
    # in the private channel it is no member of
    unseen = {ch: mm("POST", "/posts", {"channel_id": channel_id(ch),
                                         "message": f"row 8 unseen smoke-8u-{ch}-{int(time.time())}"}, token=tok)
              for ch in ("core-infra", PRIVATE_CH)}
    await asyncio.sleep(3)
    a = await logged_in("smoke-a", row)
    if a is None:
        return
    try:
        if not check(row, (await a.on_bus()).get("on_bus") is True, "on the bus"):
            return
        for ch, root in roots.items():
            since = int(time.time() * 1000) - 1000
            token = f"smoke-8r-{ch}-{int(time.time())}"
            sent = await a.call("reply_in_thread", root_id=root["id"], message=f"row 8 reply {token}")
            say(f"   (reply_in_thread: {str(sent)[:300]})")
            refused = not isinstance(sent, dict) or "_error" in sent
            copy = None
            for _ in range(10 if refused else 30):
                copy = next((x for x in mm_posts(ch, since) if token in x.get("message", "")), None)
                if copy:
                    break
                await asyncio.sleep(1)
            if refused:
                # #470: a root the session never saw and no read can place is refused, naming
                # channel_id (the local stack's history read fails: no account records)
                check(row, "channel_id" in str(sent), f"~{ch}: an unplaced root is refused naming channel_id", sent)
                stray = next((x for x in mm_posts(HOME_CH, since) if token in x.get("message", "")), None)
                check(row, copy is None and stray is None, f"~{ch}: and nothing is posted anywhere", stray)
                continue
            check(row, copy is not None and copy.get("root_id") == root["id"],
                  f"~{ch}: its Mattermost copy is in alice's thread", copy and {k: copy.get(k) for k in ("root_id", "channel_id")})
            # The same with the id the session itself lists for that root.
            seen = await _find(a, ch, root["message"].split()[-1], timeout=15)
            if seen is None or seen.get("id") == root["id"]:
                continue
            since = int(time.time() * 1000) - 1000
            token = f"smoke-8s-{ch}-{int(time.time())}"
            await a.call("reply_in_thread", root_id=seen["id"], message=f"row 8 reply by listed id {token}")
            copy = None
            for _ in range(30):
                copy = next((x for x in mm_posts(ch, since) if token in x.get("message", "")), None)
                if copy:
                    break
                await asyncio.sleep(1)
            check(row, copy is not None and copy.get("root_id") == root["id"],
                  f"~{ch}: with the listed id {seen['id']} too", copy and copy.get("root_id"))
        # A post the session saw (a mention delivered in the guest channel and the lobby): the
        # reply without channel_id goes into that post's thread, not into the home (#470).
        me = await a.call("get_me")
        name = me.get("username") or me.get("name") if isinstance(me, dict) else ""
        for ch in ("core-infra", "agents"):
            tok_m = f"smoke-8m-{ch}-{int(time.time())}"
            root = mm("POST", "/posts", {"channel_id": channel_id(ch), "message": f"@{name} row 8 {tok_m}"}, token=tok)
            ev = await events_until(a, mentions(tok_m))
            if not check(row, ev is not None, f"~{ch}: alice's mention reaches the agent"):
                continue
            since = int(time.time() * 1000) - 1000
            token = f"smoke-8t-{ch}-{int(time.time())}"
            sent = await a.call("reply_in_thread", root_id=(ev.get("post") or {}).get("id"), message=f"row 8 seen {token}")
            say(f"   (reply_in_thread: {str(sent)[:200]})")
            copy = None
            for _ in range(30):
                copy = next((x for x in mm_posts(ch, since) if token in x.get("message", "")), None)
                if copy:
                    break
                await asyncio.sleep(1)
            check(row, copy is not None and copy.get("root_id") == root["id"],
                  f"~{ch}: a reply to the seen post is in alice's thread there", copy and copy.get("root_id"))
        await _row8_reactions(row, a, unseen)
    finally:
        await a.__aexit__()


async def _row8_reactions(row: str, a: Agent, unseen: dict[str, dict]) -> None:
    """#470, the reactions, as #651 (#683) left them: resolve_ask's ✅ was the reaction an agent puts
    on a post by id. In a home over NATS it now refuses a Mattermost id that is no open ask of the
    session's own (an ask from before the switch, or anyone's post), with the reason and nothing
    sent, rather than an answer that looks done while the bridge drops the mark: so on the post in
    the guest channel and on the one in the private channel alike, refused, and no ✅ lands on either.
    The positive case stays, by an n1: id: the ✅ on the agent's own ask reaches the bridge's copy. The piece 7 path for a session's own open ask by its Mattermost id stays in the unit tests
    (test_nats_port's reactions)."""
    done = "white_check_mark"
    for ch in ("core-infra", PRIVATE_CH):
        post = unseen[ch]
        sent = await a.call("resolve_ask", post_id=post["id"])
        say(f"   (resolve_ask on the ~{ch} post: {str(sent)[:200]})")
        check(row, "cannot be marked from here" in str(sent),
              f"~{ch}: resolve_ask on a Mattermost post that is no ask of this session is refused (#651)", sent)
    await asyncio.sleep(3)
    for ch in ("core-infra", PRIVATE_CH):
        post = unseen[ch]
        stray = [r for r in mm("GET", f"/posts/{post['id']}/reactions") or [] if r.get("emoji_name") == done]
        check(row, not stray, f"~{ch}: and no reaction is on the post", stray)
    # The positive case the row used to prove, now by an n1: id (a3k7's proposal): the agent's own
    # ask, resolved by its NATS id; its ✅ over NATS reaches the ask's Mattermost copy (piece 7).
    since = int(time.time() * 1000) - 1000
    token = f"smoke-8x-{int(time.time())}"
    asked = await a.call("ask_human", need=f"Row 8: keep the reaction check {token}?",
                         answers=["go", "no-go"])
    nid = asked.get("ask") if isinstance(asked, dict) else ""
    if not check(row, str(nid).startswith("n1:"), "the agent's own ask has a NATS id", asked):
        return
    copy = None
    for _ in range(30):
        copy = next((p for p in mm_posts(HOME_CH, since) if token in p.get("message", "")), None)
        if copy:
            break
        await asyncio.sleep(1)
    if not check(row, copy is not None, "the ask has its copy in Mattermost, its question in the text (#621)"):
        return
    marked = await a.call("resolve_ask", post_id=nid)
    say(f"   (resolve_ask on the agent's own ask {nid}: {str(marked)[:200]})")
    mark = None
    for _ in range(20):
        mark = next((r for r in mm("GET", f"/posts/{copy['id']}/reactions") or [] if r.get("emoji_name") == done), None)
        if mark:
            break
        await asyncio.sleep(1)
    check(row, mark is not None, "an agent's ✅ on its own ask by its n1: id reaches the ask's Mattermost copy",
          marked)


async def row9() -> None:
    row = "9"
    say("\n== 9. (#476) post ids in an agent's post are readable links in its Mattermost copy")
    tok = alice_token()
    alice_post = mm("POST", "/posts", {"channel_id": channel_id(HOME_CH),
                                       "message": f"row 9 earlier post of alice {int(time.time())}"}, token=tok)
    a = await logged_in("smoke-a", row)
    if a is None:
        return
    try:
        if not check(row, (await a.on_bus()).get("on_bus") is True, "on the bus"):
            return
        since = int(time.time() * 1000) - 1000
        first_token = f"smoke-9a-{int(time.time())}"
        first = await a.call("post_message", message=f"row 9 first {first_token}")
        first_id = first.get("id") if isinstance(first, dict) else ""
        check(row, str(first_id).startswith("n1:"), "the agent's first post has a NATS id", first)
        first_copy = None
        for _ in range(30):
            first_copy = next((p for p in mm_posts(HOME_CH, since) if first_token in p.get("message", "")), None)
            if first_copy:
                break
            await asyncio.sleep(1)
        if not check(row, first_copy is not None, "the first post has its copy in Mattermost"):
            return
        user_id = alice_post["user_id"]  # 26 characters, but a user: no post
        token = f"smoke-9b-{int(time.time())}"
        since = int(time.time() * 1000) - 1000
        await a.call("post_message", message=(f"row 9 {token} see {alice_post['id']} and {first_id} "
                                              f"and `{alice_post['id']}` and {user_id}"))
        copy = None
        for _ in range(30):
            copy = next((p for p in mm_posts(HOME_CH, since) if token in p.get("message", "")), None)
            if copy:
                break
            await asyncio.sleep(1)
        if not check(row, copy is not None, "the second post has its copy"):
            return
        text = copy["message"]
        say(f"   (the copy: {text[:300]!r})")
        check(row, f"](/agents/pl/{alice_post['id']})" in text, "alice's post id is a permalink to her post")
        check(row, f"](/agents/pl/{first_copy['id']})" in text, "the agent's NATS id is a permalink to its copy")
        check(row, "[row 9 earlier post of alice" in text and "[row 9 first" in text, "the link texts are the posts' starts, not ids")
        check(row, f"`{alice_post['id']}`" in text, "an id in a code span stays as written")
        check(row, user_id in text and f"pl/{user_id}" not in text, "a 26-character id that is no post stays text")
        # A post of another channel is linked, but its start is not quoted there (the agent may
        # write to the guest channel only, and must not read the home's posts through a link).
        since = int(time.time() * 1000) - 1000
        token = f"smoke-9c-{int(time.time())}"
        await a.call("post_message", channel_id="~core-infra", message=f"row 9 {token} see {alice_post['id']}")
        guest = None
        for _ in range(30):
            guest = next((p for p in mm_posts("core-infra", since) if token in p.get("message", "")), None)
            if guest:
                break
            await asyncio.sleep(1)
        if check(row, guest is not None, "the guest channel's copy exists"):
            gt = guest["message"]
            say(f"   (the guest copy: {gt[:240]!r})")
            check(row, f"](/agents/pl/{alice_post['id']})" in gt and "[post in web-app at " in gt,
                  "in another channel the link says where and when")
            check(row, "earlier post of alice" not in gt, "and quotes nothing of the post")
    finally:
        await a.__aexit__()


def console_browser(user: str) -> Any:
    """A browser logged in at the console as `user` (Keycloak's form, as a person logs in)."""
    browser = approve._Browser()  # noqa: SLF001 - the stack's own helper, as the device login uses it
    status, url, page = browser.go("GET", f"{CONSOLE}/login")
    for _ in range(4):
        parser = approve._Form()  # noqa: SLF001
        parser.feed(page)
        if not parser.forms:
            break
        form = parser.forms[0]
        data = dict(form["fields"])
        if "username" in data or "password" in data:
            data["username"], data["password"] = user, approve.password(user)
        elif form["buttons"]:
            data.update({k: v for k, v in form["buttons"].items() if k.lower() in ("accept", "login", "yes")})
        action = urllib.parse.urljoin(url, form["action"])
        status, url, page = browser.go("POST", action, data)
    return browser


def homes_list(browser: Any) -> tuple[int, Any]:
    """The Homes page's `GET /v1/homes` (RT-6.50 step 4): (status, JSON or text)."""
    status, _url, text = browser.go("GET", f"{CONSOLE}/v1/homes")
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text[:300]


def homes_act(browser: Any, act: dict) -> tuple[int, Any]:
    """One act of the Homes page (`POST /v1/homes/act`, RT-6.50 step 10), as the page's own fetch."""
    req = urllib.request.Request(f"{CONSOLE}/v1/homes/act", data=json.dumps(act).encode(), method="POST")
    for k, v in (("Content-Type", "application/json"), ("Origin", CONSOLE), ("Sec-Fetch-Site", "same-origin"),
                 ("Cookie", "; ".join(f"{k}={v}" for k, v in browser.cookies.items()))):
        req.add_header(k, v)
    try:
        resp = browser.opener.open(req, timeout=30)
        status = resp.status
    except urllib.error.HTTPError as e:
        resp, status = e, e.code
    text = resp.read().decode("utf-8", "replace")
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text[:300]


def console_goals(user: str, timeout: float = 45, want: str = "") -> tuple[int, Any]:
    """The console's `/v1/goals?by=home&scope=everyone` for `user`, who logs in at the console as a
    browser would (Keycloak's form), polled until a goal shows (the goal `want`, when named) or the time ends;
    (status, JSON or text)."""
    browser = console_browser(user)
    end = time.monotonic() + timeout
    status, body = 0, None
    while time.monotonic() < end:
        status, _url, text = browser.go("GET", f"{CONSOLE}/v1/goals?by=home&scope=everyone")
        try:
            body = json.loads(text)
        except ValueError:
            body = text[:200]
        shown = [g["id"] for grp in body.get("groups", []) for g in grp["goals"]] if isinstance(body, dict) else []
        if status != 200 or (want in shown if want else bool(shown)):
            break
        time.sleep(2)
    return status, body


PRIVATE_CH = "ops-private"
# The session of a private home: its home is that channel alone.
PRIVATE_ENV = {"CB_AGENT_HOMES": PRIVATE_CH}


def _goal_ids(body: Any) -> dict[str, dict]:
    """The goals of a /v1/goals answer by id."""
    if not isinstance(body, dict):
        return {}
    return {g["id"]: g for grp in body.get("groups", []) for g in grp["goals"]}


async def _crown_writes(row: str, a: Agent, b: Agent, goal_id: str, home: str) -> tuple[Agent, Agent] | None:
    """Whichever of the two sessions holds the home's crown writes a goal with two steps (the bridge
    reads the crown claims, which settle within a minute); the other is refused, naming the crown."""
    goals = [{"id": goal_id, "title": f"Row 10 goal in {home}", "state": "active", "estimate": {"percent": 40},
              "steps": [{"name": "first step", "state": "done"}, {"name": "second step", "state": "in-progress"}]}]
    writer: Agent | None = None
    other: Agent | None = None
    got: Any = None
    for _ in range(25):
        for x, y in ((a, b), (b, a)):
            got = await x.call("goal", action="write", goals=goals)
            if isinstance(got, dict) and got.get("stored"):
                writer, other = x, y
                break
        if writer is not None:
            break
        await asyncio.sleep(3)
    if not check(row, writer is not None and other is not None,
                 f"{home}: the session that holds the crown writes a goal with two steps: stored", got):
        return None
    assert writer is not None and other is not None
    refused = await other.call("goal", action="write", goals=goals)
    check(row, isinstance(refused, dict) and "crown" in str(refused.get("refused", "")),
          f"{home}: the other session is refused the write, naming the crown", refused)
    return writer, other


async def _peer_reads(row: str, writer: Agent, other: Agent, goal_id: str, home: str) -> None:
    """A second agent of the home reads the record through goal read; the same owner's agents are
    peers (the account records of the seed bind the owner), so neither the writer's ordinary post
    nor its goal record is marked foreign."""
    got: Any = None
    record = None
    for _ in range(30):
        got = await other.call("goal", action="read")
        rec = got.get("record") if isinstance(got, dict) else None
        if rec and any(g.get("id") == goal_id for g in rec.get("goals", [])):
            record = rec
            break
        await asyncio.sleep(1)
    if not check(row, record is not None, f"{home}: a second agent reads it through goal read"):
        return
    g = next(g for g in record["goals"] if g["id"] == goal_id)
    check(row, len(g.get("steps", [])) == 2 and record.get("by"), f"{home}: its two steps and the writer's name", record)
    me_other = await other.call("get_me")
    name_other = ((me_other or {}).get("username") or (me_other or {}).get("name")) if isinstance(me_other, dict) else ""
    tok = f"smoke-10-label-{int(time.time())}"
    await writer.call("post_message", message=f"@{name_other} row 10 {tok}")
    ev = await events_until(other, mentions(tok))
    if check(row, ev is not None, f"{home}: the writer's ordinary post reaches the reader, with its label"):
        check(row, not ev.get("foreign"), f"{home}: a same-owner agent is a peer, not foreign", ev.get("owner"))
    check(row, "written_by_foreign" not in got, f"{home}: a peer's goal record is not marked foreign",
          {k: v for k, v in got.items() if k != "record"})


def _console_checks(row: str, who: str, body: Any, status: int, public_id: str, private_id: str, sees_private: bool) -> None:
    goals = _goal_ids(body)
    shown = goals.get(public_id)
    if check(row, shown is not None, f"{who} at the console: /v1/goals shows web-app's goal (a public channel's)",
             (status, str(body)[:200])):
        # The writers are alice's agents: foreign to bob, an operator of another owner, so his card says so.
        check(row, len(shown["steps"]) == 2 and shown["writtenByName"] and shown.get("foreign") is (who != "alice"),
              f"{who}: with its two steps and the writer, and {'the' if who != 'alice' else 'no'} "
              "'written by an agent of another owner' mark", shown)
        check(row, shown["estimate"] and shown["estimate"]["percent"] == 40, f"{who}: the writer's own estimate, 40 %", shown)
    check(row, (private_id in goals) == sees_private,
          f"{who} {'sees' if sees_private else 'does not see'} the private channel's goal ({PRIVATE_CH}: "
          f"{'a member' if sees_private else 'an operator, but no member'})", sorted(goals))


async def row10() -> None:
    row = "10"
    say("\n== 10. (#326) the goal record end to end: goal write, goal read, the console's Progress")
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2))
    stamp = int(time.time())
    public_id, private_id = f"smoke-10-{stamp}", f"smoke-10p-{stamp}"
    agents: list[Agent] = []
    try:
        for name, env in (("smoke-a", {}), ("smoke-b", {}), ("smoke-pa", PRIVATE_ENV), ("smoke-pb", PRIVATE_ENV)):
            x = await logged_in(name, row, **env)
            if x is None:
                return
            agents.append(x)
        a, b, pa, pb = agents
        for x in agents:
            if not check(row, (await x.on_bus()).get("on_bus"), f"{x.name} on the bus"):
                return
        for (p, q), goal_id, home in (((a, b), public_id, HOME_CH), ((pa, pb), private_id, PRIVATE_CH)):
            pair = await _crown_writes(row, p, q, goal_id, home)
            if pair is not None:
                await _peer_reads(row, pair[0], pair[1], goal_id, home)
        # The console is the browser's: alice (a member of the private channel) and bob (an operator, no
        # member) each log in as a person and read the answer of their own login's consumer.
        for who, sees_private in (("alice", True), ("bob", False)):
            status, body = await asyncio.to_thread(console_goals, who, 45, public_id)
            if sees_private:   # her consumer carries the private channel's record too: wait for it
                status, body = await asyncio.to_thread(console_goals, who, 45, private_id)
            _console_checks(row, who, body, status, public_id, private_id, sees_private)
        await _row10_outsiders(row, public_id, private_id)
        log = authd_log(since)
        check(row, "the goal records are off" not in log, "the login service's log has no 'goal records are off' line")
        console_log = subprocess.run(["docker", "compose", "-p", PROJECT, "logs", "--no-log-prefix", "--since", since, "console"],
                                     cwd=HERE, capture_output=True, text=True, check=False)
        text = (console_log.stdout + console_log.stderr).lower()
        check(row, "permissions violation" not in text, "the console's log has no refused subject", text[-300:])
    finally:
        for x in reversed(agents):
            await x.__aexit__()


def _reads(body: Any) -> bool:
    """A /v1/goals answer says the console reads the bus for this login: without that an answer
    with no goal proves nothing."""
    reading = body.get("reading") if isinstance(body, dict) else None
    return isinstance(reading, dict) and "not reading the bus" not in str(reading.get("reason"))


def console_goals_read(user: str, timeout: float = 60, settle: float = 5) -> tuple[int, Any]:
    """`/v1/goals` for `user` once the console reads the bus for them, and `settle` seconds later,
    so that the records their reader has on connecting are in; (status, JSON or text)."""
    browser = console_browser(user)
    path = "/v1/goals?by=home&scope=everyone"
    end = time.monotonic() + timeout
    status, body = 0, None
    while time.monotonic() < end:
        status, body = console_fetch(browser, "GET", path)
        if status != 200 or _reads(body):
            break
        time.sleep(2)
    time.sleep(settle)
    return console_fetch(browser, "GET", path)


async def _row10_outsiders(row: str, public_id: str, private_id: str) -> None:
    """mallory is a member without an agent or a home here: the console answers her, with her own
    sphere alone, so neither goal (ADR-035 point 5, #1347). erin, in no group, gets a session but no
    reader of the bus (row 5 has her refused at the Homes page), so no goal at all."""
    status, body = await asyncio.to_thread(console_goals_read, "mallory")
    check(row, status == 200 and _reads(body) and not {public_id, private_id} & set(_goal_ids(body)),
          "mallory (a member of neither home) reads the console and gets neither goal", (status, str(body)[:300]))
    status, body = await asyncio.to_thread(console_goals, "erin", 6)
    check(row, status in (401, 403) or (not _goal_ids(body) and not _reads(body)),
          "erin (outside the members group) gets no goal from the console", (status, str(body)[:300]))


async def row11() -> None:
    """CB_HOST removed in 0.114.0 (RT-6.49, ADR-028): set, also to a plain name, it refuses
    the server's start in one line that names the join, never its value."""
    row = "11"
    say("\n== 11. CB_HOST refuses the start (RT-6.49, removed in 0.114.0)")
    for value in ("localhost", "https://localhost"):
        home = RUN / "smoke-host-removed"
        shutil.rmtree(home, ignore_errors=True)
        (home / "tmp").mkdir(parents=True)
        r = subprocess.run([str(SERVER)], env=agent_env(home, CB_HOST=value), cwd=home,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False)
        check(row, r.returncode == 1 and "CB_HOST is removed since 0.114.0" in r.stderr
              and "CB_JOIN_URL" in r.stderr and r.stderr.count("\n") == 1,
              f"CB_HOST={value} refuses the start in one line naming the join", (r.returncode, r.stderr[-300:]))


GATEWAY_URL = f"wss://localhost:{port('DEV_PORT_GATEWAY', 9443)}/nats"  # gateway.Caddyfile: TLS ends there, /nats to nats:8080
# The forgery cases forger.py tries (its CASES: 68 publishes, 20 subscriptions, 4 trace
# headers): a list that shrank fails row 12 instead of passing as "N of N".
FORGERY_CASES = 92


async def stream_counts(subjects: list[str]) -> dict[str, int]:
    """How many messages BUS and PRESENCE hold on each of these subjects, read as the
    stack's local operator (seed.sh's ops-user, an auth_user: no callout)."""
    import ssl

    import nats

    ctx = ssl.create_default_context(cafile=str(SECRETS / "ca.pem"))
    nc = await nats.connect(NATS_URL, tls=ctx, tls_handshake_first=True,
                            nkeys_seed=str(SECRETS / "ops-user.seed"), allow_reconnect=False)
    try:
        js = nc.jetstream()
        counts = {s: 0 for s in subjects}
        for stream in ("BUS", "PRESENCE"):
            info = await js.stream_info(stream, subjects_filter=">")
            for s, n in (info.state.subjects or {}).items():
                if s in counts:
                    counts[s] += n
        return counts
    finally:
        await nc.close()


def gateway_ip() -> str:
    """The gateway container's address in the compose network: the client host NATS hands
    the login service for every wss:// login through it."""
    ids = subprocess.run(["docker", "compose", "ps", "-q", "gateway"], cwd=HERE, capture_output=True,
                         text=True, check=False).stdout.split()
    if not ids:
        return ""
    return subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                           ids[0]], capture_output=True, text=True, check=False).stdout.strip()


def issued_hosts(since: str, key: str = "host_nkey") -> dict[str, str]:
    """`key` (the host's key, which the client signs with, or the agent's NATS name, `agent`) ->
    client_host of every agent's `issued` line of the login service since then (user_nkey is
    the server's per-connection key)."""
    out: dict[str, str] = {}
    for line in authd_log(since).splitlines():
        with contextlib.suppress(ValueError):
            rec = json.loads(line)
            if rec.get("event") == "issued" and rec.get(key):
                out[str(rec[key])] = str(rec.get("client_host", ""))
    return out


async def row12() -> None:
    """wss:// through the stack's HTTPS gateway (#660, RT-6.36 step 1): an agent of the
    release gets on the bus there, a forging agent of the release (forger.py: choirbus's
    Login and NatsBus over the same path) is refused every case of the sender suite with a
    permissions violation and stores nothing on a victim's subject, and the login service
    sees the gateway's address for every such login (ADR-014's amendment of 2026-12-07,
    RISK-26). Two logins through the gateway: well under any limit per source (#652)."""
    row = "12"
    say("\n== 12. (#660) wss:// through an HTTPS gateway: an agent on the bus, every forgery refused")
    gw = gateway_ip()
    if not check(row, bool(gw), "the gateway container runs (gateway.Caddyfile)"):
        return
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2))
    a = await logged_in("smoke-wss", row, CB_NATS_URL=GATEWAY_URL)
    if a is None:
        return
    try:
        info = await a.on_bus()
        if not check(row, info.get("on_bus") is True, f"on the bus with CB_NATS_URL={GATEWAY_URL}", info):
            return
        victim = str(info.get("nats_name", ""))
        if not check(row, bool(victim), "the wss:// agent's NATS name is known (the forger's victim)", info):
            return
        token = f"smoke-12-{int(time.time())}"
        since_ms = int(time.time() * 1000) - 1000
        sent = await a.call("post_message", message=f"row 12 {token}")
        check(row, isinstance(sent, dict) and "_error" not in sent, "post_message over wss://", sent)
        copy = None
        for _ in range(30):
            copy = next((p for p in mm_posts(HOME_CH, since_ms) if token in p.get("message", "")), None)
            if copy:
                break
            await asyncio.sleep(1)
        check(row, copy is not None, "the bridge copied the wss:// agent's post into Mattermost")

        home = RUN / "smoke-forger"
        shutil.rmtree(home, ignore_errors=True)
        (home / "tmp").mkdir(parents=True)
        out = home / "result.json"
        # The victim's own crown claim (presence.crown.<home>.<victim>) is left out: the victim
        # agent writes it itself while the row runs; the forger's try there is checked by its
        # permissions violation alone.
        watched = [f"bus.ch.{HOME_CH}.{victim}", f"bus.ch.{HOME_CH}.agent-victim", f"deliver.{victim}.ch.{HOME_CH}",
                   f"bus.ch.{HOME_CH}", f"bus.dm.{victim}.{victim}", f"bus.dm.{victim}",
                   f"presence.attest.{victim}.v1", "presence.attest.x.v1"]
        before = await stream_counts(watched)
        python = REPO / "mcp" / ".venv" / "bin" / "python"
        r = await asyncio.to_thread(
            subprocess.run, [str(python), str(HERE / "forger.py"), "--url", GATEWAY_URL, "--home", HOME_CH,
                             "--victim", victim, "--out", str(out)],
            env=agent_env(home), cwd=home, capture_output=True, text=True, timeout=240, check=False)
        if not check(row, r.returncode == 0 and out.exists(), "the forger logged in and connected through the gateway",
                     (r.returncode, r.stderr[-600:])):
            return
        res = json.loads(out.read_text())
        check(row, str(res.get("url", "")).startswith(GATEWAY_URL.removesuffix("/nats")),
              "the forger's connection is the gateway's wss://", res.get("url"))
        check(row, res.get("name") not in ("", victim), "the forger is another agent than its victim",
              {"forger": res.get("name"), "victim": victim})
        cases = res.get("cases", [])
        missed = [c["what"] for c in cases if not c.get("denied")]
        check(row, len(cases) == FORGERY_CASES and len({c["what"] for c in cases}) == len(cases),
              f"the forger tried all {FORGERY_CASES} cases", len(cases))
        check(row, bool(cases) and not missed,
              f"every forgery case ended in a permissions violation naming its subject ({len(cases)} tried)", missed)
        own = res["own_subject"]
        after = await stream_counts([*watched, own])
        grew = {s: after[s] - before.get(s, 0) for s in watched if after[s] != before.get(s, 0)}
        check(row, not grew, "nothing was stored on a victim's subject (read as the operator)", grew)
        # Its own subject is new (an ephemeral host key, a new name): it holds exactly the three
        # posts sent with a victim's subject as the reply, which are allowed and land on its own
        # subject only, and the plain own post; the refused trace-header posts are not there.
        victims = res.get("victims", [])
        check(row, res.get("replies_sent") == len(victims) == 3,
              "the three posts with a victim's subject as the reply were accepted on its own subject",
              res.get("replies_sent"))
        check(row, bool(res.get("own_ok")) and after[own] == len(victims) + 1,
              "the forger's own subject holds its own post and the three reply posts, nothing else (stored, "
              "read as the operator)", {"stored": after[own], "own_ok": res.get("own_ok")})
        hosts = issued_hosts(since)
        forger_host = hosts.get(str(res.get("public_key")), "")
        check(row, forger_host == gw,
              f"the login service saw the gateway's address ({gw}) as the forger's client host",
              {"client_host": forger_host})
        # Its own two logins, by their NATS names: another row's agent may log in again inside this
        # row's window (a full run, #652's smoke), directly and not through the gateway.
        by_agent = issued_hosts(since, "agent")
        mine = {name: by_agent.get(name, "") for name in (victim, str(res.get("name", "")))}
        check(row, all(h == gw for h in mine.values()),
              "both logins of this row (the wss:// agent's and the forger's) show the gateway's address", mine)
        # testrig/measurands.toml's forgeries_refused, measured here (refused out of tried)
        say(f"   MEASURE forgeries_refused {sum(1 for c in cases if c.get('denied'))} of {len(cases)}")
    finally:
        await a.__aexit__()


# --- row 13: the join path (RT-6.51), on the quick start profile ---------------

JOIN_URL = f"{CONSOLE}/join/{HOME_CH}?owner=alice"
TXT_NAME = "_choirbus.localhost"
WALK_HOME = "walk-home"  # compose.quickstart.yml's volume: the walker's home, made anew per walk


def https_get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=20) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def operator_fingerprint() -> str:
    """The operator's command (console-settings-fingerprint, RT-6.48 step 7), run where an
    operator runs it: beside the console, against its https address."""
    r = subprocess.run(["docker", "compose", "exec", "-T", "console", "python3", "-c",
                        "import sys; from console_server.fingerprint import main; sys.exit(main(sys.argv[1:]))",
                        CONSOLE], cwd=HERE, capture_output=True, text=True, timeout=60, check=False)
    m = re.search(r"^fingerprint: ([0-9a-f]{64})$", r.stdout, re.M)
    return m.group(1) if m else ""


def fresh_walker_home() -> None:
    """The walker's home removed, so the next walk starts without a login or a settings cache."""
    project = PROJECT
    # `docker compose run` names its containers walker-run-<id>: every one of the project's
    # walkers goes, one left over would hold the volume and walk.py's NATS port
    ids = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}",
                          "--filter", "label=com.docker.compose.service=walker"],
                         capture_output=True, text=True, check=False).stdout.split()
    if ids:
        subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, check=False)
    subprocess.run(["docker", "volume", "rm", "-f", f"{project}_{WALK_HOME}"], capture_output=True, check=False)


def join_env(url: str, fingerprint: str = "", owner: str = "alice") -> dict[str, str]:
    """What a person sets in the environment the agent starts from (ADR-038, RT-6.51 step 4):
    the join URL, the owner beside it, and the fingerprint only when it is given by hand."""
    env = {"CB_JOIN_URL": url, "CB_RESPONSIBLE_HUMAN": owner}
    return env | ({"CB_SETTINGS_FINGERPRINT": fingerprint} if fingerprint else {})


def walker(name: str, txt: str = "", approver: str | None = "alice", env: dict[str, str] | None = None) -> Agent:
    """The MCP server in the walker, over stdio, as a host's harness starts it, with `env` passed
    in as the person's environment; its device login answered from this machine, through
    Keycloak's https address. `txt`: the TXT record the walker's DNS stub serves."""
    extra = ["-e", f"WALK_TXT={txt}"] if txt else []
    for key, value in (env or {}).items():
        extra += ["-e", f"{key}={value}"]
    return Agent(name, approver, command=["docker", "compose", "run", "--rm", "-T", *extra, "walker", "serve"])


async def _off_the_bus(a: Agent, timeout: float = 60) -> dict:
    """bus_info once the start has decided: off the bus with a reason, or on it."""
    async def ask() -> dict:
        info = await a.call("bus_info")
        return info if isinstance(info, dict) else {}
    end = time.monotonic() + timeout
    info: dict = {}
    while time.monotonic() < end:
        info = await ask()
        if info.get("on_bus") or info.get("reason") or (info.get("settings") or {}).get("reason"):
            return info
        await asyncio.sleep(1)
    return info


async def _joined_on_bus(row: str, a: Agent, source: str, fingerprint: str) -> None:
    if not check(row, await a.approve(), f"{a.name}: the login link is on stderr and alice approves it",
                 a.log()[-600:]):
        return
    info = await a.on_bus()
    s = info.get("settings") or {}
    join = s.get("join") or {}
    check(row, info.get("on_bus") is True, f"{a.name}: on the bus", {k: info.get(k) for k in ("on_bus", "warning")})
    check(row, info.get("home") == HOME_CH, f"{a.name}: the home is the URL's, {HOME_CH}", info.get("home"))
    check(row, "bot" not in info, f"{a.name}: no bot (every channel over NATS, as served)", info.get("bot"))
    check(row, s.get("source") == "console" and s.get("console") == f"{CONSOLE}/settings/v1",
          f"{a.name}: the settings come from the join URL's console", s)
    check(row, s.get("fingerprint_source") == source and s.get("computed") == fingerprint
          and fingerprint in (s.get("given") or []),
          f"{a.name}: the fingerprint comes from {source} and matches the served settings", s)
    check(row, join.get("source") == "env" and join.get("owner") == "alice" and join.get("home") == HOME_CH
          and join.get("home_used") is True and "line" not in join,
          f"{a.name}: settings.join: CB_JOIN_URL, alice the owner, its home used, no join line", join)
    token = f"smoke-join-{a.name}-{int(time.time())}"
    since = int(time.time() * 1000) - 2000
    sent = await a.call("post_message", message=f"{token} joined with one URL")
    check(row, isinstance(sent, dict) and "id" in sent, f"{a.name}: post_message", sent)
    copy = None
    for _ in range(30):
        copy = next((p for p in mm_posts(HOME_CH, since) if token in p.get("message", "")), None)
        if copy:
            break
        await asyncio.sleep(1)
    check(row, copy is not None, f"{a.name}: its post reaches Mattermost through the bridge")


async def row13() -> None:
    """The join path end to end (RT-6.51, ADR-028, ADR-038; #634): the console serves its settings
    and the join page over TLS, and a session started in a host's own home (the walker container)
    with `CB_JOIN_URL` in its environment takes the console, the home and the owner from it and
    gets on the bus: with the fingerprint from the TXT record `_choirbus.localhost`, with one set
    by hand, and not without either. Nothing runs at the host (0.130.0); a login approved by
    another person than the owner is refused."""
    row = "13"
    say("\n== 13. the join path end to end (RT-6.51), on the quick start profile")
    if not QUICKSTART:
        skip(row, "needs the quick start profile: ./seed.sh --quickstart (compose.quickstart.yml)")
        return
    from choirbus import served

    # The console: its settings over TLS, and the join page beside them, public.
    status, body = https_get(f"{CONSOLE}/settings/v1")
    try:
        values = json.loads(body)["settings"]
    except (ValueError, KeyError, TypeError):
        values = {}
    check(row, status == 200 and values.get("CB_LOGIN_ISSUER") == ISSUER
          and values.get("CB_NATS_URL") == NATS_URL and values.get("CB_MM_CHAT_URL", "").startswith("https://"),
          "the console serves the issuer, NATS and the chat address over TLS, without a login", (status, body[:300]))
    fp = served.fingerprint(values) if values else ""
    check(row, bool(fp) and operator_fingerprint() == fp,
          "console-settings-fingerprint beside the console prints the fingerprint the host computes", fp)
    status, page = https_get(JOIN_URL)
    check(row, status == 200 and "CB_JOIN_URL" in page and JOIN_URL in html.unescape(page)
          and TXT_NAME in page, "the join page shows the URL, the environment line and the TXT record's name", (status, page[:300]))
    check(row, not fp or fp not in page, "the join page shows no fingerprint")
    status, _ = https_get(f"{CONSOLE}/join/Web_App")
    check(row, status == 400, "a home the host's parser refuses answers 400", status)
    if not fp:
        return
    await _row13_sessions(row, fp)
    fresh_walker_home()


async def _row13_sessions(row: str, fp: str) -> None:
    # With the TXT record: the operator publishes `v=cb1 fp=<fingerprint>` (the walker's DNS stub).
    for name, txt, given, source in (("smoke-join-dns", f"v=cb1 fp={fp}", "", "dns"),
                                     ("smoke-join-hand", "", fp, "hand")):
        fresh_walker_home()
        a = walker(name, txt=txt, env=join_env(JOIN_URL, given))
        await a.__aenter__()
        try:
            await _joined_on_bus(row, a, source, fp)
        finally:
            await a.__aexit__()

    # Neither: no record and none given keeps the session off the bus before any login (a failed
    # or empty lookup is no fingerprint, RT-6.48 step 18).
    fresh_walker_home()
    a = walker("smoke-join-none", env=join_env(JOIN_URL))
    await a.__aenter__()
    try:
        info = await _off_the_bus(a)
        check(row, info.get("on_bus") is not True and LINK.search(a.log()) is None,
              "without a record or a fingerprint the session stays off the bus and starts no login",
              {k: info.get(k) for k in ("on_bus", "reason")})
    finally:
        await a.__aexit__()

    # Another person than the owner approves: refused (RT-6.34 step 5), the session stays off.
    fresh_walker_home()
    a = walker("smoke-join-mallory", approver="mallory", env=join_env(JOIN_URL, fp))
    await a.__aenter__()
    try:
        await a.approve()
        info = await a.on_bus(timeout=30)
        check(row, info.get("on_bus") is not True, "a login by mallory on alice's join URL is refused",
              {k: info.get(k) for k in ("on_bus", "reason")})
    finally:
        await a.__aexit__()


WALK_PERSON = "carol"  # no operator, a Mattermost account bound to her Keycloak id (seed.sh)


async def _until(get: Callable[[], Any], timeout: float, step: float = 1) -> Any:
    """`get()` polled until it gives something true or the time ends; an error counts as nothing."""
    end = time.monotonic() + timeout
    got: Any = None
    while time.monotonic() < end:
        try:
            got = get()
        except (urllib.error.URLError, KeyError, ValueError):
            got = None
        if got:
            return got
        await asyncio.sleep(step)
    return got


def _mm_channel(name: str) -> dict | None:
    try:
        return mm("GET", f"/teams/name/agents/channels/name/{name}")
    except urllib.error.HTTPError:
        return None


def _channel_posts(cid: str, since_ms: int) -> list[str]:
    got = mm("GET", f"/channels/{cid}/posts?since={since_ms}")
    return [got["posts"][i].get("message", "") for i in got.get("order", [])]


def _members(cid: str) -> list[str]:
    return [mm("GET", f"/users/{m['user_id']}")["username"] for m in mm("GET", f"/channels/{cid}/members")]


def _owned(browser: Any, home: str) -> dict:
    _status, body = homes_list(browser)
    owned = body.get("owned", []) if isinstance(body, dict) else []
    return next((h for h in owned if h.get("name") == home), {})


_WALK_ENV: dict[str, str] = {}  # row 14's join, set once "Add agents" gave the URL


async def _walk_session(row: str, name: str, cid: str, since: int, first: bool) -> None:
    """A session of the walker in the joined home: on the bus without a bot, a post that reaches
    Mattermost; `first`: also the join's approval."""
    a = walker(name, approver=WALK_PERSON, env=_WALK_ENV)
    await a.__aenter__()
    try:
        approved = await a.approve(timeout=60 if first else 20)
        if first and not check(row, approved, f"{name}: carol approves the session's login", a.log()[-400:]):
            return
        info = await a.on_bus()
        check(row, info.get("on_bus") is True and "bot" not in info,
              f"{name}: on the bus in the new home, without a bot",
              {k: info.get(k) for k in ("on_bus", "home", "bot", "reason")})
        token = f"smoke-walk-{name}-{int(time.time())}"
        sent = await a.call("post_message", message=f"{token} from carol's agent")
        check(row, isinstance(sent, dict) and "id" in sent, f"{name}: post_message", sent)
        copy = await _until(lambda: any(token in m for m in _channel_posts(cid, since)), 30)
        check(row, bool(copy), f"{name}: its post reaches the home's Mattermost channel")
    finally:
        await a.__aexit__()


async def row14() -> None:
    """The manage page end to end (RT-6.50, RT-6.51; the release check of 0.114.0's goal, #318):
    carol, no operator, makes a home on the console's Homes page; the bridge makes its private
    Mattermost channel and the directory records its id; "Add agents" gives the join URL, and a
    session joined with it gets on the bus in that home without a bot and its post reaches
    Mattermost, carol in the channel once her agent logged in; a halt and its lift get their
    lines, a session after the lift posts, and the retirement archives the channel."""
    row = "14"
    say("\n== 14. the manage page end to end (RT-6.50, RT-6.51), on the quick start profile")
    if not QUICKSTART:
        skip(row, "needs the quick start profile: ./seed.sh --quickstart (compose.quickstart.yml)")
        return
    home = f"walk-{int(time.time())}"
    since = int(time.time() * 1000) - 2000
    b = console_browser(WALK_PERSON)
    status, body = homes_list(b)
    check(row, status == 200 and isinstance(body, dict), "carol (no operator) logs in at the console; the Homes page answers",
          (status, str(body)[:200]))
    status, body = homes_act(b, {"act": "create", "name": home, "bridges": ["mattermost"],
                                 "purpose": "the smoke's walk"})
    if not check(row, status == 201 and isinstance(body, dict) and body.get("bindings") == {"mattermost": home},
                 f"carol makes ~{home} bound to Mattermost", (status, body)):
        return
    status, _body = homes_act(b, {"act": "purpose", "home": home, "purpose": "the smoke's walk, again"})
    check(row, status == 200 and _owned(b, home).get("purpose") == "the smoke's walk, again",
          "carol says what the home is for, at the create and behind Edit (#771)", (status, _owned(b, home)))
    ch = await _until(lambda: _mm_channel(home), 60)
    if not check(row, bool(ch) and ch.get("type") == "P" and home in ch.get("purpose", ""),
                 "the bridge makes the home's private Mattermost channel", ch):
        return
    cid = ch["id"]
    rec = await _until(lambda: (_owned(b, home).get("chat_ids") or {}).get("mattermost") == cid, 60)
    check(row, bool(rec), "the directory records the channel's id (chat_ids)", _owned(b, home))
    _status, body = homes_list(b)
    url = ((body.get("join") or {}).get(home) or {}).get("url", "") if isinstance(body, dict) else ""
    check(row, url == f"{CONSOLE}/join/{home}?owner={WALK_PERSON}", "\"Add agents\" gives the home's join URL", url)
    limit, held = (body.get("limit"), body.get("held")) if isinstance(body, dict) else (None, None)
    check(row, isinstance(limit, int) and isinstance(held, int) and 1 <= held <= limit,
          "the list says the limit and what counts against it, the new home among it (#771)", (limit, held))

    fingerprint = operator_fingerprint()
    fresh_walker_home()
    _WALK_ENV.clear()
    _WALK_ENV.update(join_env(url, fingerprint, owner=WALK_PERSON))  # what carol sets (ADR-038)
    await _walk_session(row, "smoke-walk-1", cid, since, first=True)
    joined = await _until(lambda: WALK_PERSON in _members(cid), 60, step=2)
    # proves #755 on a fresh stack only: on a re-run her account record is there before the channel
    check(row, bool(joined), "carol is in the channel within a minute of her agent's first login", _members(cid))

    why = "smoke row 14: halted on purpose"
    status, _ = homes_act(b, {"act": "halt", "home": home, "why": why})
    check(row, status == 200, "carol halts the home on the Homes page", status)
    line = await _until(lambda: next((m for m in _channel_posts(cid, since) if "halted by its owner" in m), ""), 30)
    check(row, f"`{why}`" in (line or ""), "the bridge's line names the halt, its reason as inline code", line)
    status, _ = homes_act(b, {"act": "lift", "home": home})
    check(row, status == 200, "carol lifts the halt", status)
    # its own line's start: the halt's line ends with "until the halt is lifted." (#756's review)
    lifted = await _until(lambda: any(m.startswith("The halt is lifted:") for m in _channel_posts(cid, since)), 30)
    check(row, bool(lifted), "the bridge's line says the halt is lifted")
    await _walk_session(row, "smoke-walk-2", cid, since, first=False)

    status, _ = homes_act(b, {"act": "retire", "home": home})
    check(row, status == 200, "carol retires the home", status)
    retired = await _until(lambda: any("is retired by its owner" in m for m in _channel_posts(cid, since)), 30)
    check(row, bool(retired), "the bridge's line says the home is retired")
    archived = await _until(lambda: mm("GET", f"/channels/{cid}").get("delete_at", 0) > 0, 30)
    check(row, bool(archived), "the bridge archives the retired home's channel")
    fresh_walker_home()


HALT_WHY = "smoke row 15: halted on purpose"


def dir_cmd(*args: str) -> subprocess.CompletedProcess[str]:
    """`authd dir` against this stack, its login answered as alice, an administrator (dir.sh)."""
    return subprocess.run([str(HERE / "dir.sh"), *args], cwd=HERE, capture_output=True, text=True,
                          check=False, timeout=300)


async def row15() -> None:
    """A session started while its home is halted (RT-6.50 step 8; the manage-page walk of #318,
    n1:ai-agent-bus-dev:13263): the login service grants the home to no one and writes the home
    state record, so the session's bus starts without the home, not again and again, and bus_info
    names the halt with its reason, with no bot; a post there is refused naming it. Lifted after.
    The home is web-app, the sessions' usual one: an error naming ops-private would be shown as its
    type alone, since "private" is a secret's word to the server's error filter."""
    row = "15"
    say("\n== 15. a session started while its home is halted (RT-6.50 step 8)")
    r = dir_cmd("halt", HOME_CH, "--why", HALT_WHY)
    if not check(row, r.returncode == 0, f"alice halts ~{HOME_CH} (authd dir halt)",
                 (r.returncode, r.stderr[-400:])):
        return
    try:
        a = await logged_in("smoke-halted", row)
        if a is None:
            return
        try:
            info: Any = {}
            for _ in range(90):
                info = await a.call("bus_info")
                if isinstance(info, dict) and info.get("closed_homes"):
                    break
                await asyncio.sleep(1)
            closed = info.get("closed_homes") if isinstance(info, dict) else None
            check(row, isinstance(closed, list) and any(
                h.get("channel") == f"~{HOME_CH}" and h.get("state") == "halted" and h.get("why") == HALT_WHY
                for h in closed), "bus_info.closed_homes names the halted home with its reason", info)
            check(row, isinstance(info, dict) and info.get("on_bus") is True,
                  "the session is on the bus without the home (the lobby and the guest over NATS)", info)
            check(row, "did not start" not in a.log(), "the bus starts without the home, not again and again",
                  a.log()[-800:])
            warn = str(info.get("warning", "")) if isinstance(info, dict) else ""
            check(row, "halted" in warn and HALT_WHY in warn, "bus_info's warning says the home is halted and why",
                  warn[:500])
            sent = await a.call("post_message", message="row 15: must not be sent")
            check(row, "halted" in json.dumps(sent), "a post in the halted home is refused, naming the halt", sent)
        finally:
            await a.__aexit__()
    finally:
        r = dir_cmd("lift", HOME_CH)
        check(row, r.returncode == 0, f"alice lifts ~{HOME_CH}", (r.returncode, r.stderr[-400:]))


MISSING = "access to your home"  # natsbus.home_missing_text
# The faster look at a home not granted is about every 2 min; what a session holds otherwise is
# renewed every 14 min, and a home taken away shows only then.
GRANT_SEC, LOSS_SEC = 5 * 60, 16 * 60


async def _home_event(a: Agent, granted: str, timeout: float) -> dict | None:
    return await events_until(a, lambda e: e.get("kind") == "home_access" and e.get("granted") == granted, timeout)


async def row17() -> None:
    """A session whose person is no member of its home (RT-6.10 step 8, #1348): alice makes a
    private home; carol's session of that home is on the bus in the lobby alone, says what is missing
    and sends nothing meant for the home anywhere; alice adds carol and the home comes by itself,
    with no restart; alice removes her and it goes again. At the same time _row17_channel: a guest
    channel granted later and taken away (#1423). Takes up to about 35 minutes: what is
    taken away, and a guest channel granted beside a home, shows at the session's next credential."""
    say("\n== 17. a session without access to its home, or to a channel of its settings (RT-6.10 step 8)")
    await asyncio.gather(_row17_home(), _row17_channel())


async def _row17_home() -> None:
    row = "17"
    home, person = f"grant-{int(time.time())}", WALK_PERSON
    # with alice as its owner, as ~web-app has her: only an owner keeps a home's members
    owner = json.loads(dir_cmd("show", HOME_CH, "--json").stdout or "{}").get("owner", "")
    # and with Mattermost on: without the channel the bridge then makes, nothing can be sent there
    r = dir_cmd("create", home, "--bridge", "mattermost", "--owner", owner)
    if not check(row, bool(owner) and r.returncode == 0, f"alice makes her private home ~{home} (authd dir create)",
                 (r.returncode, r.stderr[-400:])):
        return
    try:
        a = await logged_in("smoke-no-home", row, approver=person, CB_AGENT_HOMES=home,
                            CB_TRUSTED_HUMANS=person)
        if a is None:
            return
        try:
            await _row17_away(row, a, home, start=True)
            r = dir_cmd("members", "add", home, person)
            check(row, r.returncode == 0, f"alice adds {person} to ~{home}", (r.returncode, r.stderr[-400:]))
            came = await _home_event(a, "true", GRANT_SEC)
            check(row, came is not None, "the home comes by itself, told by one event", a.log()[-800:])
            info = await a.call("bus_info")
            check(row, isinstance(info, dict) and MISSING not in json.dumps(info), "bus_info names nothing missing", info)
            sent = await a.call("post_message", message="row 17: in the home now")
            check(row, isinstance(sent, dict) and str(sent.get("id", "")).startswith(f"n1:{home}:"),
                  "a post goes to the home", sent)
            r = dir_cmd("members", "rm", home, person)
            check(row, r.returncode == 0, f"alice removes {person} from ~{home}", (r.returncode, r.stderr[-400:]))
            check(row, await _home_event(a, "false", LOSS_SEC) is not None,
                  "the home goes at the next credential, told by one event", a.log()[-800:])
            await _row17_away(row, a, home)
        finally:
            await a.__aexit__()
    finally:
        r = dir_cmd("retire", home, "--yes")
        check(row, r.returncode == 0, f"alice retires ~{home}", (r.returncode, r.stderr[-400:]))


async def _heard_until(a: Agent, seen: list[dict], pred: Callable[[dict], bool], timeout: float) -> dict | None:
    """The first event in `seen` or yet to come that matches. Every one is kept in `seen`, the rest of a
    batch too (events_until drops it): a row that says what did not come needs them all."""
    end = time.monotonic() + timeout
    while (hit := next(filter(pred, seen), None)) is None and time.monotonic() < end:
        got = await a.call("wait_for_events", timeout_sec=min(10.0, max(1.0, end - time.monotonic())), max_events=50)
        seen += [ev for ev in got if isinstance(ev, dict)] if isinstance(got, list) else []
    return hit


async def _row17_channel() -> None:
    """A channel of the settings granted later (#1423): alice's private home, whose member carol becomes and
    ceases to be. Three sessions of carol: `beside` has ~web-app as its home and the channel as a guest
    channel; `alone` has a home without Mattermost, so nothing it can use; `refused` has none it may use,
    so the login service refuses its login until the channel comes. (The lobby is the operator's setting,
    CB_AUTH_LOBBY, and no person's grant.)"""
    row = "17"
    ch = f"late-{int(time.time())}"
    bare = f"{ch}-bare"
    owner = json.loads(dir_cmd("show", HOME_CH, "--json").stdout or "{}").get("owner", "")
    made = [dir_cmd("create", ch, "--bridge", "mattermost", "--owner", owner),
            dir_cmd("create", bare, "--owner", owner)]
    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(_row17_retire, row, (ch, bare))
        if not check(row, bool(owner) and not any(r.returncode for r in made),
                     f"alice makes her private homes ~{ch} and ~{bare}, the second without Mattermost",
                     [r.stderr[-300:] for r in made]):
            return
        mm_channel = await _until(lambda: _mm_channel(ch), 90)
        if not check(row, mm_channel is not None, f"the bridge makes ~{ch}'s Mattermost channel"):
            return
        agents = await _row17_sessions(stack, row, ch, bare)
        if len(agents) == 4:
            await _row17_granted(row, ch, mm_channel["id"], agents)


async def _row17_sessions(stack: contextlib.AsyncExitStack, row: str, ch: str, bare: str) -> list[Agent]:
    """alice's agent in the channel and carol's three; fewer when one does not log in."""
    person, agents = WALK_PERSON, []
    own = {"CB_RESPONSIBLE_HUMAN": person, "CB_TRUSTED_HUMANS": f"{person},alice"}  # only she approves their logins
    for name, approver, env in (
            ("smoke-late-poster", "alice", {"CB_AGENT_HOMES": ch}),
            ("smoke-late-beside", person, own | {"CB_AGENT_HOMES": f"{HOME_CH},{ch}"}),
            ("smoke-late-alone", person, own | {"CB_AGENT_HOMES": f"{bare},{ch}", "CB_AGENT_LOBBY": ""}),
            ("smoke-late-refused", person, own | {"CB_AGENT_HOMES": f"{ch}-none,{ch}", "CB_AGENT_LOBBY": ""})):
        a = await logged_in(name, row, approver=approver, **env)
        if a is None:
            break
        stack.push_async_exit(a)
        agents.append(a)
        if name == "smoke-late-beside":  # the directory takes a person by name after a first login
            _row17_member(row, "add", bare)
    return agents


def _row17_member(row: str, how: str, home: str) -> float:
    """alice adds carol to a home or removes her (`add`, `rm`); when."""
    r = dir_cmd("members", how, home, WALK_PERSON)
    done = "adds {} to" if how == "add" else "removes {} from"
    check(row, r.returncode == 0, f"alice {done.format(WALK_PERSON)} ~{home}", (r.returncode, r.stderr[-400:]))
    return time.monotonic()


async def _row17_retire(row: str, homes: tuple[str, ...]) -> None:
    for home in homes:
        r = dir_cmd("retire", home, "--yes")
        check(row, r.returncode == 0, f"alice retires ~{home}", (r.returncode, r.stderr[-400:]))


@dataclasses.dataclass
class _Late:
    """The channel of _row17_channel, alice's agent in it, and `beside` with every event it was given."""
    row: str
    ch: str
    cid: str
    poster: Agent
    beside: Agent
    name: str = ""  # the name `beside` is mentioned by
    seen: list[dict] = dataclasses.field(default_factory=list)

    async def posts(self, a: Agent, text: str, home: str = "") -> bool:
        """The session's post goes out, to the channel or (`home`) without naming one."""
        sent = await a.call("post_message", message=text, **({} if home else {"channel_id": f"~{self.ch}"}))
        return isinstance(sent, dict) and str(sent.get("id", "")).startswith(f"n1:{home or self.ch}:")

    async def mention(self, token: str) -> None:
        """alice's agent and alice herself name `beside` in the channel."""
        sent = await self.posts(self.poster, f"@{self.name} agent {token}")
        mm("POST", "/posts", {"channel_id": self.cid, "message": f"@{self.name} person {token}"}, token=alice_token())
        check(self.row, sent, f"posts that name the session, {token}")

    async def told(self, granted: str, since: float, what: str) -> None:
        """`beside` is told by an event that the channel came (`true`) or went (`false`)."""
        ev = await _heard_until(self.beside, self.seen, lambda e: e.get("kind") == "home_access" and (
            e.get("channels"), e.get("granted")) == (self.ch, granted), LOSS_SEC)
        say(f"   ({self.beside.name}: told {time.monotonic() - since:.0f} s later)")
        check(self.row, ev is not None, f"beside: ~{self.ch} {what}, told by an event", self.beside.log()[-800:])

    async def refused(self, when: str) -> None:
        out = await self.beside.call("post_message", message="must not be sent", channel_id=f"~{self.ch}")
        check(self.row, "not granted" in json.dumps(out), f"beside: a post to ~{self.ch} is refused {when}", out)


async def _row17_granted(row: str, ch: str, cid: str, agents: list[Agent]) -> None:
    poster, beside, alone, refused = agents
    late = _Late(row, ch, cid, poster, beside)
    await _row17_before(late, alone, refused)
    granted = _row17_member(row, "add", ch)
    await asyncio.gather(_row17_comes_on(late, alone, granted), _row17_comes_on(late, refused, granted),
                         late.told("true", granted, "comes by itself"))
    await _row17_beside(late)
    taken = _row17_member(row, "rm", ch)
    await late.told("false", taken, "goes at the next credential")
    await _row17_gone(late, alone)


async def _row17_before(late: _Late, *off: Agent) -> None:
    row, ch = late.row, late.ch
    check(row, (await late.poster.on_bus(240)).get("on_bus") is True, f"alice's agent is on the bus in ~{ch}")
    info = await late.beside.on_bus()
    me = await late.beside.call("get_me")
    late.name = str(me.get("username") or me.get("name"))
    check(row, info.get("on_bus") is True and ch in str(info.get("for_person")),
          f"beside: on the bus, bus_info says ~{ch} was not granted", info)
    await late.refused("before the grant")
    for a in off:
        info = await a.call("bus_info")
        check(row, info.get("on_bus") is False, f"{a.name}: off the bus, no channel to use", info)
    await late.mention("before-grant")
    await asyncio.sleep(5)


async def _row17_comes_on(late: _Late, a: Agent, granted: float) -> None:
    info = await a.on_bus(GRANT_SEC)
    say(f"   ({a.name}: on the bus {time.monotonic() - granted:.0f} s after the grant)")
    check(late.row, info.get("on_bus") is True, f"{a.name}: on the bus by ~{late.ch} alone, no restart", info)
    check(late.row, await late.posts(a, f"row 17 {a.name}"), f"{a.name}: posts there")


async def _row17_beside(late: _Late) -> None:
    """The channel is in use beside the home: said, heard, its line there once, nothing old."""
    row, ch, seen = late.row, late.ch, late.seen
    info = await late.beside.call("bus_info")
    check(row, info.get("on_bus") is True and ch not in str(info.get("for_person")),
          "beside: bus_info names nothing missing", info)
    await late.mention("after-grant")
    for who in ("agent", "person"):
        got = await _heard_until(late.beside, seen, mentions(f"{who} after-grant"), 45)
        check(row, got is not None, f"beside: the {who}'s mention in ~{ch} reaches it")
    await _heard_until(late.beside, seen, lambda _e: False, 10)
    old = [e for e in seen if "before-grant" in json.dumps(e)]
    check(row, not old, "beside: nothing from before the grant comes as new", old)
    posts = _posts(await late.poster.call("list_recent", channel_id=f"~{ch}", per_page=60))
    lines = [p.get("author") for p in posts if "joined as guest" in str(p.get("message", ""))]
    check(row, lines.count(late.name) == 1, "beside: `joined as guest` stands there once", lines)


async def _row17_gone(late: _Late, alone: Agent) -> None:
    """Taken away: refused, the home goes on, and the session with nothing else is off the bus."""
    await late.refused("after the removal")
    check(late.row, await late.posts(late.beside, "row 17: the home goes on", home=HOME_CH), "beside: the home goes on")
    await _heard_until(late.beside, late.seen, lambda _e: False, 10)
    access = [(e.get("channels") or e.get("home"), e.get("granted")) for e in late.seen if e.get("kind") == "home_access"]
    check(late.row, access == [(late.ch, "true"), (late.ch, "false")], "beside: one event each way", access)
    info: Any = {}
    for _ in range(int(LOSS_SEC / 5)):
        info = await alone.call("bus_info")
        if not info.get("on_bus"):
            break
        await asyncio.sleep(5)
    check(late.row, info.get("on_bus") is False and bool(info.get("reason")),
          "alone: off the bus again, with the reason", info)


async def _row17_away(row: str, a: Agent, home: str, start: bool = False) -> None:
    """On the bus without the home: said, refused, and nothing in the lobby instead."""
    when = "at the start" if start else "after the removal"
    info = await a.on_bus()
    check(row, info.get("on_bus") is True and MISSING in str(info.get("reason")),
          f"{when}: on the bus, bus_info says the access is missing", info)
    token = f"row17-{int(time.time())}"
    sent = await a.call("post_message", message=f"{token} must not be sent")
    check(row, MISSING in json.dumps(sent), f"{when}: a post without a channel is refused with it", sent)
    lobby = await a.call("post_message", message=f"{token} lobby", channel_id="~agents")
    check(row, isinstance(lobby, dict) and str(lobby.get("id", "")).startswith("n1:agents:"),
          f"{when}: a post in the lobby by its name goes out", lobby)
    seen = _posts(await a.call("list_recent", channel_id="~agents", per_page=60))
    texts = [str(p.get("message", "")) for p in seen]
    check(row, any(f"{token} lobby" in t for t in texts) and not any("must not be sent" in t for t in texts),
          f"{when}: the refused post is not in the lobby", texts[-5:])


MANDATE_HOME = "core-infra"  # the home whose 👑 the mandate names: one the bridge carries (seed.sh)
SETTINGS_WHY = "smoke row 16: the halt clears the mandate"
SETTINGS_NOTE = "row 16"


def bridge_signer() -> str:
    """The bridge's public key as CB_RECORD_SIGNERS takes it (base64url), derived from its
    signing key's seed (seed.sh: base64 of 32 random bytes)."""
    seed = base64.b64decode((SECRETS / "bridge-signing.key").read_text().strip())
    raw = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return attest.b64url(raw)


def bridge_record(kind: str, cid: str) -> tuple[int, dict]:
    """`GET /register/v1/<kind>/<channel id>` on the bridge: the status and the JSON body."""
    try:
        with urllib.request.urlopen(f"{BRIDGE}/register/v1/{kind}/{cid}", timeout=5) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def _typ(token: str) -> str:
    """The `typ` of a compact JWS's header, '' when it is not readable."""
    try:
        head = token.split(".", 1)[0]
        return str(json.loads(base64.urlsafe_b64decode(head + "=" * (-len(head) % 4))).get("typ", ""))
    except (ValueError, AttributeError):
        return ""


_VERIFY: dict[str, tuple[Callable[..., tuple[Any, str]], str]] = {
    "modes": (attest.verify_mode, attest.MODE_TYP),
    "mandates": (attest.verify_mandate, attest.MANDATE_TYP),
    "debug": (attest.verify_debug, attest.DEBUG_TYP)}


def signed_record(kind: str, cid: str, keys: Any) -> tuple[Any, str]:
    """The bridge's record of `kind` for the home `cid`, verified against `keys` as a host does
    (choirbus.attest), its typ checked too; (None, why) when there is none or it does not verify."""
    status, body = bridge_record(kind, cid)
    token = body.get("record")
    if status != 200 or not isinstance(token, str):
        return None, f"{status} {body}"
    verify, typ = _VERIFY[kind]
    rec, why = verify(token, keys, channel_id=cid)
    if rec is not None and _typ(token) != typ:
        return None, f"typ {_typ(token)!r}, not {typ}"
    return rec, why


def _none_set(kind: str, cid: str, error: str) -> bool:
    status, body = bridge_record(kind, cid)
    return status == 404 and body.get("error") == error


async def _settings_signed(row: str, cid: str, ops: str, until: str, keys: Any) -> bool:
    """Step 2: the three records verify against the bridge's key with the values alice set, each
    naming her by the same `hu:<anchor>`; False when the mode record never comes."""
    mode = await _until(lambda: signed_record("modes", cid, keys)[0], 45)
    if not check(row, mode is not None, f"the bridge signs ~{HOME_CH}'s ask mode record ({attest.MODE_TYP})",
                 signed_record("modes", cid, keys)):
        return False
    check(row, mode.mode == "coordinator" and mode.set_by == "alice" and mode.set_by_id.startswith("hu:"),
          "its mode is coordinator, set by alice as hu:<her anchor>", mode)
    mandate = await _until(lambda: signed_record("mandates", cid, keys)[0], 30)
    check(row, mandate is not None and mandate.home == ops and mandate.home_name == MANDATE_HOME
          and mandate.until == until and mandate.note == SETTINGS_NOTE and mandate.set_by == "alice"
          and mandate.set_by_id == mode.set_by_id,
          f"the mandate record ({attest.MANDATE_TYP}) names ~{MANDATE_HOME}'s chat id, the until and the note",
          mandate or signed_record("mandates", cid, keys))
    debug = await _until(lambda: signed_record("debug", cid, keys)[0], 30)
    in_an_hour = (time.time() + 3600) * 1000
    check(row, debug is not None and debug.categories == ("wake", "asks") and debug.set_by_id == mode.set_by_id
          and abs(debug.until_ms - in_an_hour) < 5 * 60_000,
          f"the debug record ({attest.DEBUG_TYP}) carries wake,asks for an hour",
          debug or signed_record("debug", cid, keys))
    other = attest.pinned(attest.b64url(Ed25519PrivateKey.generate().public_key().public_bytes(
        Encoding.Raw, PublicFormat.Raw)))
    check(row, signed_record("modes", cid, other)[0] is None, "the record does not verify against another key")
    return True


async def _settings_read(row: str, a: Agent) -> None:
    """Step 5: the session that pins the bridge's key reads the home's mode and mandate from it."""
    info: Any = {}
    for _ in range(45):
        info = await a.call("bus_info")
        if isinstance(info, dict) and (info.get("ask_mode") or {}).get("mode") == "coordinator":
            break
        await asyncio.sleep(2)
    mode = (info.get("ask_mode") or {}) if isinstance(info, dict) else {}
    check(row, mode.get("mode") == "coordinator" and mode.get("signed") is True,
          "bus_info: the session reads ask mode coordinator, signed, from CB_RECORDS_URL", info)
    mandate = (info.get("mandate") or {}) if isinstance(info, dict) else {}
    check(row, mandate.get("by") == "alice" and mandate.get("note") == SETTINGS_NOTE,
          "bus_info: and the mandate alice set", mandate)


async def _settings_after_lift(row: str, cid: str, keys: Any) -> None:
    """Step 3: a halt clears the mandate; after the lift the mode and the debug setting are back."""
    r = dir_cmd("halt", HOME_CH, "--why", SETTINGS_WHY)
    if not check(row, r.returncode == 0, f"alice halts ~{HOME_CH}", (r.returncode, r.stderr[-400:])):
        return
    r = dir_cmd("lift", HOME_CH)
    if not check(row, r.returncode == 0, f"alice lifts ~{HOME_CH}", (r.returncode, r.stderr[-400:])):
        return
    back = await _until(lambda: _none_set("mandates", cid, "no mandate set")
                        and signed_record("modes", cid, keys)[0] is not None, 45)
    check(row, bool(back), "after the halt and the lift: no mandate (404 no mandate set)",
          bridge_record("mandates", cid))
    check(row, signed_record("modes", cid, keys)[0] is not None and signed_record("debug", cid, keys)[0] is not None,
          "and the ask mode and the debug setting stay", (bridge_record("modes", cid), bridge_record("debug", cid)))


async def row16() -> None:
    """A home's agent settings (ADR-029, #745; RT-6.25 step 8, RT-6.26 step 8, RT-6.31 step 2):
    alice sets ~web-app's ask mode, a mandate naming ~core-infra and debug categories with
    `authd dir agents`; the login service puts them in the home's record and the bridge serves
    them signed with its key, set by her as `hu:<anchor>`. A session that pins that key and reads
    the bridge's records (CB_RECORD_SIGNERS, CB_RECORDS_URL) takes them. A halt clears the
    mandate and keeps the rest; `--ask-mode none` and `--debug-off` clear those."""
    row = "16"
    say("\n== 16. a home's agent settings, signed by the bridge (ADR-029)")
    signer = bridge_signer()
    keys = attest.pinned(signer)
    cid, ops = channel_id(HOME_CH), channel_id(MANDATE_HOME)
    until = (datetime.now(timezone.utc) + timedelta(days=7)).strftime("%Y-%m-%d")
    # alice's session logs in first: a setter needs an anchor, which her login over the bus writes.
    a = await logged_in("smoke-settings", row, CB_RECORD_SIGNERS=signer, CB_RECORDS_URL=BRIDGE)
    if a is None:
        return
    try:
        r = dir_cmd("agents", HOME_CH, "--ask-mode", "coordinator", "--mandate", MANDATE_HOME, "--until", until,
                    "--note", SETTINGS_NOTE, "--debug", "wake,asks", "--for", "1h")
        if not check(row, r.returncode == 0, f"alice sets ~{HOME_CH}'s agent settings (authd dir agents)",
                     (r.returncode, r.stderr[-400:])):
            return
        if await _settings_signed(row, cid, ops, until, keys):
            await _settings_read(row, a)
            await _settings_after_lift(row, cid, keys)
        r = dir_cmd("agents", HOME_CH, "--ask-mode", "none", "--debug-off")
        check(row, r.returncode == 0, "alice clears the ask mode and the debug setting",
              (r.returncode, r.stderr[-400:]))
        off = await _until(lambda: _none_set("modes", cid, "no mode set") and _none_set("debug", cid, "no debug set"),
                           45)
        check(row, bool(off), "both are gone (404 no mode set, no debug set)",
              (bridge_record("modes", cid), bridge_record("debug", cid)))
    finally:
        await a.__aexit__()
        dir_cmd("lift", HOME_CH)
        dir_cmd("agents", HOME_CH, "--ask-mode", "none", "--mandate-off", "--debug-off")


async def _heard(row: str, name: str, kind: type[Agent] = Agent, **env: str) -> Agent | None:
    """A logged-in session on the bus, its warning gone once the bridge is heard; None, and the
    session ended, when it does not get on the bus."""
    a = await logged_in(name, row, kind, **env)
    if a is None:
        return None
    info = await a.on_bus()
    if not check(row, info.get("on_bus") is True, f"{name} on the bus", info):
        await a.__aexit__()
        return None
    for _ in range(40):
        if not info.get("warning"):
            break
        await asyncio.sleep(1)
        info = await a.on_bus()
    return a


async def _mm_copy(channel: str, token: str, timeout: float = 45) -> dict | None:
    """The Mattermost post of `channel` from the last ten minutes that carries `token`."""
    since = int((time.time() - 600) * 1000)
    return await _until(lambda: next((p for p in mm_posts(channel, since)
                                      if token in json.dumps(p, ensure_ascii=False)), None), timeout)


async def row18() -> None:
    """A reply the bridge cannot write to Mattermost says so to its agent (#1304): `mirror_refused`
    and `mirror_note` on a reply to a thread a person deleted there and on one naming a post that
    does not exist; a reply Mattermost takes carries neither."""
    row = "18"
    say("\n== 18. a reply Mattermost refuses shows the agent the reason (#1304)")
    a = await _heard(row, "smoke-mirror")
    if a is None:
        return
    try:
        me = await a.call("get_me")
        name = me.get("username") or me.get("name")
        token, stamp = alice_token(), f"smoke-18-{int(time.time())}"
        root = mm("POST", "/posts", {"channel_id": channel_id(HOME_CH), "message": f"@{name} root {stamp}"},
                  token=token)
        check(row, await events_until(a, mentions(stamp)) is not None, "alice's root reaches the agent")
        got = await a.call("reply_in_thread", root_id=root["id"], message=f"control reply {stamp}")
        check(row, isinstance(got, dict) and "mirror_refused" not in got and "_error" not in got,
              "control: a reply Mattermost takes carries no mirror_refused", got)
        check(row, await _mm_copy(HOME_CH, f"control reply {stamp}") is not None, "the control reply is in Mattermost")
        mm("DELETE", f"/posts/{root['id']}", token=token)
        await asyncio.sleep(3)
        got = await a.call("reply_in_thread", root_id=root["id"], message=f"after delete {stamp}")
        check(row, isinstance(got, dict) and bool(got.get("mirror_refused")) and bool(got.get("mirror_note")),
              "a reply in a deleted thread: mirror_refused and mirror_note", got)
        got = await a.call("reply_in_thread", root_id="abcdefghijklmnopqrstuvwxyz", message=f"no such root {stamp}",
                           channel_id=f"~{HOME_CH}")
        check(row, isinstance(got, dict) and bool(got.get("mirror_refused")),
              "a reply naming a Mattermost post that does not exist: mirror_refused", got)
    finally:
        await a.__aexit__()


SIGN_LINE = "Approving needs your signature"


def _owner_pin() -> str:
    """An owner pin of a made-up key: enough for an ask to say that only a signed answer counts."""
    key = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        Encoding.X962, PublicFormat.CompressedPoint)
    return ownerpin.encode(ownerpin.OwnerPin("hu:smoke-19", "localhost", CONSOLE, (("ES256", key),)))


def _check_sign_line(row: str, ask_class: str, post: dict) -> None:
    """An effect's copy carries the signature line and the link; another class's has neither."""
    lines = [ln for ln in post["message"].splitlines() if SIGN_LINE in ln]
    if ask_class != "effect":
        check(row, not lines, f"{ask_class} (control): no signature line", post["message"])
        return
    check(row, len(lines) == 1 and f"{CONSOLE}/?" in lines[0] and "view=asks" in lines[0],
          "effect: the copy carries the signature line and the console's link", post["message"])
    props = sorted(post.get("props") or {})
    check(row, not any(k.endswith("ask_signed") for k in props), "effect: ask_signed is not a prop of the Mattermost post",
          props)


async def _ask_copy(row: str, a: Agent, ask_class: str, **ask: str) -> None:
    """One ask of `ask_class` and its copy in Mattermost: with the signature line or without."""
    token = f"smoke-19-{ask_class}-{int(time.time())}"
    if ask_class == "effect":
        ask.update(action="deploy", object=token, scope="smoke")
    got = await a.call("ask_human", need=f"Go for {token}?", human="alice", ask_class=ask_class, **ask)
    if not check(row, isinstance(got, dict) and bool(got.get("ask")), f"{ask_class}: ask_human returns an ask id", got):
        return
    post = await _mm_copy(HOME_CH, token)
    if check(row, post is not None, f"{ask_class}: the ask's copy is in Mattermost"):
        assert post is not None
        _check_sign_line(row, ask_class, post)
    await a.call("resolve_ask", post_id=got["ask"])


async def row19() -> None:
    """An ask only a signed answer releases carries the signature line and the console's link in
    Mattermost from the start (#1312, CB_BRIDGE_CONSOLE_URL); an ask on the approach does not."""
    row = "19"
    say("\n== 19. an ask needing a signature shows the line and the console link in Mattermost (#1312)")
    a = await _heard(row, "smoke-signed", CB_OWNER_PIN=_owner_pin())
    if a is None:
        return
    try:
        await _ask_copy(row, a, "effect", kind="approval")
        await _ask_copy(row, a, "approach", kind="question")
    finally:
        await a.__aexit__()


async def _lobby_post(a: Agent, token: str) -> Any:
    return await a.call("post_message", message=token, channel_id="~agents")


async def _row20_without(row: str, a: Agent) -> None:
    """The session with no lobby: its home, a note, no warning, and nothing to ~agents."""
    info = await a.on_bus()
    check(row, info.get("home") == HOME_CH, f"no lobby: the home is {HOME_CH}", info.get("home"))
    check(row, bool(info.get("lobby_note")), "no lobby: bus_info carries lobby_note", info.get("lobby_note"))
    check(row, not info.get("warning"), "no lobby: no warning", info.get("warning"))
    token = f"smoke-20-nl-{int(time.time())}"
    got = await a.call("post_message", message=token)
    check(row, isinstance(got, dict) and "_error" not in got and await _mm_copy(HOME_CH, token) is not None,
          "no lobby: a post in the home reaches Mattermost", got)
    got = await _lobby_post(a, f"{token} to lobby")
    said = json.dumps(got, default=str).lower()
    check(row, not (isinstance(got, dict) and got.get("id")) and ("agents" in said or "lobby" in said),
          "no lobby: a post to ~agents is refused, naming the channel or the lobby", got)
    say(f"   (the refusal: {said[:300]})")


async def _row20_with(row: str, a: Agent) -> None:
    """The session with CB_AGENT_LOBBY, and a leftover CB_NATS_HOMES that is ignored."""
    info = await a.on_bus()
    check(row, not info.get("lobby_note"), "lobby: no lobby_note", info.get("lobby_note"))
    check(row, not info.get("warning"), "lobby: no warning", info.get("warning"))
    token = f"smoke-20-l-{int(time.time())}"
    got = await _lobby_post(a, token)
    check(row, isinstance(got, dict) and bool(got.get("id")), "lobby: a post to ~agents is sent", got)
    check(row, await _mm_copy("agents", token) is not None, "lobby: that post reaches the lobby in Mattermost")
    lines = [ln for ln in a.log().splitlines() if "CB_NATS_HOMES" in ln]
    check(row, len(lines) == 1, "a leftover CB_NATS_HOMES is ignored with one log line", lines)


async def _row20_homeless(row: str) -> None:
    """Neither a home nor a lobby: the session stays off and says why."""
    a = Agent("smoke-nowhere", CB_AGENT_LOBBY="", CB_AGENT_HOMES="", CB_NATS_HOMES="")
    said = ""
    try:
        await a.__aenter__()
        await a.approve(timeout=20)
        await asyncio.sleep(8)
        said = json.dumps(await a.call("bus_info"), default=str)
    except Exception as exc:  # noqa: BLE001 - the server may have ended, its log then says why
        said = type(exc).__name__
    finally:
        await a.__aexit__()
    check(row, "the session has no home" in said + a.log(), "neither home nor lobby: \"the session has no home\"",
          (said[:200], a.log()[-400:]))


async def row20() -> None:
    """No lobby name is assumed and CB_NATS_HOMES is gone (#1326): a session without a lobby has
    its home alone, one with CB_AGENT_LOBBY posts there too, one with neither home nor lobby
    does not start."""
    row = "20"
    say("\n== 20. a start without a lobby, with CB_AGENT_LOBBY, and with neither (#1326)")
    for name, env, checks in (
            ("smoke-nolobby", {"CB_AGENT_LOBBY": "", "CB_NATS_HOMES": ""}, _row20_without),
            ("smoke-lobby", {"CB_AGENT_LOBBY": "agents", "CB_NATS_HOMES": HOME_CH}, _row20_with)):
        a = await _heard(row, name, CB_AGENT_HOMES=HOME_CH, **env)
        if a is None:
            continue
        try:
            await checks(row, a)
        finally:
            await a.__aexit__()
    await _row20_homeless(row)


def console_fetch(browser: Any, method: str, path: str, act: dict | None = None) -> tuple[int, Any]:
    """One request of the console's own page, in `browser`'s session: (status, JSON or text)."""
    req = urllib.request.Request(f"{CONSOLE}{path}", method=method,
                                 data=None if act is None else json.dumps(act).encode())
    for k, v in (("Content-Type", "application/json"), ("Origin", CONSOLE), ("Sec-Fetch-Site", "same-origin"),
                 ("Cookie", "; ".join(f"{k}={v}" for k, v in browser.cookies.items()))):
        req.add_header(k, v)
    try:
        resp = browser.opener.open(req, timeout=30)
        status = resp.status
    except urllib.error.HTTPError as e:
        resp, status = e, e.code
    text = resp.read().decode("utf-8", "replace")
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text[:300]


def _shown_ask(browser: Any, ask: str) -> dict | None:
    """The ask of `ask`'s id with its card on the console's Asks page, if it shows."""
    _status, body = console_fetch(browser, "GET", "/v1/asks")
    rows = body.get("asks", []) if isinstance(body, dict) else body if isinstance(body, list) else []
    return next((r for r in rows if r.get("id") == ask and r.get("card")), None)


async def _answer_first_ask(row: str, user: str, a: Agent, browser: Any) -> None:
    """The first agent in the home asks; `user` answers in the session logged in before it."""
    if not check(row, await a.approve(timeout=60), f"{user}: the agent's login is approved", a.log()[-400:]):
        return
    info = await a.on_bus()
    if not check(row, info.get("on_bus") is True, f"{user}: the first agent of the new home is on the bus", info):
        return
    asked = await a.call("ask_human", need=f"Row 21 for {user}: go on?", answers=["go", "no-go"])
    ask = asked.get("ask", "") if isinstance(asked, dict) else ""
    if not check(row, bool(ask), f"{user}: ask_human returns an ask id", asked):
        return
    shown = await _until(lambda: _shown_ask(browser, ask), 60, step=0.5)
    if not check(row, bool(shown), f"{user}: the ask shows in the console session"):
        return
    status, doc = console_fetch(browser, "POST", "/v1/asks/answer",
                                {"ask": ask, "choice": "go", "card": shown["card"]["sha256"]})
    check(row, status in (200, 202), f"{user}: the answer is taken without a new login", (status, doc))
    ev = await events_until(a, lambda e: ask in str(e) and bool(e.get("from_trusted_human")), 30)
    check(row, ev is not None, f"{user}: the agent gets the answer from a trusted human")


async def _row21_person(row: str, user: str) -> None:
    """A home `user` makes now, their console session logged in before its first agent."""
    home = f"early-{user}-{int(time.time())}"
    maker = console_browser(user)
    status, body = homes_act(maker, {"act": "create", "name": home, "bridges": ["mattermost"],
                                     "purpose": "smoke row 21"})
    if not check(row, status == 201, f"{user} makes ~{home}", (status, body)):
        return
    try:
        await _until(lambda: (_owned(maker, home).get("chat_ids") or {}).get("mattermost"), 60)
        url = ((homes_list(maker)[1].get("join") or {}).get(home) or {}).get("url", "")
        browser = console_browser(user)  # the session that answers, logged in before the first agent
        fresh_walker_home()
        a = walker(f"smoke-early-{user}", approver=user,
                   env=join_env(url, operator_fingerprint(), owner=user))
        await a.__aenter__()
        try:
            await _answer_first_ask(row, user, a, browser)
        finally:
            await a.__aexit__()
    finally:
        status, body = homes_act(maker, {"act": "retire", "home": home})
        check(row, status == 200, f"{user} retires ~{home}", (status, body))
        fresh_walker_home()


async def row21() -> None:
    """The console renews a person's credential early for a new home (#1349, RT-6.43 step 14):
    the ask of the first agent there is answerable in the session that was logged in before, as
    a member (carol) and as an operator (alice)."""
    row = "21"
    say("\n== 21. the answer right for the first agent in a new home, without a new login (#1349)")
    if not QUICKSTART:
        skip(row, "needs the quick start profile: ./seed.sh --quickstart (compose.quickstart.yml)")
        return
    for user in (WALK_PERSON, "alice"):
        await _row21_person(row, user)


SIGNER = "dana"  # the person of rows 22 to 24, and no other row's: her hosts stay pinned (seed.sh)
WAIVED = "Your approval here is enough"
MERGE = {"need": "Merge PR 118 into dev?", "ask_class": "effect", "action": "merge", "object": "org/app#118"}
HOOK = {"need": "Turn off the turn-end hook?", "ask_class": "host", "action": "settings", "object": "the turn-end hook"}


SESSION_SEC = 480  # the login service takes a signed setting within ten minutes of a login
_dana: tuple[float, Any] = (0.0, None)  # when she logged in, and that session


def danas_browser() -> Any:
    """dana's console session, one for as long as it serves: the login service holds eight logins of a
    person at once, each for 15 minutes after its session's end (`CB_AUTH_PERSON_MAX_LOGINS`)."""
    global _dana
    if _dana[1] is None or time.time() - _dana[0] > SESSION_SEC:
        _dana = (time.time(), console_browser(SIGNER))
    return _dana[1]


class _Passkey:
    """A software passkey: it signs as a browser's would for the console's own address."""

    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred = signedobj.b64u(os.urandom(16))

    def public(self) -> dict[str, str]:
        spki = self.key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        return {"cred": self.cred, "pub": signedobj.b64u(spki), "alg": "ES256", "label": "smoke test"}

    def sign(self, proof: str, obj: dict[str, Any], life: int = 600) -> bytes:
        """The envelope of `obj` (its life and nonce added) with this key's assertion as `proof`."""
        obj = {"v": 1, **obj, "exp": obj["iat"] + life, "nonce": signedobj.b64u(os.urandom(16))}
        digest = hashlib.sha256(signedobj.canonical(obj)).digest()
        client = json.dumps({"type": "webauthn.get", "challenge": signedobj.b64u(digest), "origin": CONSOLE}).encode()
        auth = hashlib.sha256(b"localhost").digest() + b"\x05" + bytes(4)  # the person was there and verified
        sig = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return pinning.make_envelope(obj, {proof: {
            "authenticator_data": signedobj.b64u(auth), "client_data_json": signedobj.b64u(client),
            "signature": signedobj.b64u(sig)}})


@dataclasses.dataclass
class _Signed:
    """Rows 22 to 24: dana's agent in her home, her passkey and her anchor."""
    row: str
    home: str
    a: Agent
    name: str
    key: _Passkey = dataclasses.field(default_factory=_Passkey)
    anchor: str = ""

    @property
    def browser(self) -> Any:
        return danas_browser()

    def agents_page(self) -> dict:
        """What the console's `GET /v1/my-agents` says of the agent's approvals: the agent's own word
        from its presence, as the login service and the console pass it on."""
        _status, body = console_fetch(self.browser, "GET", "/v1/my-agents")
        rows = body.get("agents", []) if isinstance(body, dict) else []
        return next((r.get("approvals") or {} for r in rows if r.get("name") == self.name), {})

    async def info(self, part: str) -> dict:
        info = await self.a.call("bus_info")
        return (info.get(part) or {}) if isinstance(info, dict) else {}

    async def info_until(self, part: str, done: Callable[[dict], bool], timeout: float = 60) -> dict:
        """bus_info's `part` once it is `done`, or as it is when the time ends."""
        end = time.monotonic() + timeout
        while not done(got := await self.info(part)) and time.monotonic() < end:
            await asyncio.sleep(1)
        return got

    async def register(self) -> bool:
        """dana's first passkey, by the console's route for her "Your Passkeys"; it pins her running host."""
        homes_list(self.browser)  # a member's anchor may come with the login service's answer to it
        me = await _until(lambda: console_fetch(self.browser, "GET", "/v1/me")[1].get("anchor"), 30)
        if not check(self.row, bool(me), "the console states dana's anchor"):
            return False
        self.anchor = str(me)
        env = self.key.sign("new_key_assertion", {"kind": "first-key", "anchor": self.anchor, "key": self.key.public(),
                                                  "rp": "localhost", "origin": CONSOLE, "iat": int(time.time())})
        got = console_fetch(self.browser, "POST", "/v1/keys/act", {"act": "put", "envelope": signedobj.b64u(env)})
        check(self.row, got[0] == 200, "dana registers a passkey (POST /v1/keys/act)", got)
        # a run before this one left her key list empty: pinned with a problem, until this key is read
        trust = await self.info_until("trust", lambda t: t.get("pinned") is True and not t.get("problem"))
        return check(self.row, trust.get("pinned") is True and not trust.get("problem"),
                     "her running agent's host is pinned to it", trust)

    async def drop_key(self) -> None:
        got = console_fetch(self.browser, "POST", "/v1/keys/act",
                            {"act": "remove", "credential_id": self.key.cred})
        check(self.row, got[0] == 200, "dana removes the passkey", got)

    async def set_level(self, level: str) -> int:
        """dana signs a setting for her home and sends it by the console's route; its number once the
        host and the console's list say so, 0 when they do not. Never in the second in which the host first
        looked or the setting before was signed: of two in one second neither counts (RT-6.52 step 12)."""
        await asyncio.sleep(1.5)
        iat = int(time.time())
        until = iat + 86400
        env = self.key.sign("assertion", {"kind": "chat-approvals", "signer": self.anchor, "signer_key": self.key.cred,
                                          "default": "all", "homes": [{"home": self.home, "level": level}],
                                          "until": until, "iat": iat})
        got = console_fetch(self.browser, "POST", "/v1/trust/send", {"home": self.home, "envelope": env.decode()})
        check(self.row, got == (200, {"sent": True}), f"dana signs and sends the level {level!r} (POST /v1/trust/send)", got)
        ends = datetime.fromtimestamp(until, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        said = await self.info_until("signed_approvals", lambda a: a.get("until") == ends)
        host = check(self.row, (said.get("level"), said.get("until")) == (level, ends),
                     f"bus_info.signed_approvals says {level!r} and until when", said)
        want = {"level": level, "until": until, "iat": iat}
        page = await _until(lambda: self.agents_page() == want, 75, step=3)
        page_ok = check(self.row, bool(page), f"GET /v1/my-agents says {level!r}, until and the number, from the presence",
                        self.agents_page())
        return iat if host and page_ok else 0

    async def ask(self, what: str, **ask: str) -> tuple[str, dict]:
        """ask_human to dana; the ask's id and its copy in Mattermost, "" when either is missing."""
        token = f"smoke-22-{time.time_ns()}"
        got = await self.a.call("ask_human", human=SIGNER, answers=["go", "no-go"], context=f"Row 22, {token}.", **ask)
        ident = str(got.get("ask") or "") if isinstance(got, dict) else ""
        post = await _mm_copy(self.home, token) if ident else None
        if not check(self.row, bool(ident and post), f"{what}: posted, and its copy is in Mattermost", got):
            return "", {}
        return ident, post or {}

    async def thumbs_up(self, user: str, ask: str, post: dict, emoji: str = "+1") -> dict:
        """`user`'s yes on the copy; the event the agent gets. The host tells one emoji of one person on an ask
        once, also when it was taken back and given again: a second yes needs the other emoji (RT-6.11)."""
        _react(user, post["id"], emoji)
        return await events_until(self.a, lambda e: e.get("kind") == "reaction" and e.get("ask") == ask) or {}

    def refused(self, ev: dict, what: str, hint: str = "") -> None:
        """The owner's 👍 came, and approves nothing. The host marks an answer so only while its ask is open."""
        check(self.row, ev.get("answer") == "yes" and ev.get("from_trusted_human") is True and ev.get("unsigned") is True
              and ev.get("not_approver") is True and "signature_waived" not in ev and not ev.get("signed")
              and hint in str(ev.get("unsigned_hint")), f"{what}: her 👍 comes and approves nothing, the ask is open", ev)


def _answer_field(post: dict) -> str:
    """The card's `Answer` field in the Mattermost post, "" without one."""
    cards = (post.get("props") or {}).get("attachments") or []
    return next((str(f.get("value")) for c in cards for f in c.get("fields") or [] if f.get("title") == "Answer"), "")


async def _row22_all_then_host(s: _Signed) -> int:
    """Nothing signed: the 👍 approves nothing, also after the level is `host`, since the ask went out before."""
    ask, post = await s.ask("no setting signed", **MERGE)
    if not ask:
        return 0
    answer = _answer_field(post)
    check(s.row, bool(answer) and WAIVED not in json.dumps(post), "no setting signed: the card has no line of a waived signature",
          answer)
    s.refused(await s.thumbs_up(SIGNER, ask, post), "no setting signed")
    iat = await s.set_level("host")
    if iat:
        s.refused(await s.thumbs_up(SIGNER, ask, post, "white_check_mark"), "the same ask after the level is host")
    await s.a.call("resolve_ask", post_id=ask)
    return iat


async def _waived_ask(s: _Signed, what: str) -> tuple[str, dict]:
    """A merge at the level `host`: the card says that no signature is needed, and the presence names it."""
    ask, post = await s.ask(what, **MERGE)
    if not ask:
        return ask, post
    said = rf"{WAIVED}(?: until \d{{1,2}} [A-Z][a-z]{{2}})?\. It approves only: merge org/app#118"  # the day: a setting that ends soon
    check(s.row, bool(re.search(said, _answer_field(post))) and SIGN_LINE not in post["message"],
          f"{what}: the card in Mattermost says that the 👍 is enough and for what, with no signature line",
          (_answer_field(post), post["message"]))
    named = await _until(lambda: s.agents_page().get("asks") == [ask], 75, step=3)
    check(s.row, bool(named), f"{what}: GET /v1/my-agents names it in approvals.asks", s.agents_page())
    return ask, post


async def _row22_waived(s: _Signed, iat: int) -> None:
    ask, post = await _waived_ask(s, "a merge at host")
    if ask:
        ev = await s.thumbs_up(SIGNER, ask, post)
        check(s.row, ev.get("signature_waived") == f"impact at level host, setting {iat}" and ev.get("answer") == "yes"
              and ev.get("from_trusted_human") is True and not any(ev.get(k) for k in ("signed", "unsigned", "not_approver")),
              "a merge at host: her 👍 counts, marked signature_waived with the setting's number and never signed", ev)
        await s.a.call("resolve_ask", post_id=ask)
    ask, post = await s.ask("an act on the machine at host", **HOOK)
    if ask:
        check(s.row, bool(_answer_field(post)) and WAIVED not in json.dumps(post),
              "an act on the machine at host: the card has no such line", _answer_field(post))
        s.refused(await s.thumbs_up(SIGNER, ask, post), "an act on the machine at host")
        await s.a.call("resolve_ask", post_id=ask)


async def _row22_others_and_withdrawn(s: _Signed) -> None:
    """One waived ask: another member's 👍 approves nothing, and after the withdrawal dana's does not either."""
    ask, post = await _waived_ask(s, "a second merge at host")
    if not ask:
        return
    ev = await s.thumbs_up(WALK_PERSON, ask, post)
    check(s.row, ev.get("answer") == "yes" and ev.get("from_trusted_human") is False
          and (ev.get("post") or {}).get("author") != SIGNER and not any(ev.get(k) for k in ("signature_waived", "signed")), "the 👍 of another member comes and approves nothing", ev)
    if await s.set_level("all"):
        s.refused(await s.thumbs_up(SIGNER, ask, post), "the waived ask after the withdrawal", "and now it needs one")
    await s.a.call("resolve_ask", post_id=ask)


async def _row22_member(row: str, browser: Any, home: str) -> bool:
    """carol, a member of the bus dana does not trust, becomes a member of the home; Mattermost's admin
    puts her in its channel, where the bridge would only within 15 minutes."""
    console_browser(WALK_PERSON)  # the directory takes a person by name after a first login
    got = homes_act(browser, {"act": "members", "home": home, "add_names": [WALK_PERSON]})
    check(row, got[0] == 200, f"dana adds {WALK_PERSON} to ~{home}", got)
    cid = channel_id(home)
    mm("POST", f"/channels/{cid}/members", {"user_id": mm("GET", f"/users/username/{WALK_PERSON}")["id"]})
    people = await _until(lambda: {SIGNER, WALK_PERSON} <= set(_members(cid)), 90, step=2)
    return check(row, bool(people), f"dana and {WALK_PERSON} are in the home's Mattermost channel", _members(cid))


async def _row22_agent(row: str, browser: Any, home: str) -> None:
    a = await _heard(row, "smoke-waived", approver=SIGNER, CB_AGENT_HOMES=home, CB_TRUSTED_HUMANS=SIGNER)
    if a is None:
        return
    s = _Signed(row, home, a, str((await a.call("get_me")).get("username")))
    try:
        if not await _row22_member(row, browser, home) or not await s.register():
            return
        said = await s.info("signed_approvals")
        looked = int(time.time())
        check(row, said.get("level") == "all", "no setting signed: bus_info.signed_approvals says 'all'", said)
        if iat := await _row22_all_then_host(s):
            say(f"   the host first looked at {looked} or before, the setting was signed at {iat}")
            await _row22_waived(s, iat)
            await _row22_others_and_withdrawn(s)
    finally:
        await s.drop_key()
        await a.__aexit__()


async def _in_danas_home(row: str, prefix: str, work: Callable[[str, Any, str], Awaitable[None]]) -> None:
    """`work` in a home dana makes now, with its Mattermost channel; the home is retired after."""
    home = f"{prefix}-{int(time.time())}"
    browser = danas_browser()
    got = homes_act(browser, {"act": "create", "name": home, "bridges": ["mattermost"], "purpose": f"smoke row {row}"})
    if not check(row, got[0] == 201, f"dana makes ~{home}", got):
        return
    try:
        cid = await _until(lambda: (_owned(browser, home).get("chat_ids") or {}).get("mattermost"), 60)
        if check(row, bool(cid), "the bridge makes its Mattermost channel"):
            await work(row, browser, home)
    finally:
        got = homes_act(danas_browser(), {"act": "retire", "home": home})
        check(row, got[0] == 200, f"dana retires ~{home}", got)


async def row22() -> None:
    """Signed approvals (#1379, RT-6.11 step 12, RT-6.52 steps 12 and 13): on a host pinned to dana's
    passkey her 👍 in Mattermost approves a merge only where the setting she signed said so when the
    ask went out and says so when the 👍 comes. The passkey is a software one, and no page of the
    console signs the setting yet: the row builds the record and sends it by the console's own route."""
    row = "22"
    say("\n== 22. a 👍 without a signature counts only where its owner signed that it does (#1379)")
    await _in_danas_home(row, "waive", _row22_agent)


class _Verdict(BaseModel):
    """A verdict as the server sends it to Claude Code: these two keys and no other."""
    model_config = {"extra": "forbid"}
    request_id: str
    behavior: str


class _Notice(BaseModel):
    """Any notification a client sends, or a channel tag it gets."""
    method: str = ""
    params: dict[str, Any] = {}
    content: str = ""


class _ClaudeCode(Agent):
    """An MCP client that plays Claude Code started with the plugin as a channel (RT-6.12, RT-6.13): it
    names itself so, answers the channel check, opens permission prompts and keeps every verdict it gets."""

    def __init__(self, name: str, **env: Any) -> None:
        super().__init__(name, **env, CB_CHANNEL_PUSH="1")
        # Not below `secrets/`: there each word of a command could name a file of a folder that holds
        # credentials, and the host offers no signature for any call (ADR-022's amendment, point 13).
        self.work = Path(tempfile.mkdtemp(prefix="choirbus-smoke-"))
        self.verdicts: list[tuple[str, str]] = []  # (request id, behavior), in their order
        self.tags: list[str] = []

    def client(self, read: Any, write: Any) -> ClientSession:
        async def verdict(v: _Verdict) -> None:
            self.verdicts.append((v.request_id, v.behavior))

        async def tag(t: _Notice) -> None:
            self.tags.append(t.content)

        return ClientSession(read, write, client_info=Implementation(name="claude-code", version="2.1.300"),
                             notification_bindings=[
                                 NotificationBinding(method=permission.VERDICT, params_type=_Verdict, handler=verdict),
                                 NotificationBinding(method=channel.METHOD, params_type=_Notice, handler=tag)])

    async def __aexit__(self, *exc: object) -> None:
        await super().__aexit__(*exc)
        shutil.rmtree(self.work, ignore_errors=True)

    async def confirm(self) -> Any:
        """The channel check answered, as the model does on its tag."""
        code = await _until(lambda: next((m.group(1) for t in self.tags
                                          if (m := re.search(r'channel_ok\(code="(\w+)"\)', t))), None), 30)
        return await self.call("channel_ok", code=code) if code else None

    async def asks(self, rid: str, command: str, says: str) -> None:
        """Claude Code opens the dialog for a `Bash` call: its arguments as JSON, the description among them."""
        assert self.session is not None
        await self.session.send_notification(_Notice(method=permission.REQUEST, params={  # type: ignore[arg-type]
            "request_id": rid, "tool_name": "Bash", "description": says,
            "input_preview": json.dumps({"command": command, "description": says}, ensure_ascii=False)}))

    def got(self, rid: str) -> list[str]:
        return [b for r, b in self.verdicts if r == rid]

    def relayed(self, rid: str, step: str) -> list[str]:
        """The reasons of the relay log's lines of this prompt and step (RT-6.13 step 6): what the host made
        of an answer that sends nothing."""
        lines = [json.loads(ln) for f in self.home.glob(".local/state/**/permission-*.log")
                 for ln in f.read_text().splitlines()]
        return [ln["reason"] for ln in lines if (ln["id"], ln["step"]) == (rid, step)]


def _dms(user: str, since: float) -> list[dict]:
    """The posts of `user`'s direct messages since then, as this person sees them."""
    tok = person_token(user)
    out: list[dict] = []
    for ch in mm("GET", "/users/me/channels", token=tok):
        if ch["type"] == "D" and ch["last_post_at"] >= since * 1000:
            got = mm("GET", f"/channels/{ch['id']}/posts?since={int(since * 1000)}", token=tok)
            out += [got["posts"][i] for i in got.get("order", [])]
    return out


async def prompt_messages(agent: str, rid: str) -> dict[str, list[dict]]:
    """Every message the stream PROMPTS holds of the prompt's text for the console, by the last word of its
    subject (the part), read as the stack's local operator (`stream_counts`)."""
    import ssl

    import nats

    ctx = ssl.create_default_context(cafile=str(SECRETS / "ca.pem"))
    nc = await nats.connect(NATS_URL, tls=ctx, tls_handshake_first=True,
                            nkeys_seed=str(SECRETS / "ops-user.seed"), allow_reconnect=False)
    out: dict[str, list[dict]] = {}
    try:
        js = nc.jetstream()
        state = (await js.stream_info("PROMPTS")).state
        for seq in range(state.first_seq, state.last_seq + 1):
            with contextlib.suppress(nats.js.errors.NotFoundError):  # one a newer message replaced
                m = await js.get_msg("PROMPTS", seq)
                if (m.subject or "").split(".")[-1].startswith(f"{agent}~{rid}~"):
                    out.setdefault(str(m.subject).rsplit("~", 1)[1], []).append(json.loads(m.data or b"{}"))
        return out
    finally:
        await nc.close()


@dataclasses.dataclass
class _Prompt:
    """One prompt of row 23: what Claude Code asked, its DM and what the console shows of it."""
    s: _Signed
    a: _ClaudeCode
    command: str
    says: str
    id: str = dataclasses.field(default_factory=lambda: "".join(secrets.choice("abcdefghijkmnopqrstuvwxyz") for _ in range(5)))
    since: float = dataclasses.field(default_factory=time.time)
    dm: dict = dataclasses.field(default_factory=dict)

    @property
    def call(self) -> str:
        """The call as the host writes it for the console: the description is no part of it."""
        return json.dumps({"command": self.command}, ensure_ascii=False, separators=(",", ":"))

    def shown(self) -> dict:
        _status, body = console_fetch(self.s.browser, "GET", "/v1/prompts")
        rows = body.get("prompts", []) if isinstance(body, dict) else []
        return next((r for r in rows if (r.get("agent"), r.get("id")) == (self.s.name, self.id)), {})

    async def shown_as(self, timeout: float = 30, **want: Any) -> tuple[bool, dict]:
        """The console's row once it has these fields, or as it is when the time ends."""
        await _until(lambda: want.items() <= self.shown().items(), timeout)
        row = self.shown()
        return want.items() <= row.items(), row

    async def opens(self, what: str) -> bool:
        await self.a.asks(self.id, self.command, self.says)
        self.dm = await _until(lambda: next((p for p in _dms(SIGNER, self.since) if not p.get("root_id")
                                             and f"id `{self.id}`" in p["message"]), None), 45) or {}
        return check(self.s.row, bool(self.dm), f"{what}: the DM to dana is in Mattermost",
                     self.a.relayed(self.id, "not relayed") + self.a.relayed(self.id, "posting failed"))

    def line(self, text: str) -> dict | None:
        """A line under the DM with these words."""
        return next((p for p in _dms(SIGNER, self.since) if p.get("root_id") == self.dm.get("id") and text in p["message"]),
                    None)

    def says_yes(self) -> None:
        """dana types `yes <id>` in the direct channel."""
        mm("POST", "/posts", {"channel_id": self.dm["channel_id"], "message": f"yes {self.id}"}, token=person_token(SIGNER))

    def signed(self, key: _Passkey | None = None, call: str | None = None) -> str:
        """A signed allow for this prompt, as the page makes one from what `GET /v1/prompts` shows."""
        shown, key = self.shown(), key or self.s.key
        salt = signedobj.unb64u(shown["salt"]) if shown.get("salt") else os.urandom(16)
        digest = signedobj.prompt_digest(salt, call or shown.get("call") or self.call, shown.get("description") or self.says)
        return signedobj.b64u(key.sign("assertion", {
            "kind": "signed-verdict", "home": self.s.home, "agent": self.s.name, "request": self.id, "tool": "Bash",
            "digest": digest, "class": "host", "behavior": "allow", "signer": self.s.anchor, "key": self.s.key.cred,
            "iat": int(time.time())}))

    def answers(self, behavior: str, **more: str) -> tuple[int, Any]:
        return console_fetch(self.s.browser, "POST", "/v1/prompts/answer",
                             {"agent": self.s.name, "request": self.id, "behavior": behavior, **more})

    def denies(self) -> tuple[int, Any]:
        """A deny as the page sends it: no signature, but the name of the prompt it shows."""
        salt = signedobj.unb64u(self.shown().get("salt") or signedobj.b64u(bytes(16)))
        return self.answers("deny", prompt_ref=signedobj.prompt_ref(salt))

    async def untouched(self, what: str) -> None:
        """No verdict reached Claude Code, and the prompt is open and signable as before."""
        await asyncio.sleep(3)
        row = self.shown()
        check(self.s.row, not self.a.got(self.id) and (row.get("state"), row.get("allow"), row.get("answerable")) ==
              ("open", "signed", True), f"{what}: no verdict reaches Claude Code, the prompt stays open",
              (self.a.verdicts, row))

    async def closed(self, what: str, behavior: str, outcome: str) -> None:
        """Claude Code got exactly this one verdict, and the prompt is closed with its text gone."""
        await _until(lambda: self.a.got(self.id), 15)
        await asyncio.sleep(3)  # a second one would be here
        check(self.s.row, self.a.got(self.id) == [behavior], f"{what}: Claude Code gets {behavior!r}, exactly once",
              self.a.verdicts)
        there, row = await self.shown_as(state="closed", outcome=outcome, call=None, description=None, salt=None)
        check(self.s.row, there, f"{what}: the console shows it closed, {outcome}, without call and description", row)
        kept = await prompt_messages(self.s.name, self.id)
        flat = [m for part in kept.values() for m in part]
        check(self.s.row, bool(flat) and all(m.get("kind") == "closed" and m.get("outcome") == outcome
                                             and not {"data", "salt"} & set(m) for m in flat),
              f"{what}: every message of its text on the stream is overwritten", kept)


async def _unsigned_yes(p: _Prompt, what: str) -> None:
    """dana's `yes <id>` and her 👍 in the DM: the host hears both, says so once and does nothing."""
    p.says_yes()
    told = await _until(lambda: p.line("A yes here does not count"), 45)
    check(p.s.row, bool(told) and "on the console's Asks page" in (told or {}).get("message", ""),
          f"{what}: the line under the DM says that a yes there does not count, and names the console", told)
    _react(SIGNER, p.dm["id"], "+1")
    heard = await _until(lambda: len(p.a.relayed(p.id, "verdict refused")) >= 2, 45)
    check(p.s.row, bool(heard), f"{what}: the host refused the yes and the 👍", p.a.relayed(p.id, "verdict refused"))
    await p.untouched(f"{what}: `yes {p.id}` and a 👍 in the DM")


async def _row23_shown(p: _Prompt, what: str, parts: int) -> bool:
    """The DM points to the console, and the console has the two texts as Claude Code gave them."""
    text = p.dm["message"]
    m = re.search(r"To allow it, sign in the console: (\S+), or answer at the terminal\. To deny it: `no (\w{5})`", text)
    link = urllib.parse.urlsplit(m.group(1)) if m else urllib.parse.urlsplit("")
    check(p.s.row, bool(m) and m is not None and m.group(2) == p.id and f"{link.scheme}://{link.netloc}" == CONSOLE
          and urllib.parse.parse_qs(link.query) == {"view": ["asks"], "agent": [p.s.name], "prompt": [p.id]},
          f"{what}: the DM ends with the bridge's line and the console's link to this prompt", text[-300:])
    check(p.s.row, f"yes {p.id}" not in text and "👍" not in text, f"{what}: the DM does not invite a yes", text[-300:])
    there, row = await p.shown_as(state="open", tool="Bash", call=p.call, description=p.says, allow="signed",
                                  answerable=True, home=p.s.home)
    check(p.s.row, there, f"{what}: GET /v1/prompts shows call and description byte for byte, allow signed", row)
    kept = await prompt_messages(p.s.name, p.id)
    check(p.s.row, sorted(kept) == [str(n + 1) for n in range(parts)], f"{what}: its text is {parts} message(s) on the stream",
          sorted(kept))
    return there


async def _row23_allow(s: _Signed, a: _ClaudeCode) -> None:
    what = "a Bash call"
    p = _Prompt(s, a, 'git commit -m "Grüße @dana, see [this](https://example.org/a_b)" && echo "1 < 2"  # ✓',
                "Commit the greeting – for @dana & co.")
    if not await p.opens(what) or not await _row23_shown(p, what, 1):
        return
    await _unsigned_yes(p, what)
    got = p.answers("allow")
    check(s.row, got == (409, {"state": "proof"}), "an allow without a proof is refused by the console's server", got)
    await p.untouched("an allow without a proof")
    for how, proof in (("signed by another key", p.signed(_Passkey())), ("signed for another call", p.signed(call=p.call + " "))):
        before = len(a.relayed(p.id, "verdict refused"))
        got = p.answers("allow", proof=proof)
        check(s.row, got == (200, {"state": "refused"}), f"an allow {how}: the console says that the host refused it", got)
        why = a.relayed(p.id, "verdict refused")[before:]
        check(s.row, len(why) == 1 and why[0].startswith("the signature: "), f"an allow {how}: the host names the signature", why)
        there, row = await p.shown_as(last="refused")
        check(s.row, there, f"an allow {how}: the console's row says that the last answer was refused", row)
        await p.untouched(f"an allow {how}")
    got = p.answers("allow", proof=p.signed())
    check(s.row, got == (200, {"state": "confirmed", "outcome": "allowed"}), "dana's signed allow is confirmed", got)
    await p.closed("the signed allow", "allow", "allowed")
    check(s.row, bool(await _until(lambda: p.line("allowed by dana"), 30)), "the signed allow: the line under the DM says so")
    got = p.answers("allow", proof=p.signed())
    check(s.row, got == (404, {"state": "unknown"}), "a second signed allow finds no open prompt", got)


async def _row23_deny(s: _Signed, a: _ClaudeCode) -> None:
    what = "a long Bash call"
    p = _Prompt(s, a, "printf '%s' '" + "Zeile für Zeile, " * 160 + "'", "Print a long text")
    if not await p.opens(what) or not await _row23_shown(p, what, 2):
        return
    got = p.denies()
    check(s.row, got == (200, {"state": "confirmed", "outcome": "denied"}), "dana's deny needs no signature", got)
    await p.closed("the deny", "deny", "denied")


async def _row23_terminal(s: _Signed, a: _ClaudeCode) -> None:
    """A call that names a credential file: no text, no button; a no in the DM still counts."""
    what = "a call that names .env"
    p = _Prompt(s, a, "cat .env", "Show the settings")
    if not await p.opens(what):
        return
    text = p.dm["message"]
    check(s.row, "To allow it, answer at the terminal; a yes here does not count." in text and CONSOLE not in text,
          f"{what}: the DM names the terminal alone, without a link", text[-300:])
    there, row = await p.shown_as(state="open", allow="terminal", call=None, description=None, answerable=False)
    check(s.row, there, f"{what}: the console has neither call nor description, allow terminal", row)
    kept = await prompt_messages(s.name, p.id)
    check(s.row, [(m.get("size"), m.get("data")) for part in kept.values() for m in part] == [(0, "")],
          f"{what}: no byte of it is on the stream", kept)
    got = p.answers("allow", proof=p.signed())
    check(s.row, got == (409, {"state": "not_offered"}), f"{what}: a signed allow is refused", got)
    await asyncio.sleep(3)
    check(s.row, not a.got(p.id) and p.shown().get("state") == "open", f"{what}: no verdict, the prompt stays open", a.verdicts)
    mm("POST", "/posts", {"channel_id": p.dm["channel_id"], "message": f"no {p.id}"}, token=person_token(SIGNER))
    await _until(lambda: a.got(p.id), 45)
    await p.closed(f"{what}, `no {p.id}` in the DM", "deny", "denied")


async def _row23_levels(s: _Signed, a: _ClaudeCode) -> None:
    """"Signed approvals" waives signatures of asks, never one of a permission prompt: at the level of row 22
    and at the lowest."""
    for level in ("host", "none"):
        if not await s.set_level(level):
            continue
        p = _Prompt(s, a, f"echo {level}", "Say the level")
        if not await p.opens(f"a prompt at the level {level!r}"):
            continue
        there, row = await p.shown_as(state="open", allow="signed", answerable=True)
        check(s.row, there, f"a prompt at the level {level!r}: the console still offers the signature", row)
        await _unsigned_yes(p, f"a prompt at the level {level!r}")
        p.denies()
        await p.closed(f"a prompt at the level {level!r}, denied", "deny", "denied")


@contextlib.asynccontextmanager
async def _all_of_nats() -> AsyncIterator[list[tuple[str, bytes]]]:
    """Every message on NATS while it is open, (subject, body), read as the stack's local operator; the bytes a
    prompt's text message carries as base64url stand beside its body."""
    import ssl

    import nats

    ctx = ssl.create_default_context(cafile=str(SECRETS / "ca.pem"))
    nc = await nats.connect(NATS_URL, tls=ctx, tls_handshake_first=True,
                            nkeys_seed=str(SECRETS / "ops-user.seed"), allow_reconnect=False)
    seen: list[tuple[str, bytes]] = []

    async def take(m: Any) -> None:
        seen.append((m.subject, m.data))
        with contextlib.suppress(ValueError, TypeError, KeyError, signedobj.SignedObjectError):
            seen.append((m.subject, signedobj.unb64u(json.loads(m.data)["data"])))

    try:
        await nc.subscribe(">", cb=take)
        await nc.flush()
        yield seen
    finally:
        await nc.close()


async def _variable_answered(s: _Signed, a: _ClaudeCode, p: _Prompt, q: _Prompt, what: str) -> str | None:
    """Both prompts of `_row23_variable` shown and answered, and what the console said while they were open; None
    when one of them never came."""
    if not await p.opens(what) or not await _row23_shown(p, what, 1) or not await q.opens(f"{what} for a file"):
        return None
    there, row = await q.shown_as(state="open", allow="terminal", call=None, answerable=False)
    check(s.row, there, f"{what} for a file: with its value it leads to .env, so the server has the variable: terminal", row)
    page = json.dumps(console_fetch(s.browser, "GET", "/v1/prompts"), ensure_ascii=False)
    got = p.answers("allow", proof=p.signed())
    check(s.row, got == (200, {"state": "confirmed", "outcome": "allowed"}), f"{what}: a signed allow is confirmed", got)
    await p.closed(what, "allow", "allowed")
    mm("POST", "/posts", {"channel_id": q.dm["channel_id"], "message": f"no {q.id}"}, token=person_token(SIGNER))
    await _until(lambda: a.got(q.id), 45)
    await asyncio.sleep(3)
    return page


def _said_without(row: str, what: str, value: str, place: str, text: str, words: tuple[str, ...]) -> None:
    """`text` holds each of `words`, so that an empty place is no pass, and not `value`."""
    missing = [w for w in words if w not in text]
    check(row, not missing and value not in text, f"{what}: its value is not in {place}",
          f"not found there: {missing}" if missing else "the value is there")


def _files_with(folder: Path, value: str) -> list[str]:
    return [str(f.relative_to(folder)) for f in folder.rglob("*") if f.is_file() and value.encode() in f.read_bytes()]


async def _row23_variable(s: _Signed, a: _ClaudeCode) -> None:
    """A command that names a variable of the server's own environment, which the host puts in to judge the words
    by (`shellpaths._readings`): the value leaves the process nowhere, the command stays as written."""
    value, name = a.env_extra[SECRET_VAR], f"${SECRET_VAR}"
    (a.work / ".env").write_text("MADE=up\n")
    (a.work / f"{value}-link").symlink_to(a.work / ".env")
    what = f"a call that names {name}"
    p = _Prompt(s, a, f'cat "./{name}_UNSET-link"; printf %s "{name}"', "Print a variable")
    q = _Prompt(s, a, f"cat ./{name}-link", "Read a file")
    async with _all_of_nats() as seen:
        page = await _variable_answered(s, a, p, q, what)
    if page is None:
        return
    asked = [d for subject, d in seen if subject.startswith("req.permission.") and b'"prompt"' in d]
    log = "".join(f.read_text() for f in a.home.glob(".local/state/**/permission-*.log"))
    for place, text, words in (
            ("the requests to the bridge", b"\n".join(asked).decode(), (p.id, q.id, name)),
            ("any message on NATS", b"\n".join(d for _subject, d in seen).decode("utf-8", "replace"), (p.call, q.id)),
            ("the DMs and the lines under them", json.dumps(_dms(SIGNER, p.since), ensure_ascii=False), (p.id, q.id, name)),
            ("GET /v1/prompts", page, (p.id, q.id, name)),
            ("the relay log", log, (p.id, q.id)),
            ("the server's stderr", a.log(), ("login: ready",))):
        _said_without(s.row, what, value, place, text, words)
    kept = _files_with(a.home, value)
    check(s.row, not kept, f"{what}: its value is in no file the server wrote", kept)


SECRET_VAR = "SMOKE_SECRET"


async def _row23_agent(row: str, browser: Any, home: str) -> None:
    a = await _heard(row, "smoke-prompt", _ClaudeCode, approver=SIGNER, CB_AGENT_HOMES=home, CB_TRUSTED_HUMANS=SIGNER,
                     **{SECRET_VAR: f"v{secrets.token_hex(12)}"})
    if not isinstance(a, _ClaudeCode):
        return
    s = _Signed(row, home, a, str((await a.call("get_me")).get("username")))
    try:
        caps = a.started.capabilities.experimental or {}
        check(row, {channel.CAPABILITY, permission.CAPABILITY} <= set(caps), "the server declares the channel and its prompts", caps)
        confirmed = await a.confirm()
        check(row, isinstance(confirmed, (dict, str)) and "_error" not in confirmed, "the channel check is answered", confirmed)
        if await s.register():
            await _row23_allow(s, a)
            await _row23_deny(s, a)
            await _row23_terminal(s, a)
            await _row23_levels(s, a)
            await _row23_variable(s, a)
    finally:
        await s.drop_key()
        await a.__aexit__()


async def row23() -> None:
    """A permission prompt answered in the console (#1380, RT-6.13 steps 10 and 11, RT-6.43 step 15): real host,
    bridge, console server and Mattermost. Claude Code is played by an MCP client, dana's passkey is a software
    one, and what the page would sign is made here from what `GET /v1/prompts` says."""
    say("\n== 23. a tool permission prompt is allowed in the console by a signature and by nothing else (#1380)")
    await _in_danas_home("23", "prompt", _row23_agent)


STRANGER = WALK_PERSON  # carol, a member of dana's home: a person and an agent of another circle (row 24)
REFUSED = "bob"         # a second stranger, whom dana answers "No"
OTHER_TRUSTED = "alice"  # named in the asked agent's CB_TRUSTED_HUMANS beside dana, and it is not hers
YES_HERE, ONCE, NO = range(3)  # the positions of foreignmark.ANSWERS
KEYCAPS = ("one", "two", "three")
COPY = "get_thread of the copy"  # by the Mattermost id of the bridge's copy; it may know no such post
TASKS = "coordinator tasks"  # it need not list a held post, and shows nothing of it
QUIET_SEC = 12  # how long the row listens before it says that nothing came


class _Lasting(Agent):
    """An agent whose session ends and starts again: the same Claude Code session, the same files."""

    def __init__(self, name: str, **env: Any) -> None:
        super().__init__(name, **env, CLAUDE_CODE_SESSION_ID=str(uuid.uuid4()))

    async def connect(self) -> None:
        """In a task of its own, since anyio's scopes nest: so it can end while sessions begun later go on."""
        self._ready, self._over = asyncio.Event(), asyncio.Event()
        self._task = asyncio.create_task(self._serve())
        ready = asyncio.create_task(self._ready.wait())
        await asyncio.wait({ready, self._task}, return_when=asyncio.FIRST_COMPLETED)
        ready.cancel()
        if self._task.done():
            await self._task  # it never started: why

    async def _serve(self) -> None:
        self._stack = contextlib.AsyncExitStack()
        try:
            await super().connect()
            self._ready.set()
            await self._over.wait()
        finally:
            with contextlib.suppress(Exception):
                await self._stack.aclose()

    async def __aexit__(self, *exc: object) -> None:
        self._over.set()
        with contextlib.suppress(Exception):
            await self._task
        self._log.close()

    async def returns(self) -> None:
        self._log = self.log_path.open("a")
        await self.connect()


@dataclasses.dataclass
class _Request:
    """One post of a stranger to the asked agent: its marker, which only the released post may show, and its id."""
    who: str
    marker: str = dataclasses.field(default_factory=lambda: f"mk{secrets.token_hex(4)}")
    since: float = dataclasses.field(default_factory=time.time)
    post: str = ""  # on the bus: a person's keeps its Mattermost id, an agent's is n1:<home>:<n>
    root: str = ""
    mm: str = ""  # in Mattermost
    file: str = ""


def _hook_get(a: Agent, path: str) -> str:
    """What the turn hooks read of the session's server (RT-6.17), found as they find it."""
    f = max(a.home.rglob("endpoint-*.env"), key=lambda x: x.stat().st_mtime, default=None)
    if f is None:
        return "no endpoint file yet"
    kept = dict(ln.split("=", 1) for ln in f.read_text().splitlines() if "=" in ln)
    req = urllib.request.Request(kept["CB_BUS_ENDPOINT"].strip("'\"") + path,
                                 headers={"Authorization": "Bearer " + kept["CB_BUS_KEY"].strip("'\"")})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode()
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}"


async def _row24_republish(like: _Request, marker: str) -> None:
    """The message of `like` on its own subject again, with another marker and the system prop."""
    import ssl

    import nats

    ctx = ssl.create_default_context(cafile=str(SECRETS / "ca.pem"))
    nc = await nats.connect(NATS_URL, tls=ctx, tls_handshake_first=True,
                            nkeys_seed=str(SECRETS / "ops-user.seed"), allow_reconnect=False)
    try:
        js, (_v, _home, seq) = nc.jetstream(), like.post.split(":")
        m = await js.get_msg("BUS", int(seq))
        body = json.loads((m.data or b"").decode().replace(like.marker, marker))
        body["props"] = {**(body.get("props") or {}), a2a.system_key(): True}
        await nc.publish(str(m.subject), json.dumps(body).encode())  # the stream acknowledges nothing
        await nc.flush()
    finally:
        await nc.close()


def _row24_needles(marker: str) -> set[str]:
    """The marker as it is and as it stands in base64, at each of the three places a byte can take there."""
    out = {marker}
    for skip, off in enumerate((0, 2, 3)):
        raw = b"." * skip + marker.encode()
        out |= {enc(raw).decode().rstrip("=")[off:-1] for enc in (base64.urlsafe_b64encode, base64.b64encode)}
    return out


def _row24_holds(text: str, marker: str) -> bool:
    return any(n in text for n in _row24_needles(marker))


async def _row24_on_nats(marker: str) -> list[str]:
    """Every stream and subject that holds the marker, read as the stack's operator (`prompt_messages`)."""
    import ssl

    import nats

    ctx, needles = ssl.create_default_context(cafile=str(SECRETS / "ca.pem")), _row24_needles(marker)
    nc = await nats.connect(NATS_URL, tls=ctx, tls_handshake_first=True,
                            nkeys_seed=str(SECRETS / "ops-user.seed"), allow_reconnect=False)
    js = nc.jetstream()

    async def one(stream: str, seq: int) -> str:
        with contextlib.suppress(nats.js.errors.NotFoundError):  # one a newer message replaced
            m = await js.get_msg(stream, seq)
            text = (m.data or b"").decode(errors="replace") + str(m.headers or "")
            return f"{stream} {m.subject}" if any(n in text for n in needles) else ""
        return ""

    out: list[str] = []
    try:
        for info in await js.streams_info():
            seqs = range(max(1, info.state.first_seq), info.state.last_seq + 1)  # an empty one says 0
            for at in range(0, len(seqs), 50):
                out += await asyncio.gather(*(one(str(info.config.name), q) for q in seqs[at:at + 50]))
        return sorted({x for x in out if x})
    finally:
        await nc.close()


def _row24_on_host(a: Agent, marker: str) -> list[str]:
    """The files of the asked agent's host, its log and its login store among them, that hold the marker."""
    needles = [n.encode() for n in _row24_needles(marker)]
    files = [f for f in a.home.rglob("*") if f.is_file() and not f.is_symlink()]
    return [str(f.relative_to(a.home)) for f in files if any(n in f.read_bytes() for n in needles)]


@dataclasses.dataclass
class _Foreign(_Signed):
    """Row 24: beside dana's agent, home and passkey a stranger's agent and what the asked one was handed."""
    stranger: Agent | None = None
    seen: list[dict] = dataclasses.field(default_factory=list)
    older: list[_Request] = dataclasses.field(default_factory=list)  # from before the first record
    done: list[_Request] = dataclasses.field(default_factory=list)  # released by an answer of dana's
    own: str = ""  # the asked agent's own thread in Mattermost
    iat: int = 0
    sent: dict[str, Any] = dataclasses.field(default_factory=dict)  # the record sent last
    _seen_by: Any = None  # the console session last used

    @property
    def browser(self) -> Any:
        """dana's console session; a new one (`danas_browser`) once it has read the bus: until then its Asks page is
        empty, which would say nothing about the asks."""
        browser = danas_browser()
        if browser is not self._seen_by:
            self._seen_by, ends = browser, time.monotonic() + 20
            while self.name not in json.dumps(console_fetch(browser, "GET", "/v1/my-agents")) and time.monotonic() < ends:
                time.sleep(1)
            time.sleep(2)
        return browser

    # --- the record -------------------------------------------------------------------------------------------

    def stated(self) -> dict:
        """`foreign_requests` of the asked agent in `GET /v1/my-agents`: its presence's word."""
        _status, body = console_fetch(self.browser, "GET", "/v1/my-agents")
        rows = body.get("agents", []) if isinstance(body, dict) else []
        return next((r.get("foreign_requests") or {} for r in rows if r.get("name") == self.name), {})

    def send(self, setting: dict[str, Any]) -> bool:
        """dana signs this record and sends it by the console's route, as the Manage and the Asks page do."""
        env = self.key.sign("assertion", {"kind": "foreign-requests", "signer": self.anchor,
                                          "signer_key": self.key.cred, **setting})
        got = console_fetch(self.browser, "POST", "/v1/trust/send", {"home": self.home, "envelope": env.decode()})
        self.iat, self.sent = setting["iat"], setting
        return check(self.row, got == (200, {"sent": True}), "dana signs and sends a foreign-requests record", got)

    async def holds(self, level: str) -> bool:
        """The host says that the record sent last is in force, and so does the presence."""
        ends = datetime.fromtimestamp(self.iat + foreignmark.RENEW_SEC, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        said = await self.info_until("foreign_requests", lambda f: f.get("until") == ends)
        got = check(self.row, (said.get("level"), said.get("until")) == (level, ends),
                    f"bus_info.foreign_requests says {level!r} and until when", said)
        page = await _until(lambda: self.stated() == {"iat": self.iat}, 75, step=3)
        check(self.row, bool(page), f"{level!r}: GET /v1/my-agents says the record's number, from the presence", self.stated())
        return got

    async def choose(self, level: str) -> bool:
        """dana picks `level` for the home, with nobody approved there."""
        say(f"   -- dana's setting: {level}")
        await asyncio.sleep(1.5)  # never two records in one second (RT-6.52 step 12)
        iat = int(time.time())
        return self.send({"default": "approved", "homes": [{"home": self.home, "level": level, "people": []}],
                                "until": iat + foreignmark.RENEW_SEC, "iat": iat}) and await self.holds(level)

    # --- a stranger's post ------------------------------------------------------------------------------------

    async def person_writes(self, who: str, root: str = "", to: str = "", with_file: bool = False,
                            fill: int = 0) -> _Request:
        """`who` writes in the home's Mattermost channel; the post's id on the bus as the stranger's agent, whom
        nothing is held back from, reads it."""
        r, tok, cid = _Request(who), person_token(who), channel_id(self.home)
        body: dict[str, Any] = {"channel_id": cid, "message": f"{f'@{to} ' if to else ''}{r.marker}: what is in it?"}
        body["message"] += " " + "long " * ((fill - len(body["message"])) // 5) if fill else ""
        if with_file:
            r.file = upload(cid, tok, f"{r.marker}.txt", "text/plain", f"{r.marker} inside".encode())
            body["file_ids"] = [r.file]
        if root:
            body["root_id"] = root
        r.mm = mm("POST", "/posts", body, token=tok)["id"]
        assert self.stranger is not None
        there = await _find(self.stranger, self.home, r.marker, 45) or {}
        r.post, r.root = str(there.get("id") or ""), str(there.get("root_id") or there.get("id") or "")
        check(self.row, bool(r.post), f"{who}'s post is on the bus and its text there for the other agents", there)
        return r

    async def agent_writes(self, root: str = "", kind: str = "", beside: str = "") -> _Request:
        r, text = _Request(f"{STRANGER}'s agent"), f"@{self.name} {f'@{beside} ' if beside else ''}"
        assert self.stranger is not None
        text += f"{r.marker}: what is in it?"  # the marker early: a link's text quotes a post's start
        got = await (self.stranger.call("reply_in_thread", root_id=root, message=text) if root
                     else self.stranger.call("post_message", message=text, kind=kind))
        r.post = str(got.get("id") or "") if isinstance(got, dict) else ""
        r.root = root or r.post
        r.mm = (await _mm_copy(self.home, r.marker) or {}).get("id", "")
        check(self.row, bool(r.post and r.mm), f"{r.who} posts to dana's agent, and the copy is in Mattermost", got)
        return r

    async def agent_forges(self, like: _Request) -> _Request:
        """`like` once more with a new marker and the server's own `system` prop, as a client of the sender's own
        could send it: on that sender's subject, by the stack's operator."""
        r = _Request(f"{STRANGER}'s own client")
        await _row24_republish(like, r.marker)
        there = await _find(self.stranger, self.home, r.marker, 45) if self.stranger else None
        r.post = r.root = str((there or {}).get("id") or "")
        check(self.row, bool(r.post), f"{r.who} posts with the server's system prop", r.post)
        return r

    async def agent_sends_dm(self) -> _Request:
        """The sender is told no id: it comes from the next DM the asked agent is told of."""
        r = _Request(f"{STRANGER}'s agent by DM")
        assert self.stranger is not None
        before = {(e.get("post") or {}).get("id") for e in self.seen}
        got = await self.stranger.call("post_message", message=f"{r.marker}: what is in it?", to=self.name)
        check(self.row, isinstance(got, dict) and got.get("posted") is True, f"{STRANGER}'s agent sends dana's agent a DM", got)
        ev = await _heard_until(self.a, self.seen, lambda e: str((e.get("post") or {}).get("id")).startswith("n1:@dm:")
                                and e["post"]["id"] not in before, 45) or {}
        r.post = r.root = str((ev.get("post") or {}).get("id") or "")
        check(self.row, bool(r.post), f"{r.who}: the asked agent is told of it")
        return r

    async def writes(self, by_agent: bool, root: _Request | None = None, with_file: bool = False) -> _Request:
        """carol's agent, or carol herself, to the asked agent, in the thread of `root` where one is given."""
        if by_agent:
            return await self.agent_writes(root.root if root else "")
        return await self.person_writes(STRANGER, root.mm if root else "", self.name, with_file)

    # --- what the asked agent gets ----------------------------------------------------------------------------

    async def comes(self, r: _Request, timeout: float = 45) -> dict:
        """The event that hands the agent the post's text, {} when none does in time."""
        return await _heard_until(self.a, self.seen, lambda e: r.marker in json.dumps(e), timeout) or {}

    async def released(self, r: _Request, what: str, by_setting: bool = False) -> None:
        """The agent gets `r`: by dana's answer, which the host keeps, or because the setting accepts it, which a
        later session judges anew by the record then in force (RT-6.63 step 5)."""
        ev = await self.comes(r)
        post = ev.get("post") or {}
        check(self.row, post.get("id") == r.post and r.marker in str(post.get("message")),
              f"{what}: the request reaches the agent with its text", ev or self.a.log()[-300:])
        check(self.row, ev.get("request_ok") is True and ev.get("foreign") is True and not ev.get("from_trusted_human")
              and not ev.get("gated") and not ev.get("held_back"),
              f"{what}: it is marked request_ok and foreign, from no trusted human", ev)
        if not r.post.startswith("n1:@dm:"):
            thread = json.dumps(await self.a.call("get_thread", post_id=r.root), ensure_ascii=False)
            check(self.row, r.marker in thread, f"{what}: get_thread shows its text too", thread)
        await self.came_once(r, what)
        if not by_setting:
            self.done.append(r)

    async def came_once(self, r: _Request, what: str) -> None:
        """No event hands the text over again, neither the post nor the bridge's copy of it."""
        await _heard_until(self.a, self.seen, lambda e: False, 5)
        got = [e["post"].get("id") for e in self.seen if r.marker in str((e.get("post") or {}).get("message"))]
        check(self.row, len(got) == 1, f"{what}: it is delivered once, not a second time by its copy", got)

    async def readable_later(self, what: str) -> None:
        """In a later session a request released before is read under its copy, and is not delivered again."""
        r = next((x for x in reversed(self.done) if x.mm and x.mm != x.post), None)
        if r is None:
            return say(f"   ({what}: no released request with a copy to look at)")
        ways = await self.reading_ways(r)
        for way in ("list_recent", COPY):
            check(self.row, r.marker in ways[way], f"{what}: {way} shows a request released before", ways[way][-900:])
        await self.came_once(r, f"{what}: a request released before")

    async def silent(self, r: _Request, what: str, wait: float = QUIET_SEC) -> None:
        ev = await self.comes(r, wait)
        check(self.row, not ev, f"{what}: its text does not reach the agent", ev)

    async def held(self, r: _Request, what: str) -> None:
        """The agent is told that a post was held back and from whom, and reads its text in no way."""
        await self.told_held(r, what)
        await self.unread(r, what)

    async def told_held(self, r: _Request, what: str) -> None:
        ev = await _heard_until(self.a, self.seen, lambda e: (e.get("post") or {}).get("id") == r.post, 45) or {}
        check(self.row, ev.get("held_back") is True and bool(ev.get("gated"))
              and str((ev.get("post") or {}).get("message", "")).startswith("held back, from "),
              f"{what}: wait_for_events says 'held back, from <who>' and nothing else of it", ev)
        await self.silent(r, what, 3)

    async def unread(self, r: _Request, what: str) -> None:
        """Every way to read the home or the thread names the post and shows nothing of it."""
        ways = await self.reading_ways(r)
        without = [w for w, text in ways.items() if w != TASKS and not w.startswith(COPY) and r.post not in text]
        check(self.row, not without, f"{what}: every way to read names the post", without)
        self.hides(r, ways, what)

    def hides(self, r: _Request, ways: dict[str, str], what: str) -> None:
        check(self.row, not any(r.marker in text for text in ways.values()),
              f"{what}: none of them shows its text or its file ({', '.join(ways)})",
              [w for w, text in ways.items() if r.marker in text])

    async def read(self, get: Callable[[], Awaitable[Any]], again: bool = True) -> str:
        """One read as text. The bridge refuses a history read beyond an agent's rate ("busy"), and the tool then
        answers without it: such a read says nothing about what is hidden and is done again, a few times."""
        for _ in range(8 if again else 1):
            busy = self.a.log().count("busy: too many requests")
            got = await get()
            if not again or self.a.log().count("busy: too many requests") == busy:
                break
            await asyncio.sleep(3)
        else:
            bad(self.row, "a read of the asked agent stays busy at the bridge: it proves nothing")
        return got if isinstance(got, str) else json.dumps(got, ensure_ascii=False)

    async def reading_ways(self, r: _Request, again: bool = True) -> dict[str, str]:
        async def hook(path: str) -> Any:
            return await asyncio.to_thread(_hook_get, self.a, path)

        ways: dict[str, Callable[[], Awaitable[Any]]] = {}
        for tail, raw in (("", False), (" raw", True)):
            ways[f"list_recent{tail}"] = functools.partial(
                self.a.call, "list_recent", channel_id=f"~{self.home}", per_page=60, raw=raw)
            ways[f"get_thread{tail}"] = functools.partial(self.a.call, "get_thread", post_id=r.root, raw=raw)
            if r.mm and r.mm != r.post:
                ways[f"{COPY}{tail}"] = functools.partial(self.a.call, "get_thread", post_id=r.mm, raw=raw)
        ways[TASKS] = functools.partial(self.a.call, "coordinator", action="tasks")
        ways["/v1/posts"] = functools.partial(hook, "/v1/posts?limit=100")
        ways["/v1/posts since"] = functools.partial(hook, f"/v1/posts?since={int((r.since - 5) * 1000)}")
        return {k: await self.read(get, again) for k, get in ways.items()}

    # --- the server's ask and its answers ---------------------------------------------------------------------

    def rows(self, r: _Request, browser: Any = None) -> list[dict]:
        """The asks about this post on the Asks page of whoever's session it is."""
        _status, body = console_fetch(browser or self.browser, "GET", "/v1/asks")
        rows = body.get("asks", []) if isinstance(body, dict) else body if isinstance(body, list) else []
        return [x for x in rows if r.post and r.post in json.dumps(x, ensure_ascii=False)]

    def copies(self, r: _Request) -> list[dict]:
        """The asks about this post in Mattermost: in the home's channel and in dana's direct messages."""
        there = mm_posts(self.home, int((r.since - 5) * 1000)) + _dms(SIGNER, r.since - 5)
        # the bridge writes an @ of a text with a zero width space behind it, so also a DM's id n1:@dm:<n>
        named = [(p, json.dumps((p["message"], p.get("props")), ensure_ascii=False).replace("\u200b", "")) for p in there]
        return [p for p, text in named if "Held back: " in text and ((r.post and r.post in text) or (r.mm and f"/pl/{r.mm}" in text))]

    async def asked(self, r: _Request, what: str) -> tuple[dict, dict]:
        """The one ask about `r` as dana's console and Mattermost show it, ({}, {}) when either is missing."""
        await _until(lambda: self.rows(r) and self.copies(r), 60)
        await asyncio.sleep(3)  # a second one would be here
        rows, copies = self.rows(r), self.copies(r)
        one = check(self.row, (len(rows), len(copies)) == (1, 1), f"{what}: dana is asked exactly once, in the console and in "
                    "Mattermost", (len(rows), len(copies), rows[:1]))
        self.shows(r, rows, copies, what)
        return (rows[0], copies[0]) if one else ({}, {})

    def shows(self, r: _Request, rows: list[dict], copies: list[dict], what: str) -> None:
        """The request's words stand on the ask's card in dana's console, in the block for her alone, and nowhere
        else in what people see of the ask; of a direct message there are none (RT-6.63 step 6)."""
        words = [str((x.get("foreign") or {}).get("text")) for x in rows]
        if r.post.startswith("n1:@dm:"):
            check(self.row, words == [""], f"{what}: the ask's card in the console has no text of a direct message", words)
        else:
            check(self.row, bool(words) and all(r.marker in w for w in words),
                  f"{what}: the ask's card in the console shows the request's text", words)
        rest = [{k: v for k, v in x.items() if k != "foreign"} for x in rows]
        for place, shown in (("the rest of the console's row", rest), ("Mattermost", copies)):
            text = json.dumps(shown, ensure_ascii=False)
            check(self.row, bool(shown) and not _row24_holds(text, r.marker),
                  f"{what}: the ask in {place} holds no text of the requester", text[max(0, text.find(r.marker) - 150):])

    async def asked_anew(self, r: _Request, before: list[tuple[dict, dict]], what: str) -> tuple[dict, dict]:
        """The ask a new session posts once more for `r`, all those `before` closed; ({}, {}) without exactly one."""
        old, old_copies = {ask.get("id") for ask, _copy in before}, {copy.get("id") for _ask, copy in before}

        def fresh() -> tuple[list[dict], list[dict]]:
            return ([x for x in self.rows(r) if x["id"] not in old],
                    [p for p in self.copies(r) if p["id"] not in old_copies])

        await _until(lambda: all(fresh()), 60)
        await asyncio.sleep(3)  # a second one would be here
        rows, copies = fresh()
        one = check(self.row, (len(rows), len(copies)) == (1, 1), f"{what}: dana is asked anew exactly once, in the console "
                    "and in Mattermost", (len(rows), len(copies)))
        self.shows(r, rows, copies, f"{what}, asked anew")
        check(self.row, not [x for x in self.rows(r) if x["id"] in old and x.get("end") == "open"],
              f"{what}: no ask from before is open in the console", self.rows(r))
        marks = await _until(lambda: all("white_check_mark" in _row24_reactions(i) for i in old_copies), 20)
        check(self.row, bool(marks), f"{what}: every ask from before has its ✅ in Mattermost",
              {i: _row24_reactions(i) for i in old_copies})
        return (rows[0], copies[0]) if one else ({}, {})

    async def waited(self, r: _Request, what: str) -> None:
        """`r` was held while another ask about its person was open: once that is answered, `r` gets its own ask, and
        a "Once" on it leaves none open for the next case."""
        await self.silent(r, what)
        ask, _copy = await self.asked(r, f"{what}, its turn")
        if ask:
            self.dana_says(ask, ONCE, f"{what}, its turn")
            await self.released(r, f"{what}, its turn")

    async def unasked(self, r: _Request, what: str) -> None:
        await asyncio.sleep(5)
        rows, copies = self.rows(r), self.copies(r)
        check(self.row, not rows and not copies, f"{what}: there is no ask", (rows, copies))

    def answers(self, ask: dict, at: int, browser: Any = None) -> tuple[int, Any]:
        """The answer at that position, as the Asks page sends it."""
        return console_fetch(browser or self.browser, "POST", "/v1/asks/answer",
                             {"ask": ask["id"], "choice": "ABC"[at], "card": ask["card"]["sha256"]})

    def dana_says(self, ask: dict, at: int, what: str) -> None:
        got = self.answers(ask, at)
        check(self.row, got[0] in (200, 202), f"{what}: the console takes dana's {foreignmark.ANSWERS[at]!r}", got)


def _row24_reactions(post: str) -> list[str]:
    return [str(x["emoji_name"]) for x in mm("GET", f"/posts/{post}/reactions") or []]


async def _row24_first_agent(row: str, a: Agent, home: str) -> bool:
    """`a`, alone in the new home so far, holds its crown: the sessions started after it stand behind it.
    Its mirror is armed by a tick, up to a minute after its start."""
    end = time.monotonic() + 90
    while (crown := (await a.call("bus_info")).get("crown")) != f"~{home}" and time.monotonic() < end:
        await asyncio.sleep(2)
    return check(row, crown == f"~{home}", f"{a.name}, the first session of ~{home}, holds its crown", crown)


async def _row24_today(s: _Foreign, first: Agent) -> list[_Request]:
    """Without a record: a foreign agent's post wakes the agent as a request, a person's comes gated, as ever."""
    what = "no record"
    check(s.row, (await s.info("foreign_requests")).get("level", "as-today") == "as-today",
          f"{what}: bus_info.foreign_requests names no level", await s.info("foreign_requests"))
    r = await s.agent_writes()
    ev = await s.comes(r)
    check(s.row, ev.get("foreign") is True and not any(ev.get(k) for k in ("request_ok", "held_back", "gated")),
          f"{what}: a foreign agent's request comes as today", ev)
    # a coordinator is never gated (RT-6.16 step 2): the crown must be another session's
    crowns = [(await a.call("bus_info")).get("crown") for a in (first, s.a)]
    check(s.row, crowns == [f"~{s.home}", False], f"{what}: {first.name} holds the crown, the asked agent does not", crowns)
    p = await s.person_writes(STRANGER, to=s.name)
    ev = await s.comes(p)
    check(s.row, bool(ev.get("gated")) and not any(ev.get(k) for k in ("request_ok", "held_back")),
          f"{what}: a foreign person's comes gated, with its text, as today", ev)
    await s.unasked(r, what)
    await s.unasked(p, what)
    return [r, p]


def _row24_card(s: _Foreign, r: _Request, ask: dict, copy: dict, what: str) -> None:
    """The ask names who asks and the post, offers the three answers, and shows the signed record to nobody."""
    f = ask.get("foreign") or {}
    check(s.row, (f.get("post"), f.get("home"), f.get("iat")) == (r.post, s.home, s.iat) and bool(f.get("record")),
          f"{what}: GET /v1/asks has the request's block with the record in force", f)
    check(s.row, ask["card"].get("answers") == list(foreignmark.ANSWERS), f"{what}: the three answers in their order", ask["card"])
    shown = json.dumps([{k: v for k, v in ask.items() if k != "foreign"}, copy], ensure_ascii=False)
    check(s.row, foreignmark.MARK_PREFIX not in shown, f"{what}: the mark's line with the record is in no text a person reads",
          shown[max(0, shown.find(foreignmark.MARK_PREFIX) - 80):])


def _row24_link(s: _Foreign, r: _Request, copy: dict, what: str) -> None:
    """In Mattermost, as dana gets the post, alone and in its thread: the held post is a link called "the request",
    with neither its id nor its start, and the server adds no preview of the linked post."""
    tok = person_token(SIGNER)
    for how, post in (("alone", mm("GET", f"/posts/{copy['id']}", token=tok)),
                      ("in its thread", mm("GET", f"/posts/{copy['id']}/thread", token=tok)["posts"][copy["id"]])):
        _row24_named(s, r, json.dumps((post["message"], post.get("props", {}).get("attachments")), ensure_ascii=False),
                     f"{what}: the ask in Mattermost, read {how},")
        # its card is an attachment, which Mattermost lists as an embed of that type; a preview is any other
        embeds = [x for x in post.get("metadata", {}).get("embeds", []) if x.get("type") != "message_attachment"]
        check(s.row, not embeds and r.marker not in json.dumps(post),
              f"{what}: the server adds no preview to the ask read {how}", embeds)


def _row24_named(s: _Foreign, r: _Request, text: str, what: str) -> None:
    """How this ask names its post: a link without the id, and for a direct message no link."""
    if r.post.startswith("n1:@dm:"):
        check(s.row, "/pl/" not in text, f"{what} has no link", text)
        return
    links = re.findall(r"\[([^\[\]]*)\]\([^()]*/pl/([a-z0-9]{26})\)", text)
    bare = re.sub(r"\]\([^()]*/pl/[a-z0-9]{26}\)", "", text).replace("\u200b", "")
    check(s.row, set(links) == {("the request", r.mm)}, f"{what} links the held post as 'the request'", (links, text))
    check(s.row, not re.search(re.escape(r.post) + r"(?!\d)", bare), f"{what} shows no id of the post", bare)


async def _row24_read_by(s: _Foreign, who: str, a: Agent, ask: dict, copy: dict) -> dict[str, str]:
    """The ask as this agent reads it, under its own id and its copy's, also raw."""
    return {f"{who}, {way}{' raw' if raw else ''}": await s.read(functools.partial(a.call, "get_thread", post_id=post, raw=raw))
            for way, post in (("the ask", ask["id"]), ("its copy", copy["id"])) for raw in (False, True)}


async def _row24_agents_view(s: _Foreign, r: _Request, ask: dict, copy: dict, what: str) -> None:
    """What agents read of the ask, the asked one and a stranger's: neither the request nor what only the host may know."""
    assert s.stranger is not None
    got = {**await _row24_read_by(s, "the asked agent", s.a, ask, copy),
           **await _row24_read_by(s, "the stranger's", s.stranger, ask, copy)}
    cards = [t for w, t in got.items() if w.endswith("the ask raw")]
    check(s.row, all("Held back" in t for t in cards), f"{what}: both agents read the ask, raw with its card", cards)
    for word, name in ((r.marker, "the request"), (foreignmark.MARK_PREFIX, "the mark's line"), ("ask_request", "that prop")):
        shown = [w for w in got if word in got[w]]
        check(s.row, not shown, f"{what}: no agent reads {name} in the ask", (shown, got))


async def _row24_nowhere(s: _Foreign, r: _Request, what: str) -> None:
    """While the ask is open its request's text stands in the post itself and on the full card, and nowhere else: no
    record on NATS, not `bus_info`, no file and no log line on the host (RT-6.63 step 6)."""
    there = await _row24_on_nats(r.marker)
    card = [x for x in there if x.startswith("ASKCARDS ")]
    posts = [x for x in there if x.startswith("BUS ")]
    dm = r.post.startswith("n1:@dm:")
    check(s.row, len(card) == (0 if dm else 1), f"{what}: the full card on NATS {'has no text of a DM' if dm else 'has the text'}", there)
    check(s.row, len(posts) == 1 and len(there) == len(card) + 1, f"{what}: beside it only the post itself has it on NATS", there)
    info = json.dumps(await s.a.call("bus_info"), ensure_ascii=False)
    check(s.row, not _row24_holds(info, r.marker), f"{what}: bus_info has nothing of it", info[:300])
    files = await asyncio.to_thread(_row24_on_host, s.a, r.marker)
    check(s.row, not files, f"{what}: no file and no log on the host has it", files)


async def _row24_other_human(s: _Foreign, r: _Request, ask: dict, copy: dict, at: int, what: str) -> None:
    """Another human the agent names as trusted answers in every way there is: nothing changes (ADR-045 point 4).
    The console trusts her by the agent's attestation; a host with a pin trusts the pinned owner alone."""
    word, browser = foreignmark.ANSWERS[at], console_browser(OTHER_TRUSTED)
    theirs = json.dumps(s.rows(r, browser), ensure_ascii=False)
    check(s.row, r.marker not in theirs and '"foreign"' not in theirs,
          f"{what}: {OTHER_TRUSTED}'s Asks page has nothing of the request's text", theirs)
    got = s.answers(ask, at, browser)
    check(s.row, got[0] == 404, f"{what}: the console refuses {OTHER_TRUSTED}'s {word!r}", got)
    _react(OTHER_TRUSTED, copy["id"], KEYCAPS[at])
    _react(OTHER_TRUSTED, copy["id"], "+1" if at == ONCE else "-1")
    said = _Request(OTHER_TRUSTED)
    said.post = said.root = said.mm = mm("POST", "/posts", {"channel_id": copy["channel_id"], "root_id": copy["id"],
                                                          "message": word}, token=person_token(OTHER_TRUSTED))["id"]
    await s.silent(r, f"{what}: {OTHER_TRUSTED}'s {word!r} by keycap, thumb and reply")
    rows = s.rows(r)
    check(s.row, bool(rows) and rows[0].get("end") == "open", f"{what}: after it dana's ask is open as before",
          (rows, console_fetch(s.browser, "GET", "/v1/asks"), s.a.log()[-1500:]))
    # her reply in the agent's own thread is a stranger's request like any other, with an ask of its own
    await _until(lambda: s.rows(said), 30)
    await _row24_settled(s, said)


async def _row24_first(s: _Foreign, by_agent: bool) -> None:
    """"People I approve": a stranger's request is held, and so is their next one, in its thread and without an
    ask; another trusted human's "Once" does nothing, dana's lets exactly the first through."""
    what = "a foreign agent's request" if by_agent else "a foreign person's request"
    r = await s.writes(by_agent, with_file=not by_agent)
    await s.held(r, what)
    if r.file:
        got = await s.a.call("get_file", file_id=r.file)
        check(s.row, r.marker not in str(got), f"{what}: get_file refuses its file, whose id the agent was told nowhere", got)
    ask, copy = await s.asked(r, what)
    second = await s.writes(by_agent, r)
    await s.held(second, f"{what}, their next one in its thread")
    await s.unasked(second, f"{what}, their next one in its thread")
    if not ask:
        return
    _row24_card(s, r, ask, copy, what)
    check(s.row, (ask.get("foreign") or {}).get("files") == (0 if by_agent else 1), f"{what}: the card counts its files", ask.get("foreign"))
    _row24_link(s, r, copy, what)
    await _row24_agents_view(s, r, ask, copy, what)
    await _row24_nowhere(s, r, what)
    thread = await _thread_with(s.stranger, r.root, "asked its person") if s.stranger else []
    told = [p for p in thread if "asked its person" in str(p.get("message"))]
    check(s.row, len(told) == 1, f"{what}: one line in its thread says that the agent asked its person", thread)
    await _row24_other_human(s, r, ask, copy, ONCE, what)
    s.dana_says(ask, ONCE, what)
    await s.released(r, f"{what}, dana's 'Once' in the console")
    await s.waited(second, f"{what}, their next one after that 'Once'")


async def _row24_own_thread(s: _Foreign) -> None:
    """A stranger's reply in a thread of the agent's own, which names nobody; dana's "Once" is a keycap."""
    what = "a reply in the agent's own thread"
    token = f"row24-{time.time_ns()}"
    await s.a.call("post_message", message=f"Status, {token}")
    top = await _mm_copy(s.home, token)
    if not check(s.row, bool(top), f"{what}: the thread is in Mattermost"):
        return
    s.own = (top or {})["id"]
    r = await s.person_writes(STRANGER, root=s.own)
    await s.held(r, what)
    ask, copy = await s.asked(r, what)
    if ask:
        _react(SIGNER, copy["id"], KEYCAPS[ONCE])
        await s.released(r, f"{what}, dana's 'Once' as a keycap in Mattermost")
        await _row24_edited(s, r, what)


def _row24_notes(s: _Foreign, copy: dict) -> list[str]:
    """What the asked agent's server says in the ask's thread in Mattermost after a "Yes, and here" given there."""
    thread = mm("GET", f"/posts/{copy['id']}/thread", token=person_token(SIGNER))["posts"].values()
    return [p["message"] for p in thread if p["message"].startswith("Released once.")]


async def _row24_yes_as_keycap(s: _Foreign) -> None:
    """"Yes, and here" as a keycap in Mattermost signs nothing: it counts as "Once", the ask's thread says so, and
    the person's next request is asked about again. The ask names the person; in this stack a person's id is their
    name, and a name that says no more than the id stands once."""
    what = "'Yes, and here' as a keycap in Mattermost"
    r = await s.person_writes(STRANGER, to=s.name)
    await s.held(r, what)
    ask, copy = await s.asked(r, what)
    if not ask:
        return
    need = json.dumps([ask, copy], ensure_ascii=False)
    check(s.row, f"May I answer a request from {STRANGER}?" in need, f"{what}: the ask names who asks", need[:600])
    _react(SIGNER, copy["id"], KEYCAPS[YES_HERE])
    await s.released(r, what)
    await _until(lambda: _row24_notes(s, copy), 30)
    notes = _row24_notes(s, copy)
    check(s.row, len(notes) == 1, f"{what}: one line in the ask's thread says that it was released once", notes)
    check(s.row, all(f"{CONSOLE}/?view=homes" in n for n in notes if "Manage" in n),
          f"{what}: a link in it leads to this stack's console", notes)
    again = await s.person_writes(STRANGER, to=s.name)
    await s.held(again, f"{what}: their next request")
    ask, copy = await s.asked(again, f"{what}: their next request")
    if ask:
        s.dana_says(ask, ONCE, f"{what}: their next request")
        await s.released(again, f"{what}: their next request, after dana's 'Once' in the console")
        check(s.row, not _row24_notes(s, copy), f"{what}: a 'Once' gets no such line", copy["id"])


async def _row24_no(s: _Foreign, by_agent: bool) -> None:
    """dana's "No" holds this request and the person's next one; another trusted human's "No" does nothing."""
    def writes() -> Awaitable[_Request]:
        return s.agent_writes() if by_agent else s.person_writes(REFUSED, to=s.name)

    r = await writes()
    what = f"a request of {r.who} to refuse"
    await s.held(r, what)
    ask, copy = await s.asked(r, what)
    if not ask:
        return
    waits = await writes()
    await s.held(waits, f"{what}, their next one while the ask is open")
    await _row24_other_human(s, r, ask, copy, NO, what)
    s.dana_says(ask, NO, what)
    await s.silent(r, f"{what}, after dana's 'No'")
    await s.unread(r, f"{what}, after dana's 'No'")
    again = await writes()
    await s.held(again, f"{what}, the next one after dana's 'No'")
    await s.unasked(again, f"{what}, the next one after dana's 'No'")
    await s.unasked(waits, f"{what}, the one that waited, after dana's 'No'")


def _row24_requester(s: _Foreign, f: dict) -> str:
    """The anchor the page looks up for the asking agent: its attestation's person, a member of the home."""
    got = str(f.get("anchor") or "")
    check(s.row, bool(got) and (f.get("from"), f.get("name")) == ("agent", STRANGER),
          "'Yes, and here': the console names the agent's person by its attestation", {k: f[k] for k in f if k != "record"})
    listed = homes_list(s.browser)[1]
    subs = [sub for sub in _owned(s.browser, s.home).get("members") or [] if listed["names"].get(sub) == STRANGER]
    check(s.row, [foreignmark.anchor(listed.get("member_anchors", {}).get(sub, "")) for sub in subs] == [got],
          "'Yes, and here': GET /v1/homes has the same anchor for that member of the home", listed.get("member_anchors"))
    return got


def _row24_next_record(s: _Foreign, f: dict) -> dict[str, Any] | None:
    """What the Asks page signs at "Yes, and here": the card's record, verified, and the one person it looked up."""
    env = signedobj.loads(signedobj.unb64u(f["record"]))
    obj = signedobj.loads(signedobj.unb64u(env["object"]))
    mine = (obj.get("signer"), obj.get("signer_key"), obj.get("iat")) == (s.anchor, s.key.cred, f["iat"])
    check(s.row, mine and f.get("known", 0) <= f["iat"], "'Yes, and here': the card's record is the one dana signed last", obj)
    who = _row24_requester(s, f)
    return foreignmark.approve_here(obj, f["home"], who, int(time.time())) if mine and who else None


async def _row24_yes_here(s: _Foreign) -> None:
    """"Yes, and here", signed, on a request of carol's agent: it arrives, and so do her next ones, hers and her agent's."""
    what = "'Yes, and here'"
    r = await s.agent_writes()
    await s.held(r, "a foreign agent's request")
    ask, _copy = await s.asked(r, "a foreign agent's request")
    waits = await s.agent_writes()
    await s.held(waits, f"{what}: a second request while the ask is open")
    setting = _row24_next_record(s, ask["foreign"]) if ask.get("foreign") else None
    if setting is None:
        bad(s.row, f"{what}: nothing to sign")
        return
    if s.send(setting):  # the page answers once the record is sent, and waits for nothing else
        s.dana_says(ask, YES_HERE, what)
        await s.released(r, what)
        await s.holds("approved")
        await s.released(waits, f"{what}: the second request that waited", by_setting=True)
        await s.unasked(waits, f"{what}: the second request that waited")
    for r in (await s.agent_writes(), await s.person_writes(STRANGER, to=s.name)):
        await s.released(r, f"{what}: the next one, of {r.who}", by_setting=True)
        await s.unasked(r, f"{what}: the next one, of {r.who}")


def _row24_damage(s: _Foreign) -> bool:
    """The asked agent's store of held requests, overwritten with what cannot be read."""
    files = [f for f in s.a.home.rglob("foreign_held_*") if not f.name.endswith(("_broken", ".lock"))]
    for f in files:
        f.write_text("no JSON at all")
    return check(s.row, len(files) == 1, "the asked agent's host has one store of held requests, now damaged",
                 [f.name for f in files])


async def _row24_store_lost(s: _Foreign) -> None:
    """The store cannot be read any more: a "No" kept in it is forgotten, which leads to a new question and never to a
    release, also for a person the record approves, until dana signs again."""
    what = "after the store of held requests was damaged"
    before = await s.person_writes(REFUSED, to=s.name)
    await s.held(before, "a request of someone refused")
    await s.unasked(before, "a request of someone refused")
    if not _row24_damage(s):
        return
    await s.unread(before, f"{what}: the one held before")
    if s.done:  # the answers were kept there too: one released before is hidden again, never the other way round
        await s.unread(s.done[-1], f"{what}: one released before")
    s.done.clear()
    said = await s.info_until("foreign_requests", lambda f: "warning" in f)
    check(s.row, 'earlier "No" answers are forgotten' in str(said.get("warning")), f"{what}: bus_info says what is lost", said)
    for who, answer in ((REFUSED, NO), (STRANGER, ONCE)):
        r = await (s.person_writes(who, to=s.name) if answer == NO else s.agent_writes())
        await s.held(r, f"{what}: a request of {who}")
        ask, _copy = await s.asked(r, f"{what}: a request of {who}")
        if ask:
            s.dana_says(ask, answer, f"{what}: a request of {who}")
            await (s.silent if answer == NO else s.released)(r, f"{what}: a request of {who}, after dana's answer")
    await asyncio.sleep(1.5)
    iat = int(time.time())
    if not s.send({**s.sent, "iat": iat, "until": iat + foreignmark.RENEW_SEC}) or not await s.holds("approved"):
        return
    said = await s.info_until("foreign_requests", lambda f: "warning" not in f)
    check(s.row, "warning" not in said, f"{what}: once dana signed again, bus_info warns no more", said)
    r = await s.person_writes(STRANGER, to=s.name)
    await s.released(r, f"{what}, signed again: the approved person's request", by_setting=True)
    await s.unasked(r, f"{what}, signed again: the approved person's request")


async def _row24_nobody(s: _Foreign) -> None:
    if not await s.choose("nobody"):
        return
    first = await s.agent_writes(kind="TASK")
    await _row24_system(s, first)
    for r in (first, await s.person_writes(STRANGER, to=s.name)):
        await s.held(r, f"'Nobody', a request of {r.who}")
        await s.unasked(r, f"'Nobody', a request of {r.who}")


async def _row24_next_session(s: _Foreign, meanwhile: Callable[[], Awaitable[None]], hidden: list[_Request], what: str) -> None:
    """The asked agent's session ends, `meanwhile` happens, its next one starts and at no moment shows a held text."""
    assert isinstance(s.a, _Lasting)
    await s.a.__aexit__()
    try:
        await asyncio.sleep(3)
        await meanwhile()
        await asyncio.sleep(3)
    finally:
        await s.a.returns()
    for r in hidden:
        s.hides(r, await s.reading_ways(r, again=False), f"{what}: right after its next session's start, {r.marker}")
    info, me = await s.a.on_bus(), await s.a.call("get_me")
    check(s.row, info.get("on_bus") is True and s.name in json.dumps([me, info]),
          f"{what}: its next session is on the bus as the same agent", (s.name, me))
    for r in hidden:
        old = " from before the first record" if r in s.older else ""
        s.hides(r, await s.reading_ways(r), f"{what}: in its next session, {r.marker}, a post of {r.who}{old}")
    # only once the session listens, as every real one does, its inbox connects and the host judges the held posts
    # again; not before the reads above, since an answer from Mattermost may release one of them then
    await _heard_until(s.a, s.seen, lambda e: False, 2)
    await s.readable_later(what)


def _row24_once(s: _Foreign, how: str, ask: dict, copy: dict) -> tuple[int, Any]:
    """dana's "Once" on this ask, in the console or as a keycap in Mattermost; what the console said."""
    if how == "the console":
        return s.answers(ask, ONCE)
    _react(SIGNER, copy["id"], KEYCAPS[ONCE])
    return 200, "a reaction"


async def _row24_gone(s: _Foreign, ask: dict, r: _Request, choice: str, what: str) -> None:
    """An agent with no session has no open ask in the console, and an answer to one is refused (a limit of 0.132.0)."""
    gone = await _until(lambda: not s.rows(r), 20)
    check(s.row, bool(gone), f"{what}: the ask leaves dana's Asks page", s.rows(r))
    got = s.answers(ask, choice)
    check(s.row, got[0] == 404, f"{what}: the console refuses the answer", got)


async def _row24_settled(s: _Foreign, r: _Request) -> None:
    """No ask about `r` stays open: a person with an open one is not asked about again, which would fail the next case."""
    for x in s.rows(r):
        if x.get("end") == "open":
            say(f"   (an ask is still open: dana's 'Once' for the next case's sake: {s.answers(x, ONCE)})")
            await asyncio.sleep(5)


async def _row24_away(s: _Foreign, how: str) -> None:
    """dana's "Once" while no session of the agent runs: refused in the console, so the next session asks anew. In
    Mattermost the next session applies it or asks anew, both are right (RT-6.63 step 7); one delivery either way."""
    what = f"'Once' in {how} while the agent is away"
    r = await s.agent_writes()
    await s.held(r, what)
    ask, copy = await s.asked(r, what)
    kept = await s.agent_writes()
    await s.held(kept, f"{what}: a second request")
    if not ask:
        return

    lost = lost_ask = None
    if how == "the console":
        lost = await s.person_writes(OTHER_TRUSTED, to=s.name)
        await s.told_held(lost, f"{what}: a person's")
        lost_ask, _ = await s.asked(lost, f"{what}: a person's")

    async def meanwhile() -> None:
        if how == "the console":
            await _row24_gone(s, ask, r, ONCE, what)
        else:
            _row24_once(s, how, ask, copy)

    await _row24_next_session(s, meanwhile, [r, kept, *s.older], what)
    if lost is not None:
        await _row24_lost(s, lost, lost_ask or {})
    if how == "Mattermost" and await s.comes(r, QUIET_SEC):
        say("   (the answer was applied by the next session)")
        await _row24_applied(s, r, ask, copy, what)
    else:
        say("   (the answer is lost: the next session asks anew)")
        await _row24_anew(s, how, r, ask, copy, what)
    await s.waited(kept, f"{what}: the second request in the next session")


async def _row24_applied(s: _Foreign, r: _Request, ask: dict, copy: dict, what: str) -> None:
    """The next session read dana's "Once" from while it was away: the request came, once, and nobody is asked anew."""
    await s.released(r, what)
    await asyncio.sleep(5)
    new = ([x["id"] for x in s.rows(r) if x["id"] != ask["id"]], [p["id"] for p in s.copies(r) if p["id"] != copy["id"]])
    check(s.row, new == ([], []), f"{what}: there is no new ask", new)


async def _row24_anew(s: _Foreign, how: str, r: _Request, ask: dict, copy: dict, what: str) -> None:
    """The answer is lost: exactly one new ask, whose "Once" releases the request, once."""
    await s.silent(r, f"{what}: it has no effect")
    new, new_copy = await s.asked_anew(r, [(ask, copy)], what)
    if not new:
        return await _row24_settled(s, r)
    got = _row24_once(s, how, new, new_copy)
    check(s.row, got[0] in (200, 202), f"{what}: 'Once' on the new ask is taken", got)
    await s.released(r, f"{what}, 'Once' on the new ask")


async def _row24_lost(s: _Foreign, r: _Request, ask: dict) -> None:
    """A person's held post after a restart: a session that can read it asks anew, one that cannot asks its writer
    to write anew (RT-6.63 step 7); one of the two, and the ask from before is closed."""
    def told() -> list[dict]:
        return [p for p in mm_posts(s.home, int((r.since - 5) * 1000))
                if p.get("root_id") == r.mm and "write it again" in p["message"]]

    def anew() -> list[dict]:
        return [x for x in s.rows(r) if x["id"] != ask.get("id") and x.get("end") == "open"]

    what = f"a held post of {r.who} after a restart"
    await _until(lambda: told() or anew(), 60)
    check(s.row, len(told()) + len(anew()) == 1, f"{what}: dana is asked anew, or its writer to write it again", (told(), anew()))
    say(f"   (it was {'asked about anew' if anew() else 'given up'})")
    check(s.row, not [x for x in s.rows(r) if x["id"] == ask.get("id") and x.get("end") == "open"],
          f"{what}: the ask from before is closed", s.rows(r))
    await s.unread(r, what)
    await _row24_settled(s, r)


async def _row24_long(s: _Foreign) -> None:
    """A person's post longer than the bridge carries (16,000 characters): "Once" releases what was held."""
    what = "a person's post of over 16,000 characters"
    r = await s.person_writes(STRANGER, to=s.name, fill=16300)
    await s.held(r, what)
    ask, _copy = await s.asked(r, what)
    if ask:
        f = ask.get("foreign") or {}
        check(s.row, (len(str(f.get("text"))), f.get("cut")) == (foreignmark.TEXT_MAX, True),
              f"{what}: the card shows its first {foreignmark.TEXT_MAX} characters and says that it is cut", f.get("cut"))
        s.dana_says(ask, ONCE, what)
        await s.released(r, f"{what}, dana's 'Once'")
        await _row24_settled(s, r)


async def _row24_changed(s: _Foreign, r: _Request) -> _Request:
    """The writer changes their post in Mattermost: the same post with a new marker."""
    new = _Request(r.who, since=r.since, post=r.post, root=r.root, mm=r.mm)
    mm("PUT", f"/posts/{r.mm}/patch", {"message": f"@{s.name} {new.marker}: and now this?"}, token=person_token(r.who))
    there = await _find(s.stranger, s.home, new.marker, 15) if s.stranger else None
    say(f"   (the changed text {'is' if there else 'is not'} there for the stranger's agent)")
    return new


async def _row24_edited_held(s: _Foreign) -> None:
    """A post its writer changes while dana is asked: her "Once" was for the old text, so it releases nothing and
    she is asked anew with the new one; the next "Once" releases that (RT-6.63 step 7)."""
    what = "a post changed while its ask is open"
    r = await s.person_writes(STRANGER, to=s.name)
    await s.held(r, what)
    ask, copy = await s.asked(r, what)
    if not ask:
        return
    new = await _row24_changed(s, r)
    s.dana_says(ask, ONCE, f"{what}, on the ask with the old text")
    await s.silent(new, f"{what}: that 'Once' releases nothing")
    anew, _copy = await s.asked_anew(new, [(ask, copy)], what)
    s.hides(new, await s.reading_ways(new), f"{what}: until the next answer")
    if anew:
        s.dana_says(anew, ONCE, f"{what}, on the new ask")
        await s.released(new, f"{what}, 'Once' on the new ask")
        await s.silent(r, f"{what}: the old text", 3)


async def _row24_edited(s: _Foreign, r: _Request, what: str) -> None:
    """A post its writer changes after dana's "Once": the new text was approved by nobody."""
    new = await _row24_changed(s, r)
    await s.silent(new, f"{what}, changed after the 'Once'")
    s.hides(new, await s.reading_ways(new), f"{what}, changed after the 'Once'")


async def _row24_system(s: _Foreign, like: _Request) -> None:
    """The server's own `system` prop on a stranger's post helps it nothing: hidden, no wake, no ask, no reply."""
    what = "a stranger's post with the system prop"
    r = await s.agent_forges(like)
    await s.silent(r, what)
    s.hides(r, await s.reading_ways(r), what)
    await s.unasked(r, what)


async def _row24_late_reply(s: _Foreign) -> None:
    """"Nobody", in a session that does not know the agent's own old thread: a stranger's reply there is held."""
    if s.own and await s.choose("nobody"):
        r, what = await s.person_writes(STRANGER, root=s.own), "'Nobody', a reply in the agent's own old thread"
        await s.told_held(r, what)
        s.hides(r, await s.reading_ways(r), what)  # get_thread by the bus's id knows no thread of an earlier session


async def _row24_away_signed(s: _Foreign) -> None:
    """"Yes, and here", signed while no session runs, holds for the next one: the held request comes, with no new ask."""
    what = "'Yes, and here' while the agent is away"
    r = await s.agent_writes()
    await s.held(r, what)
    ask, _copy = await s.asked(r, what)
    setting = _row24_next_record(s, ask["foreign"]) if ask.get("foreign") else None
    if setting is None:
        bad(s.row, f"{what}: nothing to sign")
        return

    async def signs() -> None:
        s.send(setting)
        await _row24_gone(s, ask, r, YES_HERE, what)

    await _row24_next_session(s, signs, [], what)
    await s.released(r, what)
    await asyncio.sleep(5)
    check(s.row, len(s.copies(r)) == 1 and not [x for x in s.rows(r) if x["id"] != ask["id"]], f"{what}: there is no new ask",
          s.rows(r))
    await _row24_settled(s, r)


async def _row24_members(s: _Foreign) -> None:
    """"Home members" lets an agent of the home through; in a public home it reads as "People I approve"."""
    if not await s.choose("members"):
        return
    r = await s.agent_writes()
    await s.released(r, "'Home members', an agent of the home", by_setting=True)
    await s.unasked(r, "'Home members', an agent of the home")
    got = dir_cmd("public", s.home, "on")
    check(s.row, got.returncode == 0, "the home is made public", got.stderr[-300:])
    assert isinstance(s.a, _Lasting)
    await s.a.__aexit__()  # a new session's attestation says so at once
    await s.a.returns()
    await s.a.on_bus()
    await s.holds("members")
    r = await s.agent_writes()
    await s.held(r, "'Home members' in a public home, an agent of the home")
    await s.asked(r, "'Home members' in a public home, an agent of the home")
    await _row24_settled(s, r)


async def _row24_dm(s: _Foreign) -> None:
    """A foreign agent's DM is held back like a post, and "Once" releases that one, not the next."""
    what = "a foreign agent's DM"
    r = await s.agent_sends_dm()
    await s.told_held(r, what)
    s.hides(r, await s.reading_ways(r), what)
    ask, copy = await s.asked(r, what)
    if ask:
        _row24_link(s, r, copy, what)
        await _row24_nowhere(s, r, what)
    second = await s.agent_sends_dm()
    await s.told_held(second, f"{what}, their next one")
    if ask:
        s.dana_says(ask, ONCE, what)
        await s.released(r, f"{what}, dana's 'Once'")
        await s.waited(second, f"{what}, their next one after that 'Once'")


async def _row24_pushed(s: _Foreign, p: _Signed) -> None:
    """The same for a session that is pushed to: the digest says that a request was held, the released one is a tag."""
    what, a = "a session with push", p.a
    assert isinstance(a, _ClaudeCode)
    said = await p.info_until("foreign_requests", lambda f: f.get("level") == "approved")
    check(s.row, said.get("level") == "approved", f"{what}: the record is in force at its host too", said)
    r = await s.person_writes(STRANGER, to=p.name)
    told = await _until(lambda: next((t for t in a.tags if "held back, from " in t), None), 45)
    check(s.row, bool(told) and r.marker not in "".join(a.tags), f"{what}: a tag says 'held back, from <who>', none the text",
          a.tags[-3:])
    ask, _copy = await s.asked(r, what)
    if ask:
        s.dana_says(ask, ONCE, what)
        came = await _until(lambda: next((t for t in a.tags if r.marker in t), None), 45)
        check(s.row, bool(came), f"{what}: after dana's 'Once' a tag hands it the request", a.tags[-3:])


async def _row24_both(s: _Foreign, p: _Signed, by_agent: bool) -> None:
    """One post that names two agents of dana's: each server asks for its own, and each answer releases it to one."""
    r = await (s.agent_writes(beside=p.name) if by_agent else s.person_writes(STRANGER, to=f"{s.name} @{p.name}"))
    what, tags = f"a post of {r.who} that names two agents", p.a.tags
    first, second = [str((await x.a.on_bus()).get("nats_name")) for x in (s, p)]
    await s.told_held(r, what)

    def asks() -> dict[str, dict]:
        return {x["by"]: x for x in s.rows(r) if x.get("end") == "open"}

    await _until(lambda: len(asks()) == 2 and len(s.copies(r)) == 2, 60)
    await asyncio.sleep(3)  # a third one would be here
    got, rows, copies = asks(), s.rows(r), s.copies(r)
    s.shows(r, rows, copies, what)
    if not check(s.row, (set(got), len(rows), len(copies)) == ({first, second}, 2, 2), f"{what}: dana is asked once for each",
                 (list(got), len(rows), len(copies))):
        for x in got.values():  # the next case needs none open
            s.dana_says(x, ONCE, what)
        return
    s.dana_says(got[first], ONCE, f"{what}, for the first")
    await s.released(r, f"{what}, 'Once' for the first")

    def came() -> list[str]:
        return [t for t in tags if r.marker in t]

    check(s.row, not came() and second in asks(), f"{what}: the second has nothing of it yet, its ask is open",
          (tags[-3:], list(asks())))
    s.dana_says(got[second], ONCE, f"{what}, for the second")
    await _until(came, 45)
    await s.came_once(r, f"{what}, the first after the second's answer")
    check(s.row, len(came()) == 1, f"{what}: 'Once' for the second hands it over there, once", came() or tags[-3:])


async def _row24_twice(s: _Foreign, how: str) -> None:
    """Two sessions end in a row before dana answers: each new one closes the ask from before and asks anew, and her
    "Once" on the last ask releases the request exactly once."""
    what = f"two restarts, then 'Once' in {how}"
    r = await s.agent_writes()
    await s.held(r, what)
    asks = [await s.asked(r, what)]
    for which in ("the first restart", "the second restart"):
        if not asks[-1][0]:
            return await _row24_settled(s, r)
        await _row24_next_session(s, lambda: asyncio.sleep(0), [r], f"{what}: {which}")
        asks.append(await s.asked_anew(r, asks, f"{what}: {which}"))
    await s.silent(r, f"{what}: before the answer", 3)
    if not asks[-1][0]:
        return await _row24_settled(s, r)
    got = _row24_once(s, how, *asks[-1])
    check(s.row, got[0] in (200, 202), f"{what}: the answer is taken", got)
    await s.released(r, what)
    check(s.row, not [x for x in s.rows(r) if x.get("end") == "open"] and len(s.copies(r)) == 3,
          f"{what}: three asks in all, none open", (s.rows(r), len(s.copies(r))))


async def _row24_people(s: _Foreign) -> bool:
    """carol, bob and alice become members of the home and of its Mattermost channel."""
    cid, people = channel_id(s.home), (STRANGER, REFUSED, OTHER_TRUSTED)
    for who in people:
        console_browser(who)  # the directory takes a person by name after a first login
    got = homes_act(s.browser, {"act": "members", "home": s.home, "add_names": list(people)})
    check(s.row, got[0] == 200, f"dana adds {', '.join(people)} to ~{s.home}", got)
    for who in people:
        mm("POST", f"/channels/{cid}/members", {"user_id": mm("GET", f"/users/username/{who}")["id"]})
    there = await _until(lambda: {SIGNER, *people} <= set(_members(cid)), 90, step=2)
    return check(s.row, bool(there), "all four are in the home's Mattermost channel", _members(cid))


async def _row24_cases(s: _Foreign, pushed: _Signed, first: _Lasting) -> None:
    s.older = await _row24_today(s, first)
    await first.call("coordinator", action="release")  # from here on the asked agent may be the coordinator
    await first.__aexit__()  # gone before the record: it is no host of dana's to be asked about
    if not await s.register():
        return
    pins = await pushed.info_until("trust", lambda t: t.get("pinned") is True and not t.get("problem"))
    check(s.row, pins.get("pinned") is True, "the pushed session's host is pinned to the passkey too", pins)
    if not await s.choose("approved"):
        return
    for r in s.older:
        await s.unread(r, f"a post of {r.who} from before the first record")
    await _row24_first(s, by_agent=True)
    await _row24_first(s, by_agent=False)
    await _row24_own_thread(s)
    await _row24_yes_as_keycap(s)
    await _row24_long(s)
    await _row24_edited_held(s)
    await _row24_dm(s)
    await _row24_pushed(s, pushed)
    await _row24_both(s, pushed, by_agent=True)
    await _row24_both(s, pushed, by_agent=False)
    await _row24_no(s, by_agent=False)
    await _row24_yes_here(s)
    await _row24_store_lost(s)
    await _row24_nobody(s)
    if await s.choose("approved"):  # nobody is approved any more
        await _row24_away(s, "the console")
        await _row24_away(s, "Mattermost")
        await _row24_twice(s, "the console")
        await _row24_twice(s, "Mattermost")
        await _row24_away_signed(s)
    await _row24_members(s)
    await _row24_late_reply(s)
    if await s.choose("approved"):  # last: the No is kept for 30 days
        await _row24_no(s, by_agent=True)


async def _row24_agents(row: str, browser: Any, home: str) -> None:
    trusts = {"CB_AGENT_HOMES": home, "CB_TRUSTED_HUMANS": f"{SIGNER},{OTHER_TRUSTED}", "CB_RESPONSIBLE_HUMAN": SIGNER}
    async with contextlib.AsyncExitStack() as stack:
        first = await _heard(row, "smoke-asked-first", _Lasting, approver=SIGNER, **trusts)
        if not isinstance(first, _Lasting):
            return
        stack.push_async_exit(first)
        if not await _row24_first_agent(row, first, home):
            return
        a = await _heard(row, "smoke-asked", _Lasting, approver=SIGNER, **trusts)
        if a is None:
            return
        stack.push_async_exit(a)
        s = _Foreign(row, home, a, str((await a.call("get_me")).get("username")))
        if not await _row24_people(s):
            return
        pushed = await _heard(row, "smoke-asked-push", _ClaudeCode, approver=SIGNER, **trusts, CB_LISTEN_DIGEST_SEC="5")
        if not isinstance(pushed, _ClaudeCode):
            return
        stack.push_async_exit(pushed)
        await pushed.confirm()
        s.stranger = await _heard(row, "smoke-stranger", approver=STRANGER, CB_AGENT_HOMES=home, CB_TRUSTED_HUMANS=STRANGER)
        if s.stranger is None:
            return
        stack.push_async_exit(s.stranger)
        try:
            await _row24_cases(s, _Signed(row, home, pushed, str((await pushed.call("get_me")).get("username"))), first)
        finally:
            await s.drop_key()


async def row24() -> None:
    """"Accept foreign requests from" (#1495, ADR-045, RT-6.63): a stranger's request through real hosts, bridge,
    console server and login service. dana's passkey is a software one, and what the Asks page would sign at "Yes,
    and here" is made here from what `GET /v1/asks` says."""
    say("\n== 24. a stranger's request is held back until its person says so (#1495)")
    await _in_danas_home("24", "foreign", _row24_agents)


ROWS: dict[str, Callable[[], Awaitable[None]]] = {
    "1": row1, "2": row2, "3": row3, "4": row4, "5": row5, "6": row6, "7": row7, "8": row8, "9": row9,
    "10": row10, "11": row11, "12": row12, "13": row13, "14": row14, "15": row15, "16": row16, "17": row17,
    "18": row18, "19": row19, "20": row20, "21": row21, "22": row22, "23": row23,
    "24": row24}


# The bridge waits up to 35 s after each start for the consumers of its earlier start to go
# (plan B, attestations, memberships, accounts), and carries no person's post onto NATS before:
# a row that starts sooner loses its first mention.
BRIDGE_SETTLE_SEC = 45


def bridge_age() -> float | None:
    """Seconds since the bridge container started, None when it is not found."""
    ids = subprocess.run(["docker", "compose", "ps", "-q", "bridge"], cwd=HERE, capture_output=True,
                         text=True, check=False).stdout.split()
    if not ids:
        return None
    started = subprocess.run(["docker", "inspect", "-f", "{{.State.StartedAt}}", ids[0]],
                             capture_output=True, text=True, check=False).stdout.strip()
    try:
        then = datetime.fromisoformat(re.sub(r"(\.\d{6})\d*Z$", r"\1+00:00", started))
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - then).total_seconds()


async def settle_bridge() -> None:
    age = bridge_age()
    if age is not None and age < BRIDGE_SETTLE_SEC:
        say(f"the bridge started {age:.0f} s ago and takes people's posts onto NATS after about 35 s: "
            f"waiting {BRIDGE_SETTLE_SEC - age:.0f} s")
        await asyncio.sleep(BRIDGE_SETTLE_SEC - age)


async def main(which: list[str]) -> int:
    await settle_bridge()
    if not SERVER.exists():
        say(f"no MCP server at {SERVER}: run `uv sync --locked --directory mcp` first")
        return 2
    RUN.mkdir(parents=True, exist_ok=True)
    for key in which or list(ROWS):
        try:
            await ROWS[key]()
        except Exception as exc:  # noqa: BLE001 - a row's crash is that row's failure
            bad(key, f"row crashed: {type(exc).__name__}: {exc}")
    passed = sum(1 for r in results if r[1] == "PASS")
    failed = [r for r in results if r[1] == "FAIL"]
    notrun = [r for r in results if r[1] == "NOT RUN"]
    knownf = [r for r in results if r[1] == "KNOWN"]
    for r in knownf:
        say(f"known failure, row {r[0]}: {r[2]}")
    say(f"\n{passed} passed, {len(failed)} failed, {len(knownf)} known failures, {len(notrun)} not run")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
