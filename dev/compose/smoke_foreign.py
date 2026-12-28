"""What row 24 works with (`smoke_rows_foreign.py`): a stranger's request, every place it could show in, and dana's
agent, home and answers beside it."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import functools
import json
import secrets
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from choirbus import a2a, foreignmark
from choirbus.foreignask import ASKED_AGAIN_TEXT
from smoke_common import (
    Agent, NATS_URL, SECRETS, WALK_PERSON, _find, _heard_until, _mm_copy, _until, bad, channel_id, check, console_fetch,
    mm, mm_posts, person_token, say, upload,
)
from smoke_rows_signed import SIGNER, _Signed, _dms, danas_browser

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
        r.post = r.root = await self.next_dm(before)
        check(self.row, bool(r.post), f"{r.who}: the asked agent is told of it")
        return r

    async def next_dm(self, before: set) -> str:
        """The id of the next DM the asked agent is told of, none of those `before`; "" when none comes in time."""
        ev = await _heard_until(self.a, self.seen, lambda e: str((e.get("post") or {}).get("id")).startswith("n1:@dm:")
                                and e["post"]["id"] not in before, 45) or {}
        return str((ev.get("post") or {}).get("id") or "")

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
        self.marked_ok(ev, what)
        if not r.post.startswith("n1:@dm:"):
            thread = json.dumps(await self.a.call("get_thread", post_id=r.root), ensure_ascii=False)
            check(self.row, r.marker in thread, f"{what}: get_thread shows its text too", thread)
        await self.came_once(r, what)
        if not by_setting:
            self.done.append(r)

    def marked_ok(self, ev: dict, what: str) -> None:
        """The event says that the request is one the agent may answer, and still a stranger's."""
        check(self.row, ev.get("request_ok") is True and ev.get("foreign") is True and not ev.get("from_trusted_human")
              and not ev.get("gated") and not ev.get("held_back"),
              f"{what}: it is marked request_ok and foreign, from no trusted human", ev)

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
        self.shows_words(r, rows, what)
        rest = [{k: v for k, v in x.items() if k != "foreign"} for x in rows]
        for place, shown in (("the rest of the console's row", rest), ("Mattermost", copies)):
            text = json.dumps(shown, ensure_ascii=False)
            check(self.row, bool(shown) and not _row24_holds(text, r.marker),
                  f"{what}: the ask in {place} holds no text of the requester", text[max(0, text.find(r.marker) - 150):])

    def shows_words(self, r: _Request, rows: list[dict], what: str) -> None:
        """The block for dana alone on the ask's card in the console: the request's words, or none of a DM's."""
        words = [str((x.get("foreign") or {}).get("text")) for x in rows]
        if r.post.startswith("n1:@dm:"):
            check(self.row, words == [""], f"{what}: the ask's card in the console has no text of a direct message", words)
        else:
            check(self.row, bool(words) and all(r.marker in w for w in words),
                  f"{what}: the ask's card in the console shows the request's text", words)

    async def asked_anew(self, r: _Request, before: list[tuple[dict, dict]], what: str) -> tuple[dict, dict]:
        """The ask a new session posts once more for `r`, all those `before` closed; ({}, {}) without exactly one."""
        await _until(lambda: all(self.asks_besides(r, before)), 60)
        await asyncio.sleep(3)  # a second one would be here
        rows, copies = self.asks_besides(r, before)
        one = check(self.row, (len(rows), len(copies)) == (1, 1), f"{what}: dana is asked anew exactly once, in the console "
                    "and in Mattermost", (len(rows), len(copies)))
        self.shows(r, rows, copies, f"{what}, asked anew")
        await self.all_closed(r, before, what)
        return (rows[0], copies[0]) if one else ({}, {})

    def asks_besides(self, r: _Request, before: list[tuple[dict, dict]]) -> tuple[list[dict], list[dict]]:
        """The asks about `r` that are none of those `before`, in the console and in Mattermost."""
        old, old_copies = _row24_ids(before)
        return ([x for x in self.rows(r) if x["id"] not in old],
                [p for p in self.copies(r) if p["id"] not in old_copies])

    async def all_closed(self, r: _Request, before: list[tuple[dict, dict]], what: str) -> None:
        """None of the asks `before` is open in the console, and in Mattermost each is marked as done and its thread
        names the new one: the server writes that only where asking anew closed the ask, a ✅ also on an answer."""
        old, old_copies = _row24_ids(before)
        check(self.row, not [x for x in self.rows(r) if x["id"] in old and x.get("end") == "open"],
              f"{what}: no ask from before is open in the console", self.rows(r))
        marks = await _until(lambda: all("white_check_mark" in _row24_reactions(i) for i in old_copies), 20)
        check(self.row, bool(marks), f"{what}: every ask from before has its ✅ in Mattermost",
              {i: _row24_reactions(i) for i in old_copies})
        told = await _until(lambda: all(_row24_told_again(i) for i in old_copies), 20)
        check(self.row, bool(told), f"{what}: the thread of every ask from before says it was asked again",
              {i: _row24_told_again(i) for i in old_copies})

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


def _row24_ids(asks: list[tuple[dict, dict]]) -> tuple[set, set]:
    """The ids of these asks: in the console, and of their copies in Mattermost."""
    return {ask.get("id") for ask, _copy in asks}, {copy.get("id") for _ask, copy in asks}


def _row24_told_again(post: str) -> list[str]:
    """The server's lines in the thread of this ask that name the ask that took its place."""
    said = ASKED_AGAIN_TEXT.partition("{ask}")[0]
    thread = mm("GET", f"/posts/{post}/thread")["posts"].values()
    return [p["message"] for p in thread if p["id"] != post and p["message"].startswith(said)]


def _row24_reactions(post: str) -> list[str]:
    return [str(x["emoji_name"]) for x in mm("GET", f"/posts/{post}/reactions") or []]
