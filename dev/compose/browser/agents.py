"""An agent on the bus beside the browser (#1810): the smoke test's `Agent`, a real MCP server, run in a thread of
its own, since Playwright's own loop holds the test's thread.

What it writes stays out of `secrets/`: logcheck.py takes every line of a file there for a secret, and would then
withhold every log. Nothing of its server's log is ever shown; that one has the login link with its code."""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Coroutine
from concurrent.futures import Future
from pathlib import Path
from typing import Any

from choirbus import permission
from mcp import ClientSession
from mcp.client.extension import NotificationBinding
from mcp_types import Implementation
from pydantic import BaseModel
from scrub import no_ids
from smoke_common import BRIDGE_SILENT, Agent, events_until
from smoke_rows_signed import MERGE
from steps import StepFailed


NO_WORD_YET = "no fresh word from the bridge"
FIRST_LOOK_SEC = 2      # past the second in which a host first looked for a signed setting
END_SEC = 30            # for an agent's server to end, from when it is told to
JOIN_SEC = 10           # and then for its thread
PROMPT_SEC = 90         # for a host's own permission prompt to reach the person's page


class _Verdict(BaseModel):
    """What the server sends its host once the person answered: these two keys and no other."""
    model_config = {"extra": "forbid"}
    request_id: str
    behavior: str


class _Notice(BaseModel):
    """Any notification a client sends: the host's word that it opened a prompt for a tool."""
    method: str = ""
    params: dict[str, Any] = {}


class _Elsewhere(Agent):
    """Its files in a folder of their own; `host`: it plays Claude Code, the host of the session, and not only the
    MCP server's client — it opens permission prompts and keeps every verdict the server sends it."""

    def __init__(self, name: str, person: str, home: str, host: bool = False, **env: str) -> None:
        super().__init__(name, approver=person, CB_AGENT_HOMES=home, CB_TRUSTED_HUMANS=person,
                         **({"CB_CHANNEL_PUSH": "1"} if host else {}), **env)
        self.folder = Path(tempfile.mkdtemp(prefix="cb-"))
        self.home = self.folder / name
        self.work = self.home / "work"
        self.log_path = self.home / "server.log"
        self.host = host
        self.verdicts: list[tuple[str, str]] = []     # (request id, behavior), in the order they came

    def client(self, read: Any, write: Any) -> ClientSession:
        if not self.host:
            return super().client(read, write)

        async def verdict(got: _Verdict) -> None:
            self.verdicts.append((got.request_id, got.behavior))

        return ClientSession(read, write, client_info=Implementation(name="claude-code", version="2.1.300"),
                             notification_bindings=[
                                 NotificationBinding(method=permission.VERDICT, params_type=_Verdict, handler=verdict)])

    async def asks(self, rid: str, says: str, command: str) -> None:
        """The host opens a prompt for a `Bash` call: the tool, a description, and the call's arguments as JSON.
        `input_preview` is what the person's page shows, so it holds nothing of a secret."""
        assert self.session is not None
        await self.session.send_notification(_Notice(method=permission.REQUEST, params={   # type: ignore[arg-type]
            "request_id": rid, "tool_name": "Bash", "description": says,
            "input_preview": json.dumps({"command": command, "description": says}, ensure_ascii=False)}))

    async def start_again(self, home: str) -> None:
        """Its server ends and starts anew in another home, with the same files: the login that is kept there needs no
        new approval. In the task that opened it."""
        with contextlib.suppress(Exception):    # as at its end
            await self._stack.aclose()
        self._stack = contextlib.AsyncExitStack()
        self.env_extra["CB_AGENT_HOMES"] = home
        await self.connect()


