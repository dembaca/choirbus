"""The scripted rows on the dev/compose stack (#1810, "the compose stack as a second provider").

The rows in `testrig/tests/test_scripted_agent.py` take a lab: the testrig's `LocalLab` (a bare nats-server and
stand-ins for the login service, the bridge and the console) or this one, which brings the stack's real ones.
What the rows call is the same either way; only the answers differ.

The seam, as far as the rows go:

| the rows call | the lab gives | here |
| --- | --- | --- |
| `lab.agent(label)` | `ScriptedAgent` over the `natsserver` shim | `StackSession`, one `_StackAgent` after another, one home across them |
| `lab.unbound(agent, names)` | `LabLogin.unbound`: waits until no ended process's consumer holds | nothing: the real login service removes a session's consumers itself at the bye (`WatchByes`) |
| `lab.chosen(agent, ask, want)` | the ask record on `PRESENCE` | the ask's card in the session's own `get_thread` (authd is a container here, its stream is not read) |
| `lab.bridge.person_post`, `.react` | a stand-in publishing onto NATS | a person on Mattermost: `smoke_common.mm` and `_react`, the real bridge carries it |
| `kill` | SIGKILL of the process group | none: `stdio_client` keeps no pid to signal (a row that kills stays on the lab) |

No row prints, asserts or keeps what `smoke_common.Agent.approve()` reads (the login link and its code): the
link stays in the server's own stderr, which `Agent` writes to a file in the run's folder, and no message of
this file carries either.

The stack must be up (`./seed.sh --up`) and this runs on a GitHub runner only, as `ci.sh` does.
"""

from __future__ import annotations

import asyncio
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "testrig" / "src"))

import smoke_common as stack  # noqa: E402 - after the path, so the testrig's own package is found too
from bus_testrig.scripted import ScriptedAgent  # noqa: E402

#: the stack's home, as its .env names it (`smoke_common.HOME_CH`)
HOME = stack.HOME_CH


class _StackAgent(stack.Agent):
    """`smoke_common.Agent` as one of a row's processes, on the session's home.

    Two differences from the stack's own rows, both because a row here starts a session a second time: the home
    is the session's own, so it keeps what the first process left (a resume reads it, where `Agent.__aenter__`
    clears the home it is given), and it is not under `secrets/`, where `logcheck.py` reads every line as one of
    the stack's own values - a server's log has lines shorter than it can look for, and one of them withholds a
    whole run's log (sxti, n1:ai-agent-bus-dev:76150). Every other line of `Agent` stands as it is.
    """

    def __init__(self, label: str, home: Path, fresh: bool) -> None:
        super().__init__(label)
        self.home = home
        self.work = home / "work"
        self.log_path = home / "server.log"
        #: whether this is the session's first process, which begins from a clean home; each later one keeps it
        self.fresh = fresh

    async def __aenter__(self) -> _StackAgent:
        if self.fresh:
            shutil.rmtree(self.home, ignore_errors=True)
        (self.home / "tmp").mkdir(parents=True, exist_ok=True)
        self.work.mkdir(exist_ok=True)
        self._log = self.log_path.open("w")  # the login link a process prints is its own
        await self.connect()
        return self


