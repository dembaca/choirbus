"""The ask state record (#1295, RT-6.52 step 8): whether each open ask of an agent is still open
by its own count, on `<presence>.askstate.<home>.<name>`, for the other agents of its channels.

On a host that pins keys an unsigned 👍 approves nothing and the asking session holds its ask
open (#1293); the other sessions, the 👑's too, read this record to do the same. It carries only
the state: the ask's post id, its kind, whether its asker counted an answer, whether its card was
cut and whether a plain 👎 refuses it. No title, no card and no answers: the ask record
(`<presence>.ask.…`) carries those for the console, which hands the card only to the asked human
and the asker's trusted people; this record goes to every agent of the channel, guests too.

Pure functions; `natsbus.NatsBus.publish_asks` sends it beside the ask record."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, cast

STATE_MAX = 20  # asks in one record, as the ask record's ASK_MAX
STATE_VALID_SEC = 1800  # `exp` - `iat`, as the ask record's
STATE_RECORD_MAX = 4096  # the PRESENCE stream's max_msg_size; STATE_MAX asks of the longest ids fit
KINDS = ("approval", "question")
_MM_RE = re.compile(r"[a-z0-9]{26}")
_NATS_ID_RE = re.compile(r"n1:([a-z0-9_-]{1,64}):[0-9]{1,18}")
_KEYS = {"v", "asks", "iat", "exp"}
_ASK_KEYS = {"mm", "kind", "answered", "cut", "plain_no"}


class StateError(ValueError):
    """A record that is not an ask state record; dropped whole, nothing of it is used."""


@dataclass(frozen=True)
class AskState:
    mm: str  # the ask's post id: a Mattermost id, or n1:<home>:<n> of the record's own home
    kind: str  # approval or question
    answered: bool  # its asker's server counted an answer (a signed one, a refusal, a word)
    cut: bool  # its card was cut in the ask record: no console answer counts for it
    plain_no: bool  # a plain 👎 refuses it: no answers of its own, or exactly go / no-go


def plain_no(answers: tuple[str, ...] | list[str]) -> bool:
    """Whether a plain 👎 refuses an ask with these answers (ADR-021 point 4): none, or exactly
    go / no-go; on one with other alternatives 👎 picks the second."""
    return not answers or [a.strip().lower() for a in answers] == ["go", "no-go"]


def encode(states: list[AskState], iat: int) -> bytes:
    body = {"v": 1, "asks": [{"mm": s.mm, "kind": s.kind, "answered": s.answered, "cut": s.cut,
                              "plain_no": s.plain_no} for s in states[:STATE_MAX]],
            "iat": iat, "exp": iat + STATE_VALID_SEC}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def _check(ok: bool, what: str) -> None:
    if not ok:
        raise StateError(what)


def _int(v: object, what: str) -> int:
    _check(type(v) is int and v >= 0, f"state {what}")  # type(): a bool is no number here
    return cast(int, v)


def id_ok(mm: object, home: str) -> bool:
    """A Mattermost id, or a NATS post id of the record's own home (as the ask record's, #380)."""
    if not isinstance(mm, str):
        return False
    nats = _NATS_ID_RE.fullmatch(mm)
    return bool(_MM_RE.fullmatch(mm)) or (nats is not None and nats.group(1) == home)


def _one(a: Any, home: str, seen: set[str]) -> AskState:
    """One ask: exactly its five keys, an id of this home not named before, booleans as such."""
    _check(isinstance(a, dict) and set(a) == _ASK_KEYS, "state keys")
    _check(id_ok(a["mm"], home) and a["mm"] not in seen, "state ask")
    _check(a["kind"] in KINDS, "state kind")
    _check(all(type(a[k]) is bool for k in ("answered", "cut", "plain_no")), "state flags")
    return AskState(a["mm"], a["kind"], a["answered"], a["cut"], a["plain_no"])


def _parse(data: bytes) -> dict[str, Any]:
    """The record's outer shape: small, json, exactly its four keys, version 1."""
    _check(len(data) <= STATE_RECORD_MAX, "state record too big")
    try:
        obj: Any = json.loads(data)
    except ValueError as exc:
        raise StateError("state record is no json") from exc
    _check(isinstance(obj, dict) and set(obj) == _KEYS, "state record keys")
    _check(type(obj["v"]) is int and obj["v"] == 1, "state record version")
    return obj  # type: ignore[no-any-return]


def decode(data: bytes, home: str) -> tuple[list[AskState], int, int]:
    """Strict, as the other records: unknown, missing or repeated keys, an id off the form or of
    another home, a kind off KINDS, a flag that is no boolean, more than STATE_MAX asks or a
    validity over STATE_VALID_SEC raise StateError. Returns (asks, iat, exp)."""
    obj = _parse(data)
    raw = obj["asks"]
    _check(isinstance(raw, list) and len(raw) <= STATE_MAX, "state list")
    iat, exp = _int(obj["iat"], "iat"), _int(obj["exp"], "exp")
    _check(iat < exp <= iat + STATE_VALID_SEC, "state validity")
    out: list[AskState] = []
    for a in raw:
        out.append(_one(a, home, {x.mm for x in out}))
    return out, iat, exp
