"""Lean tool results: what an agent needs from a post, nothing more.

Mattermost's post JSON carries metadata, props, hashtags, file ids and more;
an agent reads every token of it in every turn the result stays in context.
A slim post keeps id, thread, channel name, author name, time and text — about
a fifth of the size — and, for a post with attachments, a short `files` hint
(id, name, type, size) to fetch them by with get_file (RT-6.23). Tools take
raw=true for the full JSON.

What the bus brings unasked (a channel push, a wait_for_events item) has its
text cut at BODY_MAX characters with a pointer to get_thread (RT-6.12 step 3).
What the agent fetches by id or channel (get_thread, list_recent) stays whole —
but not without bound: a post's `message` there is cut at FETCH_MAX, and one
slim post stays under POST_MAX, the largest text going first, both pointing at
`raw=true` for the whole of it (issue #42). Without a bound, an ask whose card
title rides in its text was 22 KB in every thread read.
"""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, Any

from . import files, asks, a2a, ids

if TYPE_CHECKING:
    from .foreign_answers import ForeignAnswer
    from .port import ChatPort
    from .model import Post, Reaction

    # #1596: the marks a card's answer takes, by the server's own judgement of its event.
    Judge = Callable[[Post, Reaction, Mapping[str, Any]], Awaitable[Mapping[str, Any]]]


# Pushed and delivered posts are cut here (RT-6.12 step 3): about 7% of the
# measured pushes are longer, Mattermost allows 16,383 (#68).
BODY_MAX = 2000
# the decision of the agent's own ask, which it may run (#1692): whole up to here
SIGNED_MAX = 6000


# A cut's note as this module writes it, anchored at the **end** of the text: an author
# who writes "… (cut, 999999 bytes in all;" into a post must not have it read as the
# note, and a real note is always the last line. The unit is kept as found, since a
# note from _cut_bytes counts bytes and one from cut() characters.
_CUT_TOTAL = re.compile(r"… \(cut, (\d+) (chars|bytes) in all;[^\n]*\)\s*\Z")


def cut(text: str, post_id: str) -> str:
    """`text` at most about BODY_MAX characters, cut at a line or word end and
    ending with where the rest is: get_thread with the post's id, which works
    for a root and a reply alike. Unchanged when short or without an id.

    Text already cut once (the slim post's `message`, which `_one` shortened to
    FETCH_MAX) reports the **original** size: its own note carries it, and a
    push must not claim the post was 15 930 characters when it was 36 000
    (issue #42)."""
    if len(text) <= BODY_MAX or not post_id:
        return text
    total, unit = len(text), "chars"
    if (seen := _CUT_TOTAL.search(text)):
        total, unit = max(total, int(seen.group(1))), seen.group(2)
    head = text[:BODY_MAX]
    floor = BODY_MAX * 4 // 5  # a boundary further back drops too much
    end = head.rfind("\n", floor)
    if end < 0:
        end = max(head.rfind(" ", floor), head.rfind("\t", floor))
    if end > 0:
        head = head[:end]
    return f"{head.rstrip()}\n… (cut, {total} {unit} in all; get_thread {post_id})"


def _when(ms: int | None) -> str:
    if not ms:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))


# A post's `message` on the two tools that stay whole (get_thread, list_recent):
# they are where a reader goes for the rest, so they must not point back at
# themselves. Mattermost's own post limit is 16 383 bytes; a longer post comes
# only over NATS (max_msg_size 65 536), and `raw=true` is the way to the whole of
# it, without a bound (RT-6.11, issue #42).
FETCH_MAX = 16_000
# The hard bound on one slim post, text and card together. Under it, _bounded cuts
# the largest contribution first, so a field added later cannot push the whole
# over (RT-6.12 step 3, issue #42). UTF-8 bytes, since Mattermost and NATS bound
# bytes: 60 000 emoji are 64 175 bytes and would otherwise pass.
POST_MAX = 20_000
# What a cut adds: the note naming the whole-post route. Reserved before the cut
# so the result stays under POST_MAX rather than only closer to it.
CUT_NOTE_MAX = 140
# A cut keeps at least this many characters, so `need` and `decision` are never
# emptied into an unreadable stub; _bounded then cuts another field instead.
FIELD_FLOOR = 240


