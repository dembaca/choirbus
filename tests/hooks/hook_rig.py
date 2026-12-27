"""Run the shell hooks against an in-process fake Mattermost + registrar (conftest.py
hands out the fixtures).

Each test gets a fresh server (random port), a private XDG state dir and a
minimal environment, so nothing from the developer's machine leaks in. The turn hooks and the scripts an agent runs (listen, post, poll, status) hold
no token: they ask the MCP server's hook API (RT-6.17), which runs here for each
of their runs, in-process, with the run's environment and a real client against
the fake. The server's module is loaded, as in the real process: its tools'
code answers POST /v1/post and /v1/reply.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent

# Inside a corral session the temporary directory is corral's own
# (/private/tmp/corral-*), which the host scripts refuse as sandbox-writable
# (arc42 §7.1): these tests' trees and PATH entries go next to this checkout (tmp_path
# below), and theirs alone: an mcp test's tree inside the checkout would find its plugin.json.
IN_CORRAL = os.path.realpath(tempfile.gettempdir()).lower().startswith("/private/tmp/corral-")
sys.path.insert(0, str(ROOT / "mcp" / "src"))
sys.path.insert(0, str(ROOT / "mcp" / "tests"))
# A corral sandbox's markers would make the in-process server refuse
# self-registration (RT-6.18), read when it is imported below.
for _name in ("CORRAL_SANDBOX", "MM_BUS_MCP_ENDPOINT", "MM_BUS_ENDPOINT", "MM_BUS_KEY",
              "CB_BUS_MCP_ENDPOINT", "CB_BUS_ENDPOINT", "CB_BUS_KEY"):
    os.environ.pop(_name, None)
# An old name a developer's environment still sets refuses every script that sources
# cli/choirbus-lib.sh (MM_REGISTRAR_KEYS since 0.114.0, #671): no old name reaches a test.
from choirbus import config as _config  # noqa: E402

for _olds in _config.RENAMED.values():
    for _name in _olds:
        os.environ.pop(_name, None)

from choirbus import compose, gate, hookapi, release, server, threadread  # noqa: E402,F401
import fakes  # noqa: E402
from fakes import FakeChat  # noqa: E402
from choirbus.mmjson import post_of  # noqa: E402
from choirbus.model import ChannelUser, Thread, UnreadChannel  # noqa: E402

# Scripts that ask the hook API instead of Mattermost: no token in their environment.
API_USERS = ("hooks/", "cli/choirbus-listen.sh", "cli/choirbus-post.sh", "cli/choirbus-poll.sh",
             "cli/choirbus-status.sh")
ME = "a" * 26
# The version segment every server puts last in its status text (RT-6.30):
# this checkout has no SOURCE: `plugin`.
VSEG = f" · {release.segment()}" if release.segment() else ""
TEAM = "t" * 26
CHANNEL = "c" * 26
PROJECT = "p" * 26
# A run in a project channel (the fake's project_channel_name and home): a test switch only this
# fake reads, in lower case so that no CB_* name is read for it (#1130).
IN_PROJECT_SWITCH = "cb_test_project"
IN_PROJECT = {IN_PROJECT_SWITCH: "1"}
GUEST = "g" * 26
OWNER = "h" * 26          # the human the registration PAT belongs to
PAT = "pat-for-tests"


@dataclass
class FakeMattermost:
    posts: list[dict] = field(default_factory=list)  # newest first
    # Posts beyond the channel's pages (older than the last 200): only a thread read sees them.
    older: list[dict] = field(default_factory=list)
    dm_posts: list[dict] = field(default_factory=list)  # unread_dm's
    members: list[dict] = field(default_factory=list)
    channels: list[dict] = field(default_factory=list)
    writes: list[tuple[str, str, dict]] = field(default_factory=list)
    reads: list[str] = field(default_factory=list)  # the paths of every GET, in order
    users: list[dict] = field(default_factory=list)  # channel members (roster)
    presence: dict[str, str] = field(default_factory=dict)
    deny: set[str] = field(default_factory=set)  # write paths answered with 403
    reactions: dict[str, list] = field(default_factory=dict)  # post id → reactions
    bot_description: str | None = None  # the bot's profile; None: not in its user object
    prefix: str = "agent-"  # the registrar's BOT_USERNAME_PREFIX (arc42 §7.1)
    register_reply: dict | None = None  # the registrar's answer instead of a bot
    register_error: tuple[int, str] | None = None  # the registrar's refusal: status, plain text
    # DELETE /register/v1/agents/<name> by its bearer credential: (status, plain text);
    # "{auth}" in the text is the Authorization header (a proxy echoing it)
    unregister_error: dict[str, tuple[int, str]] = field(default_factory=dict)
    missing: set[str] = field(default_factory=set)  # channel names answered with 404
    user_props: dict | None = None  # the bot's user props (custom status)
    registrar_keys: dict | None = None  # GET /register/v1/keys (RT-6.24); None: 404
    # GET /register/v1/release (RT-6.30): (status, JSON body); None: no such route
    registrar_release: tuple[int, object] | None = None
    uploads: list[dict] = field(default_factory=list)  # POST /api/v4/files (RT-6.33)
    # GET /api/v4/channels/<id>: channel id -> name; any other id answers 404
    channel_names: dict[str, str] = field(default_factory=dict)
    url: str = ""

    def agent(self, uid: str, username: str, create_at: int, emoji: str = "",
              expires_in: int | None = 600, presence: str = "online") -> None:
        """A bot in the work channel; expires_in=None: a status without expiry."""
        status: dict = {}
        if emoji:
            status = {"emoji": emoji, "text": emoji}
            if expires_in is not None:
                status |= {"duration": "date_and_time",
                           "expires_at": time.strftime(
                               "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + expires_in))}
        self.users = [u for u in self.users if u["id"] != uid] + [{
            "id": uid, "username": username, "create_at": create_at, "delete_at": 0,
            "props": {"customStatus": json.dumps(status)} if status else {}}]
        self.presence[uid] = presence

    def own_post(self, message: str, create_at_ms: int | None = None) -> None:
        at = create_at_ms if create_at_ms is not None else int(time.time() * 1000)
        self.posts.insert(0, {"id": f"p{len(self.posts)}", "user_id": ME,
                              "create_at": at, "message": message})

    def unread_dm(self, n: int) -> None:
        """n posts by the owner in a DM, after the read watermark (RT-6.2)."""
        dm, at = "d" * 26, int(time.time() * 1000)
        self.members = [m for m in self.members if m["channel_id"] != dm]
        self.channels = [c for c in self.channels if c["id"] != dm]
        self.members.append({"channel_id": dm, "msg_count": 0, "mention_count": 0})
        self.channels.append({"id": dm, "type": "D", "total_msg_count": n,
                              "last_post_at": at + n})
        self.dm_posts = [{"id": f"dm{i}", "user_id": OWNER, "channel_id": dm,
                           "create_at": at + i + 1, "message": f"hi {i}"} for i in range(n)]



def presence_of(run) -> dict[str, str]:
    """What the MCP server keeps of the agent's state (`presence-<uid>.env`: STATE, LABEL): the
    status itself goes to the bridge in the presence over NATS, never to Mattermost (ADR-032,
    #831); {} while the server has written none (offline)."""
    f = run.state_dir / f"presence-{ME}.env"
    return dict(ln.split("=", 1) for ln in f.read_text().splitlines()) if f.exists() else {}


def _handler(fake: FakeMattermost):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, obj, code=200):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            p = self.path.split("?")[0]
            fake.reads.append(p)
            if p == "/api/v4/users/me":
                if self.headers.get("Authorization") == f"Bearer {PAT}":
                    return self._send({"id": OWNER, "username": "dembaca", "is_bot": False})
                if self.headers.get("Authorization") != "Bearer bot-token-for-tests":
                    return self._send({"message": "invalid token"}, 401)
                return self._send({"id": ME, "username": "agent-test", "is_bot": True})
            if p == f"/api/v4/bots/{ME}":  # the registrar's admin owns the bot
                return self._send({"message": "no permission"}, 403)
            if p == f"/api/v4/users/{ME}":
                props = {"props": fake.user_props} if fake.user_props is not None else {}
                if fake.bot_description is None:
                    return self._send({"id": ME, "is_bot": True, **props})
                return self._send({"id": ME, "is_bot": True, "bot_description": fake.bot_description,
                                   **props})
            if p == "/register/v1/release" and fake.registrar_release is not None:
                return self._send(fake.registrar_release[1], fake.registrar_release[0])
            if p == "/register/v1/keys" and fake.registrar_keys is not None:
                return self._send(fake.registrar_keys)
            if p.startswith("/api/v4/teams/name/"):
                return self._send({"id": TEAM})
            if p.startswith(f"/api/v4/teams/{TEAM}/channels/name/"):
                name = p.rsplit("/", 1)[1]
                if name in fake.missing:
                    return self._send({"message": "not found"}, 404)
                if name.startswith("guest"):  # a guest channel (RT-6.22)
                    return self._send({"id": GUEST})
                return self._send({"id": PROJECT if name.startswith("proj") else CHANNEL})
            if (m := re.fullmatch(r"/api/v4/channels/([a-z0-9]{26})", p)) and m[1] in fake.channel_names:
                return self._send({"id": m[1], "name": fake.channel_names[m[1]], "type": "O"})
            if p.startswith("/api/v4/posts/") and p.endswith("/reactions"):
                return self._send(fake.reactions.get(p.split("/")[4], []))
            if m := re.fullmatch(r"/api/v4/posts/([a-z0-9]{26})/thread", p):
                posts = [x for x in fake.posts + fake.older if m[1] in (x["id"], x.get("root_id"))]
                return self._send({"order": [x["id"] for x in posts],
                                   "posts": {x["id"]: x for x in posts}})
            if re.fullmatch(r"/api/v4/posts/[a-z0-9]{26}", p):  # a reply's root
                return self._send({"id": p.rsplit("/", 1)[1], "channel_id": CHANNEL})
            if p.endswith("/posts"):
                posts = fake.dm_posts if p == f"/api/v4/channels/{'d' * 26}/posts" else fake.posts
                return self._send({"order": [x["id"] for x in posts],
                                   "posts": {x["id"]: x for x in posts}})
            if p.endswith("/channels/members"):
                return self._send(fake.members)
            if p == "/api/v4/users/me/channels":
                return self._send(fake.channels)
            if p == "/api/v4/users":
                return self._send(fake.users)
            if p.startswith("/api/v4/users/username/"):
                known = {"dembaca": OWNER, "kollegin": "k" * 26}
                name = p.rsplit("/", 1)[1]
                if name in known:
                    return self._send({"id": known[name], "username": name, "is_bot": False})
                if name.startswith(fake.prefix):
                    return self._send({"id": "b" * 26, "username": name, "is_bot": True})
                return self._send({"message": "not found"}, 404)
            return self._send({}, 404)

        def _write(self):
            n = int(self.headers.get("Content-Length") or 0)
            p = self.path.split("?")[0]
            if p == "/api/v4/files" and self.command == "POST":  # multipart (RT-6.33)
                data = self.rfile.read(n) if n else b""
                cid = re.search(rb'name="channel_id"\r\n\r\n([a-z0-9]+)', data)
                name = re.search(rb'filename="([^"]*)"', data)
                info = {"id": f"{len(fake.uploads):0>26}", "name": name[1].decode() if name else "",
                        "channel_id": cid[1].decode() if cid else "", "size": n}
                fake.uploads.append(info | {"body": data})
                return self._send({"file_infos": [info]}, 201)
            raw = self.rfile.read(n).decode() if n else ""
            body = json.loads(raw) if raw else {}
            fake.writes.append((self.command, p, body))
            auth = self.headers.get("Authorization") or ""
            if (p.startswith("/register/v1/agents/") and self.command == "DELETE"
                    and auth.removeprefix("Bearer ") in fake.unregister_error):
                code, text = fake.unregister_error[auth.removeprefix("Bearer ")]
                b = text.replace("{auth}", auth).encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                return self.wfile.write(b)
            if p in fake.deny:
                return self._send({"message": "no permission"}, 403)
            if p == "/api/v4/users/usernames":  # people, for the mention check (RT-6.11)
                return self._send([{"username": n, "is_bot": False} for n in body
                                   if n in ("dembaca", "kollegin")])
            if p == "/api/v4/users/ids":
                return self._send([u for u in fake.users if u["id"] in body])
            if p == "/api/v4/users/status/ids":
                return self._send([{"user_id": u, "status": fake.presence.get(u, "offline")}
                                   for u in body])
            if (p.startswith("/register/v1/agents/") and self.command == "DELETE"
                    and auth not in ("Bearer bot-token-for-tests", "Bearer reg-secret-for-tests")):
                return self._send({"message": "unauthorized"}, 401)
            if p == "/register/v1/agents" and self.command == "POST" and fake.register_error:
                code, text = fake.register_error
                b = text.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                return self.wfile.write(b)
            if p == "/register/v1/agents" and self.command == "POST" and fake.register_reply:
                return self._send(fake.register_reply)
            if p == "/register/v1/agents" and self.command == "POST":
                return self._send({"username": f"{fake.prefix}{body['name']}",
                                   "bot_token": "bot-token-for-tests", "user_id": ME})
            if p == "/api/v4/posts" and self.command == "POST":
                return self._send({"id": "n" * 26, "user_id": ME, "create_at": 5000, **body})
            self._send({}, 201 if p.endswith("/members") else 200)

        do_PUT = do_POST = do_DELETE = _write

    return H


