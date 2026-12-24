"""The held foreign requests and the kept "No"s (ADR-045 point 3, RT-6.63 step 5): what the host remembers of a
stranger's request it held back from one of its agents, and what every read path of that agent shows instead.

One entry of the login store per installation (`entry_name`), which every session of the owner on
this host shares, so a restart keeps it and the next session of an agent applies an answer that came after its own
ended. It holds no secret and no text of a request: per held post its id, its thread, how it reached the agent, the
requester (an agent's name or a person's anchor, and the anchor the setting judges), the home, the agent, the time,
the ask and its answer; per person and home a "No" with the number of the record in force as it was given; per agent
and recipient the time of its own last DM to them (an answer to it passes, ADR-045 point 6). An entry
with no answer lapses after HELD_SEC, a "No" after NO_SEC. Where the store cannot be used, the entry is held for this
session only (`stored` False) and no ask goes out (RT-6.63, error handling of step 5).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from types import MappingProxyType
from typing import Any

from . import keystore, ownerkeys
from .model import Post

log = logging.getLogger(__name__)

FORM = 1
HELD_SEC = 24 * 3600     # a held post with no answer lapses (ADR-045 point 3)
NO_SEC = 30 * 86400      # a "No" holds for that person and home (ADR-045 point 4)
HELD_MAX = 256           # entries kept; the oldest go first
NOS_MAX = 256
ASKS_MAX = 3             # the server's asks open per agent (ADR-045 point 4)
LOCK_SEC = 2.0
# What an answer did to the held post: ONCE and YES_HERE released it, NO keeps it held.
ONCE, YES_HERE, NO = "once", "yes_here", "no"
RELEASED = (ONCE, YES_HERE)


@dataclass(frozen=True)
class Held:
    """A held post: `post` its id, `root` its thread's root ("" for a root), `channel` and `kind` (mention, dm,
    watched_channel) as the inbox classified it, `source` agent or person, `who` the requester as shown (an agent's
    name or a person's anchor), `anchor` the anchor the setting judges, `home` and `agent` (this session's bot id),
    `at` epoch s; `ask` the server's ask ("" for none), `iat` the record's number on its card, `answer` ""
    until one came (ONCE, YES_HERE, NO)."""

    post: str
    root: str
    channel: str
    kind: str
    source: str
    who: str
    anchor: str
    home: str
    agent: str
    at: int
    ask: str = ""
    iat: int = 0
    answer: str = ""

    @property
    def released(self) -> bool:
        return self.answer in RELEASED


@dataclass
class _State:
    held: dict[str, Held]
    nos: dict[str, tuple[int, int]]  # "<anchor> <home>" -> (at, the record's number then, never 0)
    dms: dict[str, int] = field(default_factory=dict)  # "<agent> <recipient>" -> its own last DM to them, epoch s


_lock = threading.Lock()
_local = _State({}, {})  # what this session holds where the store cannot be used
_memo: tuple[float, _State] | None = None  # the last read of the store, for the read paths (MEMO_SEC)
MEMO_SEC = 1.0


def reset() -> None:
    """Forget this session's own entries and the memo (tests)."""
    global _memo
    with _lock:
        _local.held.clear()
        _local.nos.clear()
        _local.dms.clear()
        _memo = None


def entry_name(issuer: str, client_id: str) -> str:
    """The login store's entry of one installation, named as keystore.owner_keys_entry's with its own prefix."""
    digest = hashlib.sha256("\0".join((issuer.rstrip("/"), client_id)).encode("utf-8")).hexdigest()[:20]
    return "foreign_held_" + "".join(chr(ord("a") + int(c, 16)) for c in digest)


def _name() -> str:
    got = ownerkeys.installation()
    return entry_name(*got) if got else ""


def _store() -> keystore.HostFile:
    return keystore.HostFile(keystore.store_directory())


def _decode(text: str | None) -> _State:
    if not text:
        return _State({}, {})
    doc = json.loads(text)
    if not isinstance(doc, dict) or doc.get("form") != FORM:
        raise ValueError("another form")
    return _State(_held_of(doc), _nos_of(doc), {k: int(v) for k, v in (doc.get("dms") or {}).items()})