def _nbytes(value: Any) -> int:
    """The UTF-8 size of a slim field: a string, a list of them (answers), or the
    card's dict. Counting only strings missed `answers` entirely (issue #42)."""
    if isinstance(value, str):
        return len(value.encode())
    if isinstance(value, list):
        return sum(_nbytes(v) for v in value)
    if isinstance(value, dict):
        return sum(_nbytes(v) for v in value.values())
    return 0


def _head_bytes(text: str, budget: int) -> str:
    """The longest prefix of `text` that fits in `budget` UTF-8 bytes, cut back to
    a line or word end when that keeps most of it."""
    if budget <= 0:
        return ""
    used, out = 0, []
    for ch in text:
        n = len(ch.encode())
        if used + n > budget:
            break
        used += n
        out.append(ch)
    head = "".join(out)
    floor = len(head) * 4 // 5
    end = head.rfind("\n", floor)
    if end < 0:
        end = max(head.rfind(" ", floor), head.rfind("\t", floor))
    return head[:end].rstrip() if end > 0 else head


def _cut_bytes(text: str, budget: int, post_id: str, where: str,
               total: int | None = None) -> str:
    """`text` cut to about `budget` UTF-8 bytes, ending with a note that names
    `total` — the **original** size where the caller knows it, since a second cut
    must not report the first cut's length (issue #42) — and never shorter than
    FIELD_FLOOR characters."""
    total = len(text.encode()) if total is None else total
    if total <= budget:
        return text
    keep = _head_bytes(text, max(budget - CUT_NOTE_MAX, _nbytes(text[:FIELD_FLOOR])))
    if len(keep) < FIELD_FLOOR:
        keep = _head_bytes(text, _nbytes(text[:FIELD_FLOOR]))
    pid = f" {post_id}" if post_id else ""
    return f"{keep}\n… (cut, {total} bytes in all; {where}{pid})"


# The card cannot reach POST_MAX on its own: every field in it is cut to BODY_MAX
# first - need, decision, each of at most four answers, and `chosen`, which is one
# of those answers again - so a card is at most 7 x BODY_MAX = 14 000 bytes, or with the
# agent's own decision (SIGNED_MAX in its place) 18 000.
# (`answer`, `expired` and `card_edited_after` are a few bytes each.) Only
# `message` can push a post over, and only it is cut here. Asserted by
# test_a_card_cannot_reach_the_bound_by_itself so a later field cannot quietly
# break the arithmetic (issue #42). The console answers on another session's ask (#1405) stand
# beside the card: FOREIGN_MAX rows, each choice cut as it is stored, under 2 000 bytes.
CARD_MAX_FIELDS = 7  # need, decision, four answers, chosen
assert (CARD_MAX_FIELDS - 1) * BODY_MAX + SIGNED_MAX < POST_MAX


def _bounded(out: dict[str, Any], pid: str, message_total: int | None = None) -> dict[str, Any]:
    """`out` under POST_MAX bytes. The card is bounded by construction (each field cut
    to BODY_MAX), so the message gets what is left; the note names `message_total`, the
    text's size before any cut (issue #42)."""
    card = _nbytes(out.get("ask_card") or {}) + _nbytes(out.get("foreign_console_answers") or [])
    room = POST_MAX - card - CUT_NOTE_MAX
    text = str(out.get("message") or "")
    if room > 0 and _nbytes(text) > room:
        out["message"] = _cut_bytes(text, room, pid,
                                    "the whole post: get_thread with raw=true",
                                    _nbytes(text) if message_total is None else message_total)
    return out


async def _names(client: ChatPort, posts: Sequence[Post]) -> tuple[dict[str, str], dict[str, str]]:
    users: dict[str, str] = {}
    channels: dict[str, str] = {}
    ids = {p.user_id for p in posts} - {""}
    ids |= {r.user_id for p in posts for r in p.reactions} - {""}  # RT-6.11: a reactor's name too
    try:
        users = await client.usernames(ids)
    except Exception:  # noqa: BLE001 — names are a convenience; ids still identify
        pass
    for cid in {p.channel_id for p in posts} - {""}:
        try:
            channels[cid] = (await client.get_channel(cid)).name or cid
        except Exception:  # noqa: BLE001
            channels[cid] = cid
    return users, channels


# Another session's ask: the console answers shown, trusted first (#1405).
FOREIGN_MAX = 4
# What of a post's facts stands beside its card, under its own name.
_FOREIGN_KEYS = ("foreign_console_answers", "foreign_console_answers_total")
# A trusted human's post that approves nothing, beside its card (`_approver_fields`).
_APPROVER_KEYS = ("not_approver", "edited_hint")
_NOT_CARD = ("reactions", "reactions_total", *_APPROVER_KEYS, *_FOREIGN_KEYS)