class StackSession(ScriptedAgent):
    """One session on the stack: `smoke_common.Agent`'s MCP server, restarted as the rows restart one, with
    the surface the rows use on `ScriptedAgent` (start, end, resume, call, drain). `kill` is refused with why:
    the server is this test's child through `stdio_client`, which keeps no pid to signal."""

    def __init__(self, label: str) -> None:
        super().__init__(label, spawn=lambda _state: None, state_dir=str(stack.RUN / label))  # type: ignore[arg-type,return-value]
        self._client: _StackAgent | None = None
        #: the session's home, one across its processes: a resume reads what the first process left there, so
        #: it is made once, here, and handed to every process. Outside `secrets/` (`_StackAgent`).
        self.home = Path(tempfile.mkdtemp(prefix=f"stack-{label}-"))

    async def start(self) -> None:
        if self._client is not None:
            raise RuntimeError(f"{self.label}: process {self.processes} still runs")
        client = _StackAgent(self.label, self.home, fresh=self.processes == 0)
        await client.__aenter__()
        try:
            info = await self._up(client)
            if not info.get("on_bus"):
                # `bus_info` carries the login's link and code while the login waits: a runner's log is public,
                # so its field names alone may stand here (jm53, n1:ai-agent-bus-dev:76376)
                fields = sorted(info) if isinstance(info, dict) else []
                raise RuntimeError(f"{self.label}: not on the bus after its start; bus_info answered with the "
                                   f"fields {fields}")
        except BaseException:
            await client.__aexit__()
            raise
        self._client, self.proc = client, client  # type: ignore[assignment] - `call` runs through it
        self.processes += 1
        me = await client.call("get_me")
        self.name = str(me.get("id") or "") if isinstance(me, dict) else ""

    async def _up(self, client: _StackAgent, timeout: float = 120.0) -> dict[str, Any]:
        """`bus_info` once the process is on the bus; a login is answered where the process asks for one.

        Only a session's first process logs in: a resumed one finds the credential its predecessor left in the
        home and prints no link, so waiting for a link there is waiting for something that never comes - the
        second run of the scripted part failed exactly so (run 53022336799, `STEP agent ended` then the login).
        """
        end = time.monotonic() + timeout
        asked = False
        info: Any = {}
        while True:
            info = await client.call("bus_info")
            if isinstance(info, dict) and info.get("on_bus"):
                return info
            asked = await self._answer_login(client, asked)
            if time.monotonic() >= end:
                return info if isinstance(info, dict) else {}
            await asyncio.sleep(0.5)

    async def _answer_login(self, client: _StackAgent, asked: bool) -> bool:
        """Whether the login was answered: once only, and only when the process asks for one. `asked` comes in as it
        stands, so a resumed process - which prints no link - is never waited for."""
        if asked or not stack.LINK.search(client.log()):
            return asked
        if not await client.approve():  # the device login answered as alice; its link is never read out
            raise RuntimeError(f"{self.label}: the login link was not answered")
        print("STEP login approved", flush=True)  # fixed words, so a red run's log names no link
        return True

    async def end(self) -> None:
        client, self._client, self.proc = self._client, None, None
        if client is not None:
            await client.__aexit__()  # stdin closed: the server says `bye` and exits

    resume = start

    async def kill(self) -> None:
        raise RuntimeError(f"{self.label}: a stack session keeps no pid; a kill stays with the lab's provider")


class StackBridge:
    """A person on the stack: her posts and her reactions through Mattermost's REST, where the real bridge
    carries them onto NATS. `person_post` and `react` take a NATS sequence and answer the Mattermost post they
    made or reacted on, found through the copy's `x_nats_id`."""

    def __init__(self, user: str = "alice") -> None:
        self.user = user
        #: the lab's `BridgeStandIn` keeps these for the rows that read them; the real bridge answers with its
        #: own history reads, so nothing is counted here
        self.answered_copies: set[str] = set()

    def token(self) -> str:
        return stack.person_token(self.user)

    async def copy_of(self, seq: int, *, wait_sec: float = 45.0) -> dict[str, Any]:
        """The Mattermost post that is the bridge's copy of `n1:<home>:<seq>`, once it is there."""
        wanted = f"n1:{HOME}:{seq}"
        end = time.monotonic() + wait_sec
        while True:
            since = int((time.time() - 600) * 1000)
            for post in stack.mm_posts(HOME, since):
                if wanted in str((post.get("props") or {}).get("x_nats_id") or ""):
                    print("STEP copy found", flush=True)  # fixed words for a red run's log (7dw7, 76549)
                    return post
            if time.monotonic() >= end:
                raise AssertionError(f"the bridge's copy of {wanted} did not come within {wait_sec:.0f} s")
            await asyncio.sleep(0.5)

    async def person_post(self, text: str, *, root_seq: int | None = None) -> dict[str, Any]:
        """A post of the person's in the home, in the ask's thread when `root_seq` names its NATS post."""
        body: dict[str, Any] = {"channel_id": stack.channel_id(HOME), "message": text}
        if root_seq is not None:
            body["root_id"] = str((await self.copy_of(root_seq))["id"])
        return stack.mm("POST", "/posts", body, token=self.token())

    async def react(self, seq: int, emoji: str) -> dict[str, Any]:
        """The person's reaction on the copy of `n1:<home>:<seq>`: her yes or no on an ask."""
        post = await self.copy_of(seq)
        stack._react(self.user, str(post["id"]), emoji)  # noqa: SLF001 - the stack's own helper, as its rows use it
        return post


