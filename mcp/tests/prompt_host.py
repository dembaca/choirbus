"""A host with its permission relay wired as in the product, for test_permission_console*.py (RT-6.13 step 11,
#1380): the server's functions, the NATS port, and in front of it the bus's own delivery of `<bus>.ans`. Only the
two ends are played: `Bridge` takes the host's requests, each held to the contract's strict readers
(test_permission_prompt_vectors), and `Page` signs as the console's page does, from what the bridge was given."""
from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections.abc import Awaitable, Callable
from types import MappingProxyType
from typing import Any

import pytest
from test_natsbus import _unit_bus, attested
from test_permission_prompt_vectors import read_note, read_prompt
from test_pinning import ORIGIN, RP, Dev
from ask_world import ALL_PIECES
from reply_world import Carrier
from test_nats_port import _settings
from ask_world import Recording
from fakes import WORK, FakeRegistrar

from choirbus import approvals, background, channel, keystore, natsbus, ownerkeys, permission, promptrelay, requests, server, signedobj, trust
from choirbus.nats_port import NatsPort
from choirbus.natsbus import Attestation, PersonMessage
from choirbus.signedobj import b64u, unb64u

HOME, AGENT, ID, OWNER, TOKEN = "projekt-x", "agent-a", "abcde", "ann.k", "ann~k"
KEY, OTHER_KEY = Dev.make("ann-laptop"), Dev.make("ann-phone")
POST, ANSWER = "p" * 26, "r" * 26
ASKED = 4_000_000_000.0  # the bus's server time when a prompt is added; a person's answer is newer (RT-6.13 step 7)
BASH = {"request_id": ID, "tool_name": "Bash", "description": "Remove the build folder",
        "input_preview": '{"command": "rm -rf build", "description": "Remove the build folder"}'}
WRITE = {"request_id": ID, "tool_name": "Write", "description": "Notes",
         "input_preview": '{"file_path": "/w/notes.md", "content": "one two"}'}
Obj = dict[str, Any]


def pinned_state(*keys: Dev, anchor: str = OWNER, until: int = 4_000_000_000) -> trust.State:
    pin = trust.Pin(anchor, "", tuple(d.key for d in (keys or (KEY,))), until, 1)
    return trust.State(True, (pin,), RP, ORIGIN, MappingProxyType({}))


async def within(step: Awaitable[Any], sec: float = 10) -> Any:
    """A broken rule can leave a wait without an end: it fails then, instead of the run."""
    return await asyncio.wait_for(step, sec)


async def once(holds: Callable[[], bool]) -> None:
    """Until `holds`, for at most 10 s."""
    async def look() -> None:
        while not holds():
            await asyncio.sleep(0.005)
    await within(look())


