"""Follow (RT-6.54 in docs/arc42/06-runtime-view.md; ADR-030 point 3 and its amendments).

A person decides per home of another person whether their agents there follow its crown: a
`follow` record (signedobj.py), signed in the console with their own passkey, carried on the
trust carrier of that home (RT-6.52 step 10a) and judged here, by this host's server, against
the key its owner pinned (`choirbus-trust init`). A host without a pin follows nobody, and no
record the console, the login service or anyone but the pinned owner made counts.

What it grants: a `TASK` of the home's crown holder, another person's agent, is a task in the
follower's name, as a peer's would be. Never an approval: effects still go to the agent's own
humans (RT-6.26 step 7).

Nothing is written: the server reads the carrier from its start at every start (RT-6.52 step
10a) and keeps, per home, the newest record by `iat` that verifies; an older one never replaces
it, and nothing counts before the carrier has caught up, so an old wide record is never in force
for the moment before the narrower one that followed it arrives. One that names nobody ends the
follow. Each use judges the kept record again against the pins as they are then: a key removed
since, a pin that ended, a removal at the terminal or a host no longer pinned ends it.
"""

from __future__ import annotations

import logging
import re
import socket
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import gate, hostjoin, lease, pinning, trust, workspace_project
from .ids import NATS_POST
from .model import Post
from .signedobj import SignedObjectError

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

TASK = "TASK"
HOMES_MAX = 64       # homes a record is kept for; the one with the oldest record goes first
JUDGED_MAX = 5_000   # task roots judged once (step 5); the oldest go first
REPO_URL_MAX = 2048  # a remote longer than this matches no expression


@dataclass(frozen=True)
class Record:
    """A follow record that verified against this host's pins."""

    signer: str               # the owner's anchor
    by: str                   # the owner's name as the pin has it
    home: str
    persons: frozenset[str]   # anchors whose crown is followed
    any_owner: bool           # the home's owner, whoever it is (sandboxed agents only)
    sandboxed: bool
    repo: str
    hosts: frozenset[str]
    iat: int
    until: int
    digest: str

    @property
    def ended(self) -> bool:
        """It names nobody: the person's end of the follow."""
        return not self.persons and not self.any_owner

    @property
    def id(self) -> str:
        return f"follow-{self.digest[:16]}"


_kept: dict[str, pinning.Checked] = {}  # home -> the newest envelope that verified when it came
_caught_up = False
_judged: dict[str, tuple[str, str]] = {}  # TASK root id -> (record id, by), ('', '') none
_noted: set[tuple[str, ...]] = set()


def reset() -> None:
    """Forget everything (tests, and a server that starts anew reads the carrier again)."""
    global _caught_up
    _kept.clear()
    _judged.clear()
    _noted.clear()
    _caught_up = False


def _note(key: tuple[str, ...], msg: str, *args: object) -> None:
    if key not in _noted:
        _noted.add(key)
        log.info(msg, *args)


def _record(c: pinning.Checked, state: trust.State, now: int) -> Record:
    """The envelope judged against the pins as they are now (pinning.follow), or a SignedObjectError."""
    obj = pinning.follow(c, pinning.Host(state, now))
    pin = next(p for p in state.pins if p.anchor == obj["signer"])
    return Record(obj["signer"], pin.name, obj["home"], frozenset(obj["persons"]), obj["owner"] == "any",
                  obj["sandboxed"] == "yes", obj["repo"], frozenset(h.lower() for h in obj["hosts"]),
                  obj["iat"], min(obj["until"], int(pin.until)), c.digest)


def delivered(pending: int) -> None:
    """A delivery of the trust consumer with JetStream's count of what it still has to deliver:
    at zero the carrier has caught up, and the kept records count from then on."""
    global _caught_up
    if pending == 0:
        _caught_up = True


