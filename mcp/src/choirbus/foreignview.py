"""What the agent reads of a stranger's request (RT-6.63 step 5): every read path, judged as the inbox judges.

While a record is in force, a post addressed to the agent by someone outside its circle shows only when it was
released or the setting passes it (foreignjudge.verdicts, the inbox's own judgement): a task by mandate or follow,
an answer to the agent's own question, a request the setting accepts. Else it reads "held back, from <who>", also
an older post from before the first record and one the store dropped or never kept. Without a record only the
held entries the store keeps are blanked, as before. The read paths: get_thread and list_recent (`raw` too), the
hook API's /v1/posts, the unread count, coordinator("tasks") and the stall check (server._work_posts,
stall._look); get_file refuses a held post's files. The digest and wait_for_events read the inbox's events, which
the inbox blanked itself.

Cost: one look-up of the record in force per read, one batched author check over the page's candidates, and what
the setting reads of an author once per author (foreignjudge.Judging). A read that is not a whole thread
(`whole` False) reads no thread: a stranger's reply counts as addressed, and the thread's facts come from what
the session already read (gate.thread_facts with no reads left), so a reply in an unknown thread is held back.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from . import (a2a, foreignarrival, foreignask, foreignentry, foreignhold, foreignjudge, foreignnames, foreignrequests as fr, gate, homes,
               identity, ids, tasks, unread)
from .foreignrecord import AS_TODAY
from .model import Post

log = logging.getLogger(__name__)

# get_file refuses these files: file id -> the held post that named it (hold_files); this session only.
_held_files: dict[str, str] = {}
_FILES_MAX = 4096


def hold_files(post: Any) -> None:
    for f in getattr(post, "files", ()) or ():
        if getattr(f, "id", ""):
            _held_files[f.id] = post.id
    while len(_held_files) > _FILES_MAX:
        del _held_files[next(iter(_held_files))]


def free_files(post: Any) -> None:
    for f in getattr(post, "files", ()) or ():
        _held_files.pop(getattr(f, "id", ""), None)


def file_held(file_id: str) -> bool:
    """A file a post held back from this agent named: get_file refuses it (RT-6.63 step 5)."""
    return file_id in _held_files


def reset() -> None:
    _held_files.clear()


async def shown(client: Any, posts: Sequence[Post], me: str, *, whole: bool = False) -> list[Post]:
    """`posts` as `me` may read them; `whole`: they are one whole thread (get_thread)."""
    return blanked(posts, await hidden(client, posts, me, whole=whole))


def blanked(posts: Sequence[Post], got: Mapping[str, str]) -> list[Post]:
    """`posts` with each that hidden() judged held blanked."""
    return [foreignentry.blank(p, got[p.id]) if p.id in got else p for p in posts]


def shown_raw(items: Sequence[Mapping[str, Any]], got: Mapping[str, str]) -> list[dict[str, Any]]:
    """Raw posts (JSON) as hidden() judged their posts."""
    return [_raw_blank(i, got[str(i.get("id", ""))]) if str(i.get("id", "")) in got else dict(i) for i in items]


def _raw_blank(item: Mapping[str, Any], who: str) -> dict[str, Any]:
    return foreignentry.blank_raw(item, foreignentry.held_text(who, foreignentry.status_word(a2a.kind_of(item), who)))


async def hidden_to_read(client: Any, posts: Sequence[Post], me: str, *, whole: bool = False) -> dict[str, str]:
    """hidden() for get_thread and list_recent alone: a bridge's copy it cannot name is shown where the bridge's
    record proves it this agent's or one of its owner's (#1612). Reading only: the unread count, the tasks, the
    stall check and /v1/posts go by hidden(), so such a proof wakes, releases and tasks nothing. Its files are
    free on every path (hidden)."""
    got = await hidden(client, posts, me, whole=whole)
    own = _own_copies(client, posts, got, me)
    return {i: who for i, who in got.items() if i not in own} if own else got


def _own_copies(client: Any, posts: Sequence[Post], got: Mapping[str, str], me: str) -> set[str]:
    """Of the posts held back, the bridge's copies proven this agent's circle's own (`_proven_own`)."""
    return {p.id for p in posts if got.get(p.id) == COPY_WHO and _proven_own(client, p, me)}


def _proven_own(client: Any, p: Post, me: str) -> bool:
    """An unedited copy by the bot the bridge's record, fresh or stale, names for `me` or for an agent whose
    presence names this host's owner; or one whose NATS sender the bridge named so in its history answer
    (`_said_sender`, #1642), under whichever bot. Its props and text prove nothing; a webhook is no bot; unknown,
    and a word without a sender, is no."""
    if p.edit_at or p.from_webhook:
        return False
    named = getattr(client, "agent_of_bot", None)
    agent = (str(named(p.user_id)) if callable(named) and p.user_id else "") or _said_sender(client, p)
    if not agent:
        return False
    return agent == me or _of(_circle(client), foreignarrival.author_of(client, replace(p, user_id=agent)))


async def hidden(client: Any, posts: Sequence[Post], me: str, *, whole: bool = False) -> dict[str, str]:
    """Post id -> who, for each post `me` reads only as "held back, from <who>". In doubt (the judgement failed)
    every addressed post of an author the setting judges is held back. A copy proven the agent's circle's own
    (`_own_copies`, the proof hidden_to_read shows it by) stays held back here, its files alone are not refused:
    a pass for the unread count, the tasks or the stall check does not take back a file its reader may fetch."""
    if not me or not posts:
        return {}
    try:
        got = await _hidden(client, posts, me, whole)
    except Exception as exc:  # noqa: BLE001 — in doubt held back
        log.info("foreign requests: a read not judged, its strangers' posts held back: %s", _where(exc))
        got = _in_doubt(client, posts, me)
    _hold_files_of(posts, got, _own_copies(client, posts, got, me))
    return _notes_named(client, got)


def _said(client: Any, post_id: str) -> Any:
    """What the bridge said of the Mattermost post in a history answer the session read (NatsPort.bridge_word,
    ADR-046): its copy of a NATS post with that post's sender, or a note line of its own; None for nothing."""
    read = getattr(client, "bridge_word", None)
    return read(post_id) if callable(read) and post_id else None


def _said_sender(client: Any, p: Post) -> str:
    """The NATS sender the bridge named for the copy `p` (RT-6.42 step 11); "" for none and for a note line."""
    word = _said(client, p.id)
    return str(word.sender) if word is not None and not word.note else ""


def _notes_named(client: Any, got: Mapping[str, str]) -> dict[str, str]:
    """A held post the host cannot name that the bridge called its own note line reads as the bridge's (NOTE_WHO).
    It stays held, and is never a copy proven anyone's own."""
    return {i: NOTE_WHO if who == COPY_WHO and getattr(_said(client, i), "note", False) else who
            for i, who in got.items()}


def _where(exc: BaseException) -> str:
    """The exception's type and the file and line that raised it, never its text (it may quote a post)."""
    tb = exc.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    at = f" at {os.path.basename(tb.tb_frame.f_code.co_filename)}:{tb.tb_lineno}" if tb is not None else ""
    return type(exc).__name__ + at


def _in_doubt(client: Any, posts: Sequence[Post], me: str) -> dict[str, str]:
    """The judgement failed: what the store holds stays held, and every other post the setting judges that may be
    addressed to the agent (a mention, a DM, a reply) is held back too, except one certainly of its circle (its
    owner, or an agent of that owner). With the agent's own names unreadable, every such post: a mention by one of
    them cannot be told."""
    try:
        out = _by_store(client, posts, me)[0]
    except Exception:  # noqa: BLE001 — the store in doubt too: what follows holds the rest
        out = {}
    copies = {p.id: n for p in posts if (n := claimed(client, p))}
    own, names = _circle(client), _names(client)
    for p in (p for p in posts if _judged_here(client, p, me, copies) and _may_address(client, p, me, names)):
        author = foreignarrival.author_of(client, p)
        if not _of(own, author):
            out[p.id] = _who(author) if author is not None else COPY_WHO
    return out


def _circle(client: Any) -> str:
    """This host's owner's anchor, "" where it cannot be read."""
    try:
        return foreignask.owner(client)[0]
    except Exception:  # noqa: BLE001 — nobody is certainly of the circle then
        return ""


def _names(client: Any) -> frozenset[str] | None:
    """The agent's own names, None where they cannot be read (every post may then name it)."""
    try:
        return identity.own_names(client)
    except Exception:  # noqa: BLE001 — in doubt every post
        return None


def _may_address(client: Any, p: Post, me: str, names: frozenset[str] | None) -> bool:
    if names is None or foreignnames.by_bot_name(client, me, p.message):
        return True
    return bool(p.root_id) or ids.dm_seq(p.id) is not None or unread.names_me(p.message, me, me, names)


def _of(own: str, author: Any) -> bool:
    """The author is certainly of the circle of the host's owner `own`: the owner, or one of their agents."""
    from .foreignmark import anchor

    return bool(own and author is not None and anchor(author.anchor) == own)


def _hold_files_of(posts: Sequence[Post], got: Mapping[str, str], own: Collection[str] = ()) -> None:
    """The files of the posts held back are refused, those of the posts shown free again (the same post judged
    by a read that knows its thread, or released), and those of a held copy proven own (`own`)."""
    for p in posts:
        if p.id in got and p.id not in own:
            hold_files(p)
        else:
            _free_own(p)


def _free_own(post: Any) -> None:
    for f in getattr(post, "files", ()) or ():
        if _held_files.get(getattr(f, "id", "")) == post.id:
            del _held_files[f.id]


@dataclass
class _Read:
    client: Any
    me: str
    whole: bool
    page: Sequence[Post]
    username: str = ""
    names: frozenset[str] = frozenset()
    elsewhere: set[str] = field(default_factory=set)
    unsure: set[str] = field(default_factory=set)  # replies counted as addressed without knowing their thread
    unnamed: set[str] = field(default_factory=set)  # addressed posts whose author the host cannot name: held back


def mirrored(client: Any, post: Any) -> str:
    """The NATS post (`n1:<home>:<seq>`) a bridge's copy names in `<prefix>nats_id`, for a copy by an account the
    setting cannot map to an agent or a person (foreignarrival.author_of None); "" for any other post. Such a copy is
    judged as its NATS post: readable where that was released, else held back while a record is in force (the
    review of #1521, row 24's finding 3). A copy counts only when its origin is proven (`_proven`, RT-6.63 step 5):
    a post that carries the prop without the proof stands for no NATS post, and stays held as one that does
    (`claimed`)."""
    nats = claimed(client, post)
    return nats if nats and _proven(client, post, nats) else ""


def unproven(client: Any, post: Any) -> bool:
    """A post that carries the copy's prop (`claimed`) and whose origin is not proven: it counts as no copy."""
    nats = claimed(client, post)
    return bool(nats) and not _proven(client, post, nats)


def _proven(client: Any, post: Any, nats: str) -> bool:
    """The origin of a post that names `nats` as the post it copies: the bridge said in its history answer that
    this post is its copy of exactly that post, with its sender and its time (NatsPort.bridge_word, ADR-046: a
    word without them proves nothing), or the bridge's record names the bot the post stands under
    (`agent_of_bot`). From a bridge that names no copies the record is the only proof."""
    if post.from_webhook:
        return False  # a webhook is no bot
    if _word_for(client, post, nats) is not None:
        return True
    named = getattr(client, "agent_of_bot", None)
    return callable(named) and bool(post.user_id) and bool(named(post.user_id))


def for_watch(client: Any, post: Any, page: Sequence[Post] = ()) -> tuple[bool, Post | None]:
    """How the watch reads `post` (stall, RT-6.62 steps 9 and 11): whether it stands for a post at all, and that
    post, None where the session does not know it. A proven copy and any other post: by `original`. A post the
    bridge named its copy of that number without a sender or a time is in doubt: it stands for the post of that
    number the session knows, else for one it does not. With no word of the bridge and no bot's record it stands
    for none."""
    nats = claimed(client, post)
    if not nats or _proven(client, post, nats):
        return True, original(client, post, page)
    word = _said(client, str(post.id or ""))
    if post.from_webhook or word is None or word.note or word.of != nats:
        return False, None
    return True, _held_original(client, nats, page)


def _word_for(client: Any, post: Any, nats: str) -> Any:
    """The bridge's word that `post` is its copy of `nats`, with a sender and a time; None for any other."""
    word = _said(client, str(post.id or ""))
    return word if word is not None and not word.note and word.of == nats and word.sender and word.at else None


def _of_that_time(client: Any, post: Any, got: Any) -> bool:
    """Whether the NATS post `got` the session holds is the one `post` copies, by the time the bridge named for
    the original (a stream that was reset uses a sequence again); yes for a copy the bot's record alone proves."""
    word = _word_for(client, post, str(got.id))
    return word is None or word.at_ms == got.create_at


def claimed(client: Any, post: Any) -> str:
    """The NATS post a post names in `<prefix>nats_id`, by an account the setting cannot map to an agent or a
    person; "" for any other post. The prop alone, which proves no copy: read only where it makes a post count for
    less (it is judged, held and skipped as a copy is)."""
    if foreignarrival.author_of(client, post) is not None:
        return ""
    try:
        key = f"{a2a.user_prefix()}{ids.MIRROR_PROP}"
    except ValueError:
        return ""
    got = post.props.get(key)
    return got if isinstance(got, str) and ids.NATS_POST.fullmatch(got) else ""


def _by_store(client: Any, posts: Sequence[Post], me: str) -> tuple[dict[str, str], list[Post], set[str]]:
    """What the store decides (a held post, or the copy of one, by who; a released one shown), the posts left to
    judge (by an author the setting judges, or a copy) and which of them are copies."""
    copies = {p.id: n for p in posts if (n := claimed(client, p))}
    entry = _entries(posts, copies, foreignhold.held_for(me))
    out = {p.id: h.who for p in posts if (h := entry[p.id]) is not None and not _shows(client, h, p, posts)}
    rest = [p for p in posts if entry[p.id] is None and _judged_here(client, p, me, copies)]
    return out, rest, set(copies)


def _shows(client: Any, h: Any, p: Post, page: Sequence[Post]) -> bool:
    """Released, and the post unchanged since it was held (foreignentry.changed): a changed one is held again. A
    bridge's copy, under whichever id, carries no digest of its own: by its NATS post where the session knows it;
    else only while the bridge never edited it: the chat's times alone, never against the host's clock."""
    if not h.released:
        return False
    if p.id == h.post and not claimed(client, p):
        return not foreignentry.changed(h, p)
    if unproven(client, p):
        return False  # it stands for no released post
    got = _held_original(client, mirrored(client, p), page)
    if got is None:
        return not p.edit_at
    return _of_that_time(client, p, got) and not foreignentry.changed(h, got)  # a number used again is another post


def _entries(posts: Sequence[Post], copies: Mapping[str, str], kept: Mapping[str, Any]) -> dict[str, Any]:
    """Each post's stored entry, a copy's by its NATS post; None for none."""
    return {p.id: kept.get(p.id) or kept.get(copies.get(p.id, "")) for p in posts}


def _judged_here(client: Any, p: Post, me: str, copies: Mapping[str, str]) -> bool:
    """Someone else's post the setting judges: by an agent or a person, or a bridge's copy."""
    return p.user_id != me and (p.id in copies or foreignarrival.author_of(client, p) is not None)


async def _in_force(client: Any) -> Any:
    """The setting in force for the read paths, None where nothing beyond the store holds: no record (and no
    wait), the gate off."""
    setting = await foreignarrival.in_force()
    if setting.level == AS_TODAY and not setting.wait:
        return None
    return setting if await gate.active(client) else None


async def _hidden(client: Any, posts: Sequence[Post], me: str, whole: bool) -> dict[str, str]:
    out, rest, copies = _by_store(client, posts, me)
    if not rest:
        return out
    if (setting := await _in_force(client)) is None:
        return out
    r = await _read(client, posts, me, whole)
    own, mirrors = _split(rest, copies)
    known = _originals(r, mirrors)
    out |= await _copies_hidden(r, [p for p in mirrors if p.id not in known])
    out |= await _system_hidden(client, own)
    originals = list({o.id: o for o in known.values()}.values())
    j = foreignjudge.judging(client, me, setting)
    judged = _words_kept(await _judged(j, await _items(r, own + originals)), r.unsure)
    judged |= dict.fromkeys(r.unnamed, COPY_WHO)
    out |= judged | {cid: judged[o.id] for cid, o in known.items() if o.id in judged}
    under = _under_copies(r, own)  # their thread's authors are copies' accounts: judged there again
    return await _own_threads_hidden(r, j, mirrors + under, known | {p.id: p for p in under}) | out


def _split(rest: list[Post], copies: set[str]) -> tuple[list[Post], list[Post]]:
    """The posts of authors the setting judges, and the bridge's copies."""
    return [p for p in rest if p.id not in copies], [p for p in rest if p.id in copies]


def _originals(r: _Read, copies: list[Post]) -> dict[str, Post]:
    """Per copy, its NATS post where the session knows it: the copy reads as that post is judged, by its author,
    channel and text (one of the owner's own agents is shown, a stranger's text is not)."""
    return {p.id: got for p in copies if (got := original(r.client, p, r.page)) is not None}


async def _copies_hidden(r: _Read, copies: list[Post]) -> dict[str, str]:
    return {p.id: COPY_WHO for p in copies if await _addressed(r, _as_original(r, p))}


async def _own_threads_hidden(r: _Read, j: foreignjudge.Judging, copies: list[Post],
                              known: Mapping[str, Post]) -> dict[str, str]:
    """Replies in a thread with copies this agent wrote in, or may have: after a restart its posts there are copies
    too, by a bot's account. Each is judged as its NATS post (`known`) is in that thread; one whose NATS post is not known is
    shown only for an agent of the owner's."""
    page, own = [replace(p, user_id=_writer(r, p)) for p in r.page], _circle(r.client)
    mine = await _maybe_mine(r, page, {p.id for p in copies if p.root_id})
    out = {p.id: COPY_WHO for p in mine if p.id not in known and not _of(own, foreignarrival.author_of(r.client, p))}
    return out | await _judged_there(j, page, mine, known)


def _under_copies(r: _Read, own: list[Post]) -> list[Post]:
    """Of the posts that are no copies, the replies in a thread a bridge's copy on the page is part of."""
    threads = {p.root_id or p.id for p in r.page if claimed(r.client, p)}
    return [p for p in own if p.root_id in threads and not a2a.system(p)]


async def _judged_there(j: foreignjudge.Judging, page: list[Post], copies: list[Post],
                        known: Mapping[str, Post]) -> dict[str, str]:
    there = [(p, o, foreignarrival.author_of(j.client, o)) for p in copies if (o := known.get(p.id)) is not None]
    items = {p.id: foreignjudge.Item(o, author, False, _whole(page, p)) for p, o, author in there if author is not None}
    judged = await _judged(j, list(items.values()))
    unnamed = {p.id: COPY_WHO for p, _o, author in there if author is None}
    return unnamed | {cid: judged[i.post.id] for cid, i in items.items() if i.post.id in judged}


async def _maybe_mine(r: _Read, page: list[Post], replies: set[str]) -> list[Post]:
    return [p for p in page if p.id in replies and await _after_me(r, page, p)]


async def _after_me(r: _Read, page: list[Post], p: Post) -> bool:
    """This agent, or one this host cannot name (""), wrote in the thread before `p`: on the page, whose authors are
    `_writer`'s, or as the session read the thread before. A root not on the page is by one it cannot name."""
    before = {q.id: q.user_id for q in page if p.root_id in (q.id, q.root_id) and q.create_at < p.create_at}
    return bool({r.me, ""} & {*before.values(), before.get(p.root_id, "")}) or await _read_there(r, p.root_id)


async def _read_there(r: _Read, root: str) -> bool:
    if r.whole:
        return False
    with gate.thread_reads(0):
        facts = await gate.thread_facts(r.client, root, (r.me,))
    return facts is not None and r.me in {_agent_of(r, uid) for uid in facts.posters}


def _writer(r: _Read, p: Post) -> str:
    """The author on the bus; a copy's by the bridge's record of its bot, else by the sender the bridge named for it
    (`_said_sender`), else by its NATS post, "" with none known."""
    got = original(r.client, p, r.page)
    return _agent_of(r, p.user_id) or _said_sender(r.client, p) or (got.user_id if got is not None else "")


def _agent_of(r: _Read, uid: str) -> str:
    named = getattr(r.client, "agent_of_bot", None)
    return uid if uid == r.me or not callable(named) else str(named(uid))


def _as_original(r: _Read, copy: Post) -> Post:
    """A copy judged by the text of its NATS post where the session knows it (`original`); else by its own, which
    names_me reads without the bridge's zero-width marks (a2a.visible)."""
    got = original(r.client, copy, r.page)
    return replace(copy, message=got.message) if got is not None else copy


def original(client: Any, post: Post, page: Sequence[Post] = ()) -> Post | None:
    """The post as its author wrote it: for a bridge's copy (`mirrored`) its NATS post where the session knows it
    (on `page` or in its memory), None where it does not; any other post itself. A copy is never an
    original, also not where a read shows it under its bus id (NatsPort.shown_thread). The one mapping the read paths
    and the inbox's thread check (server._in_my_thread) share. A copy counts only when its origin is proven
    (`mirrored`): a post that carries the prop without the proof has no original, None, and neither has a copy the
    bridge made of another post of that number (`_of_that_time`)."""
    if not claimed(client, post):
        return post
    nats = mirrored(client, post)
    if not nats:
        return None
    got = _held_original(client, nats, page)
    return got if got is not None and _of_that_time(client, post, got) else None


def _held_original(client: Any, nats: str, page: Sequence[Post]) -> Any:
    """The NATS post `nats` where the session knows it, on `page` or in its memory; None where it does not."""
    known = getattr(client, "known_post", None)
    found = (q for q in page if q.id == nats and not claimed(client, q))
    got: Any = next(found, None) or (known(nats) if callable(known) else None)
    return got if isinstance(getattr(got, "message", None), str) and isinstance(got.user_id, str) else None


def _words_kept(got: dict[str, str], unsure: set[str]) -> dict[str, str]:
    """A reply counted as addressed without knowing its thread keeps its fyi status word (WordKept)."""
    return {i: foreignentry.WordKept(who) if i in unsure else who for i, who in got.items()}


async def _system_hidden(client: Any, posts: list[Post]) -> dict[str, str]:
    """A system reply (anyone's client can set the prop) by someone of another circle: held back while a record
    is in force, as the inbox hides it (RT-6.63 step 2)."""
    posts = [p for p in posts if a2a.system(p)]
    if not posts:
        return {}
    strange = await foreignask.strangers(client, posts)
    return {p.id: _who(foreignarrival.author_of(client, p)) for p, s in zip(posts, strange, strict=True) if s}


COPY_WHO = "an author this host cannot name"  # a bridge's copy of a post not released (mirrored)
NOTE_WHO = "the bridge, as a note line"  # such a post the bridge named a note line of its own (ADR-046)


async def _judged(j: foreignjudge.Judging, items: list[foreignjudge.Item]) -> dict[str, str]:
    """Post id -> who for the items by someone of another circle that the judgement holds back."""
    if not items:
        return {}
    strange = await foreignask.strangers(j.client, [i.post for i in items])
    items = [i for i, s in zip(items, strange, strict=True) if s]
    got = await foreignjudge.verdicts(j, items)
    return {i.post.id: _who(i.author) for i in items if got[i.post.id] not in foreignarrival.SHOWN}


async def _read(client: Any, posts: Sequence[Post], me: str, whole: bool) -> _Read:
    r = _Read(client, me, whole, posts)
    try:
        r.username = (await identity.self_me(client)).username
    except Exception:  # noqa: BLE001 — mentioned by its id and own names only
        r.username = ""
    r.names = identity.own_names(client)
    r.elsewhere = await homes.guest_ids(client) | await homes.lobby_ids(client)
    return r


def _who(author: Any) -> str:
    """Who the agent reads as the sender, as foreigngate._entry keeps it."""
    from .foreignmark import anchor

    return author.who if author.source == fr.AGENT else anchor(author.who) or author.who


async def _items(r: _Read, rest: Sequence[Post]) -> list[foreignjudge.Item]:
    """The posts the setting judges, as the inbox picks them (foreignarrival.judged_here, _in_scope): in the home,
    no system reply, addressed to the agent (a mention, a DM, a reply in its own thread). One whose author the host
    cannot name is not judged, it is held back alone (`unnamed`)."""
    out = []
    for p in rest:
        dm = ids.dm_seq(p.id) is not None
        facts = await _facts(r, p) if p.root_id and not dm else None
        if await _addressed(r, p, facts):
            author = foreignarrival.author_of(r.client, p)
            if author is None:
                r.unnamed.add(p.id)
            else:
                out.append(foreignjudge.Item(p, author, dm=dm, facts=facts))
    return out


_UNREAD = object()


async def _addressed(r: _Read, p: Post, facts: Any = _UNREAD) -> bool:
    """In the home, no system reply, and a mention, a DM or a reply in the agent's own thread."""
    if p.channel_id in r.elsewhere or a2a.system(p):
        return False
    if ids.dm_seq(p.id) is not None or unread.names_me(p.message, r.me, r.username, r.names):
        return True
    if foreignnames.by_bot_name(r.client, r.me, p.message):
        return True
    if foreignnames.may_name_it(r.client, r.me, p.message):
        return True  # by a name not read now: judged as one that names the agent (RT-6.63 step 4)
    if facts is _UNREAD:
        facts = await _facts(r, p) if p.root_id else None
    return _mine(r, p, facts)


def _mine(r: _Read, p: Post, facts: Any) -> bool:
    """A reply in the agent's own thread. Not knowing the thread, on a read that is not a whole thread, it counts
    as one (`unsure`: read with its fyi status word only). A page with the root by someone else that does not
    name the agent: not addressed."""
    if not p.root_id:
        return False
    if facts is None:
        return _unknown_thread(r, p)
    if r.whole:
        return bool(facts.author == r.me or facts.first.get(r.me, p.create_at) < p.create_at)
    return _on_page(r, facts)


def _unknown_thread(r: _Read, p: Post) -> bool:
    if not r.whole:
        r.unsure.add(p.id)
    return not r.whole


def _on_page(r: _Read, facts: Any) -> bool:
    if facts.author == r.me or r.me in facts.posters:
        return True
    return bool(getattr(facts, "partial", False)) and _root_names_me(r, facts)


def _root_names_me(r: _Read, facts: Any) -> bool:
    named = {n.lower().lstrip("@") for n in facts.named}
    return bool(named & ({r.me.lower(), r.username.lower()} | {n.lower() for n in r.names}) - {""})


@dataclass
class _Thread:
    """A whole thread's facts as answers_own_question reads them, from the read itself."""

    author: str
    named: tuple[str, ...]
    posters: set[str]
    last: dict[str, int]
    first: dict[str, int]
    partial: bool = False  # from a read that is not the whole thread, with its root
    people: tuple[str, ...] = ()  # the names the root mentions that are no agent's (tasks.person_mentions)


async def _facts(r: _Read, p: Post) -> Any:
    """The thread's facts: from the whole thread read, else from what the session read before (no new read)."""
    if r.whole:
        return _whole(r.page, p)
    with gate.thread_reads(0):
        known = await gate.thread_facts(r.client, p.root_id, (r.me,))
    return known if known is not None else _whole(r.page, p, partial=True)


def _whole(page: Sequence[Post], p: Post, *, partial: bool = False) -> _Thread | None:
    """The facts of p's thread as they stood when p came: the agent's posts before it."""
    root = next((q for q in page if q.id == p.root_id), None)
    if root is None:
        return None
    thread = (q for q in page if root.id in (q.id, q.root_id))
    before = sorted((q for q in thread if q.create_at < p.create_at and q.user_id), key=lambda q: q.create_at)
    last = {q.user_id: q.create_at for q in before}
    first = {q.user_id: q.create_at for q in reversed(before)}
    return _Thread(author="" if root.from_webhook else root.user_id, named=tuple(tasks.mentions(root.message)),
                   posters=set(last), last=last, first=first, partial=partial,
                   people=tuple(tasks.person_mentions(root.message)))