class BusAgent:
    """An agent of `person`'s in `home`, on the bus once `start` returns; `env`: further settings of its host."""

    def __init__(self, name: str, person: str, home: str, host: bool = False, **env: str) -> None:
        self.person = person
        self.home = home
        self.name = ""      # the name people see: its bot's, or its bus name while the bridge's record of the bot is not read
        self.ident = ""     # its name on the bus, which stays the same in every home
        self._agent = _Elsewhere(name, person, home, host=host, **env)
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name=f"agent {name}", daemon=True)
        self._up: Future[None] = Future()
        self._orders: asyncio.Queue[tuple[str, Future[None]] | None] = asyncio.Queue()     # a home to go to, None: the end
        self._life: Future[None] | None = None
        self._told: float | None = None     # when it was told to end

    # --- its life: opened and closed in one task, as the MCP client's scopes want it ---------

    def start(self, timeout: float = 180) -> BusAgent:
        self.begin()
        return self.up(timeout)

    def begin(self) -> None:
        """Its life starts, in its own thread; `up` waits until it is on the bus."""
        self._thread.start()
        self._life = asyncio.run_coroutine_threadsafe(self._live(), self._loop)

    def up(self, timeout: float = 180) -> BusAgent:
        self._up.result(timeout)
        return self

    def end(self) -> None:
        """Tells it to end and does not wait: several agents told at once share one time to end in."""
        if self._told is None:
            self._told = time.monotonic()
            self._loop.call_soon_threadsafe(self._orders.put_nowait, None)

    def stop(self) -> None:
        self.end()
        assert self._told is not None
        ends_by = self._told + END_SEC
        try:
            if self._life is not None:
                self._life.result(max(0.0, ends_by - time.monotonic()))
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(max(1.0, ends_by + JOIN_SEC - time.monotonic()))
            shutil.rmtree(self._agent.folder, ignore_errors=True)

    async def _live(self) -> None:
        try:
            async with self._agent:
                await self._arrive()
                self._up.set_result(None)
                while (order := await self._orders.get()) is not None:
                    await self._go(*order)
        except Exception as exc:
            if self._up.done():
                raise
            self._up.set_exception(exc)

    def move(self, home: str, timeout: float = 120) -> None:
        """The same agent in another home from now on: started there anew. The login service keeps one record of an agent,
        with the home of its newest credential, so its person has no agent in the home it left at once. One that only
        ends stays on their list for up to 15 minutes."""
        moved: Future[None] = Future()
        self._loop.call_soon_threadsafe(self._orders.put_nowait, (home, moved))
        moved.result(timeout)
        self.home = home

    async def _go(self, home: str, moved: Future[None]) -> None:
        try:
            await self._agent.start_again(home)
            info = await self._agent.on_bus()
            if info.get("on_bus") is not True:
                raise StepFailed(f"{self.person}'s agent is not on the bus in its new home")
            if (await self._agent.call("get_me")).get("id") != self.ident:
                raise StepFailed(f"{self.person}'s agent came back as another one: the login service still lists the first")
            moved.set_result(None)
        except Exception as exc:  # noqa: BLE001 - raised where the test waits
            moved.set_exception(exc)

    async def _arrive(self) -> None:
        """Logged in by its person, on the bus, and it hears the bridge (`_heard` of the smoke test)."""
        if not await self._agent.approve():
            raise StepFailed(f"the login of {self.person}'s agent was not approved")
        info = await self._agent.on_bus()
        if info.get("on_bus") is not True:
            raise StepFailed(f"{self.person}'s agent is not on the bus")
        for _ in range(40):
            if BRIDGE_SILENT not in str(info.get("warning", "")):
                break
            await asyncio.sleep(1)
            info = await self._agent.on_bus()
        me = await self._agent.call("get_me")
        self.name, self.ident = str(me.get("username") or ""), str(me.get("id") or "")
        if not self.ident:
            raise StepFailed(f"{self.person}'s agent has no name on the bus")

    # --- what a test has it do -----------------------------------------------------------------

    def _run(self, work: Coroutine[Any, Any, Any], timeout: float) -> Any:
        return asyncio.run_coroutine_threadsafe(work, self._loop).result(timeout)

    def call(self, tool: str, **args: Any) -> Any:
        return self._run(self._agent.call(tool, **args), 90)

    def info(self, part: str) -> dict[str, Any]:
        """One part of its bus_info."""
        got = self.call("bus_info")
        found = got.get(part) if isinstance(got, dict) else None
        return found if isinstance(found, dict) else {}

    def info_until(self, part: str, done: Callable[[dict[str, Any]], bool], timeout: float = 60) -> dict[str, Any]:
        """bus_info's `part` once it is `done`; StepFailed with what it says when the time ends."""
        end = time.monotonic() + timeout
        while not done(got := self.info(part)):
            if time.monotonic() > end:
                raise StepFailed(f"after {timeout:.0f} s the agent's bus_info.{part} is {no_ids(str(got))[:300]}")
            time.sleep(1)
        return got

    def pinned(self) -> None:
        """Its host has taken its person's passkey from the login service's list, and looked for a signed setting once
        since. It counts none that was signed before that look or in the same second, so this lets the second pass."""
        self.info_until("trust", lambda t: t.get("pinned") is True and not t.get("problem"))
        self.info("foreign_requests")
        time.sleep(FIRST_LOOK_SEC)

    def wears_crown(self) -> bool:
        """Whether it is its home's coordinator by its own word: `crown_is` is "you" for the holder alone (RT-6.53)."""
        said = self.call("coordinator", action="who")
        return isinstance(said, dict) and said.get("crown_is") == "you"

    def event(self, kind: str, done: Callable[[dict[str, Any]], bool] = lambda _event: True,
              timeout: float = 60) -> dict[str, Any]:
        """The next event of this kind that is `done`; those before it are dropped."""
        got = self._run(events_until(self._agent, lambda e: e.get("kind") == kind and done(e), timeout), timeout + 60)
        if not got:
            raise StepFailed(f"no {kind} came to the agent within {timeout:.0f} s")
        return got

    def ask(self, timeout: float = 240, **ask: Any) -> str:
        """ask_human to its person; the ask's id. In a home made a moment ago the bridge has not yet said that it
        posts there (it says so once a minute): the tool then sends nothing and says to ask again."""
        began = time.monotonic()
        while NO_WORD_YET in str(got := self.call("ask_human", human=self.person, **ask)):
            if time.monotonic() - began > timeout:
                break
            time.sleep(2)
        if (waited := time.monotonic() - began) > 10:
            print(f"the agent could ask in its new home after {waited:.0f} s")
        ident = str(got.get("ask") or "") if isinstance(got, dict) else ""
        if not ident:
            raise StepFailed(f"ask_human gave no ask: {no_ids(str(got))[:300]}")
        return ident

    def ask_to_merge(self, number: int) -> tuple[str, str]:
        """An ask of class `effect`, whose yes needs a signature: its id and its question."""
        need = f"Merge PR {number} into dev?"
        return self.ask(**{**MERGE, "need": need, "object": f"org/app#{number}"}, answers=["go", "no-go"],
                        context="All checks passed."), need

    def asks(self, rid: str, says: str, command: str) -> str:
        """The host opens a permission prompt for a `Bash` call and gives the request's id: five letters, as Claude
        Code makes them. `says` is what the person reads on their page."""
        self._run(self._agent.asks(rid, says, command), 30)
        return rid

    def verdict(self, rid: str, behavior: str, timeout: float = PROMPT_SEC) -> None:
        """Whether the host got the verdict of that request: the answer the person gave, back over its own session.
        This is what "the host really got it" means, and it is the server's word, not the page's."""
        end = time.monotonic() + timeout
        while (rid, behavior) not in self._agent.verdicts:
            if time.monotonic() > end:
                raise StepFailed(f"the host got no verdict for its prompt within {timeout:.0f} s")
            time.sleep(1)

    def answer_to(self, ask: str, timeout: float = 45) -> dict[str, Any]:
        """The answer to `ask` as the agent gets it, {} when none comes."""
        return self._run(events_until(
            self._agent, lambda e: e.get("kind") == "reaction" and e.get("ask") == ask, timeout), timeout + 60) or {}


def start_together(pair: tuple[BusAgent, BusAgent]) -> None:
    """Both at once, so that the seconds a login, the way to the bus and the bridge's word take pass once. Each is waited
    for before the first failure is raised, so that the test's end finds neither half way."""
    for agent in pair:
        agent.begin()
    failed: list[Exception] = []
    for agent in pair:
        try:
            agent.up()
        except Exception as exc:  # noqa: BLE001 - raised below
            failed.append(exc)
    if failed:
        raise failed[0]


def coordinator_and_other(pair: tuple[BusAgent, BusAgent], timeout: float = 120) -> tuple[BusAgent, BusAgent]:
    """The one of the two that wears their home's crown, then the other. The claims settle within a minute."""
    end = time.monotonic() + timeout
    while True:
        one, two = (agent.wears_crown() for agent in pair)
        if one != two:
            return pair if one else (pair[1], pair[0])
        if time.monotonic() > end:
            raise StepFailed(f"after {timeout:.0f} s {'both' if one else 'neither'} of the two agents wear the crown")
        time.sleep(2)
