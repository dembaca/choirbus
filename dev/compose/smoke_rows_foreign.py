"""Smoke row 24: a stranger's request is held back until its person says so (#1495)."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from choirbus import foreignmark, signedobj
from smoke_common import (
    Agent, CONSOLE, _find, _heard, _heard_until, _members, _mm_copy, _owned, _react, _thread_with, _until, bad,
    channel_id, check, console_browser, console_fetch, dir_cmd, homes_act, homes_list, mm, mm_posts, person_token, say,
)
from smoke_rows_signed import SIGNER, _ClaudeCode, _Signed, _in_danas_home
from smoke_foreign import (
    KEYCAPS, NO, ONCE, OTHER_TRUSTED, QUIET_SEC, REFUSED, STRANGER, YES_HERE, _Foreign, _Lasting, _Request,
    _row24_holds, _row24_on_host, _row24_on_nats,
)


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

    lost = await _row24_person_held(s, what) if how == "the console" else None

    async def meanwhile() -> None:
        if how == "the console":
            await _row24_gone(s, ask, r, ONCE, what)
        else:
            _row24_once(s, how, ask, copy)

    await _row24_next_session(s, meanwhile, [r, kept, *s.older], what)
    if lost is not None:
        await _row24_lost(s, *lost)
    if await _row24_took(s, how, r):
        say("   (the answer was applied by the next session)")
        await _row24_applied(s, r, ask, copy, what)
    else:
        say("   (the answer is lost: the next session asks anew)")
        await _row24_anew(s, how, r, ask, copy, what)
    await s.waited(kept, f"{what}: the second request in the next session")


async def _row24_person_held(s: _Foreign, what: str) -> tuple[_Request, dict]:
    """A person's post held back beside the agent's, and the ask about it."""
    r = await s.person_writes(OTHER_TRUSTED, to=s.name)
    await s.told_held(r, f"{what}: a person's")
    ask, _copy = await s.asked(r, f"{what}: a person's")
    return r, ask


async def _row24_took(s: _Foreign, how: str, r: _Request) -> bool:
    """The next session applied the answer given while it was away; only one in Mattermost can be there for it."""
    return how == "Mattermost" and bool(await s.comes(r, QUIET_SEC))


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


def _row24_open(s: _Foreign, r: _Request) -> dict[str, dict]:
    """The open asks about `r`, by the agent that asks."""
    return {x["by"]: x for x in s.rows(r) if x.get("end") == "open"}


async def _row24_asked_for_each(s: _Foreign, r: _Request, agents: set[str], what: str) -> dict[str, dict]:
    """The one ask of each of these two agents about `r`, by agent; {} when dana was not asked exactly so."""
    await _until(lambda: len(_row24_open(s, r)) == 2 and len(s.copies(r)) == 2, 60)
    await asyncio.sleep(3)  # a third one would be here
    got, rows, copies = _row24_open(s, r), s.rows(r), s.copies(r)
    s.shows(r, rows, copies, what)
    if check(s.row, (set(got), len(rows), len(copies)) == (agents, 2, 2), f"{what}: dana is asked once for each",
             (list(got), len(rows), len(copies))):
        return got
    for x in got.values():  # the next case needs none open
        s.dana_says(x, ONCE, what)
    return {}


async def _row24_both(s: _Foreign, p: _Signed, by_agent: bool) -> None:
    """One post that names two agents of dana's: each server asks for its own, and each answer releases it to one."""
    r = await (s.agent_writes(beside=p.name) if by_agent else s.person_writes(STRANGER, to=f"{s.name} @{p.name}"))
    what, tags = f"a post of {r.who} that names two agents", p.a.tags
    first, second = [str((await x.a.on_bus()).get("nats_name")) for x in (s, p)]
    await s.told_held(r, what)
    got = await _row24_asked_for_each(s, r, {first, second}, what)
    if not got:
        return
    s.dana_says(got[first], ONCE, f"{what}, for the first")
    await s.released(r, f"{what}, 'Once' for the first")

    def came() -> list[str]:
        return [t for t in tags if r.marker in t]

    check(s.row, not came() and second in _row24_open(s, r), f"{what}: the second has nothing of it yet, its ask is open",
          (tags[-3:], list(_row24_open(s, r))))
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