class Bridge:
    """The bridge's side of `<req>.permission.<agent>`: strict, one open prompt an id, and in between
    whatever a test wants to happen (`before`, `after` it has made the prompt)."""

    def __init__(self) -> None:
        self.prompts: list[Obj] = []
        self.notes: list[Obj] = []  # each closing or open line that reached it, `ok` False when it refused it
        self.open: set[str] = set()
        self.doubts: list[Obj] = []  # each `doubt` that reached it, `ok` False when it refused it
        self.older = False  # a bridge from before #1696, which has no op `doubt`
        self.refuse = ""  # an explicit refusal of the prompt
        self.lost = False  # it made the prompt, its answer never came
        self.unsent: Exception | None = None  # what fails before the request is on the connection
        self.fails: Exception | None = None  # what fails after it, before the bridge has read it
        self.answer: Obj = {"v": 1, "post": POST}
        self.before: Callable[[], Any] | None = None
        self.after: Callable[[], Any] | None = None

    async def request(self, _bus: Any, kind: str, payload: Obj | None = None, **kw: Any) -> Obj:
        assert kind == "permission" and payload is not None
        raw = json.dumps(payload, ensure_ascii=False).encode()
        if payload["op"] == "note":
            return self._note(payload, raw)
        if payload["op"] == "doubt":
            return self._doubt(payload)
        read_prompt(raw)
        if self.unsent:
            self.prompts.append(dict(payload))
            await _run(self.before)
            raise self.unsent
        kw["written"]()
        await _run(self.before)
        self.prompts.append(dict(payload))
        if self.fails:
            raise self.fails
        if self.refuse:
            raise requests.RequestError(self.refuse, refused=True)
        self.open.add(payload["id"])
        await _run(self.after)
        if self.lost:
            raise requests.RequestError("the bridge did not answer a permission request within 5 s")
        return self.answer

    def _note(self, payload: Obj, raw: bytes) -> Obj:
        closes, _ = read_note(raw)
        known = payload["id"] in self.open
        self.notes.append(dict(payload) | {"ok": known})
        if not known:
            raise requests.RequestError("no open prompt", refused=True)
        if closes:
            self.open.discard(payload["id"])
        return {"v": 1, "posted": True}

    def _doubt(self, payload: Obj) -> Obj:
        assert set(payload) == {"op", "channel", "id"}
        known = payload["id"] in self.open and not self.older
        self.doubts.append(dict(payload) | {"ok": known})
        if not known:
            raise requests.RequestError('op "doubt" is not prompt or note' if self.older else "no open prompt",
                                        refused=True)
        return {"v": 1}

    def told(self) -> list[tuple[bool, str | None]]:
        """(close, outcome) of each line it took."""
        return [(n["close"], n.get("outcome")) for n in self.notes if n["ok"]]


async def _run(step: Callable[[], Any] | None) -> None:
    if step is not None:
        await step()


class _Conn:
    def __init__(self) -> None:
        self.sent: list[Obj] = []

    async def notify(self, method: str, params: Obj) -> None:
        assert method == permission.VERDICT
        self.sent.append(params)