# RT-6.42 step 1: what an agent does with a trusted human's edited post (`edited_hint`), on the event
# (server._edited_marks) and on the reads alike.
EDITED_HINT = ("this post was edited, and a yes counts only from a post never edited, a no always: a yes in it "
               "approves nothing; where it says yes to your ask, close that ask with resolve_ask and ask again in "
               "a new one (RT-6.42 step 1)")


async def _answerers(client: ChatPort, ids: set[str]) -> tuple[Mapping[str, str], Mapping[str, str]]:
    """This session's trusted humans and the names of `ids`; either empty when unreadable:
    nobody is then marked trusted, and ids still identify."""
    trusted: Mapping[str, str] = {}
    names: Mapping[str, str] = {}
    try:
        trusted = await client.trusted_humans()
    except Exception:  # noqa: BLE001
        pass
    try:
        names = await client.usernames(ids)
    except Exception:  # noqa: BLE001
        pass
    return trusted, names


async def _add_foreign(client: ChatPort, posts: Sequence[Post], facts: dict[str, Any]) -> None:
    """RT-6.11 step 8, #1405: `foreign_console_answers` on another session's ask. A field of the
    post, not of `ask_card`, which says what was approved: these are a hint, and approve nothing."""
    found = {p.id: (p, got) for p in posts if p.kind == a2a.ASK
             if (got := client.foreign_console_answers(p))}
    if not found:
        return
    trusted, names = await _answerers(client, {a.user_id for _, got in found.values() for a in got})
    for pid, (p, got) in found.items():
        shown = sorted(got, key=lambda a: (a.user_id not in trusted, -a.at))[:FOREIGN_MAX]
        fields = facts.setdefault(pid, {})
        fields["foreign_console_answers"] = [_foreign_row(p, a, names, a.user_id in trusted) for a in shown]
        if len(got) > len(shown):
            fields["foreign_console_answers_total"] = len(got)


def _foreign_row(p: Post, a: ForeignAnswer, names: Mapping[str, str], trusted: bool) -> dict[str, Any]:
    row: dict[str, Any] = {"by": names.get(a.user_id) or a.user_id}
    edited_after = bool(p.edit_at) and a.at < p.edit_at  # what was answered is not what is shown
    if a.choice and not edited_after:
        row["choice"] = a.choice
    row |= {"at": _when(a.at), "trusted_human": trusted, "checked": "sender",
            "not_checked": ["card", "signature"] if a.signed else ["card"]}
    if a.also_reacted:
        row["also_reacted"] = True
    return row


def _foreign_fields(got: Mapping[str, Any]) -> dict[str, Any]:
    return {k: got[k] for k in _FOREIGN_KEYS if k in got}


async def _facts(client: ChatPort, posts: Sequence[Post], users: dict[str, str],
                 judge: Judge | None = None) -> dict[str, Any]:
    """What a slim post carries beyond its text (RT-6.11, issue #30): per post id
    {"reactions"?} for every post, plus {"ask_card"?} for an ask from an agent.

    `reactions` is Mattermost's own metadata, so it holds for any post: a 👍 on a
    RESULT is as visible as one on an ask. It is capped (REACTIONS_MAX) with the
    trusted humans first, so a crowd cannot push the people who answered out of
    a post's budget, and `reactions_total` says how many there were.

    `ask_card` needs the author to be an agent by the bus's own test
    (`gate.author_classes`: AGENT or FOREIGN), never a name prefix a person
    could carry: anyone may write a post's props, so a card on a person's post
    is no ask and shows nothing. Its `decision` is cut like a message. `answer`
    and `chosen` count only a trusted human's reaction; where two contradict,
    the newest wins, as the live reaction event does. An ask with more than two
    answers has no `answer`, only `chosen` (#1596)."""
    from . import gate

    try:
        trusted = await client.trusted_humans()
    except Exception:  # noqa: BLE001 — no names: no flag, no chosen. Reactions still show.
        trusted = {}
    try:
        # RT-6.42 step 9: what came over NATS from a person without a fresh approver
        # record is marked not_approver here too, as wait_for_events marks it.
        unapproved = await client.unapproved(posts) if trusted else set()
    except Exception:  # noqa: BLE001 — unknown: nothing marked (the events marked it)
        unapproved = set()
    out: dict[str, Any] = {}
    for p in posts:
        if p.reactions:
            out[p.id] = _reactions(p, users, trusted, unapproved)
        if marks := _approver_marks(p, trusted, unapproved):
            out.setdefault(p.id, {}).update(marks)
    await _mark_reset_replies(client, posts, out)
    asks_only = [p for p in posts if p.kind == a2a.ASK]
    if not asks_only:
        return out
    try:
        classes = await gate.author_classes(client, asks_only)
    except Exception:  # noqa: BLE001 — unsure whether agent or person: no card at all
        return out
    uid = await _own_id(client)
    for p, cls in zip(asks_only, classes, strict=True):
        if cls not in gate.AGENTS:
            continue  # a person's post, whatever its props claim
        card = a2a.ask_card(p)
        facts: dict[str, Any] = out.setdefault(p.id, {})
        if p.title:
            facts["need"] = _cut_bytes(p.title, BODY_MAX, p.id, "get_thread with raw=true")
        if card.get("decision"):
            facts["decision"] = _decision(uid, p.id, card["decision"])
        answers = [_cut_bytes(a, BODY_MAX, p.id, "get_thread with raw=true")
                   for a in a2a.ask_answer_list(p)]
        if answers:
            facts["answers"] = answers
        await _judged_answer(p, answers, trusted, unapproved, facts, judge)
    return {pid: facts for pid, facts in out.items() if facts}


