"""Smoke row 26: a person's DM to an agent's bot reaches the agent, which answers there (#1756, RT-6.67).

Checked against the merged code of #1760 (bridge), #1761 (the bridge's reply) and #1769 (host).
The agent is alice's, in ~web-app, and trusts alice and carol (its circle); carol and bob
are members of the home only while their case runs: bob is first no member, then a member outside the
circle. The older host is a real one, the MCP server of the tag OLD_HOST, built once in a folder of the
run's own under the system's temporary directory.
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import re
import secrets
import ssl
import subprocess
import tarfile
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from smoke_common import (
    HOME_CH, NATS_URL, REPO, SECRETS, WALK_PERSON, Agent, _heard, _heard_until, _members, _until, channel_id, check,
    console_browser, mm, person_token, say,
)
from smoke_foreign import _Lasting

ROW = "26"
OWNER = "alice"         # the agents' person: every session here is approved by her
MEMBER = WALK_PERSON    # carol, in the agent's CB_TRUSTED_HUMANS: inside its circle
OUTSIDER = "bob"        # a Mattermost account bound to their Keycloak id, outside its circle
OLD_HOST = "v0.132.0"   # the last release without `person_dm` in its presence
BOT_MARKER = "bus bridge copies of "  # agentbots.Marker: an agent's bot says in its description whose it is

# The bridge polls a bot's DMs every 10 s while its agent is present and every 60 s while it is away
# (RT-6.67 step 1). It finds a new bot only at its next list of bots (every minute, asked again a minute after
# a list that found none); a DM written since the bot was made waits for that and is carried then.
FIRST_SEC = 180         # how long the first DM to a new bot may take
CARRY_SEC = 60          # how long a present agent's DM may take to arrive, or its notice to appear
CROWN_SEC = 180         # how long the first session may take to hold the home's crown
QUIET_SEC = 25          # two rounds of a present agent: after it, nothing more comes
AWAY_SEC = 180          # how long the bridge may take to show a stopped session's bot as not online
AWAY_NOTICE_SEC = 100   # one round of an away agent, and slack
AWAY_QUIET_SEC = 130    # two rounds of an away agent

WELCOME = "add_bot_teams_channels"  # the type of the post Mattermost itself writes to a bot's creator

PERSON_DM_KEY = "person_dm"  # the presence's capability, a JSON true (step 9)

# The bridge's fixed notices, by the reason it keeps (notice.go).
NOTICES = {
    "other": "This message was not delivered: you cannot write to this agent here.",
    "nohost": "Not delivered: the agent's session cannot take direct messages yet. "
              "Mention it in its home channel instead.",
    "away": "Delivered. The agent is away and reads it when it comes back.",
}


@dataclasses.dataclass
class _DM:
    """One person's direct channel with an agent's bot."""
    user: str
    bot_id: str
    account: str = ""
    channel: str = ""
    since: int = 0

    def __post_init__(self) -> None:
        self.account = mm("GET", "/users/me", token=person_token(self.user))["id"]
        self.channel = mm("POST", "/channels/direct", [self.account, self.bot_id], token=person_token(self.user))["id"]
        self.mark_now()

    def mark_now(self) -> None:
        """Only what comes from here on counts for `from_bot`."""
        self.since = int(time.time() * 1000)

    def says(self, text: str) -> tuple[str, str]:
        """The person writes a DM with a marker of its own: (marker, post id)."""
        mark = f"smoke-26-{secrets.token_hex(4)}"
        post = mm("POST", "/posts", {"channel_id": self.channel, "message": f"{mark}: {text}"},
                  token=person_token(self.user))
        return mark, post["id"]

    def from_bot(self) -> list[dict]:
        got = mm("GET", f"/channels/{self.channel}/posts?since={self.since}", token=person_token(self.user))
        posts = [got["posts"][i] for i in got.get("order", [])]
        return [p for p in posts if p["user_id"] == self.bot_id and p["create_at"] >= self.since
                and not p.get("delete_at")]


def _bot_of(agent: str) -> str:
    """The id of the bridge's enabled bot for `agent`, "" while it has none."""
    for page in range(20):
        bots = mm("GET", f"/bots?per_page=200&page={page}")
        hit = next((b for b in bots if b.get("description") == BOT_MARKER + agent), None)
        if hit:
            return str(hit["user_id"])
        if len(bots) < 200:
            break
    return ""


