"""RT-6.64 as a whole (#1494), beside the walk of test_foreigngate_random, whose host has one signed setting throughout:
here the settings and what they stand on change at random. An unsigned record arrives (either kind), a signed one arrives,
the first passkey is registered, the host restarts, the note cannot be written, the attestation or the carrier is not
read, the carrier delivers all it holds again. After every step a stranger's and a friend's request go through the real
gate and a coordinator's TASK through the real judgement, and each verdict is compared with `Rules`, the rules written
down once more. The invariant: no release and no followed task that a certain "never" or a signed record, or for the
foreign requests the record noted while it was "never", does not cover.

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

from choirbus import (approvallevel, everpinned, follow, foreigngate, foreignhold, foreignunsigned, lease, ownerkeys, signedobj,
                      unsigned, unsignedfollow)
from choirbus.everpinned import NEVER, Standing

SEEDS = range(int(os.environ.get("CB_UNSIGNED_SEEDS", "150")))
STEPS = 24
MUTANT_SEEDS = 60
OPS = ("unsigned setting", "unsigned setting", "unsigned follow", "unsigned follow", "signed setting", "signed follow",
       "first passkey", "restart", "restart", "note unwritable", "attestation", "carrier", "replay")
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
        if signed is not None:
            return self._by_signed(signed)
        if self.signed_known:
            return None, self.unread   # a known signed one not here: never an unsigned one in its place
        return self._after_a_key() if self.key else self._before_any_key()

    def _checked_nobody(self, signed: Rec | None) -> bool:
        """A checked signed "Nobody" counts on through a doubt, while no newer one came (RT-6.63 step 4)."""
        last = self.last_signed
        return self.unread and last is not None and last.gives == "nobody" and signed in (None, last)

    def _by_signed(self, signed: Rec) -> tuple[Rec | None, bool]:
        self.signed_known = True   # noted as it is checked, also before the carrier is read
        if self.unread and signed.gives != "nobody":
            return None, True
        self.last_signed = signed
        return signed, False

    def _after_a_key(self) -> tuple[Rec | None, bool]:
        if self.unread:
            return None, self.noted is not None  # a signed one may have come meanwhile
        return self.noted if self.noted in self.came["setting"] else None, False

    def _before_any_key(self) -> tuple[Rec | None, bool]:
        bare = self.newest("setting", False)
        if self.never():
            return bare, False
        return None, bare is not None or self.noted is not None

    def follow(self) -> Rec | None:
        if self.key:
            return self.newest("follow", True)  # through a lost connection as well (RT-6.54 step 5), as before
        return self.newest("follow", False) if self.never() else None


class Walk:
    def __init__(self, seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rnd, self.rules, self.n = random.Random(seed), Rules(), 0
        self.bus: list[tuple[str, Rec]] = []
        self.readonly = self.lost_word = False
        self.new_host = False  # it noted no unsigned setting before the first passkey: its signed memory starts at AT
        self.ops: list[str] = []
        monkeypatch.setattr(everpinned.os, "access", lambda *a, **k: not self.readonly and REAL_ACCESS(*a, **k))

    # --- what happens to the host -------------------------------------------------------------------------------

    def step(self) -> None:
        self.ops.append(self.rnd.choice(OPS))
        getattr(self, self.ops[-1].replace(" ", "_"))()
        self.rules.doubt = self.readonly or self.lost_word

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
        self.rules.unread, self.rules.last_signed = False, None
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
        self.n_post = getattr(self, "n_post", 0) + 1
        client = Client()
        client.attestation = SimpleNamespace(owner_anchor=w.ALICE, owner_name="alice", home_public=False)
        e = _event(f"hu:{person}", self.n_post)
        text = e.post.message
        verdict = _arrive(client, e)
        return all((verdict in (foreigngate.PASS, foreigngate.DECIDED), not e.gated, not e.held_back, e.post.message == text))

    def followed(self) -> bool:
        self.n_post = getattr(self, "n_post", 0) + 1
        task = _post(self.n_post)
        return bool(asyncio.run(follow.task_marks(_Client([task]), [task], w.AT + 400)))  # type: ignore[arg-type]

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
        rec, seen = self.rules.follow(), self.followed()
        return [] if seen is (rec is not None and rec.gives) else [f"the TASK followed={seen} with {rec}"]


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
