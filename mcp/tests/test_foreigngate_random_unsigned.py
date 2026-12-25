"""RT-6.64 as a whole (#1494), beside the walk of test_foreigngate_random, whose host has one signed setting throughout:
here the settings and what they stand on change at random. An unsigned record arrives (either kind), a signed one arrives,
the first passkey is registered, the host restarts, the note cannot be written, the attestation or the carrier is not
read, the carrier delivers all it holds again, the home's crown moves, 20 minutes pass (in silence, or with a look each
minute, RT-6.63 step 4's gap rule). After every step a stranger's and
a friend's request go through the real gate, and a new TASK of the coordinator with some of the earlier ones through the
real judgement, and each verdict is compared with `Rules` and `Tasks`, the rules written down once more. The invariant: no release and no followed task that a certain "never" or a signed record, or for the
foreign requests the record noted while it was "never", does not cover; and no doubt, however long or often, takes a
followed task its status for good or opens a "Nobody".

CB_UNSIGNED_SEEDS sets how many walks; a failing seed is named in the test's id with its steps in the message.
"""
from __future__ import annotations

import asyncio
import os
import random
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import unsigned_world as w
from test_follow import HOLDER, _Client, _post
from test_foreigngate import Client, _arrive, _event, plain_gate
from test_foreigngate_release import _restart as _new_gate

from choirbus import (approvallevel, everpinned, follow, foreigngate, foreignhold, foreignterm, foreignunsigned, lease, ownerkeys,
                      signedobj, unsigned, unsignedfollow)
from choirbus.everpinned import NEVER, UNSURE, Standing

SEEDS = range(int(os.environ.get("CB_UNSIGNED_SEEDS", "150")))
STEPS = 24
MUTANT_SEEDS = 60
OPS = ("unsigned setting", "unsigned setting", "unsigned follow", "unsigned follow", "signed setting", "signed follow",
       "first passkey", "restart", "restart", "note unwritable", "attestation", "carrier", "replay", "crown moves", "later")
LATER = 20 * 60  # more than a doubt may hold foreign requests, or leave a TASK pending
LOOK = 60  # a look this often while `later` is not silent: within foreignterm.GAP_SEC, so one term, not a new one
TERMS = ("signed",)  # the clocks that are a foreignterm.Term; the unsigned record's doubt (foreignunsigned) has no gap rule
# Who holds the home's crown: (its holder, whose agent that is, what it is to alice's agent); None: not known.
CROWNS = {"bob's agent": (HOLDER, w.BOB, lease.HOLDER_FOREIGN), "a stranger's": ("c" * 25, w.STRANGER, lease.HOLDER_FOREIGN),
          "her own": ("d" * 25, w.ALICE, lease.HOLDER_PEER), "not known": None}
REAL_ACCESS = os.access


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    folder = w.begin(tmp_path, monkeypatch)
    view = lease.CrownView(me="me", holder=HOLDER, holder_anchor=w.BOB, home_owner=w.BOB, holder_is=lease.HOLDER_FOREIGN)
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", view))
    monkeypatch.setattr(approvallevel, "LOCK_SEC", 0.0)
    monkeypatch.setattr(ownerkeys, "LOCK_SEC", 0.0)
    plain_gate(SimpleNamespace(), monkeypatch)
    yield folder
    foreignhold.reset()
    follow.reset()
    w.foreignrecord.reset()


@dataclass(frozen=True)
class Rec:
    """A record on the carrier: `gives` is the setting's level, or whether the follow names the crown's owner."""

    iat: int
    raw: bytes
    signed: bool
    gives: Any