class StackLab:
    """The rows' provider on the stack: sessions as MCP servers, a person through Mattermost, and the two
    questions the lab's stand-ins answer directly - whether a session's consumers are gone (`unbound`) and
    which answer an ask record names (`chosen`)."""

    #: the home the rows name (`n1:<home>:<seq>`), this stack's own
    home = HOME

    def __init__(self, *_labels: str) -> None:  # the rows pass their labels; this lab makes a session on demand
        self.agents: dict[str, StackSession] = {}
        self.bridge = StackBridge()
        #: the lab's own stand-ins; on the stack they are the real services, and no row here reads them
        self.login: Any = None
        self.console: Any = None

    async def __aenter__(self) -> StackLab:
        # The bridge binds a Mattermost account to its person only after a first login (as smoke_rows_persondm.py
        # says, "the bridge binds an account to its person only after a first login"): without it the person's
        # reaction on an ask is no answer the bridge carries, and the row waits for one that never comes.
        # One login per lab, as the person herself would make it.
        await asyncio.to_thread(stack.console_browser, self.bridge.user)
        print("STEP person logged in", flush=True)  # fixed words for a red run's log (7dw7, 76549)
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        for agent in self.agents.values():
            await agent.end()

    def pids(self) -> list[int]:
        """Nothing to check: every server here is this test's own child."""
        return []

    def agent(self, label: str) -> StackSession:
        if label not in self.agents:
            self.agents[label] = StackSession(label)
        return self.agents[label]

    async def unbound(self, agent: str, names: list[str] | None = None, timeout: float = 30.0) -> None:
        """Nothing to wait for: the real login service removes a session's consumers at its `bye`
        (`consumers.Manager.WatchByes`, `RemoveBefore`), where the stand-in keeps them."""

    async def chosen(self, agent: str, ask: int, want: str, wait_sec: float = 5.0) -> dict[str, Any]:
        """The ask's answer once its card names `want` chosen, or as it stands after `wait_sec`: the card in
        the session's own `get_thread`, in the shape the lab's ask record is read in (`answered`, `chosen`).

        `agent` is the session as the row names it - its bus name, as `LocalLab.chosen` takes it - so a label
        serves where a row names the session before its first start."""
        session = self.agents.get(agent) or next((s for s in self.agents.values() if s.name == agent), None)
        if session is None:
            raise RuntimeError(f"no session under the name the row gave ({len(self.agents)} of this lab)")
        end = time.monotonic() + wait_sec
        card: dict[str, Any] = {}
        while True:
            card = _card(await session.call("get_thread", post_id=f"n1:{HOME}:{ask}"))
            if card.get("chosen") == want or time.monotonic() > end:
                return {"answered": card.get("answer") is not None, "chosen": card.get("chosen"), "card": card}
            await asyncio.sleep(0.25)


def _card(thread: Any) -> dict[str, Any]:
    """The `ask_card` a thread's ask carries, {} for none (as `test_scripted_agent._card`)."""
    posts = thread.get("posts") if isinstance(thread, dict) else thread
    for post in posts if isinstance(posts, list) else [thread]:
        if isinstance(post, dict) and isinstance(post.get("ask_card"), dict):
            return post["ask_card"]
    return {}


__all__ = ["HOME", "StackBridge", "StackLab", "StackSession"]