def _held_of(doc: Mapping[str, Any]) -> dict[str, Held]:
    return {h["post"]: Held(**h) for h in doc.get("held", []) if isinstance(h, dict)}


def _nos_of(doc: Mapping[str, Any]) -> dict[str, tuple[int, int]]:
    return {k: (int(v[0]), int(v[1])) for k, v in (doc.get("nos") or {}).items()}


def _encode(state: _State) -> str:
    return json.dumps({"form": FORM, "held": [asdict(h) for h in state.held.values()],
                       "nos": {k: list(v) for k, v in state.nos.items()}, "dms": state.dms}, sort_keys=True,
                      separators=(",", ":"))


def _pruned(state: _State, now: float) -> _State:
    """Without what lapsed, and within the bounds: the oldest go first."""
    held = {p: h for p, h in state.held.items() if h.released or now - h.at < HELD_SEC}
    held = dict(sorted(held.items(), key=lambda kv: kv[1].at)[-HELD_MAX:])
    nos = {k: v for k, v in state.nos.items() if now - v[0] < NO_SEC}
    nos = dict(sorted(nos.items(), key=lambda kv: kv[1][0])[-NOS_MAX:])
    dms = dict(sorted(((k, v) for k, v in state.dms.items() if now - v < HELD_SEC), key=lambda kv: kv[1])[-NOS_MAX:])
    return _State(held, nos, dms)


def _merged(stored: _State) -> _State:
    return _State({**stored.held, **_local.held}, {**stored.nos, **_local.nos}, {**stored.dms, **_local.dms})


def _read_store() -> _State:
    name = _name()
    if not name:
        return _State({}, {})
    try:
        return _decode(_store().load(name))
    except (OSError, ValueError, TypeError, KeyError, keystore.KeyStoreError) as exc:
        log.info("foreign requests: the held entries were not read: %s", type(exc).__name__)
        return _State({}, {})


def load(now: float | None = None) -> _State:
    """What is held now: the store's entries and this session's own, without what lapsed."""
    global _memo
    at = time.time() if now is None else now
    if now is None and (fresh := _fresh()) is not None:
        return fresh
    got = _pruned(_merged(_read_store()), at)
    with _lock:
        _memo = (time.monotonic(), got)
    return got


def _fresh() -> _State | None:
    """The last read, when it is younger than MEMO_SEC."""
    with _lock:
        memo = _memo
    return memo[1] if memo is not None and time.monotonic() - memo[0] < MEMO_SEC else None


def _change(update: Any, now: float | None = None) -> bool:
    """`update(state)` applied under the entry's lock and written; True when the store took it. Where it cannot,
    the change goes into this session's own entries (False)."""
    global _memo
    at = time.time() if now is None else now
    name = _name()
    with _lock:
        _memo = None
    if name:
        try:
            return _change_stored(name, update, at)
        except (OSError, ValueError, TypeError, KeyError, keystore.KeyStoreError) as exc:
            log.info("foreign requests: the held entries were not written: %s", type(exc).__name__)
    with _lock:
        update(_local)
    return False


def _change_stored(name: str, update: Any, at: float) -> bool:
    store = _store()
    end = time.monotonic() + LOCK_SEC
    while (handle := store.try_lock(name)) is None:
        if time.monotonic() >= end:
            raise OSError("locked")
        time.sleep(0.02)
    try:
        state = _pruned(_decode(store.load(name)), at)
        update(state)
        store.save(name, _encode(state))
    finally:
        store.unlock(handle)
    return True


def hold(h: Held, now: float | None = None) -> bool:
    """Keep `h`, unless that post is held already; True when the store keeps it (an ask may go out)."""
    return _change(lambda s: s.held.setdefault(h.post, h), now)


def held_for(agent: str, now: float | None = None) -> dict[str, Held]:
    """The posts held from `agent` and those released to it, by post id."""
    return {p: h for p, h in load(now).held.items() if h.agent == agent}