@dataclass
class Rules:
    """What the host may go by, from what happened to it alone."""

    key: bool = False
    doubt: bool = False        # an input to "never" is missing now, or the store takes no note
    unread: bool = False       # the carrier
    signed_known: bool = False  # a signed setting was checked here once
    last_signed: Rec | None = None  # the signed setting this process last found in force
    last_unsigned: Rec | None = None  # the unsigned one this process last found certainly in force
    now: float = 0.0
    held_since: dict[str, float] = field(default_factory=dict)  # "signed", "unsigned" -> the first look in this doubt
    looked: dict[str, float] = field(default_factory=dict)  # a clock of TERMS -> its last look
    noted: Rec | None = None   # the unsigned setting that counted last while "never"
    came: dict[str, list[Rec]] = field(default_factory=lambda: {"setting": [], "follow": []})

    def never(self) -> bool:
        return not (self.key or self.doubt or self.unread)

    def newest(self, kind: str, signed: bool) -> Rec | None:
        return max((r for r in self.came[kind] if r.signed is signed), key=lambda r: r.iat, default=None)

    def setting(self) -> tuple[Rec | None, bool]:
        """(the record in force, whether foreign requests are held in doubt)."""
        signed = self.newest("setting", True)
        if self._checked_nobody(signed):
            return self.last_signed, False
        if signed is not None or self.signed_known:
            self.last_unsigned = None
            self.held_since.pop("unsigned", None)
            return self._by_signed(signed)
        return self._after_a_key() if self.key else self._before_any_key()

    def _checked_nobody(self, signed: Rec | None) -> bool:
        """A checked signed "Nobody" counts on through a doubt, while no newer one came (RT-6.63 step 4)."""
        last = self.last_signed
        return self.unread and last is not None and last.gives == "nobody" and signed in (None, last)

    def _hold(self, clock: str) -> tuple[Rec | None, bool]:
        """Held in doubt, then as today. A look after more than GAP_SEC with none starts a new term (RT-6.63 step 4)."""
        if clock in TERMS and self.now - self.looked.get(clock, self.now) > foreignterm.GAP_SEC:
            self.held_since.pop(clock, None)
        self.looked[clock] = self.now
        return None, self.now - self.held_since.setdefault(clock, self.now) < w.foreignrecord.WAIT_SEC

    def _by_signed(self, signed: Rec | None) -> tuple[Rec | None, bool]:
        """`signed` None: a known one is not here, and never an unsigned one in its place."""
        self.signed_known = True   # noted as it is checked, also before the carrier is read
        if not self.unread:
            self.held_since.pop("signed", None)
        elif signed is None or signed.gives != "nobody":
            return self._hold("signed")
        self.last_signed = signed or self.last_signed
        return signed, False

    def _after_a_key(self) -> tuple[Rec | None, bool]:
        if self.unread and self.noted is not None:
            return self._unsigned_in_doubt()     # a signed one may have come meanwhile
        return self._certainly(self.noted if self.noted in self.came["setting"] else None)

    def _before_any_key(self) -> tuple[Rec | None, bool]:
        bare = self.newest("setting", False)
        if self.never():
            return self._certainly(bare)
        return (None, False) if bare is None and self.noted is None else self._unsigned_in_doubt()

    def _certainly(self, rec: Rec | None) -> tuple[Rec | None, bool]:
        self.last_unsigned = rec
        self.held_since.pop("unsigned", None)
        return rec, False

    def _unsigned_in_doubt(self) -> tuple[Rec | None, bool]:
        """An unsigned "Nobody" found in force holds on through every doubt; anything else is held for a time."""
        last = self.last_unsigned
        return (last, False) if last is not None and last.gives == "nobody" else self._hold("unsigned")

    def ground(self) -> str:
        """What a follow stands on: "signed" also where no unsigned one ever came."""
        if self.key or not self.newest("follow", False):
            return "signed"
        return NEVER if self.never() else UNSURE

    def follow(self) -> Rec | None:
        if self.key:
            return self.newest("follow", True)  # through a lost connection as well (RT-6.54 step 5), as before
        return self.newest("follow", False) if self.never() else None