def _bot_status(bot_id: str) -> str:
    return str(mm("GET", f"/users/{bot_id}/status").get("status"))


@asynccontextmanager
async def _operator() -> AsyncIterator[Any]:
    """JetStream as the stack's local operator (seed.sh's ops-user), as `stream_counts` reads it."""
    import nats

    ctx = ssl.create_default_context(cafile=str(SECRETS / "ca.pem"))
    nc = await nats.connect(NATS_URL, tls=ctx, tls_handshake_first=True,
                            nkeys_seed=str(SECRETS / "ops-user.seed"), allow_reconnect=False)
    try:
        yield nc.jetstream()
    finally:
        await nc.close()


async def _carried(agent: str) -> int:
    """How many of people's posts BUS holds on `agent`'s DM subjects, bus.hu.dm.<agent>.<anchor>."""
    async with _operator() as js:
        info = await js.stream_info("BUS", subjects_filter=f"bus.hu.dm.{agent}.>")
        return sum((info.state.subjects or {}).values())


async def _states_person_dm(agent: str) -> bool:
    """Whether the newest presence of `agent` names the capability."""
    async with _operator() as js:
        info = await js.stream_info("PRESENCE", subjects_filter=">")
        cards = [await js.get_last_msg("PRESENCE", s) for s in (info.state.subjects or {}) if agent in s.split(".")]
    return any(re.search(rb'"%s"\s*:\s*true' % PERSON_DM_KEY.encode(), m.data or b"") for m in cards)


async def _noticed(agent: str, account: str) -> str:
    """The reason of the last notice to that person, from the bridge's `pdm.n.<agent>.<account>` (step 12),
    "" while it keeps none (a carried DM deletes the key)."""
    subject = f"$KV.BUS_BRIDGE.pdm.n.{agent}.{account}"
    async with _operator() as js:
        info = await js.stream_info("KV_BUS_BRIDGE", subjects_filter=subject)
        if not info.state.subjects:
            return ""
        data = (await js.get_last_msg("KV_BUS_BRIDGE", subject)).data
    return str(json.loads(data).get("reason", "")) if data else ""


def _text(ev: dict) -> str:
    return str((ev.get("post") or {}).get("message", ""))


async def _event(a: Agent, seen: list[dict], mark: str, timeout: float = CARRY_SEC) -> dict:
    return await _heard_until(a, seen, lambda ev: mark in _text(ev), timeout) or {}


async def _nothing_delivered(a: Agent, seen: list[dict], marks: list[str], carried: int, what: str) -> None:
    """Neither an event of the session nor a new message on the DM subjects."""
    await _heard_until(a, seen, lambda ev: False, 10)
    got = [ev for ev in seen if any(m in _text(ev) for m in marks)]
    now = await _carried(a.agent_name)
    check(ROW, not got and now == carried, f"{what}: nothing is delivered and nothing more is on the bus",
          (got, carried, now))


async def _one_notice(a: Agent, dm: _DM, reason: str, what: str, wait: float, quiet: float) -> None:
    """One post of the bot, the reason's fixed text, and after two more rounds still only that one; the
    bridge's record names the reason."""
    await _until(dm.from_bot, wait, step=2)
    await asyncio.sleep(quiet)
    posts = dm.from_bot()
    check(ROW, len(posts) == 1, f"{what}: the bot sends one notice for two DMs", [p["message"] for p in posts])
    kept = await _noticed(a.agent_name, dm.account)
    check(ROW, kept == reason and [p["message"] for p in posts] == [NOTICES[reason]],
          f"{what}: it is the notice `{reason}`", (kept, [p["message"] for p in posts]))


def _is_task(ev: dict) -> bool:
    """RT-6.67 step 10: the host's event of a person's DM."""
    post = ev.get("post") or {}
    return (ev.get("kind") == "dm" and ev.get("task_only") is True
            and not (ev.get("channel_id") or post.get("channel_id"))
            and not any(ev.get(k) for k in ("mandated", "followed", "held_back")))


def _not_sent(got: Any) -> bool:
    """A tool error, or a refusal, which is a plain result: {"posted": false, "refused": …}."""
    return isinstance(got, dict) and bool(got.get("_error") or got.get("refused"))