def offer(raw: bytes, now: float | None = None) -> bool:
    """An envelope from the carrier. True when it is a follow record, kept or not: such a one
    is never for the trust inbox. It is kept when it verifies against the pins now and is newer
    by `iat` than the one held for its home; a record signed before its key was pinned here
    counts only after this server's next start."""
    try:
        c = pinning.parse_envelope(raw)
    except SignedObjectError:
        return False  # no envelope at all: the inbox's to drop
    if c.kind != "follow":
        return False
    home = c.obj["home"]
    try:
        rec = _record(c, trust.load(), int(time.time() if now is None else now))
    except SignedObjectError as exc:
        _note(("refused", c.digest), "follow: a record for ~%s refused: %s", home, exc)
        return True
    held = _kept.get(home)
    if held is not None and held.obj["iat"] >= rec.iat:
        return True  # the same again, or an older one replayed: the newer one stays
    _kept[home] = c
    while len(_kept) > HOMES_MAX:
        _kept.pop(min(_kept, key=lambda h: _kept[h].obj["iat"]))
    log.info("follow: a record for ~%s kept (%s, until %d)", home,
             "ends the follow" if rec.ended else "follows", rec.until)
    return True


def current(home: str, now: float | None = None) -> tuple[Record | None, str]:
    """The follow record of this host's owner for `home` as it counts now, or why none does."""
    now = time.time() if now is None else now
    state = trust.load()
    if not state.pinned:
        return None, "this host has no pinned key: `choirbus-trust init` in your own shell (it follows nobody)"
    if state.problem:
        return None, f"the pins cannot be used ({state.problem})"
    if not _caught_up:
        return None, "the trust carrier has not been read to its end yet"
    c = _kept.get(home)
    if c is None:
        return None, f"no follow record of this host's owner for ~{home}"
    try:
        rec = _record(c, state, int(now))
    except SignedObjectError as exc:
        return None, f"the follow record for ~{home} no longer verifies ({exc})"
    if rec.ended:
        return None, f"the follow of ~{home} was ended"
    if rec.until <= now:
        return None, f"the follow record for ~{home} has run out"
    return rec, ""


def host_name() -> str:
    return socket.gethostname().lower()


def mismatch(rec: Record, holder_anchor: str) -> str:
    """Why the record does not cover this session and this holder, '' when it does. A missing
    fact is the safe value: an unknown owner of the crown, a server that cannot say it is
    sandboxed, a workspace without a remote or an expression that does not compile match nothing."""
    if not rec.any_owner and (not holder_anchor or holder_anchor not in rec.persons):
        return "the crown's owner is none of the persons the record names"
    if rec.any_owner and not holder_anchor:
        return "the crown's owner is not known"
    if rec.sandboxed and not hostjoin.sandboxed():
        return "the record is for sandboxed agents, and this session does not run in a sandbox"
    if rec.hosts and host_name() not in rec.hosts:
        return f"this host ({host_name()}) is none of the record's hosts"
    if rec.repo:
        url = workspace_project.remote_url()
        if not url or len(url) > REPO_URL_MAX:
            return "the record names a repo, and this workspace has no git remote to match"
        try:
            if re.search(rec.repo, url) is None:
                return "this workspace's git remote does not match the record's repo expression"
        except (re.error, RecursionError, OverflowError):
            return "the record's repo expression does not compile here"
    return ""


async def _home(client: ChatPort) -> tuple[str, str]:
    home_id = await client.work_channel_id()
    return home_id, (await client.get_channel(home_id)).name or ""


def _holder() -> tuple[str, str, str]:
    """(the home's crown holder, its owner's anchor, why not) when the holder is another
    person's agent that holds the crown now (RT-6.53 step 2); a peer needs no follow."""
    state = lease.nats_state()
    view = state.view
    if state.kind != "ok" or view is None:
        return "", "", f"the crown over NATS is not known ({state.why or state.kind})"
    if view.awaited:
        return "", "", f"the crown is being handed to {view.awaited}: not taken yet"
    if not view.holder:
        return "", "", "the crown is not held"
    if view.holder_is != lease.HOLDER_FOREIGN:
        return "", "", "the crown's holder is no other person's agent: nothing to follow"
    return view.holder, view.holder_anchor, ""


