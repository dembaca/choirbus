"""A person's answer to an agent's ask from the console (RT-6.43 step 14, RT-6.11 step 8,
#285; the ADR-015 addition of 2026-12-05 "answering an ask from the console").

The browser posts ``{"ask":"n1:<home>:<n>","choice":"go|no|A|B|C|D","card":"<sha256>"}`` to
``POST /v1/asks/answer``; the server publishes ``{"v":1,"kind":"answer","ask":<n>,
"choice":…,"card":…,"name":…}`` on ``<bus>.ans.<home>.<anchor>`` with the person's own NATS
credential. For a classed ask (card v3) of an agent on 0.125.0 or later the page may add
``proof``, the base64url of a signed approval's envelope that the page made (RT-6.56, ADR-022
point 4); the server checks its form and bound only and passes it on: whether it approves is the
asking host's check, never the console's. The anchor comes from the login's own record, never from the browser; the body's
``name`` is display only (the asking MCP server checks its form and drops it).

Pure here: the request's decoder, which choices an ask offers, the body (checked with the MCP
server's own decoder before it goes out), the login's age (for the trust right's window alone
since 0.127.0: an answer asks for no fresh login, #1167), and the bounds: six answers a
minute per person, one per ten seconds per person and ask, and a repeat within a minute
answered from the first result without a second publish. The fleet finds the ask, the reader
publishes, the app wires the route.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Protocol

from choirbus import ids, natsbus
from choirbus.natsbus import ANSWER_CHOICES, card_text

REQUEST_MAX = 512             # bytes of the browser's body without a proof
# A proof's characters: what fits the published body's raised bound (natsbus.ANSWER_PROOF_MAX) with
# the other keys at their largest (an 18-digit ask, the hash, a name of 64 four-byte characters).
PROOF_CHARS_MAX = natsbus.ANSWER_PROOF_MAX - 512
REQUEST_PROOF_MAX = REQUEST_MAX + PROOF_CHARS_MAX   # bytes of the browser's body with one
LOGIN_FRESH_SEC = 600.0       # sending keys: the login (Keycloak's auth_time) at most 10 min old
LOGIN_SKEW_SEC = 60.0         # an auth_time may lie this far ahead of the server's clock
PER_MINUTE = 6                # answers a person publishes within RATE_WINDOW_SEC
RATE_WINDOW_SEC = 60.0
PER_ASK_SEC = 10.0            # one answer per person and ask this often
REPEAT_SEC = 60.0             # the same person, ask and choice: the first result, no publish
PEOPLE_MAX = 1024             # people whose times are kept (a flood clears, never grows)
REPEATS_MAX = 4096            # remembered results
CONFIRM_WAIT_SEC = 5.0        # how long the route waits for the ask record to show the answer
# The first release whose MCP server reads a console answer (#598): an older agent has no
# consumer filter on <bus>.ans, so an answer to it would be lost without a word.
ANSWER_RELEASE = (0, 111, 0)
# The first release whose MCP server takes a console answer over the v2 hash of a full card (#667).
FULL_CARD_RELEASE = (0, 113, 0)
# The first release whose MCP server takes a signed verdict to a permission prompt (#1380): the
# page offers its buttons to no older one.
VERDICT_RELEASE = (0, 132, 0)
# The first release whose host keeps its open asks at a clean bye and reads answers to them back after
# its session ended (#1547, RT-6.65): the console keeps such an agent's last ask record, and takes
# answers to it, until each ask is 24 h old, as long as the login's own record grants an `answer_grace`.
AWAY_RELEASE = (0, 134, 0)
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_CARD_HASH = re.compile(r"[0-9a-f]{64}")
_KEYS = {"ask", "choice", "card"}
_B64U = re.compile(r"[A-Za-z0-9_-]+")
_LETTERS = ("A", "B", "C", "D")
# The first release whose MCP server sets a class on an ask and writes it in the card v3 (ADR-021):
# an older agent's ask has none, so there is nothing to wait for (#1767).
CLASS_RELEASE = (0, 125, 0)


class BadRequest(ValueError):
    """The browser's body is not an answer request; the text names the rule, never the body."""


class TooBig(BadRequest):
    """The browser's body is over its bound (512 bytes without a proof): a 413."""