async def _reply(a: Agent, root: str, answer: str) -> Any:
    """reply_in_thread, tried again while refused (nothing sent): it works only once the host read piece 15 in the
    bridge's signal. An error is not tried again, since the reply may be in the DM (RT-6.67 step 11)."""
    end = time.monotonic() + CARRY_SEC
    while True:
        got = await a.call("reply_in_thread", root_id=root, message=answer)
        if not (isinstance(got, dict) and got.get("refused")) or time.monotonic() >= end:
            return got
        await asyncio.sleep(3)


async def _reply_lands(a: Agent, dm: _DM, ev: dict, post_id: str, what: str) -> None:
    """The agent answers with reply_in_thread; its bot writes that under the person's post in the same DM."""
    answer = f"smoke-26-answer-{secrets.token_hex(4)}"
    got = await _reply(a, str(ev.get("post_id") or (ev.get("post") or {}).get("id") or ""), answer)
    check(ROW, not _not_sent(got), f"{what}: {a.name} replies in the thread", got)
    hit = await _until(lambda: next((p for p in dm.from_bot() if answer in p["message"]), None), CARRY_SEC) or {}
    check(ROW, hit.get("root_id") == post_id and any(k.endswith("dm_reply") for k in hit.get("props") or {}),
          f"{what}: the bot's reply is in the same DM, under the person's post", hit)


async def _carried_dm(a: Agent, dm: _DM, what: str) -> None:
    """A DM of the owner or a member inside the circle: one task for the agent, its answer in that DM, no notice."""
    dm.mark_now()
    carried, seen = await _carried(a.agent_name), []
    mark, pid = dm.says("please answer here")
    ev = await _event(a, seen, mark, FIRST_SEC)
    check(ROW, _is_task(ev), f"{what}: {a.name} gets it as kind dm, task_only, in no channel", ev or seen)
    check(ROW, ev.get("from_trusted_human") is True and not ev.get("gated"),
          f"{what}: from_trusted_human, not gated", ev)
    check(ROW, await _carried(a.agent_name) == carried + 1, f"{what}: one message on bus.hu.dm.{a.agent_name}.*")
    if ev:
        await _reply_lands(a, dm, ev, pid, what)
    check(ROW, len(dm.from_bot()) == 1, f"{what}: the bot sends nothing but that reply",
          [p["message"] for p in dm.from_bot()])


def _creator_dm_is_quiet(bot_id: str) -> None:
    """Step 1: the DM the bot has with the account that made it, and its system post, start nothing."""
    admin = mm("GET", "/users/me")["id"]
    ch = mm("POST", "/channels/direct", [admin, bot_id])["id"]
    posts = mm("GET", f"/channels/{ch}/posts")["posts"].values()
    sent = [p["message"] for p in posts if p["user_id"] == bot_id and not str(p.get("type", "")).startswith("system_")
            and p.get("type") != WELCOME]
    check(ROW, not sent, "the bot sends nothing in the DM it has with its creator", sent)


async def _not_a_member(a: Agent, dm: _DM) -> None:
    say("   -- a DM from someone who is no member of the home")
    what = f"{OUTSIDER}'s DM"
    carried, seen = await _carried(a.agent_name), []
    marks = [dm.says("let me in")[0], dm.says("hello?")[0]]
    await _one_notice(a, dm, "other", what, CARRY_SEC, QUIET_SEC)
    await _nothing_delivered(a, seen, marks, carried, what)


async def _outside_circle(a: Agent, dm: _DM) -> None:
    """RT-6.67 step 10 with no foreign-requests record ("as today", RT-6.63, RT-6.16 step 2): carried to the
    host, which gates it: data for the agent, no task by a trusted human, nothing held back. The host answers the
    person once, "Not woken", under their post in the DM (step 10)."""
    say("   -- a DM from a member of the home outside the owner's circle")
    what = f"{OUTSIDER}'s DM as a member outside the circle"
    info = await a.call("bus_info")
    check(ROW, info.get("crown") is False, f"{a.name} does not hold the crown, which would not be gated",
          info.get("crown"))
    carried, seen = await _carried(a.agent_name), []
    dm.mark_now()  # the earlier notice is not this case's
    mark, pid = dm.says("please do this")
    ev = await _event(a, seen, mark)
    check(ROW, bool(ev.get("gated")) and ev.get("from_trusted_human") is False
          and not any(ev.get(k) for k in ("held_back", "request_ok", "mandated", "followed")),
          f"{what}: {a.name} gets it gated, no task", ev or seen)
    check(ROW, await _carried(a.agent_name) == carried + 1, f"{what}: the bridge carries it, a member's post")
    await _until(dm.from_bot, CARRY_SEC, step=2)
    await asyncio.sleep(QUIET_SEC)
    posts = dm.from_bot()
    check(ROW, len(posts) == 1 and posts[0]["message"].startswith("Not woken:") and posts[0].get("root_id") == pid
          and any(k.endswith("dm_reply") for k in posts[0].get("props") or {}),
          f"{what}: the bot answers once, `Not woken`, under the person's post", posts)


