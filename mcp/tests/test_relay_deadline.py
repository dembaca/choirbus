"""#1743: the host's wait for the bridge's answer to a permission prompt (RT-6.13 step 7), the wait it states to
the bridge (`wait_ms`), the bridge's `late`, and the answers that hang on a prompt's post while the host does not
know it yet."""
from __future__ import annotations

import asyncio
import time
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from prompt_host import BASH, ID, POST, Host, once, within

from choirbus import permission, promptrelay, requests, server, trust
from choirbus.requests import RequestError, Unanswered

Obj = dict[str, Any]


# --- the request itself ---------------------------------------------------------------------------

class _Conn:
    """The bus's connection: the answer subject's callback, and an answer `after` the request when given."""

    def __init__(self, answer: Obj | None) -> None:
        self.answer, self.cb = answer, None

    async def subscribe(self, subject: str, cb: Any) -> Any:
        self.cb = cb
        return SimpleNamespace(unsubscribe=_nothing)

    async def flush(self) -> None:
        pass


async def _nothing() -> None:
    pass


class _Bus:
    name, _connected = "agent-a", True

    def __init__(self, answer: Obj | None = None) -> None:
        self._nc, self._s, self.sent = _Conn(answer), SimpleNamespace(req="req"), []

    def gives_up(self, nc: Any) -> Any:
        return contextlib.nullcontext()

    async def _publish(self, subject: str, body: bytes, written: Any) -> None:
        sent = json.loads(body)
        self.sent.append(sent)
        written()
        if self._nc.answer is not None:
            reply = {"v": 1, "request": sent["request"], "kind": sent["kind"]} | self._nc.answer
            await self._nc.cb(SimpleNamespace(data=json.dumps(reply).encode()))


@pytest.mark.parametrize("tell", [True, False])
async def test_the_wait_goes_into_the_envelope_never_into_the_payload(tell: bool) -> None:
    """RT-6.13 step 7: the bridge reads each payload strictly and the envelope leniently. The wait it is told ends
    two seconds before the host's own, so it posts no prompt the host has stopped waiting for."""
    bus = _Bus({"result": {"v": 1, "post": POST}})
    await requests.request(bus, "permission", {"op": "prompt"}, timeout=35, tell_wait=tell)  # type: ignore[arg-type]
    sent = bus.sent[0]
    assert sent["payload"] == {"op": "prompt"}
    assert sent.get("wait_ms") == (33000 if tell else None) and ("wait_ms" in sent) is tell


async def test_no_answer_at_all_is_unanswered_and_no_refusal() -> None:
    """RT-6.13 step 7: what the bridge did is not known then; its own error (`late` among them) is a refusal."""
    with pytest.raises(Unanswered) as got:
        await requests.request(_Bus(), "permission", {"op": "prompt"}, timeout=0.05, tell_wait=True)  # type: ignore[arg-type]
    assert isinstance(got.value, RequestError) and not got.value.refused
    with pytest.raises(RequestError) as late:
        await requests.request(_Bus({"error": "late: nothing was posted", "code": requests.LATE}), "permission",  # type: ignore[arg-type]
                               {"op": "prompt"}, tell_wait=True)
    assert late.value.refused and late.value.code == "late" and not isinstance(late.value, Unanswered)


# --- the prompt's own wait ------------------------------------------------------------------------

@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Host:
    return Host(monkeypatch, tmp_path)


def _waits(host: Host, monkeypatch: pytest.MonkeyPatch, *, short: float = 0.1) -> list[Obj]:
    """The bridge behind a host that waits as `requests.request` does: the kind's default, or what the
    caller names, then `Unanswered`. REQUEST_SEC is cut to `short`; the keywords of each request are kept."""
    monkeypatch.setattr(requests, "REQUEST_SEC", short)
    asked, bridge = [], host.bridge.request

    async def request(bus: Any, kind: str, payload: Obj | None = None, **kw: Any) -> Obj:
        asked.append(dict(kw))
        wait = kw.get("timeout") or requests.default_timeout(kind)
        try:
            return await asyncio.wait_for(bridge(bus, kind, payload, **kw), wait)
        except asyncio.TimeoutError:
            raise Unanswered(f"the bridge did not answer a {kind} request within {wait:.0f} s") from None

    monkeypatch.setattr(requests, "request", request)
    return asked


