"""Smoke rows 19, 22 and 23: answers that need a signature, where dana signed that they do not, and tool
permission prompts allowed by one. Row 24 builds on its `_Signed`."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import time
import urllib.parse
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from choirbus import channel, ownerpin, permission, pinning, signedobj
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from mcp import ClientSession
from mcp.client.extension import NotificationBinding
from mcp_types import Implementation
from pydantic import BaseModel
from smoke_common import (
    Agent, CONSOLE, HERE, HOME_CH, NATS_URL, SECRETS, WALK_PERSON, _heard, _members, _mm_copy, _owned, _react, _until,
    agent_env, channel_id, check, console_browser, console_fetch, events_until, homes_act, homes_list, mm,
    person_token, say,
)

SIGN_LINE = "Approving needs your signature"
SIGN_LINK = "sign on the console"  # the words of the link in a card's `Answer` field (#1718)


def _owner_pin() -> str:
    """An owner pin of a made-up key: enough for an ask to say that only a signed answer counts."""
    key = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        Encoding.X962, PublicFormat.CompressedPoint)
    return ownerpin.encode(ownerpin.OwnerPin("hu:smoke-19", "localhost", CONSOLE, (("ES256", key),)))


def _check_sign_line(row: str, ask_class: str, post: dict) -> None:
    """An effect's copy has the console's link in its card's `Answer` field and no signature line in
    its text (#1718); another class's has no such link and no such line."""
    answer = _answer_field(post)
    link = re.search(rf"\[{SIGN_LINK}\]\(([^)]*)\)", answer)
    if ask_class != "effect":
        check(row, not link and SIGN_LINE not in post["message"],
              f"{ask_class} (control): no link in the card and no signature line", (answer, post["message"]))
        return
    check(row, bool(link) and link[1].startswith(f"{CONSOLE}/?") and "view=asks" in link[1]
          and SIGN_LINE not in post["message"],
          "effect: the card's Answer field has the console's link, the text no signature line",
          (answer, post["message"]))
    props = sorted(post.get("props") or {})
    check(row, not any(k.endswith("ask_signed") for k in props), "effect: ask_signed is not a prop of the Mattermost post",
          props)


async def _ask_copy(row: str, a: Agent, ask_class: str, **ask: str) -> None:
    """One ask of `ask_class` and its copy in Mattermost: with the console's link in its card or without."""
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
    """An ask only a signed answer releases has the console's link in its card in Mattermost from
    the start (#1312, #1718, CB_BRIDGE_CONSOLE_URL); an ask on the approach does not."""
    row = "19"
    say("\n== 19. an ask needing a signature shows the console link in Mattermost (#1312)")
    a = await _heard(row, "smoke-signed", CB_OWNER_PIN=_owner_pin())
    if a is None:
        return
    try:
        await _ask_copy(row, a, "effect", kind="approval")
        await _ask_copy(row, a, "approach", kind="question")
    finally:
        await a.__aexit__()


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
    check(s.row, SIGN_LINK in answer and WAIVED not in json.dumps(post),
          "no setting signed: the card has the link to sign and no line of a waived signature", answer)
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
    answer = _answer_field(post)
    check(s.row, bool(re.search(said, answer)) and SIGN_LINK not in answer and SIGN_LINE not in post["message"],
          f"{what}: the card in Mattermost says that the 👍 is enough and for what, with no link to sign",
          (answer, post["message"]))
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
        flat = [m for part, all_of in kept.items() if part != "doubt" for m in all_of]  # no text: never taken back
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


async def _hook(a: _ClaudeCode, script: str, **data: str) -> bool:
    """One of the plugin's turn hooks, as Claude Code runs it: the event on stdin, the workspace in
    CLAUDE_PROJECT_DIR, by which it finds this session's server (RT-6.17)."""
    plugin = HERE.parents[1]
    env = agent_env(a.home, **a.env_extra, CLAUDE_PROJECT_DIR=str(a.work), CLAUDE_PLUGIN_ROOT=str(plugin))
    run = await asyncio.create_subprocess_exec("bash", str(plugin / "hooks" / script), cwd=a.work, env=env,
                                               stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL)
    await asyncio.wait_for(run.communicate(json.dumps(data).encode()), 30)
    return run.returncode == 0


async def _row23_asked(p: _Prompt, what: str, **who: str) -> None:
    """A prompt Claude Code opens together with its PermissionRequest hook, `who` naming a subagent."""
    # The host judges who asked by every request and report for the tool within 10 s (promptorigin.NEAR_SEC).
    await asyncio.sleep(11)
    p.since = time.time()
    await p.a.asks(p.id, p.command, p.says)
    check(p.s.row, await _hook(p.a, "permission-request.sh", tool_name="Bash", **who),
          f"{what}: its PermissionRequest hook ran")
    p.dm = await _until(lambda: next((d for d in _dms(SIGNER, p.since) if not d.get("root_id")
                                      and f"id `{p.id}`" in d["message"]), None), 45) or {}
    there, row = await p.shown_as(state="open", doubt=False, allow="signed", answerable=True)
    check(p.s.row, bool(p.dm) and there, f"{what}: open in the console, without doubt", row)


async def _row23_doubt(s: _Signed, a: _ClaudeCode) -> None:
    """A prompt that stays open past the person's next prompt says so in the console (#1696, RT-6.13 step 5):
    the host's real hooks say who asks and that the person wrote. A prompt of the main conversation, closed by
    that next prompt, shows that the hooks' words reach the server: without them it too would stay, in doubt."""
    main = _Prompt(s, a, "echo main", "Say main")
    sub = _Prompt(s, a, "echo sub", "Say sub")
    await _row23_asked(main, "a main conversation's prompt")
    await _row23_asked(sub, "a subagent's prompt", agent_id="sub-1")
    await asyncio.sleep(2)  # the hook's time of the next prompt is in whole seconds
    check(s.row, await _hook(a, "turn-status.sh", prompt="and now?"), "the person's next prompt: its hook ran")
    there, row = await main.shown_as(state="closed")
    check(s.row, there, "the next prompt closes the main conversation's prompt in the console", row)
    there, row = await sub.shown_as(state="open", doubt=True, call=sub.call, allow="signed", answerable=True)
    check(s.row, there, "the subagent's prompt: GET /v1/prompts shows doubt true, open and signable", row)
    await asyncio.sleep(3)  # a verdict would be here
    check(s.row, not a.got(sub.id) and not a.got(main.id), "the next prompt sends Claude Code no verdict", a.verdicts)
    control = _Prompt(s, a, "echo after", "Say after")
    if await control.opens("a prompt asked after the person's"):
        there, row = await control.shown_as(state="open", doubt=False)
        check(s.row, there and sub.shown().get("doubt") is True, "a prompt without doubt shows doubt false beside it", row)
        control.denies()
        await control.closed("the prompt without doubt, denied", "deny", "denied")
    got = sub.answers("allow", proof=sub.signed())
    check(s.row, got == (200, {"state": "confirmed", "outcome": "allowed"}),
          "a signed allow of the prompt in doubt is confirmed", got)
    await sub.closed("the signed allow of the prompt in doubt", "allow", "allowed")
    said = (await prompt_messages(s.name, sub.id)).get("doubt", [])
    check(s.row, bool(said) and all(set(m) == {"v", "kind", "asked", "iat", "exp"} for m in said),
          "the doubt message, which stays on the stream, holds no call and no description", said)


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
            await _row23_doubt(s, a)
    finally:
        await s.drop_key()
        await a.__aexit__()


async def row23() -> None:
    """A permission prompt answered in the console (#1380, RT-6.13 steps 10 and 11, RT-6.43 step 15): real host,
    bridge, console server and Mattermost. Claude Code is played by an MCP client, dana's passkey is a software
    one, and what the page would sign is made here from what `GET /v1/prompts` says."""
    say("\n== 23. a tool permission prompt is allowed in the console by a signature and by nothing else (#1380)")
    await _in_danas_home("23", "prompt", _row23_agent)
