"""The world of the tests of an unsigned approval that is enough (RT-6.11 step 12): a host that pins its
owner's passkey, the owner's signed setting on the carrier, and an ask_human session over the real port."""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from test_approvals import OWN, SPKI, _cert, _raw_sig
from test_approvals import _obj as _signed_v3
from test_console_answer import World
from test_pinning import _chat_approvals_obj

from choirbus import approvallevel, approvals, askhint, follow, keystore, natsbus, pinning, server, signedobj, trust
from choirbus.natsbus import AnswerEvent, ConsoleAnswer, PersonEvent, PersonMessage

OWNER = "dembaca"
DAY = 86400
GO = ["go", "no-go"]
ROUTINE = {"need": "Comment on the issue with the test results?", "ask_class": "effect", "action": "write",
           "object": "comment on issue org/app#5"}
IMPACT = {"need": "Merge PR 118 into dev?", "ask_class": "effect", "action": "merge", "object": "org/app#118"}
HOST = {"need": "Turn off the hook?", "ask_class": "host", "action": "settings", "object": "the turn-end hook"}


class Host(World):
    """One agent's host in ~home; `setting` is what its owner signs, `item` what the agent is handed."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        now = int(time.time())
        pin = trust.Pin(OWNER, "", (OWN.key,), now + 60 * DAY, now - DAY, None)  # a key list pins no name
        self.state = trust.State(True, (pin,), "console.example.org", "https://console.example.org", MappingProxyType({}))
        monkeypatch.setattr(trust, "load", lambda: self.state)
        super().__init__(monkeypatch, ask=False)
        self.port._nonces = approvals.NonceStore(keystore.HostFile(tmp_path / "login"))
        self.home = "home"
        self.signed = now - 1000                       # each setting a second newer than the one before
        self.records: list[bytes] = []
        askhint.BOOK.clear()
        self.restart()
        approvallevel._look(now - DAY, 1.0)            # this host first looked for a setting a day ago

    def restart(self, *, read: bool = True) -> None:
        """The server's memory is gone; the asks file, the login store and the carrier stay."""
        follow.reset()
        approvallevel.reset()
        approvallevel.bind(lambda: self.home)
        if read:
            self.read()

    def read(self) -> None:
        for raw in self.records:
            approvallevel.offer(raw, sender=OWNER)
        follow.delivered(0, first=True)

    def setting(self, level: str, **kw: Any) -> int:
        """The owner signs a setting that gives ~home this level; its number."""
        self.signed += 1
        obj = _chat_approvals_obj(**{"signer": OWNER, "default": "all", "homes": [{"home": "home", "level": level}],
                                     "iat": self.signed, "exp": self.signed + 3600, "until": self.signed + 30 * DAY} | kw)
        self.records.append(pinning.make_envelope(obj, {"assertion": OWN.assertion(signedobj.canonical(obj))}))
        self.read()
        return self.signed

    async def ask(self, **kw: Any) -> str:
        """ask_human as the agent calls it; the ask's id."""
        self.out = json.loads(await server.ask_human(**({"answers": GO, "human": OWNER} | kw)))
        return str(self.out["ask"])

    def posted(self) -> dict[str, Any]:
        """The props of the newest post on the bus."""
        return dict(self.port._posts["home"][max(self.port._posts["home"])].props)

    def answer_line(self) -> str:
        (card,) = self.posted()["attachments"]
        return str(next(f["value"] for f in card["fields"] if f["title"] == "Answer"))

    async def react(self, ask: str, emoji: str = "+1", *, by: str = OWNER, at: float = 0) -> dict[str, Any]:
        """The bridge brings a person's reaction on the ask; the item the agent gets."""
        self._seq += 1
        await self.port._on_person(PersonEvent("home", by, self._seq, at or self.when(), PersonMessage(
            "reaction", f"{self._seq:026d}", by, emoji=emoji, ref=int(ask.rsplit(":", 1)[1]))))
        return await self.item()

    async def reply(self, ask: str, text: str = "yes", *, by: str = OWNER) -> dict[str, Any]:
        self._seq += 1
        await self.port._on_person(PersonEvent("home", by, self._seq, self.when(), PersonMessage(
            "post", f"{self._seq:026d}", by, text=text, root=int(ask.rsplit(":", 1)[1]))))
        return await self.item()

    async def console(self, choice: str = "go", *, proof: bool = False, spoilt: bool = False) -> dict[str, Any] | None:
        """The owner answers on the console, with a signed approval or without; None when the host drops it."""
        told = await self.console_told(choice, proof=proof, spoilt=spoilt)
        return told[1] if told else None

    async def console_told(self, choice: str = "go", *, proof: bool = False,
                           spoilt: bool = False) -> tuple[Any, dict[str, Any]] | None:
        """The same with its event: the one thing the agent is told of that answer, None when the host drops it."""
        (ask,) = server._open_asks()
        card = natsbus.ask_card_sha256_v3(ask)
        env = self._approval(ask, card, choice, spoilt) if proof else b""
        self._seq += 1
        await self.port._on_console_answer(AnswerEvent("home", OWNER, self._seq, self.when(), ConsoleAnswer(
            int(ask.mm.rsplit(":", 1)[1]), choice, card, env)))
        got = await self.items(timeout=0.3)
        assert len(got) <= 1, got
        return got[0] if got else None

    def _approval(self, ask: Any, card: str, choice: str, spoilt: bool) -> bytes:
        now = int(time.time())
        f = approvals.AskFacts(id=ask.mm, agent=self.port.own_name(), home="home", card="0" * 64 if spoilt else card,
                               cls=ask.cls, action=ask.action, object=ask.object, scope=ask.scope, answers=("go", "no"))
        obj = _signed_v3(f, approvals.key_id(SPKI), iat=now, exp=now + 300, answer=choice, signer=OWNER)
        cert = _cert(iat=now - 60, exp=now + 3600, homes=["home"], signer=OWNER)
        return approvals.make_envelope(obj, {"session_signature": signedobj.b64u(_raw_sig(signedobj.canonical(obj))),
                                             "certificate": signedobj.b64u(cert)})

    async def item(self) -> dict[str, Any]:
        ((_event, item),) = await self.items()
        return item


def counts(item: dict[str, Any]) -> bool:
    """Whether the agent may take the item as the owner's go: what its instructions say of the marks."""
    return bool(item["from_trusted_human"]) and not any(
        item.get(k) for k in ("not_approver", "unsigned", "expired", "refused"))