async def test_a_prompt_waits_its_own_time_and_states_it_and_a_note_keeps_five_seconds(
        host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7: the bridge's answer that comes after REQUEST_SEC but within PROMPT_SEC names the post,
    and a reaction on it counts; the line that closed it meanwhile goes out again once the bridge has it."""
    asked = _waits(host, monkeypatch)
    host.pins = trust.UNPINNED

    async def slow() -> None:
        await host.turn_ends()  # the note goes out while the bridge still sends the DM: "no open prompt"
        await asyncio.sleep(0.3)  # longer than a note may wait

    host.bridge.before = slow
    await host.asks()
    prompt, note = asked[0], asked[1]
    assert prompt["timeout"] == requests.PROMPT_SEC == requests.HISTORY_SEC and prompt["tell_wait"] is True
    assert "timeout" not in note and "tell_wait" not in note  # a note keeps REQUEST_SEC and states no wait
    assert promptrelay._relay.get(ID) is None and ("posting failed", "Unanswered") not in host.log
    assert [(n["ok"], n["close"]) for n in host.bridge.notes] == [(False, True), (True, True)]  # sent again


async def test_a_reaction_counts_once_the_late_answer_names_the_post(
        host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7: an answer later than REQUEST_SEC, within PROMPT_SEC; nothing else closed the prompt."""
    _waits(host, monkeypatch)
    host.pins = trust.UNPINNED

    async def slow() -> None:
        await asyncio.sleep(0.3)

    host.bridge.before = slow
    await host.asks()
    assert promptrelay._relay.get(ID) is not None and promptrelay._relay.get(ID).post_id == POST  # type: ignore[union-attr]
    await host.dm(emoji="+1")
    assert host.claude == ["allow"]


@pytest.mark.parametrize(("how", "told", "line"), [
    ({"emoji": "-1"}, "deny", None), ({"text": f"no {ID}", "root": POST}, "deny", None),
    ({"emoji": "+1"}, "allow", None), ({"text": f"yes {ID}", "root": POST}, "allow", None),
    ({"text": f"yes {ID}", "root": "q" * 26}, None, None),
    ({"text": f"yes {ID}"}, None, permission.older_yes(ID))], ids=str)
async def test_an_answer_that_waits_longer_than_settle_sec_is_held_and_counts_once_the_post_is_named(
        host: Host, monkeypatch: pytest.MonkeyPatch, how: Obj, told: str | None, line: str | None) -> None:
    """RT-6.13 step 7 (#1743): the person answers on the DM before the bridge's answer names its post. The
    answer holds up the people's other messages SETTLE_SEC at most, then waits beside them and is judged by
    the same rules once the post is named: under the prompt it counts, under another post not, and a yes as
    a message of its own, older than the bridge's answer, never."""
    monkeypatch.setattr(permission, "SETTLE_SEC", 0.05)
    host.pins = trust.UNPINNED

    async def answers_meanwhile() -> None:
        await within(host.dm(**how), 1)  # back long before the bridge answers: held
        assert host.claude == [] and promptrelay._relay.held
        await asyncio.sleep(0.2)

    host.bridge.after = answers_meanwhile
    await host.asks()
    assert host.claude == ([told] if told else []) and promptrelay._relay.held == []
    assert [n["text"] for n in host.bridge.notes if not n["close"]] == ([line] if line else [])
    assert ("answer held", "the bridge's word on a prompt's post is still out") in host.log


async def test_a_held_answer_is_judged_also_when_the_request_fails(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7 (#1743): the bridge's answer never comes; the held reaction is then on a post nobody
    knows, and the person is told under the prompt that it does not count."""
    monkeypatch.setattr(permission, "SETTLE_SEC", 0.05)
    host.pins, host.bridge.lost = trust.UNPINNED, True

    async def reacts() -> None:
        await within(host.dm(emoji="+1"), 1)

    host.bridge.after = reacts
    await host.asks()
    assert host.claude == [] and promptrelay._relay.held == [] and promptrelay._relay.get(ID) is not None
    assert [n["text"] for n in host.bridge.notes if not n["close"]] == [permission.unposted_answer(ID)]


async def test_a_held_thumbs_down_on_an_unknown_post_is_said_not_to_count(host: Host,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7 (#1743): as a held yes reaction, a held no reaction on a post nobody knows denies nothing
    and gets the line under the prompt."""
    monkeypatch.setattr(permission, "SETTLE_SEC", 0.05)
    host.pins, host.bridge.lost = trust.UNPINNED, True

    async def reacts() -> None:
        await within(host.dm(emoji="-1"), 1)
        assert promptrelay._relay.held

    host.bridge.after = reacts
    await host.asks()
    assert host.claude == [] and promptrelay._relay.held == [] and promptrelay._relay.get(ID) is not None
    assert [n["text"] for n in host.bridge.notes if not n["close"]] == [permission.unposted_answer(ID)]


async def test_one_open_request_holds_up_the_answers_behind_it_only_once(host: Host,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7: SETTLE_SEC is waited once per open request, not once per answer, so a written "stop"
    behind several answers to a prompt is not held up by each of them."""
    monkeypatch.setattr(permission, "SETTLE_SEC", 0.2)
    host.pins = trust.UNPINNED
    took: list[float] = []

    async def answers() -> None:
        start = time.monotonic()
        for _ in range(6):
            await within(host.dm(emoji="+1"), 1)
        took.append(time.monotonic() - start)
        assert len(promptrelay._relay.held) == 6

    host.bridge.after = answers
    await host.asks()
    assert took[0] < 0.6 and host.claude == ["allow"]


async def test_a_reaction_on_a_closed_prompts_post_is_neither_held_nor_said_to_miss_an_unposted_one(
        host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7 (#1743) beside RT-6.67 step 9: a closed prompt's post is known, so no request still out can
    name it, and a reaction on it is none on a prompt whose post the host never learned."""
    host.pins = trust.UNPINNED
    await host.asks()
    await host.turn_ends()  # POST is a closed prompt's now
    host.bridge.lost = True

    async def reacts() -> None:
        await within(host.dm(emoji="+1"), 1)
        assert promptrelay._relay.held == []

    host.bridge.after = reacts
    await host.asks(dict(BASH) | {"request_id": "fghij"})
    await host.dm(emoji="+1")
    assert host.claude == []
    assert [n["text"] for n in host.bridge.notes if not n["close"]] == []


async def test_a_prompt_that_waits_holds_up_no_other_prompt_no_turn_end_and_no_next_prompt(host: Host) -> None:
    """RT-6.13 steps 5 and 7: each prompt's request runs in a task of its own (channel.py); while one waits
    for the bridge up to PROMPT_SEC, a second prompt is relayed, the turn's end and the person's next prompt
    close what is open, and none of them waits for it."""
    go, calls = asyncio.Event(), []

    async def hangs() -> None:  # the first prompt's request only: the bridge has not answered it yet
        calls.append(1)
        if len(calls) == 1:
            await go.wait()

    host.bridge.before = hangs
    first = asyncio.create_task(promptrelay._permission_request(dict(BASH)))
    await once(lambda: bool(calls))
    await within(promptrelay._permission_request(dict(BASH) | {"request_id": "fghij"}), 1)
    assert promptrelay._relay.get("fghij") is not None
    server.permissions_left(host.port, 1e12)  # the person's next prompt: back at once
    await within(host.turn_ends(), 1)
    assert promptrelay._relay.get(ID) is None and promptrelay._relay.get("fghij") is None
    go.set()
    await within(first)
    assert host.bridge.open == set()  # the first prompt's line went out once its DM was there


async def test_after_the_bridges_late_the_prompt_is_taken_back(host: Host) -> None:
    """RT-6.13 step 7: `late` says the bridge posted nothing (the wait it was told had passed): nothing is
    open, and a reaction, a yes and a no count for nothing. With a bridge that never answers `late` (one
    before #1743) a lost answer keeps the prompt, as before (test_permission_console_races)."""
    host.bridge.refuse = "late: the agent had stopped waiting before this was posted; nothing was posted"
    real = host.bridge.request

    async def late(*a: Any, **kw: Any) -> Obj:
        try:
            return await real(*a, **kw)
        except RequestError as exc:
            if exc.refused and str(exc).startswith("late"):
                raise RequestError(str(exc), code=requests.LATE, refused=True) from None
            raise

    host.patch.setattr(requests, "request", late)
    await host.asks()
    assert promptrelay._relay.get(ID) is None
    for how in ({"emoji": "+1"}, {"text": f"no {ID}"}):
        await host.dm(**how)
    assert host.claude == []


# --- the answers held while a request is out -------------------------------------------------------

OTHER, ITS_POST = "fghij", "q" * 26  # a second prompt to the same person, and the post the bridge names for it


async def test_held_answers_wait_for_no_second_prompt_and_are_held_again_until_it_is_named(
        host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7 (#1743): two prompts to the same person. The first one's request ends while the second
    one's is still out: of the answers held meanwhile the first's counts at once, those that hang on the
    second's post are held again without SETTLE_SEC each, and they count once its post is named."""
    monkeypatch.setattr(permission, "SETTLE_SEC", 0.05)
    host.pins = trust.UNPINNED
    go, calls, answered = asyncio.Event(), [], []

    async def before() -> None:
        calls.append(1)
        if len(calls) == 1:  # the second prompt's request, out first: the bridge has not answered it yet
            await go.wait()

    async def after() -> None:  # the first prompt's request, while the second's is out
        if answered:
            return
        answered.append(1)
        await within(host.dm(emoji="-1"), 1)  # on the first prompt's post
        for _ in range(3):
            await within(host.dm(text=f"yes {OTHER}", root=ITS_POST), 1)
        assert len(promptrelay._relay.held) == 4
        monkeypatch.setattr(permission, "SETTLE_SEC", 5.0)  # what a wait per held answer would cost now

    host.bridge.before, host.bridge.after = before, after
    second = asyncio.create_task(promptrelay._permission_request(dict(BASH) | {"request_id": OTHER}))
    await once(lambda: bool(calls))
    await within(promptrelay._permission_request(dict(BASH)), 1)
    assert host.claude == ["deny"] and [(n["id"], n["ok"]) for n in host.bridge.notes] == [(ID, True)]
    assert len(promptrelay._relay.held) == 3  # the second prompt's, held again
    host.bridge.answer = {"v": 1, "post": ITS_POST}
    go.set()
    await within(second)
    assert [(p["request_id"], p["behavior"]) for p in host.conn.sent] == [(ID, "deny"), (OTHER, "allow")]
    assert promptrelay._relay.held == []


async def test_the_closing_line_goes_out_again_before_the_held_answers_are_judged(
        host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7 (#1743): the turn ended while the prompt's request was out, and a yes of its own was
    held. The closing line, which the bridge refused then, closes the DM's prompt once the bridge has it;
    the held yes's line (no open prompt) comes after it and closes nothing."""
    monkeypatch.setattr(permission, "SETTLE_SEC", 0.05)

    async def before() -> None:
        await within(host.dm(text=f"yes {ID}"), 1)  # held: it waits for this very request
        await host.turn_ends()  # the prompt is closed; the bridge has none yet and refuses the line

    host.bridge.before = before
    await host.asks()
    notes = [(n["text"], n["ok"]) for n in host.bridge.notes]
    closing = notes[0][0]
    assert notes[:2] == [(closing, False), (closing, True)]
    assert len(notes) == 3 and notes[2][0].startswith(f"No open permission prompt `{ID}`") and not notes[2][1]


async def test_past_held_max_the_oldest_held_answer_is_dropped_and_the_relay_log_says_so(
        host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 steps 6 and 7 (#1743): at most HELD_MAX answers are held; the one pushed out is logged."""
    monkeypatch.setattr(permission, "SETTLE_SEC", 0.001)

    async def answers() -> None:
        for _ in range(permission.HELD_MAX + 1):
            await within(host.dm(text=f"yes {ID}", root=ITS_POST), 1)
        assert len(promptrelay._relay.held) == permission.HELD_MAX

    host.bridge.after = answers
    await host.asks()
    dropped = [line for line in host.log if line[0] == "held answer dropped"]
    assert dropped == [("held answer dropped", f"more than {permission.HELD_MAX} answers held, the oldest goes")]
