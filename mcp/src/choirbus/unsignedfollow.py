"""Whether an unsigned follow record ("Accept tasks from") counts (RT-6.64, RT-6.54, #1494): only on a host without a
pin, and only while `ownerkeys.standing` says that no key of the owner ever was. It ends with the first passkey.

`ask` puts the question once per judgement, never on the event loop (it reads files and may wait for a lock); the
Ground it gives goes with that judgement and is never kept. `follow` notes only its `kind` beside a verdict, to see
that the verdict must be judged again. A "yes" given under `never` rests while the answer is `unsure`
(`Basis.doubt`): it does not count then, and holds again when the answer is `never` again.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import ownerkeys, pinning, trust, unsigned
from .everpinned import NEVER, UNSURE, Standing

SIGNED = ""  # the ground's kind where no unsigned record has a say: a pinned host, or none came for the home
SIGNED_CAME = "a signed one came too, and the key list is not read yet"
Ground = Standing
NO_GROUND = Ground(SIGNED, "", "")  # type: ignore[arg-type]


@dataclass(frozen=True)
class Basis:
    """What one judgement of a follow goes by: this host's pins, and what an unsigned record stands on. `doubt`: why it
    is unsure now whether a key ever was, "" while it is not; also on a host whose pins are closed for just that."""

    state: trust.State
    ground: Ground = NO_GROUND
    doubt: str = ""


def basis(home: str | None, now: float) -> Basis:
    """Both, asked now, for this session's `home` (None: it could not be read, a doubt). In a thread: each
    may wait for a memory's lock. Never raises: in doubt nothing counts, and the posts are judged again."""
    try:
        state = trust.load()
    except Exception as exc:  # noqa: BLE001 — in doubt no record counts
        why = f"not looked at ({type(exc).__name__})"
        return Basis(trust.State(True, (), problem=why), doubt=why)
    if state.pinned and not state.problem:
        return Basis(state)
    ground = ask(home, now) if home is not None else Ground(UNSURE, "the session's home could not be read", "")
    return Basis(state, NO_GROUND if state.pinned else ground, ground.why if ground.kind == UNSURE else "")


def ask(home: str, now: float) -> Ground:
    """What an unsigned follow record for `home` stands on now. In a thread."""
    if unsigned.follow_of(home, now) is None:
        return NO_GROUND
    got = ownerkeys.standing(now)
    if got.kind == NEVER and unsigned.has_signed(unsigned.FOLLOW):
        return Ground(UNSURE, SIGNED_CAME, got.owner)
    return got


def record(home: str, now: float, ground: Ground) -> tuple[pinning.Checked | None, str]:
    """The unsigned record that counts for `home`, or why none does."""
    c = unsigned.follow_of(home, now)
    if c is None:
        return None, f"no follow record of this host's owner for ~{home}"
    if ground.kind != NEVER:
        return None, unsigned.why_not(ground)
    if c.obj["signer"] != ground.owner:
        return None, "the unsigned follow record is not of the attested owner"
    return c, ""


def undecided(b: Basis) -> bool:
    """A pinned host, or an unsigned record that may count: a post that could not be judged is judged again."""
    return b.state.pinned or b.ground.kind in (NEVER, UNSURE)