async def _in_task(client: ChatPort, post: Post, home_id: str, holder: str, now: float) -> bool:
    """A TASK root, or a reply in the thread of a TASK root in the home that is a task: by a
    trusted human or a peer (RT-6.14 step 3), or a followed one of this holder."""
    if not post.root_id:
        return post.kind == TASK
    if _judged.get(post.root_id, ("", ""))[0]:
        return True
    root = next((q for q in (await client.thread(post.root_id)).posts if q.id == post.root_id), None)
    if root is None or root.root_id or root.kind != TASK or root.channel_id != home_id or root.delete_at:
        return False
    if root.user_id == holder:
        return bool((await judge(client, [root], now)).get(root.id))
    return (await gate.author_classes(client, [root]))[0] in (gate.TRUSTED, gate.AGENT)


async def _judge(client: ChatPort, posts: Sequence[Post], now: float) -> dict[str, tuple[str, str]]:
    holder, anchor, why = _holder()
    if why:
        return {}
    home_id, home = await _home(client)
    rec, why = current(home, now)
    if rec is None:
        return {}
    if why := mismatch(rec, anchor):
        _note(("mismatch", rec.digest, why), "follow %s for ~%s does not count here: %s", rec.id, home, why)
        return {}
    out: dict[str, tuple[str, str]] = {}
    for p in posts:
        if (NATS_POST.fullmatch(p.id) and p.user_id == holder and p.channel_id == home_id and not p.type
                and not p.from_webhook and not p.delete_at
                and rec.iat * 1000 <= p.create_at < rec.until * 1000
                and await _in_task(client, p, home_id, holder, now)):
            out[p.id] = (rec.id, rec.by)
    return out


async def judge(client: ChatPort, posts: Sequence[Post], now: float | None = None) -> dict[str, tuple[str, str]]:
    """Step 4, when the events arrive: of these posts, the ones by the home's crown holder,
    another person's agent, that this host's follow record covers now, each with (record id, the
    follower's name). A TASK root is judged once and kept so (step 5). Never raises: unsure, no
    marker, and the post stays a request."""
    if not posts:
        return {}
    try:
        out = await _judge(client, posts, time.time() if now is None else now)
    except Exception as exc:  # noqa: BLE001 — unsure: no marker
        log.info("follow: events not judged: %s", exc)
        return {}
    for p in posts:
        if not p.root_id and p.kind == TASK:
            _judged.setdefault(p.id, out.get(p.id, ("", "")))
    while len(_judged) > JUDGED_MAX:
        _judged.pop(next(iter(_judged)))
    return out


async def task_marks(client: ChatPort, posts: Sequence[Post], now: float | None = None) -> dict[str, tuple[str, str]]:
    """Step 5: the home's TASK roots that are followed tasks, each with (record id, the
    follower's name). Each is judged once, at first sight, and kept so: a follow that ends later
    takes no task back, and one made later reaches nothing older than itself."""
    roots = [p for p in posts if not p.root_id and p.kind == TASK]
    new = [p for p in roots if p.id not in _judged]
    if new:
        await judge(client, new, now)
    return {p.id: _judged[p.id] for p in roots if _judged.get(p.id, ("", ""))[0]}


async def info(client: ChatPort, now: float | None = None) -> Mapping[str, Any]:
    """bus_info's `follow` (step 6): the record for this session's home with what it names and
    whether it counts for this session now; only `why` when none holds."""
    _home_id, home = await _home(client)
    rec, why = current(home, now)
    if rec is None:
        return {"why": why}
    out: dict[str, Any] = {
        "home": home, "by": rec.by, "record": rec.id,
        "whose_crown": "the home's owner, whoever it is" if rec.any_owner else sorted(rec.persons),
        "sandboxed_only": rec.sandboxed, "until": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(rec.until)),
        **({"repo": rec.repo} if rec.repo else {}), **({"hosts": sorted(rec.hosts)} if rec.hosts else {}),
    }
    holder, anchor, why = _holder()
    why = why or mismatch(rec, anchor)
    return out | {"counts": not why} | ({"holder": holder} if holder and not why else {}) | ({"why": why} if why else {})
