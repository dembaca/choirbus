"""Smoke rows 13, 14 and 21, on the quick start profile: the join path, the manage page and the answer right in a
new home."""

from __future__ import annotations

import asyncio
import html
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any

from smoke_common import (
    Agent, CONSOLE, HERE, HOME_CH, ISSUER, LINK, NATS_URL, PROJECT, QUICKSTART, WALK_PERSON, _answer_words, _members,
    _mm_channel, _owned, _until, check, console_browser, console_fetch, events_until, homes_act, homes_list, mm,
    mm_posts, say, skip,
)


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
        # The page must be answered for the refusal to prove anything: with no link at all the session stays off the
        # bus for the other reason, and this check was green without having shown a refusal.
        answered = await a.approve()
        info = await a.on_bus(timeout=30)
        check(row, answered and info.get("on_bus") is not True,
              "a login by mallory on alice's join URL is answered and refused",
              {k: info.get(k) for k in ("on_bus", "reason")})
    finally:
        await a.__aexit__()


def _channel_posts(cid: str, since_ms: int) -> list[str]:
    got = mm("GET", f"/channels/{cid}/posts?since={since_ms}")
    return [got["posts"][i].get("message", "") for i in got.get("order", [])]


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


def _shown_ask(browser: Any, ask: str) -> dict | None:
    """The ask of `ask`'s id with its card on the console's Asks page, if it shows."""
    _status, body = console_fetch(browser, "GET", "/v1/asks")
    rows = body.get("asks", []) if isinstance(body, dict) else body if isinstance(body, list) else []
    return next((r for r in rows if r.get("id") == ask and r.get("card")), None)


def _class_pending(shown: dict | None) -> bool:
    """What the page reads before a yes: the card's `class_pending` (Asks.tsx, `awaitsClass`). Only the card states an
    ask's class, so a yes sent before it is read is refused, and the page keeps its button disabled until then."""
    card = (shown or {}).get("card")
    return isinstance(card, dict) and card.get("class_pending") is True


async def _answer_now(browser: Any, ask: str, *, wait_class: float = 0) -> tuple[int, Any]:
    """`POST /v1/asks/answer` as the page sends it (RT-6.43 step 14): the ask's row read just before, so the hash is
    the one this session shows now; with `wait_class`, the wait the page's disabled button makes, up to that many
    seconds, for the card that states the class."""
    end = time.monotonic() + wait_class
    shown = _shown_ask(browser, ask)      # one request of the page's own fetch: synchronous, never awaited
    while wait_class and _class_pending(shown) and time.monotonic() < end:
        await asyncio.sleep(1)
        shown = _shown_ask(browser, ask)
    card = (shown or {}).get("card") or {}
    return console_fetch(browser, "POST", "/v1/asks/answer",
                         {"ask": ask, "choice": "go", "card": card.get("sha256")})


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
    status, doc = await _answer_now(browser, ask, wait_class=60)
    if not check(row, status in (200, 202), f"{user}: the answer is taken without a new login", (status, doc)):
        # The red stays a red. Said here: the status as a number and the state as one of the console's own words,
        # never the document, which carries the path of a fresh login; and whether a later try is taken at all. Each
        # try reads the ask's row again first, so it sends the hash the session shows then and not a stale card's.
        say(f"   {_answer_words(status, doc)}")
        for at, since in ((5, 0), (30, 5)):
            await asyncio.sleep(at - since)
            again_status, again_doc = await _answer_now(browser, ask, wait_class=0)
            said = "taken" if again_status in (200, 202) else "still refused"
            say(f"   {said} after {at} s: {_answer_words(again_status, again_doc)}")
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
