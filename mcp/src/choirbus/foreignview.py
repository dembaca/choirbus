"""What the agent reads of a stranger's request (RT-6.63 step 5): every read path, judged as the inbox judges.

While a record is in force, a post addressed to the agent by someone outside its circle shows only when it was
released or the setting passes it (foreigngate.verdicts, the inbox's own judgement): a task by mandate or follow,
an answer to the agent's own question, a request the setting accepts. Else it reads "held back, from <who>", also
an older post from before the first record and one the store dropped or never kept. Without a record only the
held entries the store keeps are blanked, as before. The read paths: get_thread and list_recent (`raw` too), the
hook API's /v1/posts, the unread count, coordinator("tasks") and the stall check (server._work_posts,
stall._look); get_file refuses a held post's files. The digest and wait_for_events read the inbox's events, which
the inbox blanked itself.

Cost: one look-up of the record in force per read, one batched author check over the page's candidates, and what
the setting reads of an author once per author (foreigngate.Judging). A read that is not a whole thread
(`whole` False) reads no thread: a stranger's reply counts as addressed, and the thread's facts come from what
the session already read (gate.thread_facts with no reads left), so a reply in an unknown thread is held back.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import a2a, foreigngate, foreignrequests as fr, foreignhold, gate, homes, identity, ids, tasks, trust, unread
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
    return [foreignhold.blank(p, got[p.id]) if p.id in got else p for p in posts]


def shown_raw(items: Sequence[Mapping[str, Any]], got: Mapping[str, str]) -> list[dict[str, Any]]:
    """Raw posts (JSON) as hidden() judged their posts."""
    return [foreignhold.blank_raw(i, foreignhold.held_text(got[str(i.get("id", ""))]))
            if str(i.get("id", "")) in got else dict(i) for i in items]


async def hidden(client: Any, posts: Sequence[Post], me: str, *, whole: bool = False) -> dict[str, str]:
    """Post id -> who, for each post `me` reads only as "held back, from <who>". In doubt (the judgement failed)
    every addressed post of an author the setting judges is held back."""
    if not me or not posts:
        return {}
    try:
        got = await _hidden(client, posts, me, whole)
    except Exception as exc:  # noqa: BLE001 — in doubt held back
        log.info("foreign requests: a read not judged, its strangers' posts held back: %s", type(exc).__name__)
        got = _in_doubt(client, posts, me)
    _hold_files_of(posts, got)
    return got


def _in_doubt(client: Any, posts: Sequence[Post], me: str) -> dict[str, str]:
    """Every post the setting judges, held back: the judgement failed."""
    copies = {p.id: n for p in posts if (n := mirrored(client, p))}
    return {p.id: _who(a) if (a := foreigngate.author_of(client, p)) else COPY_WHO
            for p in posts if _judged_here(client, p, me, copies)}


def _hold_files_of(posts: Sequence[Post], got: Mapping[str, str]) -> None:
    for p in (p for p in posts if p.id in got):
        hold_files(p)


@dataclass
class _Read:
    client: Any
    me: str
    whole: bool
    page: Sequence[Post]
    username: str = ""
    names: frozenset[str] = frozenset()
    elsewhere: set[str] = field(default_factory=set)


def mirrored(client: Any, post: Any) -> str:
    """The NATS post (`n1:<home>:<seq>`) a bridge's copy names in `<prefix>nats_id`, for a copy by an account the
    setting cannot map to an agent or a person (foreigngate.author_of None); "" for any other post. Such a copy is
    judged as its NATS post: readable where that was released, else held back while a record is in force (the
    review of #1521, row 24's finding 3)."""
    if foreigngate.author_of(client, post) is not None:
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
    copies = {p.id: n for p in posts if (n := mirrored(client, p))}
    entry = _entries(posts, copies, foreignhold.held_for(me))
    out = {i: h.who for i, h in entry.items() if h is not None and not h.released}
    rest = [p for p in posts if entry[p.id] is None and _judged_here(client, p, me, copies)]
    return out, rest, set(copies)


def _entries(posts: Sequence[Post], copies: Mapping[str, str], kept: Mapping[str, Any]) -> dict[str, Any]:
    """Each post's stored entry, a copy's by its NATS post; None for none."""
    return {p.id: kept.get(p.id) or kept.get(copies.get(p.id, "")) for p in posts}


def _judged_here(client: Any, p: Post, me: str, copies: Mapping[str, str]) -> bool:
    """Someone else's post the setting judges: by an agent or a person, or a bridge's copy."""
    return p.user_id != me and (p.id in copies or foreigngate.author_of(client, p) is not None)


async def _in_force(client: Any) -> Any:
    """The setting in force for the read paths, None where nothing beyond the store holds: no record (and no
    wait), a host without pins, the gate off."""
    setting = await foreigngate.in_force()
    if setting.level == AS_TODAY and not setting.wait:
        return None
    return setting if trust.pinned() and await gate.active(client) else None


async def _hidden(client: Any, posts: Sequence[Post], me: str, whole: bool) -> dict[str, str]:
    out, rest, copies = _by_store(client, posts, me)
    if not rest:
        return out
    if (setting := await _in_force(client)) is None:
        return out
    r = await _read(client, posts, me, whole)
    out |= {p.id: COPY_WHO for p in rest if p.id in copies and await _addressed(r, p)}
    items = await _items(r, [p for p in rest if p.id not in copies])
    return out | (await _judged(foreigngate.judging(client, me, setting), items) if items else {})


COPY_WHO = "an author this host cannot name"  # a bridge's copy of a post not released (mirrored)


async def _judged(j: foreigngate.Judging, items: list[foreigngate.Item]) -> dict[str, str]:
    """Post id -> who for the items by someone of another circle that the judgement holds back."""
    classes = await gate.author_classes(j.client, [i.post for i in items])
    items = [i for i, c in zip(items, classes, strict=True) if c in (gate.OTHER, gate.FOREIGN)]
    got = await foreigngate.verdicts(j, items)
    return {i.post.id: _who(i.author) for i in items if got[i.post.id] not in foreigngate.SHOWN}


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


async def _items(r: _Read, rest: Sequence[Post]) -> list[foreigngate.Item]:
    """The posts the setting judges, as the inbox picks them (foreigngate.judged_here, _in_scope): in the home,
    no system reply, addressed to the agent (a mention, a DM, a reply in its own thread)."""
    out = []
    for p in rest:
        dm = ids.dm_seq(p.id) is not None
        facts = await _facts(r, p) if p.root_id and not dm else None
        if await _addressed(r, p, facts):
            author = foreigngate.author_of(r.client, p)
            out.append(foreigngate.Item(p, author, dm=dm, facts=facts))  # type: ignore[arg-type]
    return out


_UNREAD = object()


async def _addressed(r: _Read, p: Post, facts: Any = _UNREAD) -> bool:
    """In the home, no system reply, and a mention, a DM or a reply in the agent's own thread."""
    if p.channel_id in r.elsewhere or a2a.system(p):
        return False
    if ids.dm_seq(p.id) is not None or unread.names_me(p.message, r.me, r.username, r.names):
        return True
    if facts is _UNREAD:
        facts = await _facts(r, p) if p.root_id else None
    return _mine(r, p, facts)


def _mine(r: _Read, p: Post, facts: Any) -> bool:
    """A reply in the agent's own thread; not knowing the thread, on a read that is not a whole thread, it counts
    as one."""
    if not p.root_id:
        return False
    if facts is None:
        return not r.whole
    if r.whole:
        return bool(facts.author == r.me or facts.first.get(r.me, p.create_at) < p.create_at)
    return bool(facts.author == r.me or r.me in facts.posters)


@dataclass
class _Thread:
    """A whole thread's facts as answers_own_question reads them, from the read itself."""

    author: str
    named: tuple[str, ...]
    posters: set[str]
    last: dict[str, int]
    first: dict[str, int]


async def _facts(r: _Read, p: Post) -> Any:
    """The thread's facts: from the whole thread read, else from what the session read before (no new read)."""
    if r.whole:
        return _whole(r.page, p)
    with gate.thread_reads(0):
        return await gate.thread_facts(r.client, p.root_id, (r.me,))


def _whole(page: Sequence[Post], p: Post) -> _Thread | None:
    """The facts of p's thread as they stood when p came: the agent's posts before it."""
    root = next((q for q in page if q.id == p.root_id), None)
    if root is None:
        return None
    before = sorted((q for q in page if q.create_at < p.create_at and q.user_id), key=lambda q: q.create_at)
    last = {q.user_id: q.create_at for q in before}
    first = {q.user_id: q.create_at for q in reversed(before)}
    return _Thread(author="" if root.from_webhook else root.user_id, named=tuple(tasks.mentions(root.message)),
                   posters=set(last), last=last, first=first)