async def _agent_away(a: _Lasting, dm: _DM) -> None:
    say("   -- a DM to an agent that is not running")
    what = f"{OWNER}'s DM while {a.name} is not running"
    await a.__aexit__()
    away = await _until(lambda: _bot_status(dm.bot_id) != "online", AWAY_SEC, step=5)
    check(ROW, bool(away), f"the bridge no longer shows {a.name}'s bot as online", _bot_status(dm.bot_id))
    dm.mark_now()
    status = _bot_status(dm.bot_id)
    sent = [dm.says("for when you are back"), dm.says("and this one")]
    await _one_notice(a, dm, "away", what, AWAY_NOTICE_SEC, AWAY_QUIET_SEC)
    check(ROW, _bot_status(dm.bot_id) == status, f"{what}: the notice leaves the bot's status {status!r}",
          _bot_status(dm.bot_id))
    await a.returns()
    await a.on_bus()
    seen: list[dict] = []
    events = [await _event(a, seen, mark) for mark, _pid in sent]
    check(ROW, all(_is_task(ev) and ev.get("stale") and ev.get("replayed") for ev in events),
          f"{what}: both are delivered when it returns, marked stale and replayed", events)
    if events[-1]:
        await _reply_lands(a, dm, events[-1], sent[-1][1], f"{what}, after its return")


async def _agent_with_bot(a: Agent) -> str:
    """The session's agent name and its bot, which the bridge makes for its first post: the bot's id."""
    a.agent_name = str((await a.on_bus()).get("nats_name"))  # get_me gives the readable alias, no NATS name
    await a.call("post_message", message=f"{a.name}: here for smoke row 26", kind="fyi")
    bot = str(await _until(lambda: _bot_of(a.agent_name), CARRY_SEC, step=2) or "")
    check(ROW, bool(bot), f"the bridge makes a bot for {a.agent_name}")
    return bot


@asynccontextmanager
async def _member_of_home(user: str) -> AsyncIterator[None]:
    """`user` in ~web-app's Mattermost channel, which is all the bridge reads for a member (step 5)."""
    cid, uid = channel_id(HOME_CH), mm("GET", f"/users/username/{user}")["id"]
    mm("POST", f"/channels/{cid}/members", {"user_id": uid})
    try:
        yield
    finally:
        mm("DELETE", f"/channels/{cid}/members/{uid}")


async def _cases(a: _Lasting, bot: str) -> None:
    there = _members(channel_id(HOME_CH))
    if not check(ROW, not {MEMBER, OUTSIDER} & set(there), f"{MEMBER} and {OUTSIDER} are not yet in ~{HOME_CH}", there):
        return
    check(ROW, await _states_person_dm(a.agent_name), f"{a.name}'s presence states {PERSON_DM_KEY}: true")
    owner = _DM(OWNER, bot)
    say("   -- a DM from the owner, and the agent's reply")
    await _carried_dm(a, owner, f"{OWNER}'s DM (owner)")
    say("   -- a DM from a member of the home inside the owner's circle")
    async with _member_of_home(MEMBER):
        await _carried_dm(a, _DM(MEMBER, bot), f"{MEMBER}'s DM (member)")
    outsider = _DM(OUTSIDER, bot)
    await _not_a_member(a, outsider)
    async with _member_of_home(OUTSIDER):
        await _outside_circle(a, outsider)
    _creator_dm_is_quiet(bot)
    await _agent_away(a, owner)