@pytest.fixture
def tmp_path(request, tmp_path):
    """pytest's own, except for a test under tests/hooks in a corral session (IN_CORRAL)."""
    if not IN_CORRAL or HERE not in request.path.parents:
        yield tmp_path
        return
    (ROOT / ".pytest-tmp").mkdir(exist_ok=True)
    name = re.sub(r"\W", "_", request.node.name)[:30]
    with tempfile.TemporaryDirectory(prefix=name + "-", dir=ROOT / ".pytest-tmp",
                                     ignore_cleanup_errors=True) as own:
        yield Path(own)


@pytest.fixture
def mm():
    fake = FakeMattermost()
    ACTIVE.append(fake)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _handler(fake))
    fake.url = f"http://127.0.0.1:{srv.server_address[1]}"
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield fake
    srv.shutdown()
    ACTIVE.remove(fake)


ACTIVE: list[FakeMattermost] = []  # the test's fake, for the client the hook API holds


class MmChat(FakeChat):
    """The chat port over a FakeMattermost's data: what the hook API reads in a session
    (its posts, the DMs, the unread channels, the roster, the reactions). Nothing speaks
    HTTP any more (no host talks to Mattermost since 0.118.0, ADR-032)."""

    permalink_base = ""

    def __init__(self, fake: FakeMattermost) -> None:
        super().__init__(uid=ME, username="agent-test", channel="agents",
                         people={OWNER: "dembaca", "k" * 26: "kollegin"})
        self.fake = fake

    @property
    def work_channel_name(self) -> str:  # type: ignore[override]
        """The first of the session's homes, as the port names its work channel."""
        return (os.environ.get("CB_AGENT_HOMES", "").split(",")[0].strip() or "agents")

    @property
    def channel(self) -> str:  # type: ignore[override]
        return self.work_channel_name

    @channel.setter
    def channel(self, _value: str) -> None:
        pass

    @property
    def bot_id(self) -> str:
        return ME

    async def agent_owner(self, user_id: str, *, at: float | None = None) -> str | None:
        """The other agents of the fake are owned by its person account (the first non-bot user);
        my own bot's owner is not readable (the owner split then stays on, ADR-016)."""
        if user_id == ME:
            return None
        return next((u["username"] for u in self.fake.users if u.get("is_bot") is False), None)

    async def trusted_humans(self) -> dict[str, str]:
        """The run's CB_MM_TRUSTED_HUMAN_USER_IDS, by the names the fake knows."""
        ids = [i.strip() for i in os.environ.get("CB_MM_TRUSTED_HUMAN_USER_IDS", "").split(",") if i.strip()]
        return {i: (self._account(i) or {}).get("username") or self.people.get(i, i) for i in ids}

    def _account(self, uid: str) -> dict | None:
        return next((u for u in self.fake.users if u["id"] == uid), None)

    async def agents(self, user_ids: set[str]) -> set[str]:
        """The accounts the fake knows as bots (a roster agent has no is_bot key: a bot)."""
        return {i for i in user_ids if (u := self._account(i)) is not None and u.get("is_bot", True)}

    async def usernames(self, user_ids: set[str]) -> dict[str, str]:
        return {i: u["username"] for i in user_ids if (u := self._account(i)) is not None}

    async def reactions(self, post_id: str) -> list:
        from choirbus.mmjson import reaction_of
        return [r if not isinstance(r, dict) else reaction_of(r) for r in self.fake.reactions.get(post_id, [])]

    async def upload_file(self, channel_id: str, name: str, data: bytes):
        from choirbus.model import FileInfo
        info = {"id": f"{len(self.fake.uploads):0>26}", "name": name, "channel_id": channel_id,
                "size": len(data)}
        self.fake.uploads.append(info | {"body": data})
        return FileInfo(id=info["id"], name=name, extension=name.rpartition(".")[2], size=len(data))

    @property
    def posts(self) -> list:  # type: ignore[override]
        return self.fake.posts

    @posts.setter
    def posts(self, _value: object) -> None:
        pass

    @property
    def channel_name(self) -> str:  # type: ignore[override]
        """The lobby's name (CB_AGENT_LOBBY), as the port names it: the server watches the lobby
        by name, never by CB_MM_CHANNEL_ID (read by nothing since 0.131.0, #1130)."""
        return "agents"

    @channel_name.setter
    def channel_name(self, _value: str) -> None:
        pass

    @property
    def project_channel_name(self) -> str:  # type: ignore[override]
        """The project channel the port names, when the run is in one (IN_PROJECT: the test switch
        cb_test_project, which only this fake reads)."""
        return "proj-x" if os.environ.get(IN_PROJECT_SWITCH) else ""

    @project_channel_name.setter
    def project_channel_name(self, _value: str) -> None:
        pass

    async def work_channel_id(self) -> str:
        """The home: the project channel when the run is in one (IN_PROJECT), else the lobby."""
        return PROJECT if os.environ.get(IN_PROJECT_SWITCH) else CHANNEL

    async def close(self) -> None:
        return None

    async def get_channel_id(self, channel_name: str | None = None,
                             team_name: str | None = None) -> str:
        """As the fake Mattermost answered by name: missing names are NotFound, guest-* is the guest
        channel, proj* the project channel, any other the work channel."""
        from choirbus.model import NotFound

        name = channel_name or ""
        if name in self.fake.missing:
            raise NotFound(f"no channel {name}")
        if name == self.work_channel_name:
            return CHANNEL
        if name.startswith("guest"):
            return GUEST
        return PROJECT if name.startswith("proj") else CHANNEL

    async def join_channel(self, channel_name: str) -> str:
        return await self.get_channel_id(channel_name)

    async def guest_channel_ids(self) -> set[str]:
        """The bot's other channels (RT-6.22): those it is a member of beyond the home and the lobby."""
        return {c["id"] for c in self.fake.channels
                if c["id"] not in (CHANNEL, PROJECT) and c.get("type", "O") in ("O", "P")}

    async def channel_posts(self, channel_id: str, *, per_page: int | None = None,
                            since_ms: int | None = None) -> list:
        src = self.fake.dm_posts if channel_id == "d" * 26 else self.fake.posts
        posts = [post_of({"channel_id": channel_id, **p}) for p in src]
        if since_ms is not None:
            return [p for p in posts if p.create_at >= since_ms or p.edit_at >= since_ms]
        return posts[:per_page]

    async def thread(self, post_id: str) -> Thread:
        every = [post_of({"channel_id": CHANNEL, **p}) for p in self.fake.posts + self.fake.older]
        return Thread(post_id, posts=tuple(p for p in every if post_id in (p.id, p.root_id)))

    async def member_channels(self) -> list[UnreadChannel]:
        """As the old adapter counted them: a DM or group counts unread messages (total minus
        the member's msg_count), elsewhere mentions."""
        by_id = {c["id"]: c for c in self.fake.channels}
        out: list[UnreadChannel] = []
        for member in self.fake.members:
            cid = member.get("channel_id")
            if not cid:
                continue
            channel = by_id.get(cid) or {}
            ctype = channel.get("type") or "O"
            unread = (channel.get("total_msg_count") or 0) - (member.get("msg_count") or 0)
            pending = unread if ctype in ("D", "G") else member.get("mention_count") or 0
            out.append(UnreadChannel(channel_id=cid, channel_type=ctype,
                                     last_post_at=int(channel.get("last_post_at") or 0),
                                     pending=max(pending, 0), unread=max(unread, 0),
                                     name=channel.get("name") or ""))
        return out

    async def channel_users(self, channel_id: str) -> list[ChannelUser]:
        return [ChannelUser(id=u["id"], username=u["username"], create_at=u.get("create_at", 0),
                            deleted=bool(u.get("delete_at")),
                            custom_status=json.loads(u["props"]["customStatus"]) if u.get("props") else {})
                for u in self.fake.users]

    async def presences(self, user_ids: list[str]) -> dict[str, str]:
        return {i: self.fake.presence.get(i, "offline") for i in user_ids}

    async def post(self, message, *, channel_id=None, root_id=None, props=None, file_ids=()):
        body = {"channel_id": channel_id or CHANNEL, "message": message, "root_id": root_id or ""}
        if props:
            body["props"] = props
        if file_ids:
            body["file_ids"] = list(file_ids)
        self.fake.writes.append(("POST", "/api/v4/posts", body))
        return post_of({"id": "n" * 26, "user_id": ME, "create_at": 5000, **body})