def _approver_marks(p: Post, trusted: Mapping[str, str],
                    unapproved: AbstractSet[tuple[str, ...]]) -> dict[str, Any]:
    """A trusted human's post that approves nothing, shown `not_approver`: one judged so as it came (RT-6.42 step
    9), or one edited, with `edited_hint` (step 1: a yes counts only from a post never edited, a no always; as the
    event marks it, server._edited_marks). Someone else's approves nothing anyway: no mark."""
    if p.user_id not in trusted:
        return {}
    if p.edit_at:
        return {"not_approver": True, "edited_hint": EDITED_HINT}
    return {"not_approver": True} if ("post", p.id) in unapproved else {}


def _approver_fields(got: Mapping[str, Any]) -> dict[str, Any]:
    return {k: got[k] for k in _APPROVER_KEYS if got.get(k)}


async def _mark_reset_replies(client: ChatPort, posts: Sequence[Post], out: dict[str, Any]) -> None:
    """RT-6.68: no answer to the server's ask approves anything, so a reply under it is `not_approver`
    here as in wait_for_events and on the card. The ask is known by this session's card of it, or by
    the server's mark on a root that is read along."""
    if not (replies := [p for p in posts if p.root_id]):
        return
    uid = await _own_id(client)
    marked = await _reset_roots(client, posts)
    for p in replies:
        if p.user_id != uid and (p.root_id in marked or uid and asks.is_reset(uid, p.root_id)):
            out.setdefault(p.id, {})["not_approver"] = True


async def _reset_roots(client: ChatPort, posts: Sequence[Post]) -> set[str]:
    """RT-6.68: the thread roots among `posts` that carry the server's mark of its ask for `/clear`. Only an
    agent's post counts, and the mark only ever takes an approval away."""
    from . import gate

    if not (roots := [p for p in posts if not p.root_id and a2a.is_context_reset(p.props)]):
        return set()
    try:
        classes = await gate.author_classes(client, roots)
    except Exception:  # noqa: BLE001 — unsure whether agent or person: the mark says nothing
        return set()
    return {p.id for p, cls in zip(roots, classes, strict=True) if cls in gate.AGENTS}


async def reset_thread(client: ChatPort, root: str) -> bool:
    """Whether the thread `root`, read now, is the server's ask for `/clear` (_reset_roots). Only a NATS root is
    read: the server posts that ask over NATS alone, and any other root's thread would be asked of the bridge."""
    if not ids.NATS_POST.fullmatch(root):
        return False
    try:
        posts = (await client.thread(root)).posts
    except Exception:  # noqa: BLE001 — unreadable: in doubt it is that ask, so the reply approves nothing
        return True
    return root in await _reset_roots(client, [p for p in posts if p.id == root])