def entry_of_ask(agent: str, ask: str) -> Held | None:
    return next((h for h in held_for(agent).values() if h.ask == ask), None)


def asked(post: str, ask: str, iat: int) -> None:
    """The server's ask for the held post went out."""
    _change(lambda s: _set(s, post, ask=ask, iat=iat))


def answer(post: str, got: str, now: float | None = None) -> None:
    _change(lambda s: _set(s, post, answer=got), now)


def _set(state: _State, post: str, **fields: Any) -> None:
    if post in state.held:
        state.held[post] = replace(state.held[post], **fields)


def open_asks(agent: str, now: float | None = None) -> list[Held]:
    """The server's asks open for `agent`: asked, not answered, not lapsed."""
    return [h for h in held_for(agent, now).values() if h.ask and not h.answer]


def may_ask(agent: str, anchor: str, home: str, now: float | None = None) -> bool:
    """One ask per person, home and agent, at most ASKS_MAX open per agent (ADR-045 point 4)."""
    open_now = open_asks(agent, now)
    return len(open_now) < ASKS_MAX and not any(h.anchor == anchor and h.home == home for h in open_now)


def dm_sent(agent: str, recipient: str, now: float | None = None) -> None:
    """The agent's own DM to `recipient` went out: a DM back from them within HELD_SEC answers it."""
    at = int(time.time() if now is None else now)
    _change(lambda s: s.dms.__setitem__(f"{agent} {recipient}", at), now)


def dm_answered(agent: str, sender: str, at: float) -> bool:
    """A DM from `sender` is an answer to the agent's own: its own last DM went to them, within HELD_SEC."""
    sent = load().dms.get(f"{agent} {sender}")
    return sent is not None and at - sent <= HELD_SEC


def _no_key(anchor: str, home: str) -> str:
    return f"{anchor} {home}"


def refuse(anchor: str, home: str, iat: int, now: float | None = None) -> None:
    """A "No" for that person and home, for every agent of the owner on this host. `iat` is the number of the
    record in force as it was given, at least 1: 0 would mean "no No" to the judgement (Sender.refused_iat)."""
    at = int(time.time() if now is None else now)
    _change(lambda s: s.nos.__setitem__(_no_key(anchor, home), (at, max(1, int(iat)))), now)


def refused_iat(anchor: str, home: str, now: float | None = None) -> int:
    """The number kept with a "No" for that person and home, 0 for none."""
    got = load(now).nos.get(_no_key(anchor, home))
    return got[1] if got else 0


# --- what the agent reads instead -----------------------------------------------------------------------------

def held_text(who: str) -> str:
    return f"held back, from {who}"


def blank(post: Post, h: Held) -> Post:
    """The post as the addressed agent reads it while it is held: who sent it, no text, no files, nothing else."""
    text = held_text(h.who)
    raw = {"id": post.id, "channel_id": post.channel_id, "root_id": post.root_id, "user_id": post.user_id,
           "create_at": post.create_at, "message": text, "held_back": True}
    return Post(id=post.id, channel_id=post.channel_id, root_id=post.root_id, user_id=post.user_id,
                create_at=post.create_at, edit_at=post.edit_at, message=text, raw=MappingProxyType(raw))


def shown(posts: Sequence[Post], agent: str) -> list[Post]:
    """`posts` as `agent` may read them: every one held from it blanked (RT-6.63 step 5)."""
    if not agent or not posts:
        return list(posts)
    held = {p: h for p, h in held_for(agent).items() if not h.released}
    return [blank(p, held[p.id]) if p.id in held else p for p in posts]


def shown_raw(items: Iterable[Mapping[str, Any]], agent: str) -> list[dict[str, Any]]:
    """Raw posts (JSON) as `agent` may read them, for the `raw` read paths."""
    held = {p: h for p, h in held_for(agent).items() if not h.released} if agent else {}
    out = []
    for item in items:
        h = held.get(str(item.get("id", "")))
        out.append(dict(item) if h is None else {k: item.get(k) for k in ("id", "channel_id", "root_id", "user_id",
                                                                           "create_at")}
                   | {"message": held_text(h.who), "held_back": True})
    return out