async def _holds_crown(a: Agent) -> bool:
    """`a` takes the home's crown, by a tick up to a minute after its start, an earlier run's lapsed before."""
    end = time.monotonic() + CROWN_SEC
    while (crown := (await a.call("bus_info")).get("crown")) != f"~{HOME_CH}" and time.monotonic() < end:
        await asyncio.sleep(2)
    return check(ROW, crown == f"~{HOME_CH}", f"{a.name} holds the crown of ~{HOME_CH}", crown)


async def _current_host() -> None:
    for who in (MEMBER, OUTSIDER):
        console_browser(who)  # the bridge binds an account to its person only after a first login
    # The home's first session holds its crown, so the asked agent does not: a crown holder is never gated.
    lead = await _heard(ROW, "smoke-persondm-lead", _Lasting)
    if lead is None:
        return
    try:
        if not await _holds_crown(lead):
            return
        a = await _heard(ROW, "smoke-persondm", _Lasting, CB_TRUSTED_HUMANS=f"{OWNER},{MEMBER}")
        if a is None:
            return
        try:
            if bot := await _agent_with_bot(a):
                await _cases(a, bot)
        finally:
            await a.__aexit__()
    finally:
        await lead.__aexit__()


def _release_tree() -> bytes:
    """The tree of the release tag, fetched first where the clone holds no tags: a runner's checkout is one commit.

    `actions/checkout` brings a single commit and no tags, so `git archive v0.132.0` fails there with the tag alone
    missing - which is what row 26 found on a runner (`row crashed: CalledProcessError`). The tag is fetched from the
    remote when it is not there, and a clone that cannot get it says so in fixed words.
    """
    for attempt in (1, 2):
        got = subprocess.run(["git", "archive", OLD_HOST], cwd=REPO, capture_output=True, check=False)
        if got.returncode == 0:
            return got.stdout
        if attempt == 1:
            subprocess.run(["git", "fetch", "--depth", "1", "origin", f"+refs/tags/{OLD_HOST}:refs/tags/{OLD_HOST}"],
                           cwd=REPO, capture_output=True, check=False)
    raise RuntimeError(f"the tag {OLD_HOST} is not in this clone and could not be fetched")


_OLD_SERVER: Path | None = None


def _old_server() -> Path:
    """The MCP server of the release OLD_HOST, built once in a folder of this run's own.

    Outside `secrets/`: the tree is a whole checkout, with binaries in it that no log check can read, and nothing
    of it is a secret of the stack. A read that cannot be made would withhold every log of the part it ran in.

    The folder's name is made fresh for this process: the temporary directory belongs to every user of the machine,
    and a `choirbus-mcp` that another one put at a name one can guess would be run here unchecked.
    """
    global _OLD_SERVER
    if _OLD_SERVER is not None:
        return _OLD_SERVER
    root = Path(tempfile.mkdtemp(prefix=f"choirbus-old-{OLD_HOST}-"))
    server = root / "mcp" / ".venv" / "bin" / "choirbus-mcp"
    tree = _release_tree()
    say("   the older release: the tree is here")
    with tarfile.open(fileobj=io.BytesIO(tree)) as tar:
        tar.extractall(root, filter="data")
    say("   the older release: unpacked, building")
    subprocess.run(["uv", "sync", "--locked", "--directory", str(root / "mcp")], check=True, timeout=600)
    say("   the older release: built")
    _OLD_SERVER = server
    return server


class _OldHost(Agent):
    def server_path(self) -> Path:
        return _old_server()  # at connect, so that only this case builds it


async def _older_host() -> None:
    say(f"   -- a DM to a host without the capability ({OLD_HOST})")
    what = f"{OWNER}'s DM to a host of {OLD_HOST}"
    a = await _heard(ROW, "smoke-persondm-old", _OldHost)
    if a is None:
        return
    try:
        bot = await _agent_with_bot(a)
        if not bot:
            return
        check(ROW, not await _states_person_dm(a.agent_name), f"{what}: its presence states no {PERSON_DM_KEY}")
        dm = _DM(OWNER, bot)
        carried, seen = await _carried(a.agent_name), []
        marks = [dm.says("can you hear me")[0], dm.says("anybody?")[0]]
        await _one_notice(a, dm, "nohost", what, FIRST_SEC, QUIET_SEC)
        await _nothing_delivered(a, seen, marks, carried, what)
    finally:
        await a.__aexit__()


async def row26() -> None:
    say("\n== 26. a person's DM to an agent (#1756, RT-6.67)")
    await _current_host()
    await _older_host()