def _hooks_only(patch):
    """An autouse fixture for the tests under tests/hooks alone: in one run with mcp/tests
    (rootdir mcp/) pytest applies the hooks conftest's autouse fixtures to those tests too."""
    def fixture(request, monkeypatch):
        if HERE in request.path.parents:
            patch(monkeypatch)

    return pytest.fixture(autouse=True, name=patch.__name__)(fixture)


@_hooks_only
def _card_reminder_given(monkeypatch):
    """The card reminder (RT-6.14 step 1) is once a process: given by default here, so no other
    turn end blocks for it; test_turn_end's card test turns it on."""
    from choirbus import hellocard

    monkeypatch.setattr(hellocard, "_card_reminded", True)


@_hooks_only
def _the_hook_clients_have_a_nats_name(monkeypatch):
    """A session's key is its NATS name (ADR-032): the port the hook API holds here stands for a
    session, so it is named by the bot id of the fake (as mcp/tests/conftest.py does for FakeChat)."""
    from choirbus import identity, lease

    real, real_name, real_me = identity.nats_name, identity.self_name, identity.self_me

    def inner(client):
        return getattr(client, "port", client)

    def nats_name(client):
        got = real(client)
        if got:
            return got
        port = inner(client)
        if isinstance(port, FakeChat):
            return getattr(port, "nats_name_for_tests", port.me.id)
        return ""

    async def self_name(client):
        port = inner(client)
        return port.me.username if isinstance(port, FakeChat) else await real_name(client)

    async def self_me(client):
        port = inner(client)
        if isinstance(port, FakeChat):
            return type(port.me)(id=port.me.id, username=port.me.username, raw=port.me.raw)
        return await real_me(client)

    monkeypatch.setattr(identity, "nats_name", nats_name)
    monkeypatch.setattr(identity, "self_name", self_name)
    monkeypatch.setattr(identity, "self_me", self_me)

    # What waits is counted from the fake Mattermost's channels here (the counters the hook tests
    # feed); a session over NATS counts its inbox's queue (hookapi.queued, #812), which these
    # tests do not run.
    async def counted(client):
        from choirbus import ownpost, unread

        from choirbus import homes

        guests = await homes.guest_ids(client)
        if not guests:
            rows = await unread.channels(client, await hookapi.watched(client))
        else:
            rows = await unread.channels(client, await hookapi.watched(client), guests=guests,
                                         threads=ownpost.guest_threads(await hookapi._uid(client)))
        have = {p.id for row in rows for p in row.posts}
        for row in hookapi.edits():
            posts = [p for p in row.posts if p.id not in have]
            if posts:
                rows.append(unread.Pending(row.channel, len(posts), posts))
        return rows

    monkeypatch.setattr(hookapi, "counted", counted)
    # the status goes to the bridge in the presence in every home (ADR-032): the server keeps its
    # presence file and heartbeat as it does on a NATS home
    monkeypatch.setattr(lease, "status_mirrored", lambda name: True)
    real_rows = lease._rows

    async def rows(client, channel_id, name=""):
        # the roster is NATS's alone (#1548): without a NATS home the chat fake's members are it
        if lease._nats_source is None and not lease._nats_home:
            return await fakes.member_rows(client, name)
        return await real_rows(client, channel_id, name)

    monkeypatch.setattr(lease, "_rows", rows)