class Bounded(Protocol):
    """What the bounds tell one answer apart by (an ask's Request, a verdicts.Request)."""

    @property
    def ask(self) -> str: ...
    @property
    def choice(self) -> str: ...
    @property
    def signed(self) -> str: ...


@dataclass(frozen=True)
class Request:
    ask: str       # n1:<home>:<n>
    home: str
    seq: int
    choice: str    # one of ANSWER_CHOICES
    card: str      # the SHA-256 the browser showed
    proof: str = ""   # base64url of a signed approval's envelope (RT-6.56), "" for none

    @property
    def signed(self) -> str:
        """What tells this answer's proof apart in the bounds: "" for none, else a digest of it, so a
        new signed approval (the host dropped the first one, or the first try went unsigned) is a new
        answer, not a repeat of the first try's result (the read of #1115)."""
        return hashlib.sha256(self.proof.encode("ascii")).hexdigest()[:32] if self.proof else ""


def decode_request(raw: bytes) -> Request:
    """Strict: a JSON object of exactly ``ask``, ``choice`` and ``card``, at most REQUEST_MAX
    bytes, the ask an ask over NATS (``n1:<home>:<n>``: a Mattermost ask is answered in the
    chat), the choice one of ANSWER_CHOICES, the card 64 lower-case hex characters; or those
    three and ``proof``, base64url of 1 to PROOF_CHARS_MAX characters, in at most
    REQUEST_PROOF_MAX bytes."""
    if len(raw) > REQUEST_PROOF_MAX:
        raise TooBig("the answer's body is larger than its bound")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (UnicodeDecodeError, ValueError):
        raise BadRequest("the body is no JSON object") from None
    if len(raw) > REQUEST_MAX and not (isinstance(doc, dict) and "proof" in doc):
        raise TooBig("the answer's body is larger than 512 bytes")
    if not isinstance(doc, dict) or set(doc) not in (_KEYS, _KEYS | {"proof"}):
        raise BadRequest("the body takes exactly ask, choice and card, and maybe proof")
    proof = _proof(doc)
    ask, choice, card = doc["ask"], doc["choice"], doc["card"]
    m = ids.NATS_POST.fullmatch(ask) if isinstance(ask, str) else None
    if m is None:
        raise BadRequest("ask: an ask over NATS, n1:<home>:<n>")
    if not isinstance(choice, str) or choice not in ANSWER_CHOICES:
        raise BadRequest("choice: one of go, no, A, B, C, D")
    if not isinstance(card, str) or not _CARD_HASH.fullmatch(card):
        raise BadRequest("card: the SHA-256 of the ask's card, 64 lower-case hex")
    return Request(ask=ask, home=m["channel"], seq=int(m["seq"]), choice=choice, card=card,
                   proof=proof)


def _proof(doc: dict[str, Any]) -> str:
    """The request's ``proof``, "" for none."""
    proof = doc.get("proof")
    if proof is None:
        return ""   # a body without one was held to REQUEST_MAX already
    if not isinstance(proof, str) or len(proof) > PROOF_CHARS_MAX or not _B64U.fullmatch(proof):
        raise BadRequest("proof: base64url of a signed approval's envelope, within its bound")
    return proof


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a duplicate key")
        out[key] = value
    return out


def choices(answers: tuple[str, ...]) -> tuple[str, ...]:
    """The choices an ask offers (docs/protocol.md): go and no for no answers or two, A to
    the last letter for three or four."""
    if len(answers) in (3, 4):
        return _LETTERS[:len(answers)]
    return ("go", "no") if len(answers) in (0, 2) else ()


def chosen_text(answers: tuple[str, ...], choice: str) -> str:
    """The answer a choice stands for, as the ask record's ``chosen`` names it once the agent
    took it; "" for an ask without answers (its record shows only ``answered``)."""
    if len(answers) == 2:
        return answers[0] if choice == "go" else answers[1]
    if len(answers) in (3, 4):
        return answers[_LETTERS.index(choice)]
    return ""


def release_answers(version: str) -> bool:
    """Whether an agent's stated release reads console answers (ANSWER_RELEASE or later);
    False for none or an unreadable one."""
    m = _VERSION.fullmatch(version or "")
    return m is not None and tuple(int(x) for x in m.groups()) >= ANSWER_RELEASE