async def _judged_answer(p: Post, answers: list[str], trusted: Mapping[str, str],
                         unapproved: AbstractSet[tuple[str, ...]], facts: dict[str, Any],
                         judge: Judge | None) -> None:
    """_card_answer, then `judge` on it. With more than two answers the card ends up without
    `answer`: they are no yes or no, only `chosen` counts (#1596). Dropped after the judge, which
    reads `answer` for whether the card shows a verdict it has to mark."""
    counted = _card_answer(p, answers, trusted, unapproved, facts)
    if judge is not None and counted is not None:
        facts.update(await judge(p, counted, facts))  # #1596: does that answer count here?
    if len(answers) > 2:
        facts.pop("answer", None)


async def _own_id(client: ChatPort) -> str:
    """This bot's id, '' when it cannot be read: then no ask counts as its own."""
    from . import identity

    try:
        return str((await identity.self_me(client)).id)
    except Exception:  # noqa: BLE001 — unknown: the post's own card is shown
        return ""


def _decision(uid: str, pid: str, posted: str) -> str:
    """The `decision` of an ask's `ask_card`. Of this agent's own ask it is the signed form
    (asks.signed_decision), not the post's, so that what it runs is what was approved (#1692);
    the post's where the ask is another's."""
    if signed := (asks.signed_decision(uid, pid) if uid else ""):
        return _cut_bytes(signed, SIGNED_MAX, pid, "not the whole signed text: run nothing from it")
    return _cut_bytes(posted, BODY_MAX, pid, "get_thread with raw=true")


def _card_answer(p: Post, answers: list[str], trusted: Mapping[str, str],
                 unapproved: AbstractSet[tuple[str, ...]], facts: dict[str, Any]) -> Reaction | None:
    """Put the card's answer into `facts` and return the reaction that gave it, None for none. The
    newest trusted human's answer wins, as the live event counts it. The sort is stable, so reactions
    in the same millisecond keep Mattermost's own order: that is the order a reader of the card would
    have seen (RT-6.11). An answer past APPROVAL_SEC approves nothing and is flagged `expired`, as
    the live event flags it (the verdict stays readable, the reader is told)."""
    for r in sorted(p.reactions, key=lambda r: r.create_at, reverse=True):
        if r.user_id in trusted and (said := _said(r.emoji_name, answers)) is not None:
            facts.update(said)
            _card_caveats(p, r, unapproved, facts)
            return r
    return None


def _said(emoji: str, answers: list[str]) -> dict[str, str] | None:
    """What a reaction answers on an ask that offers `answers`; None for none."""
    if (choice := asks.choice_of(emoji)) is not None:
        # a keycap the ask never offered expresses nothing: the search goes on with
        # older reactions rather than ending on it (a 👍 on a yes/no ask stays readable
        # when a stray keycap follows)
        if not 0 < choice <= len(answers):
            return None
        return {"answer": "yes" if choice == 1 else "no", "chosen": answers[choice - 1]}
    if (answer := asks.answer_of(emoji)) is None:
        return None
    pair = {"chosen": answers[0 if answer == "yes" else 1]} if len(answers) == 2 else {}
    return {"answer": answer, **pair}


def _over(p: Post) -> bool:
    """Whether that ask lapsed, for all this session knows: also while its own asks file cannot be read."""
    return asks.lapsed(p.user_id, p.id) or not asks.readable(p.user_id)


def _card_caveats(p: Post, r: Reaction, unapproved: AbstractSet[tuple[str, ...]],
                  facts: dict[str, Any]) -> None:
    """Mark in `facts` why the answer `r` gave approves nothing, where the card can tell."""
    if ("reaction", p.id, r.emoji_name, r.user_id) in unapproved or a2a.is_context_reset(p.props):
        facts["answer_not_approver"] = True  # RT-6.68: nothing answers the ask for /clear  # RT-6.42 step 9: no approver: approves nothing
    if p.edit_at and r.create_at < p.edit_at:
        # The card was edited after this reaction: what it approved is not what
        # the human saw. Keep the fact that an answer exists, drop the verdict.
        for k in ("answer", "chosen"):
            facts.pop(k, None)
        facts["card_edited_after"] = True
    elif r.create_at - p.create_at >= asks.APPROVAL_SEC * 1000 or _over(p):
        facts["expired"] = True  # RT-6.11: a late answer approves nothing, nor any to an own ask that lapsed


# How many reactions one slim post carries: enough to see who answered, small
# enough that a popular post costs every turn the same (200 reactions were 13 KB).
REACTIONS_MAX = 8


