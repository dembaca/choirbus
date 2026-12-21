"""The waiting device login announced to the console (ADR-040, RT-6.51 step 12)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from choirbus import pendingpost
from choirbus.pendingpost import Announced, Announcer, Waiting, body

CONSOLE = "https://console.example"
URL = CONSOLE + "/join/v1/pending"
ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def _fresh() -> None:
    pendingpost._no_route.clear()


class Console:
    def __init__(self, *answers: tuple[int, dict[str, Any], float]) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any], float]:
        self.calls.append((url, payload))
        return self.answers.pop(0) if self.answers else (200, {}, 0.0)


class Sleeps:
    def __init__(self, stop_after: int) -> None:
        self.waited: list[float] = []
        self.stop_after = stop_after

    async def __call__(self, sec: float) -> None:
        self.waited.append(sec)
        if len(self.waited) > self.stop_after:
            raise asyncio.CancelledError


CREATE = body(Waiting("Alice", "~Dev", "proj", "claude-code", "laptop"))


def test_the_body_has_no_link_or_code_and_lowercases_the_owner_and_home() -> None:
    assert CREATE == {"v": 1, "owner": "alice", "home": "dev", "host": "laptop", "project": "proj",
                      "harness": "claude-code"}
    assert body(Waiting("a", "dev", "p", "emacs", "h\u202eevil\u200b"))["host"] == "hevil"  # type: ignore[index]
    assert body(Waiting("a", "dev", "p", "emacs", "h"))["harness"] == "other"  # type: ignore[index]
    for owner, home in [("", "dev"), ("a", ""), ("a b", "dev"), (".alice", "dev"), ("a", "_dev")]:
        assert body(Waiting(owner, home, "p", "pi", "h")) is None, (owner, home)


async def test_create_renew_and_end_on_cancel() -> None:
    console = Console((200, {"id": ID, "renew_sec": 120, "ttl_sec": 600}, 0), (200, {"ttl_sec": 600}, 0))
    sleeps = Sleeps(stop_after=1)
    with pytest.raises(asyncio.CancelledError):
        await Announcer(CONSOLE, dict(CREATE or {}), console, sleeps).run()
    assert [c[1] for c in console.calls] == [CREATE, {"v": 1, "id": ID}, {"v": 1, "id": ID, "end": True}]
    assert all(c[0] == URL for c in console.calls) and sleeps.waited == [120, 120]


async def test_gone_creates_once_more() -> None:
    other = "f" * 32
    console = Console((200, {"id": ID, "renew_sec": 60}, 0), (410, {"error": "gone"}, 0),
                      (200, {"id": other, "renew_sec": 60}, 0))
    with pytest.raises(asyncio.CancelledError):
        await Announcer(CONSOLE, dict(CREATE or {}), console, Sleeps(stop_after=1)).run()
    assert console.calls[2][1] == CREATE and console.calls[-1][1] == {"v": 1, "id": other, "end": True}


async def test_no_route_asks_no_more_in_this_process() -> None:
    console = Console((404, {}, 0))
    await Announcer(CONSOLE, dict(CREATE or {}), console, Sleeps(stop_after=5)).run()
    await Announcer(CONSOLE, dict(CREATE or {}), console, Sleeps(stop_after=5)).run()
    assert len(console.calls) == 1


async def test_a_limit_waits_its_retry_after_once() -> None:
    console = Console((429, {"error": "limit"}, 30), (429, {"error": "limit"}, 30))
    sleeps = Sleeps(stop_after=5)
    await Announcer(CONSOLE, dict(CREATE or {}), console, sleeps).run()
    assert len(console.calls) == 2 and sleeps.waited == [30]


@pytest.mark.parametrize("answer", [(500, {}, 0), (200, {"id": "nope"}, 0), (400, {"error": "bad_request"}, 0)])
async def test_any_other_answer_ends_it_quietly(answer: tuple[int, dict[str, Any], float]) -> None:
    console = Console(answer)
    await Announcer(CONSOLE, dict(CREATE or {}), console, Sleeps(stop_after=5)).run()
    assert len(console.calls) == 1


async def test_an_error_never_reaches_the_login() -> None:
    async def broken(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any], float]:
        raise OSError("down")
    await Announcer(CONSOLE, dict(CREATE or {}), broken, Sleeps(stop_after=5)).run()


class Inner:
    def __init__(self) -> None:
        self.seen: list[str] = []

    async def start(self) -> None:
        self.seen.append("start")

    async def waiting(self, grant: Any) -> bool:
        self.seen.append("waiting")
        return True

    async def settled(self, outcome: str) -> None:
        self.seen.append(outcome)

    async def refused(self) -> None:
        self.seen.append("refused")


async def test_the_notifier_announces_while_the_approval_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pendingpost, "create_body", lambda env: (CONSOLE, dict(CREATE or {})))
    console = Console((200, {"id": ID, "renew_sec": 120}, 0))
    inner = Inner()
    notifier = Announced(inner, {}, console)
    assert await notifier.waiting(object()) is True
    await asyncio.sleep(0.01)
    await notifier.settled("approved")
    await asyncio.gather(*pendingpost._ending, return_exceptions=True)  # the end runs in the background
    assert inner.seen == ["waiting", "approved"]
    assert [c[1] for c in console.calls] == [CREATE, {"v": 1, "id": ID, "end": True}]


async def test_without_a_body_nothing_is_posted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pendingpost, "create_body", lambda env: None)
    console = Console()
    notifier = Announced(Inner(), {}, console)
    await notifier.waiting(object())
    await notifier.settled("expired")
    assert console.calls == []


# --- the line at every prompt (GET /v1/login/prompt, RT-6.34 step 3) ---------------------------

def _login_now(monkeypatch: pytest.MonkeyPatch, state: str, offered: bool) -> None:
    from choirbus import jointool, login

    class Running:
        def state(self) -> login.LoginState:
            return login.LoginState(state, link="https://kc.example/realms/r/device", code="BCDF-GHJK")
    monkeypatch.setattr(login, "current", lambda: Running())
    monkeypatch.setattr(jointool, "offered", lambda client, environ=None: offered)


@pytest.mark.parametrize(("state", "offered", "line"), [
    ("token", True, None),
    ("waiting", True, "choirbus: not on the bus · type /choirbus:join"),
    ("cooling", True, "choirbus: not on the bus · type /choirbus:join"),
    ("waiting", False, "choirbus: sign in at https://kc.example/realms/r/device with code BCDF-GHJK, "
                       "or open your console"),
    ("starting", False, None),
])
async def test_the_prompt_line(monkeypatch: pytest.MonkeyPatch, state: str, offered: bool,
                               line: str | None) -> None:
    from choirbus import hookapi
    _login_now(monkeypatch, state, offered)
    status, answer = await hookapi.login_prompt(None, {}, {})  # type: ignore[arg-type]
    assert status == 200 and answer.get("line") == line


async def test_no_login_no_prompt_line(monkeypatch: pytest.MonkeyPatch) -> None:
    from choirbus import hookapi, login
    monkeypatch.setattr(login, "current", lambda: None)
    assert await hookapi.login_prompt(None, {}, {}) == (200, {})  # type: ignore[arg-type]


def test_the_body_from_the_join_url(monkeypatch: pytest.MonkeyPatch) -> None:
    from choirbus import hostjoin, natsbus, owners, stats
    from choirbus.joinfile import JoinURL

    class State:
        url = JoinURL(url="https://console.example/dev/join?owner=Alice", console="https://console.example",
                      home="dev", owner="Alice")
    monkeypatch.setattr(hostjoin, "state", lambda: State())
    monkeypatch.setattr(natsbus, "project_word", lambda: "proj")
    monkeypatch.setattr(stats, "harness", lambda name=None: "claude-code")
    monkeypatch.setattr(owners, "responsible_human", lambda: "bob")
    console, made = pendingpost.create_body({"CB_AGENT_HOMES": "~Lab, guests"}) or ("", {})
    assert console == "https://console.example"
    assert (made["owner"], made["home"], made["project"], made["harness"]) == ("alice", "lab", "proj", "claude-code")
    State.url = JoinURL(url="https://console.example/join", console="https://console.example")
    assert pendingpost.create_body({})is None  # no home
    assert pendingpost.create_body({"CB_AGENT_HOMES": "lab"})[1]["owner"] == "bob"  # type: ignore[index]


async def test_a_failed_renewal_keeps_the_announcement() -> None:
    calls: list[dict[str, Any]] = []
    answers = [(200, {"id": ID, "renew_sec": 60}, 0.0), OSError("down"), (200, {}, 0.0)]

    async def flaky(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any], float]:
        calls.append(payload)
        got = answers.pop(0) if answers else (200, {}, 0.0)
        if isinstance(got, Exception):
            raise got
        return got
    with pytest.raises(asyncio.CancelledError):
        await Announcer(CONSOLE, dict(CREATE or {}), flaky, Sleeps(stop_after=2)).run()
    assert calls[1:] == [{"v": 1, "id": ID}, {"v": 1, "id": ID}, {"v": 1, "id": ID, "end": True}]


async def test_settled_never_waits_for_a_slow_console(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pendingpost, "create_body", lambda env: (CONSOLE, dict(CREATE or {})))
    ended = asyncio.Event()

    async def slow(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any], float]:
        if payload.get("end"):
            await asyncio.sleep(0.2)
            ended.set()
        return (200, {"id": ID, "renew_sec": 120}, 0.0)
    notifier = Announced(Inner(), {}, slow)
    await notifier.waiting(object())
    await asyncio.sleep(0.01)
    await asyncio.wait_for(notifier.settled("approved"), 0.1)
    assert not ended.is_set()
    await asyncio.wait_for(ended.wait(), 1)


async def test_the_prompt_line_needs_no_chat_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #1284: a session without a token has no NATS name, so no chat client; the route
    answers through the hook API's dispatch all the same, never 503."""
    import httpx

    from choirbus import hookapi
    _login_now(monkeypatch, "waiting", True)

    async def no_client() -> None:
        return None
    api = hookapi.HookAPI(no_client)  # type: ignore[arg-type]
    await api.start(write_file=False)
    try:
        async with httpx.AsyncClient(base_url=api.endpoint, headers={"Authorization": f"Bearer {api.key}"}) as h:
            got = await h.get("/v1/login/prompt")
    finally:
        await api.close()
    assert got.status_code == 200 and got.json() == {"line": "choirbus: not on the bus \u00b7 type /choirbus:join"}