def release_full_cards(version: str) -> bool:
    """Whether an agent's stated release takes the v2 card hash (FULL_CARD_RELEASE or later);
    False for none or an unreadable one."""
    m = _VERSION.fullmatch(version or "")
    return m is not None and tuple(int(x) for x in m.groups()) >= FULL_CARD_RELEASE


def release_classes(version: str) -> bool:
    """Whether an agent's stated release classes its asks (CLASS_RELEASE or later); False for none
    or an unreadable one."""
    m = _VERSION.fullmatch(version or "")
    return m is not None and tuple(int(x) for x in m.groups()) >= CLASS_RELEASE


def refusal(answers: tuple[str, ...], choice: str) -> bool:
    """Whether `choice` is the plain "no" of a go / no-go ask, which takes no signature in any
    class (ADR-021 point 4): an ask without answers or with exactly go and no-go."""
    return choice == "no" and [a.strip().lower() for a in answers] in ([], ["go", "no-go"])


def release_away(version: str) -> bool:
    """Whether an agent's stated release reads answers back after its session ended (AWAY_RELEASE
    or later); False for none or an unreadable one."""
    m = _VERSION.fullmatch(version or "")
    return m is not None and tuple(int(x) for x in m.groups()) >= AWAY_RELEASE


def free_text(ask: natsbus.OpenAsk) -> bool:
    """A question without answers of its own: its answer is free text, which no host reads back
    after its session ended yet (#1558), so the console takes none for an ended agent (#1547)."""
    return ask.kind == "question" and not ask.answers


def release_verdicts(version: str) -> bool:
    """Whether an agent's stated release takes a signed verdict (VERDICT_RELEASE or later);
    False for none or an unreadable one."""
    m = _VERSION.fullmatch(version or "")
    return m is not None and tuple(int(x) for x in m.groups()) >= VERDICT_RELEASE


def card_sha256(ask: natsbus.OpenAsk, whole: natsbus.OpenAsk | None) -> str:
    """The card hash a console answer carries (RT-6.11 step 8): the record's v1 hash without a
    full card, the v2 hash of a full card, the v3 hash of a classed ask's card (RT-6.56 step 3:
    the hash a signed approval binds as well)."""
    if whole is None:
        return natsbus.ask_card_sha256(ask)
    return natsbus.ask_card_sha256_v3(whole) if whole.cls else natsbus.ask_card_sha256_v2(whole)


def display_name(display: str, username: str) -> str:
    """The body's ``name``: the person's display name as one line the MCP server's decoder
    takes, else the username, else "operator". Display only: no agent trusts it."""
    for text in (display, username):
        line = card_text(text, natsbus.ANSWER_NAME_MAX) or ""
        if line and _encodes(line):
            return line
    return "operator"