class Host:
    """One session's host. `claude` is what Claude Code was told, `log` the relay log's lines."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        self.patch = monkeypatch
        inner = Recording(FakeRegistrar())
        inner.registrar.session = inner.registrar.info
        self.port = NatsPort(_settings(home=HOME), (HOME,), echo_wait=0.5)  # type: ignore[arg-type]
        self.port._nonces = approvals.NonceStore(keystore.HostFile(tmp_path / "login"))
        self.fake = Carrier(self.port)
        self.fake.name, self.fake.carries, self.fake.pieces = AGENT, {HOME}, ALL_PIECES | {14}
        self.fake.attestations[AGENT] = Attestation(
            owner_anchor=OWNER, owner_name="ann", trusted=((OWNER, "ann"),), cut=False, exp=1e12)
        self.fake.server_now = ASKED
        self.port.use_bus(self.fake)
        self.port._ids = {HOME: WORK}
        self.bridge, self.conn = Bridge(), _Conn()
        self.log: list[tuple[str, str]] = []
        self.pins = pinned_state()
        self.bus, _ = _unit_bus()
        self.bus.on_verdict, self.bus.on_answer = self.port._on_console_verdict, self.port._on_console_answer
        self._seq = self._spent = 0
        pusher = channel.Pusher()
        pusher.connection = self.conn  # type: ignore[assignment]
        monkeypatch.delenv("CB_RESPONSIBLE_HUMAN", raising=False)
        monkeypatch.setattr(server, "_get_client", lambda: self.port)
        monkeypatch.setattr(promptrelay, "_relay", permission.Relay())
        monkeypatch.setattr(promptrelay, "_pusher", pusher)
        monkeypatch.setattr(promptrelay, "_verdict_tasks", {"allow": set(), "deny": set()})
        monkeypatch.setattr(ownerkeys, "overlay", lambda base, now=None: self.pins)
        monkeypatch.setattr(requests, "request", self.bridge.request)
        monkeypatch.setattr(permission, "note",
                            lambda step, rid, tool="", reason="": self.log.append((step, reason)))
        server.wire_nats(self.port)

    # --- what happens to it

    async def asks(self, params: Obj | None = None) -> Obj:
        """Claude Code opens a prompt; the request the bridge got for it."""
        await within(promptrelay._permission_request(dict(params or BASH)), 20)
        return self.bridge.prompts[-1]

    async def hears(self, body: Obj | bytes, *, sender: str = TOKEN, home: str = HOME) -> None:
        """A body on `<bus>.ans.<home>.<sender>`, through the people's consumer; back at once, whatever
        becomes of it."""
        self._seq += 1
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        reply = f"$JS.ACK.BUS.{self.bus.name}_hu_{home}.1.{self._seq}.{self._seq}.{int(time.time() * 1e9)}.0"
        attested(self.bus, time.time())  # by the clock of the case (RT-6.42 step 9a)
        await self.bus._on_person_deliver(home, f"bus.ans.{home}.{sender}", reply, raw)

    async def settle(self) -> None:
        while tasks := [t for some in promptrelay._verdict_tasks.values() for t in some]:
            await within(asyncio.gather(*tasks))

    async def answered(self, body: Obj | bytes, **kw: Any) -> None:
        await self.hears(body, **kw)
        await self.settle()

    async def dm(self, text: str = "", *, sender: str = OWNER, at: float | None = None, **where: str) -> None:
        """An answer in the DM, the owner's, as the bridge carries it: a text, under the post `root` when
        that is given, or the reaction `emoji` on the prompt's post. `at` is the server's time of it, 5 s after
        the newest the bus has seen unless given; the bus takes it into its clock before it hands the message on."""
        at = self.fake.server_now + 5 if at is None else at
        self.fake.server_now = max(self.fake.server_now, at)
        message = PersonMessage("reaction", POST, "ann", emoji=where["emoji"]) if "emoji" in where else \
            PersonMessage("post", ANSWER, "ann", text=text, mm_root=where.get("root"))
        await self.port._on_person_dm(natsbus.PersonEvent(natsbus.DM_SINCE, sender, 1, at, message))

    async def turn_ends(self) -> None:
        """No subagent runs on, as the Stop hook reports it first."""
        background.record((0, 0))
        await server.permissions_obsolete(self.port)

    # --- what became of it

    @property
    def claude(self) -> list[str]:
        assert all(p["request_id"] == ID for p in self.conn.sent)
        return [p["behavior"] for p in self.conn.sent]

    def is_open(self) -> bool:
        return promptrelay._relay.get(ID) is not None

    def spent(self) -> int:
        """How many nonces this host has kept as used, since `from_here`."""
        return len(self.port._nonces._load()) - self._spent

    def from_here(self) -> None:
        """What came before is not asked about any more."""
        self._spent += self.spent()
        self.conn.sent.clear()
        self.bridge.notes.clear()


def deny(ref: str | None = None, **more: Any) -> Obj:
    return {"v": 1, "kind": "verdict", "agent": AGENT, "request": ID, "behavior": "deny"} | \
        ({"prompt_ref": ref} if ref is not None else {}) | more


def ref_of(asked: Obj) -> str:
    return signedobj.prompt_ref(unb64u(asked["salt"]))


def signed(asked: Obj, dev: Dev = KEY, **change: Any) -> Obj:
    """The body of a yes the page signed for the request `asked`, over the strings it draws; `change`
    to what is signed."""
    now = int(time.time())
    call, says = asked.get("call", '{"command":"x"}'), asked.get("description", "")
    obj = {"v": 1, "kind": "signed-verdict", "home": asked["channel"], "agent": AGENT, "request": asked["id"],
           "tool": asked["tool"], "digest": signedobj.prompt_digest(unb64u(asked["salt"]), call, says), "class": "host",
           "behavior": "allow", "signer": OWNER, "key": dev.cred, "iat": now, "exp": now + 600,
           "nonce": b64u(secrets.token_bytes(16))} | change
    proof = approvals.make_envelope(obj, {"assertion": dev.assertion(signedobj.canonical(obj))})
    return {"v": 1, "kind": "verdict", "agent": AGENT, "request": asked["id"], "behavior": "allow", "proof": b64u(proof)}