@contextlib.contextmanager
def hook_api(env: dict[str, str], *, write_file: bool = False):
    """The MCP server's hook API (RT-6.17) as it runs under this environment:
    yields MM_BUS_ENDPOINT / MM_BUS_KEY for the hook. The server side reads
    os.environ (state dir, channel ids), so it is the run's for the duration."""
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    # A fresh server's thread records (RT-6.6 step 5): none of an earlier run.
    gate._roots.clear()
    gate._failed.clear()
    gate._reach = None
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        # As the server builds it (#255): the wrapper keeps the bus's own-post
        # record, which the harness reads back after a CLI post.
        # no token or no chat URL in the run's environment: a session without a bus (RT-6.4)
        up = (ACTIVE and os.environ.get("CB_MM_BOT_TOKEN")
              and os.environ.get("CB_MM_CHAT_URL") == ACTIVE[-1].url)  # a dead URL: the bus is out
        client = compose.Remembered(MmChat(ACTIVE[-1])) if up else None  # type: ignore[arg-type]
    except RuntimeError:
        client = None

    async def get_client():
        return client

    api = hookapi.HookAPI(get_client)
    try:
        asyncio.run_coroutine_threadsafe(api.start(write_file=write_file), loop).result(5)
        yield {"MM_BUS_ENDPOINT": api.endpoint, "MM_BUS_KEY": api.key}
    finally:
        loop.call_soon_threadsafe(threadread.stop)  # as compose.stop_nats does
        asyncio.run_coroutine_threadsafe(api.close(), loop).result(5)
        if client is not None:
            asyncio.run_coroutine_threadsafe(client.close(), loop).result(5)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()
        os.environ.clear()
        os.environ.update(saved)