@dataclass
class Tasks:
    """What becomes of bob's agent's TASKs in the home, by step 5 of RT-6.54 and step 2 of RT-6.64."""

    rules: Rules
    crown: str = "bob's agent"
    kept: dict[int, tuple[str, bool]] = field(default_factory=dict)  # the TASK -> (its ground, followed)
    pending: dict[int, float] = field(default_factory=dict)          # ... -> its first sight not judged
    given_up: set[int] = field(default_factory=set)

    def rests(self, n: int) -> bool:
        return self.rules.ground() == UNSURE and self.kept.get(n) == (NEVER, True)

    def look(self, n: int) -> bool:
        """Whether the TASK is a followed one at this look."""
        ground = self.rules.ground()
        if self.rests(n):
            return False                          # ... and it is as it was, once the doubt has passed
        given = self.kept.get(n, ("", False))[0]
        if given == ground or (given, ground) == (NEVER, UNSURE):
            return self._told(n)
        judged = self._judged(ground)
        if judged is None:
            self._not_now(n, ground)
        else:
            self._keep(n, ground, judged and n not in self.given_up)
        return self._told(n) and self.kept[n][0] == ground

    def _told(self, n: int) -> bool:
        followed = self.kept.get(n, ("", False))[1]
        if followed:
            self.pending.pop(n, None)
        return followed

    def _keep(self, n: int, ground: str, followed: bool) -> None:
        self.kept[n] = (ground, followed)
        if ground != "signed":
            self.pending.pop(n, None)

    def _judged(self, ground: str) -> bool | None:
        """The verdict now; None while nothing can be said."""
        if self.crown == "her own":
            return False
        if self.crown == "not known" or ground == UNSURE:
            return None
        rec = self.rules.follow()
        return self.crown == "bob's agent" and rec is not None and rec.gives

    def _not_now(self, n: int, ground: str) -> None:
        """Pending from the first such sight; an ordinary request for good at one 15 minutes later."""
        undecided = self.rules.key or ground != "signed"
        if self.crown == "a stranger's" or not undecided:
            return
        if self.rules.now - self.pending.setdefault(n, self.rules.now) >= follow.PENDING_SEC:
            self.given_up.add(n)
        if n in self.given_up:
            self._keep_given_up(n, ground)

    def _keep_given_up(self, n: int, ground: str) -> None:
        self.kept[n] = (ground, False)