def _reactions(p: Post, users: dict[str, str], trusted: Mapping[str, str],
               unapproved: AbstractSet[tuple[str, ...]] = frozenset()) -> dict[str, Any]:
    """A post's reactions, the trusted humans' first, at most REACTIONS_MAX, with
    the count of all of them (RT-6.11); a trusted one that came over NATS without a
    fresh approver record is marked not_approver (RT-6.42)."""
    rows = [{"emoji": r.emoji_name, "author": users.get(r.user_id) or r.user_id,
             "trusted_human": r.user_id in trusted,
             **({"not_approver": True} if r.user_id in trusted
                and ("reaction", p.id, r.emoji_name, r.user_id) in unapproved else {})}
            for r in p.reactions]
    kept = ([row for row in rows if row["trusted_human"]]
            + [row for row in rows if not row["trusted_human"]])[:REACTIONS_MAX]
    return {"reactions": kept, "reactions_total": len(rows)}


def _one(p: Post, users: dict[str, str], channels: dict[str, str],
         facts: Mapping[str, Any] | None = None, shown: Mapping[str, str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"id": p.id}
    if p.root_id:
        out["root_id"] = p.root_id
    out["channel"] = channels.get(p.channel_id, p.channel_id)
    out["author"] = users.get(p.user_id) or p.user_id
    out["at"] = _when(p.create_at)
    # get_thread and list_recent stay whole by contract, but not without bound:
    # an ask whose card title rides in `message` can be 20 000 characters. The
    # reader gets raw=true as the way to all of it (issue #42).
    out["message"] = _cut_bytes(p.text, FETCH_MAX, "", "the whole post: get_thread with raw=true")
    if p.type:
        out["type"] = p.type
    if p.edit_at:
        out["edited"] = True
    if p.reply_count:
        out["replies"] = p.reply_count
    if p.files:
        out["files"] = [files.hint(f) for f in p.files]  # RT-6.23: get_file fetches one
        files.saw(p.files, p.channel_id)  # piece 8: the file's channel, read without Mattermost
    if facts and p.id in facts:
        got = facts[p.id]
        if got.get("reactions"):
            out["reactions"] = got["reactions"]  # RT-6.11: who answered, on any post
            out["reactions_total"] = got["reactions_total"]
        # RT-6.42: a person over NATS without the approvers' group, or an edited post (step 1, `edited_hint`)
        out.update(_approver_fields(got))
        out.update(_foreign_fields(got))
        card = {k: v for k, v in got.items() if k not in _NOT_CARD}
        if card.pop("answer_not_approver", False):
            card["not_approver"] = True  # the answer is by a person over NATS without the group
        if card:
            out["ask_card"] = card  # what a 👍 approves; `ask` is the ask's id elsewhere
    if shown:  # #66: to show and to DM (to=), never an identity; `author` decides
        if p.user_id in shown:
            out["shown_as"] = shown[p.user_id]
        if out.get("reactions"):  # a NATS sender's author is its NATS name
            out["reactions"] = [dict(r, shown_as=shown[r["author"]]) if r["author"] in shown else r
                                for r in out["reactions"]]
    return _bounded(out, p.id, _nbytes(p.text))


async def posts(client: ChatPort, items: Sequence[Post], *, drop_system: bool = False,
                judge: Judge | None = None) -> list[dict[str, Any]]:
    if drop_system:
        items = [p for p in items if not p.type]
    users, channels = await _names(client, items)
    facts = await _facts(client, items, users, judge)
    await _add_foreign(client, items, facts)
    from . import lease  # lease imports this module's neighbours; late, as elsewhere

    shown = await lease.shown_as(client, {p.user_id for p in items}
                                 | {r.user_id for p in items for r in p.reactions})
    return [_one(p, users, channels, facts, shown) for p in items]  # shown_as inside the bound


async def post(client: ChatPort, item: Post) -> dict[str, Any]:
    return (await posts(client, [item]))[0]


def text_of(item: Mapping[str, Any]) -> str:
    """The message of a wait_for_events item's slim post; '' without one."""
    return str((item.get("post") or {}).get("message") or "")


def cut_item(item: dict[str, Any]) -> None:
    """A wait_for_events item's post text cut in place (see `cut`)."""
    post = item.get("post")
    if isinstance(post, dict) and isinstance(post.get("message"), str):
        post["message"] = cut(post["message"], str(post.get("id") or ""))


def root_of(item: Mapping[str, Any]) -> str:
    """The thread root of a wait_for_events item's slim post; '' for a root."""
    return str((item.get("post") or {}).get("root_id") or "")