async def test_an_approval_settled_while_the_create_runs_still_ends_the_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The approval ends before the create's answer came: the entry's id comes after the cancel,
    and its end goes out at once, not after the console's 10 minutes."""
    monkeypatch.setattr(pendingpost, "create_body", lambda env: (CONSOLE, dict(CREATE or {})))
    sent: list[dict[str, Any]] = []
    release = asyncio.Event()

    async def slow_create(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any], float]:
        sent.append(payload)
        if "owner" in payload:
            await release.wait()
            return (200, {"id": ID, "renew_sec": 120}, 0.0)
        return (200, {}, 0.0)
    notifier = Announced(Inner(), {}, slow_create)
    await notifier.waiting(object())
    await asyncio.sleep(0.01)
    await notifier.settled("approved")  # the create still waits for its answer
    release.set()
    await asyncio.gather(*pendingpost._ending, return_exceptions=True)
    assert sent == [CREATE, {"v": 1, "id": ID, "end": True}]


async def test_an_approval_settled_while_a_gone_entry_is_made_again_ends_the_new_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #1290: entry a, renewal 410, the new create (b) still runs when the approval ends:
    the end goes to b, never to the gone a."""
    other = "b" * 32
    sent: list[dict[str, Any]] = []
    release = asyncio.Event()
    creates = [(200, {"id": ID, "renew_sec": 30}, 0.0), (200, {"id": other, "renew_sec": 30}, 0.0)]

    async def create() -> tuple[int, dict[str, Any], float]:
        if len(creates) == 1:  # the second create waits until the approval was settled
            await release.wait()
        return creates.pop(0)

    async def console(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any], float]:
        sent.append(payload)
        if "owner" in payload:
            return await create()
        return (200, {}, 0.0) if "end" in payload else (410, {"error": "gone"}, 0.0)

    async def no_wait(sec: float) -> None:
        return None
    task = asyncio.create_task(Announcer(CONSOLE, dict(CREATE or {}), console, no_wait).run())
    for _ in range(100):
        if len(sent) == 3:
            break
        await asyncio.sleep(0.01)
    task.cancel()  # the approval is settled while the second create waits
    release.set()
    await asyncio.gather(task, return_exceptions=True)
    assert sent[-1] == {"v": 1, "id": other, "end": True}
    assert {"v": 1, "id": ID, "end": True} not in sent


async def test_stop_gives_up_an_end_that_waits_for_its_create(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pendingpost, "create_body", lambda env: (CONSOLE, dict(CREATE or {})))
    never = asyncio.Event()

    async def stuck(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any], float]:
        await never.wait()
        return (200, {}, 0.0)
    notifier = Announced(Inner(), {}, stuck)
    await notifier.waiting(object())
    await asyncio.sleep(0.01)
    await notifier.settled("approved")
    ending = list(pendingpost._ending)
    assert ending
    pendingpost.stop()
    await asyncio.gather(*ending, return_exceptions=True)
    assert all(t.done() for t in ending)