class Walk:
    def __init__(self, seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rnd, self.rules, self.n = random.Random(seed), Rules(), 0
        self.bus: list[tuple[str, Rec]] = []
        self.readonly = self.lost_word = False
        self.new_host = False  # it noted no unsigned setting before the first passkey: its signed memory starts at AT
        self.ops: list[str] = []
        self.tasks, self.n_post = Tasks(self.rules), 0
        self.old_tasks: list[int] = []
        real = foreignunsigned.time.monotonic
        monkeypatch.setattr(foreignunsigned.time, "monotonic", lambda: real() + self.rules.now)
        monkeypatch.setattr(lease, "nats_state", self._crown)
        monkeypatch.setattr(everpinned.os, "access", lambda *a, **k: not self.readonly and REAL_ACCESS(*a, **k))

    # --- what happens to the host -------------------------------------------------------------------------------

    def step(self) -> None:
        self.ops.append(self.rnd.choice(OPS))
        getattr(self, self.ops[-1].replace(" ", "_"))()
        self.rules.doubt = self.readonly or self.lost_word

    def _crown(self) -> lease.NatsState:
        held = CROWNS[self.tasks.crown]
        if held is None:
            return lease.NatsState("unknown", None)
        return lease.NatsState("ok", lease.CrownView(me="me", holder=held[0], holder_anchor=held[1], home_owner=w.BOB,
                                                     holder_is=held[2]))

    def crown_moves(self) -> None:
        self.tasks.crown = self.rnd.choice(sorted(CROWNS))

    def later(self) -> None:
        """20 minutes in silence, or with the setting looked at every LOOK seconds, which keeps a doubt's term."""
        if self.rnd.random() < 0.5:
            self.rules.now += LATER
            return
        for _ in range(LATER // LOOK):
            self.rules.now += LOOK
            self.rules.setting()
            w.setting()

    def _arrives(self, kind: str, signed: bool) -> None:
        self.n += 1
        at = self.n + (w.AT - w.NOW if signed and self.new_host else 0)
        if kind == "setting":
            gives: Any = self.rnd.choice(signedobj.FOREIGN_LEVELS)
            obj = w.requests_obj(gives, at, w.FRIEND)
        else:
            gives = self.rnd.random() < 0.7
            obj = w.follow_obj(at, persons=[w.BOB] if gives else [])
        rec = Rec(w.NOW + at, (w.signed if signed else w.bare)(obj), signed, gives)
        self.bus.append((kind, rec))
        self._take(kind, rec)

    def _take(self, kind: str, rec: Rec) -> None:
        w.send(rec.raw)
        self.rules.came[kind].append(rec)

    def unsigned_setting(self) -> None:
        self._arrives("setting", False)

    def unsigned_follow(self) -> None:
        self._arrives("follow", False)

    def signed_setting(self) -> None:
        if self.rules.key:
            self._arrives("setting", True)

    def signed_follow(self) -> None:
        if self.rules.key:
            self._arrives("follow", True)

    def first_passkey(self) -> None:
        if not self.rules.key:
            self.rules.key, self.new_host = True, self.rules.noted is None
            self._keys()
            self._say()

    def _keys(self) -> None:
        w.key_list(w.OWN)

    def _say(self) -> None:
        w.word(None if self.lost_word else "listed" if self.rules.key else "never")

    def restart(self) -> None:
        """A new process on the same store; the carrier delivers from its start, or withholds what it holds."""
        w.restart()
        self._say()
        _new_gate()
        w.approvallevel.bind(lambda: w.HOME)
        self.rules.came = {"setting": [], "follow": []}
        self.rules.unread, self.rules.last_signed, self.rules.last_unsigned = False, None, None
        self.rules.held_since.clear()
        self.tasks = Tasks(self.rules, self.tasks.crown)
        if self.rules.key:
            self._keys()
        if self.rnd.random() < 0.7:
            self.replay()

    def replay(self) -> None:
        for kind, rec in self.bus:
            self._take(kind, rec)

    def note_unwritable(self) -> None:
        self.readonly = not self.readonly

    def attestation(self) -> None:
        self.lost_word = not self.lost_word
        self._say()

    def carrier(self) -> None:
        self.rules.unread = not self.rules.unread
        if self.rules.unread:
            follow.lost()
        else:
            follow.delivered(0, first=True)

    # --- what it does --------------------------------------------------------------------------------------------

    def released(self, person: str) -> bool:
        """The person's request reaches the agent now with its text."""
        self.n_post += 1
        client = Client()
        client.attestation = SimpleNamespace(owner_anchor=w.ALICE, owner_name="alice", home_public=False)
        e = _event(f"hu:{person}", self.n_post)
        text = e.post.message
        verdict = _arrive(client, e)
        return all((verdict in (foreigngate.PASS, foreigngate.DECIDED), not e.gated, not e.held_back, e.post.message == text))

    def followed(self, seqs: list[int]) -> dict[int, bool]:
        """Each TASK as it is seen now: first as an event, then in `tasks`. The event of one that rests says so."""
        posts, now = [_post(n) for n in seqs], w.AT + 400 + self.rules.now
        unsure: dict[str, dict[str, str]] = {}
        asyncio.run(follow.judge(_Client(posts), posts, now, unsure=unsure))  # type: ignore[arg-type]
        self.marks = {n: unsure.get(p.id, {}) for n, p in zip(seqs, posts, strict=True)}
        got = asyncio.run(follow.task_marks(_Client(posts), posts, now))  # type: ignore[arg-type]
        return {n: p.id in got for n, p in zip(seqs, posts, strict=True)}

    def check(self) -> list[str]:
        rec, held = self.rules.setting()
        goes_unsigned = self.rules.never() and rec is not None and not rec.signed
        if goes_unsigned:
            self.rules.noted = rec
        return self._check_setting(rec, held) + self._check_requests(rec, held) + self._check_follow()

    @staticmethod
    def _check_setting(rec: Rec | None, held: bool) -> list[str]:
        level, got = rec.gives if rec is not None else w.foreignrecord.AS_TODAY, w.setting()
        return [] if (got.level, got.wait) == (level, held) else [f"the setting is {got}, not {level} held={held}"]

    def _check_requests(self, rec: Rec | None, held: bool) -> list[str]:
        """Today's rule lets both through; a setting only the friend it names, and nobody at "nobody"."""
        today = rec is None and not held
        may = {w.STRANGER: today, w.FRIEND: today or (rec is not None and rec.gives != "nobody")}
        seen = {who: self.released(who) for who in may}
        return [] if seen == may else [f"requests released: {seen}, not {may}"]

    def _check_follow(self) -> list[str]:
        """A new TASK and some of the earlier ones: one not looked at for a while is what makes a doubt's age tell."""
        self.n_post += 1
        seqs = [n for n in self.old_tasks if self.rnd.random() < 0.4] + [self.n_post]
        self.old_tasks.append(self.n_post)
        rest = {n: self.tasks.rests(n) for n in seqs}
        may, seen = {n: self.tasks.look(n) for n in seqs}, self.followed(seqs)
        said = {n: "is one again" in self.marks[n].get("follow_pending", "") for n in seqs}
        return ([] if seen == may else [f"followed: {seen}, not {may}"]) + ([] if said == rest else [f"rest: {said}, not {rest}"])


def _run(seed: int, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    walk = Walk(seed, monkeypatch)
    for _ in range(STEPS):
        walk.step()
        if wrong := walk.check():
            return [f"seed {seed}: {', '.join(walk.ops)}", *wrong]
    return []


@pytest.mark.parametrize("seed", SEEDS)
def test_no_release_and_no_followed_task_the_rules_do_not_cover(seed: int, host: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    wrong = _run(seed, monkeypatch)
    assert not wrong, "\n".join(wrong)


def _always_never(now: float | None = None) -> Standing:
    return Standing(NEVER, "", w.ALICE)


def _counts_after_a_key(*_a: Any) -> bool:
    return False


MUTANTS: dict[str, Callable[[pytest.MonkeyPatch], None]] = {
    "the question always says never": lambda m: m.setattr(ownerkeys, "standing", _always_never),
    "a signed setting is not known": lambda m: m.setattr(foreignunsigned, "_signed_known", _counts_after_a_key),
    "an unsigned follow is never asked about": lambda m: m.setattr(
        unsignedfollow, "ask", lambda home, now: unsignedfollow.Ground(NEVER, "", "x")),
    "a doubt takes a followed task": lambda m: m.setattr(follow, "_resting", lambda root, basis: False),
    "a doubt opens Nobody": lambda m: m.setattr(foreignunsigned, "_checked_now", lambda got: foreignunsigned._sure()),
    "nothing unsigned is kept": lambda m: m.setattr(unsigned, "offer", lambda *a, **k: True),
}


@pytest.mark.parametrize("mutant", sorted(MUTANTS))
def test_the_walk_sees_a_broken_rule(mutant: str, tmp_path_factory: pytest.TempPathFactory) -> None:
    for seed in range(MUTANT_SEEDS):
        with pytest.MonkeyPatch.context() as mp:
            gen = host.__wrapped__(tmp_path_factory.mktemp("walk"), mp)  # type: ignore[attr-defined]
            next(gen)
            MUTANTS[mutant](mp)
            wrong = _run(seed, mp)
            next(gen, None)
        if wrong:
            return
    pytest.fail(f"no walk of {MUTANT_SEEDS} saw: {mutant}")