def _encodes(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def body(req: Request, name: str) -> bytes:
    """The published body, decoded with the MCP server's own strict decoder before it goes out
    (``natsbus.decode_console_answer``): what an agent would drop is never sent."""
    doc: dict[str, Any] = {"v": 1, "kind": "answer", "ask": req.seq, "choice": req.choice,
                           "card": req.card, "name": name}
    if req.proof:
        doc["proof"] = req.proof   # only for a target answer_check let take one (RT-6.56)
    out = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    natsbus.decode_console_answer(out)
    return out


def login_fresh(auth_time: float, now: float | None = None) -> bool:
    """The person signed in at Keycloak at most LOGIN_FRESH_SEC ago (the token's
    ``auth_time``, which a refresh keeps); 0, a missing one, is never fresh."""
    at = time.time() if now is None else now
    return auth_time > 0 and -LOGIN_SKEW_SEC <= at - auth_time <= LOGIN_FRESH_SEC


def login_fresh_sec(auth_time: float, now: float | None = None) -> int:
    """The whole seconds left until the login is no longer fresh enough to send keys
    (login_fresh, the trust right's window, RT-6.52 step 10a), 0 when it is not fresh now.
    `/v1/me` hands it to the page, whose box "Your Passkeys" asks for a fresh login once it
    runs out: a hint the browser counts down. Answering an ask needs no fresh login since
    0.127.0 (#1167)."""
    at = time.time() if now is None else now
    if not login_fresh(auth_time, at):
        return 0
    return int(min(LOGIN_FRESH_SEC, auth_time + LOGIN_FRESH_SEC - at))


@dataclass(frozen=True)
class Result:
    status: int
    doc: dict[str, Any]


class Bounds:
    """The answers' bounds, per person (the token's ``sub``, over all of a person's logins):
    PER_MINUTE published in RATE_WINDOW_SEC, one per ask in PER_ASK_SEC, and a repeat (the
    same person, ask and choice) within REPEAT_SEC answered with the first result, its
    publish not made again; a repeat while the first still waits shares its result. An answer with
    a proof counts as its own (Request.signed) for the repeat and the one-per-ask bound: the person
    may sign again after the host dropped a signed approval, within the per-minute bound."""

    def __init__(self) -> None:
        self._times: dict[str, deque[float]] = {}
        self._per_ask: dict[tuple[str, str, str], float] = {}
        self._repeats: dict[tuple[str, str, str, str], tuple[float, asyncio.Future[Result]]] = {}

    def repeat(self, who: str, req: Bounded, now: float | None = None
               ) -> asyncio.Future[Result] | None:
        at = time.monotonic() if now is None else now
        held = self._repeats.get((who, req.ask, req.choice, req.signed))
        if held is None or at - held[0] > REPEAT_SEC or held[1].cancelled():
            return None   # a first try that was cancelled (its client went) is no result
        return held[1]

    def take(self, who: str, req: Bounded, now: float | None = None
             ) -> asyncio.Future[Result] | None:
        """Reserve one publish for `who` on `req`: a future the route settles with its result,
        or None over a bound (nothing is reserved)."""
        at = time.monotonic() if now is None else now
        if who not in self._times and len(self._times) >= PEOPLE_MAX:
            self._times.clear()
            self._per_ask.clear()
        seen = self._times.setdefault(who, deque())
        while seen and at - seen[0] > RATE_WINDOW_SEC:
            seen.popleft()
        last = self._per_ask.get((who, req.ask, req.signed))
        if len(seen) >= PER_MINUTE or (last is not None and at - last < PER_ASK_SEC):
            return None
        seen.append(at)
        self._per_ask[(who, req.ask, req.signed)] = at
        if len(self._repeats) >= REPEATS_MAX:
            self._sweep(at)
        future: asyncio.Future[Result] = asyncio.get_running_loop().create_future()
        self._repeats[(who, req.ask, req.choice, req.signed)] = (at, future)
        return future

    def forget(self, who: str, req: Bounded) -> None:
        """A reservation whose answer was not sent (refused before the publish): the next try
        is no repeat of it. Its rate slot stays taken."""
        self._repeats.pop((who, req.ask, req.choice, req.signed), None)

    def _sweep(self, at: float) -> None:
        for key, (when, _f) in list(self._repeats.items()):
            if at - when > REPEAT_SEC:
                del self._repeats[key]
        if len(self._repeats) >= REPEATS_MAX:
            self._repeats.clear()
        for key2, when2 in list(self._per_ask.items()):
            if at - when2 >= PER_ASK_SEC:
                del self._per_ask[key2]


# --- the answer right a session's own record names (#1341, RT-6.43 step 14) -------------------

def without_right(view: Any, fresh_login: str) -> tuple[str, int, dict[str, Any] | None]:
    """The refusal (state, status, extra) before the publish of a credential whose own record
    names no answer right now: a credential awaiting its renewal (one the fresh-login window cut,
    #1167, or a member's whose right ended with it, #1341) 503 `unavailable`, try again; a
    member's with none at all (`answer_until` 0: no home of her sphere where an agent that is hers
    or trusts her asks, or a login service before 0.131.0) 403 `no_right` with no way to a new
    login: a refusal by NATS comes after the publish (`Console._answer_not_sent`); an operator's
    whose right ended or never came 403 `login_stale` with the fresh login's path (#628)."""
    if view.answer_renewing():
        return "unavailable", 503, None
    if getattr(getattr(view, "reader", None), "member", False):
        return "no_right", 403, None
    return "login_stale", 403, {"login": fresh_login}


def member_answers(view: Any) -> str:
    """`/v1/me`'s `member_answers` (#1341): "yes" while the session's reader holds an answer
    right by its own record (answer_until after now), else "none"."""
    until = getattr(getattr(view, "reader", None), "answer_until", None)
    return "yes" if isinstance(until, int) and until > time.time() else "none"