@dataclass
class Result:
    code: int
    stdout: str
    stderr: str

    @property
    def decision(self) -> dict:
        """The hook's JSON output on stdout ({} when it lets the stop through)."""
        try:
            return json.loads(self.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {}

    @property
    def blocked(self) -> bool:
        return self.code == 0 and self.decision.get("decision") == "block"

    @property
    def passed(self) -> bool:
        """Exited cleanly and let the stop through."""
        return self.code == 0 and not self.blocked

    @property
    def reason(self) -> str:
        return self.decision.get("reason", "")

    @property
    def banner(self) -> str:
        return self.decision.get("systemMessage", "")


@pytest.fixture
def run(mm, tmp_path):
    """run(script, *args, stdin=..., **env) → Result. Bot session env is set by default;
    pass key=None to drop a variable. Hooks and the agent's scripts get the hook
    API (RT-6.17) by env (bus="env"), by its file (bus="file") or none (bus=None).
    with_api=True: a script outside API_USERS gets
    the hook API and no token too (plan B piece 13)."""
    state = tmp_path / "state"

    def _run(script: str, *args: str, stdin: str = "{}", bus: str | None = "env",
             cwd: str | None = None, with_api: bool = False, **env) -> Result:
        base = {
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "XDG_STATE_HOME": str(state),
            "CB_MM_CHAT_URL": mm.url,
            "CB_MM_BOT_TOKEN": "bot-token-for-tests",
            "CB_MM_BOT_USER_ID": ME,
            "CB_MM_TEAM_ID": TEAM,
        }
        base.update({k: v for k, v in env.items() if v is not None})
        for k, v in env.items():
            if v is None:
                base.pop(k, None)
        argv = ["bash", str(ROOT / script), *args]
        if script == "cli/choirbus-listen.sh" and not any(p["user_id"] == ME for p in mm.posts):
            # The listener's wake (GET /v1/wake) answers only a session that has posted: the Stop
            # hook starts the listener after the agent's own last post.
            mm.posts.append({"id": "pfirst", "user_id": ME, "create_at": 1000, "message": "IDLE · x"})
        with contextlib.ExitStack() as stack:
            if (script.startswith(API_USERS) or with_api):
                if bus:
                    found = stack.enter_context(hook_api(base, write_file=bus == "file"))
                    if bus == "env":
                        base |= found
                # The token is the MCP server's alone: hooks and listener never see it.
                base = {k: v for k, v in base.items() if k not in ("CB_MM_BOT_TOKEN", "CB_MM_BOT_TOKEN", "CB_MM_BOT_TOKEN")}
            p = subprocess.run(argv, input=stdin, env=base,
                               capture_output=True, text=True, timeout=60, cwd=cwd)
        return Result(p.returncode, p.stdout, p.stderr)

    _run.state_dir = state / "choirbus"
    yield _run
    kill_host_processes(_run.state_dir)


def kill_host_processes(state_dir: Path) -> None:
    """The MCP servers corral's preStart started on the host (RT-6.18) end
    with the test: their watchdog would wait for pytest to end."""
    pids = set()
    for f in [*state_dir.glob("*.env"), *state_dir.glob("*.host.json")]:
        try:
            text = f.read_text()
        except OSError:
            continue
        pids |= {int(p) for p in re.findall(r"(?:MM_BUS_HOST_PID=|\"pid\": ?)(\d+)", text)}
    for pid in pids - {0, 1, os.getpid()}:
        try:
            cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True,
                                 text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):  # a sandbox may deny ps
            cmd = "choirbus --host"   # recorded by this test's own preStart
        if "choirbus --host" in cmd:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
