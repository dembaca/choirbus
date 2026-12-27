"""RT-6.13 step 11, ADR-022's amendment of 2026-12-23 (#1380): a permission prompt that closes, runs out or comes
again while its answer, its request or its signature's check is under way, and each case of the design's point 9 at
the wired host (prompt_host.Host)."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fakes import WORK, FakeRegistrar
from prompt_host import (
    BASH,
    ID,
    KEY,
    OTHER_KEY,
    OWNER,
    ASKED,
    POST,
    Host,
    deny,
    once,
    pinned_state,
    ref_of,
    signed,
    within,
)
from test_natsbus import Rig, _api, _consumer_specs, until, server_has_subs
from test_permission_prompt_vectors import VECTORS, ids
from test_planb_piece1 import _record
from test_planb_piece6 import Recording

from choirbus import (
    approvals,
    channel,
    keystore,
    natsbus,
    ownerkeys,
    permission,
    requests,
    promptrelay, server,
    trust,
)
from choirbus.nats_port import NatsPort, NatsPortError
from choirbus.natsbus import Attestation, NatsBusError, NatsSettings, PublishRefused
from choirbus.requests import RequestError

Obj = dict[str, Any]


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Host:
    return Host(monkeypatch, tmp_path)


class Held:
    """The check of a signature, stopped at its end: all is verified, the nonce spent, the word not out."""

    def __init__(self, host: Host) -> None:
        self.reached, self.go = threading.Event(), threading.Event()
        self.calls, real = 0, approvals.verify_verdict

        def verify(*a: Any, **k: Any) -> approvals.VerifiedVerdict:
            self.calls += 1
            got = real(*a, **k)
            self.reached.set()
            assert self.go.wait(10)
            return got

        host.patch.setattr(approvals, "verify_verdict", verify)

    async def at_the_end(self) -> None:
        await once(self.reached.is_set)


@pytest.fixture
def held(host: Host) -> Iterator[Held]:
    stopped = Held(host)
    yield stopped
    stopped.go.set()


# --- while the signature is checked -------------------------------------------------------------

async def test_the_people_go_on_while_a_signature_is_checked(host: Host, held: Held) -> None:
    asked, heard = await host.asks(), []
    host.bus._on_person = heard.append
    await asyncio.wait_for(host.hears(signed(asked)), 1)
    await held.at_the_end()
    host.bus.on_answer = heard.append
    body = {"v": 1, "kind": "answer", "ask": 5, "choice": "go", "card": "c" * 64, "name": "ann"}
    await asyncio.wait_for(host.hears(body), 1)
    assert len(heard) == 1 and host.claude == []
    held.go.set()
    await host.settle()
    assert host.claude == ["allow"]


async def test_the_turn_that_ends_meanwhile_leaves_no_allow_and_the_nonce_spent(host: Host, held: Held) -> None:
    """Rule 5: the prompt closed between the check and the take."""
    await host.hears(signed(await host.asks()))
    await held.at_the_end()
    await host.turn_ends()
    held.go.set()
    await host.settle()
    assert host.claude == [] and host.spent() == 1 and host.bridge.told() == [(True, "terminal")]
    assert ("verdict refused", "the prompt closed meanwhile") in host.log


async def test_a_no_that_comes_meanwhile_wins(host: Host, held: Held) -> None:
    await host.hears(signed(await host.asks()))
    await held.at_the_end()
    await host.dm(f"no {ID}")
    held.go.set()
    await host.settle()
    assert host.claude == ["deny"] and host.bridge.told() == [(True, "denied")]


async def test_an_allow_never_reaches_another_prompt_with_the_same_id(host: Host, held: Held) -> None:
    """Claude Code's five letters can come again: the new prompt is not the one that was signed."""
    await host.hears(signed(await host.asks()))
    await held.at_the_end()
    await host.asks(BASH | {"input_preview": '{"command": "rm -rf /"}'})
    held.go.set()
    await host.settle()
    assert host.claude == [] and host.is_open()


async def test_a_new_prompt_ends_the_old_one_of_its_id_before_it_is_relayed(host: Host) -> None:
    """While the new one is still looked at, or never goes out, a yes to the old one would reach it."""
    asked = await host.asks()
    host.fake.pieces = frozenset({7})
    await promptrelay._permission_request(dict(BASH))
    host.fake.pieces = frozenset({10, 14})
    await host.answered(signed(asked))
    assert host.claude == [] and host.spent() == 0


async def test_a_prompt_that_runs_out_meanwhile_is_not_allowed(host: Host, held: Held) -> None:
    await host.hears(signed(await host.asks()))
    await held.at_the_end()
    real = time.time
    host.patch.setattr(permission.time, "time", lambda: real() + permission.MAX_AGE_SEC + 1)
    held.go.set()
    await host.settle()
    assert host.claude == []


async def test_a_refusal_after_the_prompt_closed_is_not_told(host: Host) -> None:
    asked = await host.asks()

    def verify(*_a: Any, **_k: Any) -> None:
        promptrelay._relay.pending.clear()
        raise approvals.SignedObjectError("signature", "x")

    host.patch.setattr(approvals, "verify_verdict", verify)
    await host.answered(signed(asked))
    assert host.claude == [] and host.bridge.notes == []


@pytest.mark.parametrize("change", ["another owner", "no owner", "no pin and no owner", "the pin is gone", "another key is pinned",
                                    "the pin ran out", "the pins are not read"])
async def test_what_changed_while_the_signature_was_checked_refuses_it(host: Host, held: Held, change: str) -> None:
    """The check said yes to what held when it began; the nonce is spent all the same."""
    await host.hears(signed(await host.asks()))
    await held.at_the_end()
    if change == "another owner":
        host.fake.attestations["agent-a"] = Attestation("bob", "bob", ((OWNER, "ann"), ("bob", "bob")), False, 1e12)
    elif change.endswith("no owner"):
        host.fake.attestations.clear()
        host.pins = host.pins if change == "no owner" else trust.UNPINNED
    else:
        host.pins = {"the pin is gone": trust.UNPINNED, "another key is pinned": pinned_state(OTHER_KEY),
                     "the pin ran out": pinned_state(until=int(time.time()) - 1),
                     "the pins are not read": trust.State(True, (), problem="not read yet")}[change]
    held.go.set()
    await host.settle()
    assert host.claude == [] and host.is_open() and host.spent() == 1
    # the owner is told, as of a bad signature; somebody who is not the owner any more hears nothing
    assert host.bridge.told() == ([] if change.endswith("owner") else [(False, "refused")])


async def test_an_error_in_the_last_look_refuses(host: Host) -> None:
    asked = await host.asks()

    def broken(_got: Any) -> bool:
        raise OSError("x")

    host.patch.setattr(host.port, "permission_still_pinned", broken)
    await host.answered(signed(asked))
    assert host.claude == [] and host.is_open() and ("verdict refused", "the signature: OSError") in host.log


async def test_the_line_about_a_refused_signature_holds_up_no_good_one(host: Host) -> None:
    asked, bridge_answers = await host.asks(), asyncio.Event()
    real = host.port.permission_note

    async def slow(*a: Any, **k: Any) -> None:
        if not k["close"]:
            await bridge_answers.wait()
        await real(*a, **k)

    host.patch.setattr(host.port, "permission_note", slow)
    for _ in range(3):
        await host.hears(signed(asked | {"call": '{"command":"ls"}'}))
    await host.hears(signed(asked))
    try:
        await once(lambda: host.claude == ["allow"])
    finally:
        bridge_answers.set()
    await host.settle()


async def test_a_refused_signature_leaves_the_prompt_open_for_the_next(host: Host) -> None:
    asked = await host.asks()
    await host.answered(signed(asked | {"call": '{"command":"ls"}'}))
    assert host.claude == [] and host.bridge.told() == [(False, "refused")]
    await host.answered(signed(asked))
    assert host.claude == ["allow"] and host.bridge.told() == [(False, "refused"), (True, "allowed")]


# --- while the request is out -------------------------------------------------------------------

async def _answer_in_between(host: Host, when: str, act: Callable[[], Awaitable[None]]) -> None:
    async def step() -> None:
        await act()
    setattr(host.bridge, when, step)
    await host.asks()


async def _signs(host: Host) -> None:
    await host.answered(signed(host.bridge.prompts[-1]))


async def _denies(host: Host) -> None:
    await host.answered(deny(ref_of(host.bridge.prompts[-1])))


@pytest.mark.parametrize(("act", "told"), [(_signs, "allow"), (_denies, "deny"), (lambda h: h.dm(f"no {ID}"), "deny")],
                         ids=["a signed yes", "a no in the console", "a no in the DM"])
async def test_an_answer_counts_before_the_bridges_own(host: Host, act: Any, told: str) -> None:
    """The DM and the button are there before the host hears that they are."""
    await _answer_in_between(host, "after", lambda: act(host))
    assert host.claude == [told] and not host.is_open()
    assert host.bridge.told() == [(True, {"allow": "allowed", "deny": "denied"}[told])]


@pytest.mark.parametrize(("how", "told"), [({"emoji": "-1"}, "deny"), ({"text": f"no {ID}", "root": POST}, "deny"),
                                           ({"emoji": "+1"}, "allow"), ({"text": f"yes {ID}", "root": POST}, "allow"),
                                           ({"text": f"yes {ID}", "root": "q" * 26}, None)])
async def test_an_answer_under_the_post_waits_for_the_posts_name(host: Host, how: Obj, told: str | None) -> None:
    host.pins, waiting = trust.UNPINNED, []

    async def reacts() -> None:
        waiting.append(asyncio.create_task(host.dm(**how)))
        await asyncio.sleep(0.01)
        assert host.claude == []

    host.bridge.after = reacts
    await host.asks()
    await within(waiting[0])
    assert host.claude == ([told] if told else [])


async def _while_the_request_is_out(host: Host, step: Callable[[], Awaitable[None]]) -> None:
    async def at_once() -> None:
        await asyncio.wait_for(step(), 0.5)
    host.bridge.after = at_once
    await host.asks()
    assert not [reason for what, reason in host.log if what == "posting failed"]  # a step that had to wait


@pytest.mark.parametrize("how", [{"text": "danke"}, {"text": "danke", "root": POST}, {"emoji": "tada"},
                                 {"emoji": "+1", "sender": "bob"}, {"text": f"yes {ID}", "root": POST, "sender": "bob"},
                                 {"text": "no zzzzz", "root": POST}, {"text": f"no {ID}"},
                                 {"text": f"yes {ID}", "sender": "bob"}, {"text": "yes zzzzz"}], ids=str)
async def test_a_message_that_is_no_answer_under_the_post_waits_for_nothing(host: Host, how: Obj) -> None:
    """A remark, another person's answer, one to another id and a no as a message of its own: the home's
    other messages come behind it. Of the messages of their own only the asked person's yes with this very
    id waits (RT-6.13 step 7)."""
    await _while_the_request_is_out(host, lambda: host.dm(**how))


@pytest.mark.parametrize(("ends", "still_open"), [("named", True), ("refused", False), ("lost", True)])
async def test_a_yes_of_its_own_from_while_the_request_is_out_never_counts(
        host: Host, ends: str, still_open: bool) -> None:
    """RT-6.13 step 7: a `yes <id>` as a message of its own that is there before the bridge's answer was
    not written to this prompt, whose DM the person had not seen. It waits only so that its line lands
    under the right post: the bridge names the post and the person is asked to answer again, or it
    refused the prompt and nothing is open, or its answer was lost and the person is sent to the terminal."""
    host.pins, waiting = trust.UNPINNED, []
    host.bridge.lost, host.bridge.refuse = ends == "lost", "already open" if ends == "refused" else ""

    async def says_yes() -> None:
        waiting.append(asyncio.create_task(host.dm(f"yes {ID}")))
        await asyncio.sleep(0.01)
        assert host.claude == [] and not waiting[0].done()

    host.bridge.before = says_yes
    await host.asks()
    await within(waiting[0])
    assert host.claude == [] and host.is_open() is still_open
    lines = [n["text"] for n in host.bridge.notes if not n["close"]]
    assert lines == {"named": [permission.older_yes(ID)], "lost": [permission.unposted_yes(ID)], "refused": []}[ends]
    if ends == "named":  # one line, also for a second one; a yes written after the bridge's answer counts
        await host.dm(f"yes {ID}", at=ASKED)
        assert len(host.bridge.notes) == 1 and host.claude == []
        await host.dm(f"yes {ID}")
        assert host.claude == ["allow"]


@pytest.mark.parametrize(("how", "told"), [({"text": f"yes {ID}"}, []), ({"text": f"yes {ID}", "root": POST}, ["allow"]),
                                           ({"emoji": "+1"}, ["allow"]), ({"text": f"no {ID}"}, ["deny"])], ids=str)
async def test_a_yes_of_its_own_stamped_before_the_bridges_answer_and_delivered_after_it_does_not_count(
        host: Host, how: Obj, told: list[str]) -> None:
    """RT-6.13 step 7: for a `yes <id>` as a message of its own the prompt's time is the moment the
    bridge's answer arrives. A reply under the post, a reaction on it and a no keep the time of the add."""
    host.pins = trust.UNPINNED

    async def time_passes() -> None:
        host.fake.server_now = ASKED + 10

    host.bridge.after = time_passes
    await host.asks()
    await host.dm(**how, at=ASKED + 5)
    assert host.claude == told
    if not told:
        assert [n["text"] for n in host.bridge.notes] == [permission.older_yes(ID)]
        await host.dm(**how, at=ASKED + 15)
        assert host.claude == ["allow"]


async def test_a_yes_of_its_own_that_waits_holds_up_no_message_that_is_handled_beside_it(host: Host) -> None:
    """RT-6.13 step 7: only that yes waits; a remark handled meanwhile is through at once."""
    host.pins, waiting = trust.UNPINNED, []

    async def both() -> None:
        waiting.append(asyncio.create_task(host.dm(f"yes {ID}")))
        await asyncio.sleep(0.01)
        await asyncio.wait_for(host.dm("danke"), 0.5)
        await asyncio.wait_for(host.dm(f"no {ID}", sender="bob"), 0.5)
        assert not waiting[0].done()

    host.bridge.before = both
    await host.asks()
    await within(waiting[0])
    assert host.claude == [] and host.is_open()


async def test_an_answer_waits_only_for_a_request_that_could_name_its_post() -> None:
    relay = permission.Relay()
    first, second, third = (relay.add(rid, "Bash", to=to) for rid, to in (("abcde", "ann"), ("fghij", "ann"), ("kmnop", "bob")))
    await asyncio.wait_for(relay.settled("q" * 26, "ann"), 0.5)  # no request was written yet
    for prompt in (first, second, third):
        prompt.went_out()
    first.post_id = POST
    first.asked.set()
    await asyncio.wait_for(relay.settled(POST, "ann"), 0.5)  # a known post
    await asyncio.wait_for(relay.settled("q" * 26, "ann", "abcde"), 0.5)  # the id of an answered one
    waiting = asyncio.create_task(relay.settled("q" * 26, "ann"))
    await asyncio.sleep(0.01)
    assert not waiting.done()
    second.asked.set()  # the third went to somebody else
    await asyncio.wait_for(waiting, 0.5)


async def test_the_line_that_closes_a_prompt_the_bridge_has_not_made_yet_goes_out_again(host: Host) -> None:
    """The turn ends while the request is out: "no open prompt" at first, and once more after the answer."""
    await _answer_in_between(host, "before", host.turn_ends)
    assert [(n["ok"], n["close"], n["outcome"]) for n in host.bridge.notes] == [
        (False, True, "terminal"), (True, True, "terminal")]
    assert host.bridge.open == set() and not host.is_open()


async def test_a_line_the_bridge_took_goes_out_once(host: Host) -> None:
    await _answer_in_between(host, "after", host.turn_ends)
    assert host.bridge.told() == [(True, "terminal")] and len(host.bridge.notes) == 1


async def test_after_a_lost_answer_the_prompt_stays_open_and_an_answer_counts(host: Host) -> None:
    host.bridge.lost = True
    asked = await host.asks()
    assert host.is_open() and ("posting failed", "RequestError") in host.log
    await host.answered(signed(asked))
    assert host.claude == ["allow"] and host.bridge.told() == [(True, "allowed")]


async def test_after_a_lost_answer_a_closing_line_goes_out_again_too(host: Host) -> None:
    host.bridge.lost = True
    await _answer_in_between(host, "before", host.turn_ends)
    assert [n["ok"] for n in host.bridge.notes] == [False, True]


@pytest.mark.parametrize(("how", "told"), [({"text": f"yes {ID}"}, None), ({"text": f"no {ID}"}, "deny"),
                                           ({"text": f"no {ID}", "root": POST}, "deny"),
                                           ({"text": f"yes {ID}", "root": POST}, None), ({"emoji": "+1"}, None),
                                           ({"emoji": "-1"}, None)])
async def test_after_a_lost_answer_the_dm_counts_by_the_id_it_names(host: Host, how: Obj, told: str | None) -> None:
    """Nobody knows the prompt's post: a yes does not count, as a message of its own (RT-6.13 step 7),
    under some post or as a reaction; a no with the id does. Each that does not count gets a line under the
    prompt, a reply and a reaction too (#1743), since it may have been on the prompt's DM."""
    host.pins, host.bridge.lost = trust.UNPINNED, True
    await host.asks()
    await host.dm(**how)
    assert host.claude == ([told] if told else [])
    line = permission.unposted_answer(ID) if "emoji" in how else permission.unposted_yes(ID)
    assert [n["text"] for n in host.bridge.notes if not n["close"]] == ([] if told else [line])


async def test_only_an_explicit_refusal_takes_the_prompt_back(host: Host) -> None:
    host.bridge.refuse = "16 prompts are open"
    await _answer_in_between(host, "before", lambda: asyncio.sleep(0))
    assert not host.is_open()
    await host.answered(signed(host.bridge.prompts[-1]))
    assert host.claude == [] and host.bridge.notes == []


async def test_a_refused_prompt_gets_no_second_closing_line(host: Host) -> None:
    host.bridge.refuse = "16 prompts are open"
    await _answer_in_between(host, "before", host.turn_ends)
    assert len(host.bridge.notes) == 1


@pytest.mark.parametrize("failed", [NatsPortError("no bridge"), RequestError("the bus is not connected"),
                                    ValueError("the permission request's body is larger than its kind may be"),
                                    NatsBusError("not connected")], ids=lambda e: str(e))
@pytest.mark.parametrize("turn_ends", [False, True])
async def test_a_request_that_never_went_out_takes_the_prompt_back(host: Host, failed: Exception, turn_ends: bool) -> None:
    host.bridge.unsent = failed
    host.bridge.before = host.turn_ends if turn_ends else None
    asked = await host.asks()
    assert not host.is_open() and ("posting failed", type(failed).__name__) in host.log
    assert len(host.bridge.notes) == int(turn_ends)  # the turn's own line, and never once more
    host.bridge.notes.clear()
    await host.answered(signed(asked))
    assert host.claude == [] and host.spent() == 0


async def test_a_request_the_nats_server_refused_takes_the_prompt_back(host: Host) -> None:
    host.bridge.fails = PublishRefused("publish refused by the server: no permission for it")
    await host.asks()
    assert not host.is_open()


@pytest.mark.parametrize("how", ["the connection stopped", "no post in the answer"])
async def test_a_request_the_bridge_may_have_keeps_the_prompt(host: Host, how: str) -> None:
    if how == "the connection stopped":
        host.bridge.fails = NatsBusError("the connection stopped answering; the post may have arrived")
    else:
        host.bridge.answer = {"v": 1}
    asked = await host.asks()
    assert host.is_open() and any(what == "posting failed" for what, _ in host.log)
    await host.answered(signed(asked))
    assert host.claude == ["allow"]


async def test_a_line_sent_again_never_closes_a_new_prompt_with_the_same_id(host: Host) -> None:
    """The turn ends and Claude Code asks again under the id while the first request is still out."""
    async def ends_and_asks_again() -> None:
        host.bridge.before = None
        await host.turn_ends()
        await host.asks()

    await _answer_in_between(host, "before", ends_and_asks_again)
    assert host.is_open() and len(host.bridge.prompts) == 2
    assert [n["ok"] for n in host.bridge.notes] == [False]


async def test_a_first_line_never_closes_a_new_prompt_with_the_same_id(host: Host) -> None:
    """Claude Code asks again between the no that reached it and the line under the old prompt."""
    await host.asks()
    real = host.conn.notify

    async def asks_again(method: str, params: Obj) -> None:
        await real(method, params)
        await host.asks()

    host.patch.setattr(host.conn, "notify", asks_again)
    await host.dm(f"no {ID}")
    assert host.claude == ["deny"] and host.is_open() and host.bridge.notes == []


async def test_a_prompt_that_ran_out_is_told_as_lapsed(host: Host) -> None:
    await host.asks()
    real = time.time
    host.patch.setattr(permission.time, "time", lambda: real() + permission.MAX_AGE_SEC + 1)
    await host.dm(f"no {ID}")
    assert host.claude == [] and host.bridge.told() == [(True, "lapsed")]
    await host.dm("no zzzzz")
    assert "outcome" not in host.bridge.notes[-1]  # nobody knows what became of that one


# --- the design's point 9, and the other cases of the contract ----------------------------------

async def _signed_yes(host: Host) -> None:
    await host.answered(signed(await host.asks()))


async def _long_comment(host: Host) -> None:
    asked = await host.asks({"request_id": ID, "tool_name": "mcp__issues__comment", "description": "",
                             "input_preview": json.dumps({"issue": 7, "comment": "word " * 100})})
    assert "word word" not in asked["text"] and "word word" in asked["call"]
    await host.answered(signed(asked))


async def _after_the_turn(host: Host) -> None:
    asked = await host.asks()
    await host.turn_ends()
    await host.answered(signed(asked))


async def _after_a_restart(host: Host) -> None:
    asked = await host.asks()
    host.patch.setattr(promptrelay, "_relay", permission.Relay())
    await host.answered(signed(asked))


async def _bridge_restarts(host: Host) -> None:
    asked = await host.asks()
    host.bridge.open.clear()  # it knows the prompt no more, so it refuses the line under it
    await host.answered(signed(asked))


async def _nothing(host: Host) -> None:
    await host.asks()


async def _replayed(host: Host) -> None:
    """Spent the first time, it stays so: for the closed prompt, and for a new one of the same id and call."""
    body = signed(await host.asks())
    await host.answered(body)
    assert host.claude == ["allow"] and host.bridge.told() == [(True, "allowed")]
    host.conn.sent.clear()
    await host.answered(body)
    host.bridge.notes.clear()
    assert host.claude == []
    again = await host.asks()
    await host.answered(body)
    assert again["call"] and host.is_open() and host.bridge.told() == [(False, "refused")]
    host.bridge.notes.clear()


async def _two_browsers(host: Host) -> None:
    asked = await host.asks()
    first, second = signed(asked), signed(asked)
    await host.hears(first)
    await once(lambda: not host.is_open())
    host.from_here()
    await host.answered(second)


async def test_two_browsers_at_once_spend_one_nonce(host: Host) -> None:
    asked = await host.asks()
    await host.hears(signed(asked))
    await host.hears(signed(asked))
    await host.settle()
    assert host.claude == ["allow"] and host.spent() == 1 and host.bridge.told() == [(True, "allowed")]


async def _a_day_later(host: Host) -> None:
    asked, real = await host.asks(), time.time
    host.patch.setattr(permission.time, "time", lambda: real() + permission.MAX_AGE_SEC + 1)
    await host.answered(signed(asked))


async def _denied(host: Host) -> None:
    await host.answered(deny(ref_of(await host.asks())))


async def _denied_unnamed(host: Host) -> None:
    await host.asks()
    await host.answered(deny())


async def _denied_another(host: Host) -> None:
    await host.asks()
    await host.answered(deny("0" * 64))


async def _unsigned(host: Host) -> None:
    body = signed(await host.asks())
    del body["proof"]
    await host.answered(body)


async def _refused(host: Host) -> None:
    await host.answered(signed(await host.asks(), tool="Write"))


async def _anothers(host: Host) -> None:
    await host.answered(signed(await host.asks()), sender="bob")


async def _closes_in_between(host: Host) -> None:
    held = Held(host)
    await test_the_turn_that_ends_meanwhile_leaves_no_allow_and_the_nonce_spent(host, held)


async def _yes_in_the_dm(host: Host) -> None:
    await host.asks()
    await host.dm(f"yes {ID}")


async def _yes_without_pins(host: Host) -> None:
    host.pins = trust.UNPINNED
    await _yes_in_the_dm(host)


async def _unknown_in_the_dm(host: Host) -> None:
    await host.asks()
    promptrelay._relay.pending.clear()
    await host.dm(f"no {ID}")


CASES: dict[str, Callable[[Host], Awaitable[None]]] = {
    "The DM shows a size, the console the whole value": _long_comment,
    "The terminal answered, the turn goes on": _signed_yes,
    "The turn ended": _after_the_turn,
    "The host's server restarts": _after_a_restart,
    "The bridge restarts": _bridge_restarts,
    "The NATS server restarts": _nothing,
    "A verdict is replayed": _replayed,
    "Two browsers answer": _two_browsers,
    "A yes after 24 hours": _a_day_later,
    "A deny in the console": _denied,
    "A deny that names no prompt": _denied_unnamed,
    "A deny that names another prompt with the same id": _denied_another,
    "An allow without a signature, at every level of Signed approvals": _unsigned,
    "An allow whose signature the host refuses": _refused,
    "The same from another person's anchor": _anothers,
    "The prompt closes between the check and the allow": _closes_in_between,
    "A yes in the DM on a host that pins keys": _yes_in_the_dm,
    "A yes in the DM on a host that pins no key": _yes_without_pins,
    "A closing note without an outcome": _unknown_in_the_dm,
}


@pytest.mark.parametrize("case", VECTORS["outcomes"]["cases"], ids=ids)
async def test_each_case_ends_at_the_host_as_the_contract_says(host: Host, case: Obj) -> None:
    """Rule 6: `claude`, `nonce` and `note` of every row; a case the file gains fails here until it is played."""
    await CASES[case["when"]](host)
    assert host.claude == ([case["claude"]] if case["claude"] else [])
    assert host.spent() == (1 if case["nonce"] else 0)
    notes = [{k: v for k, v in n.items() if k in ("close", "outcome")} for n in host.bridge.notes]
    assert notes == ([case["note"]] if case["note"] else [])


def test_every_case_of_the_contract_is_played() -> None:
    assert set(CASES) == {c["when"] for c in VECTORS["outcomes"]["cases"]}


# --- against a real server ----------------------------------------------------------------------

async def test_a_request_says_when_it_is_written_and_not_before(rig: Rig) -> None:
    """What `Pending.out` rests on: nothing is said of a request that is too large or finds no connection,
    all of one that only lacks its answer, and the NATS server's refusal has a name of its own."""
    bus, _ = await rig.agent("alice")
    written: list[str] = []

    async def ask(what: str, **kw: Any) -> None:
        await requests.request(bus, "permission", written=lambda: written.append(what), timeout=0.2, **kw)

    with pytest.raises(ValueError):
        await ask("too large", payload={"text": "x" * natsbus.MAX_BODY})
    with pytest.raises(RequestError, match="did not answer"):
        await ask("no answer")
    with pytest.raises(PublishRefused):
        await ask("refused", prefix="not.mine")
    bus._connected = False
    with pytest.raises(RequestError, match="not connected"):
        await ask("no connection")
    bus._ready.set()
    with pytest.raises(NatsBusError, match="not connected"):
        await bus._publish("req.permission.x", b"{}", lambda: written.append("gone meanwhile"))
    assert written == ["no answer", "refused"]


async def test_against_a_real_server_a_signed_yes_from_the_console_releases_the_call(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The signal with piece 14, the request with the new keys, `bus.ans.home.<owner>` on the people's
    consumer, the line with its outcome; a yes without its proof before it does nothing."""
    name = rig.names["alice"]
    for stream, cname, cfg in _consumer_specs(name, ["home"], {}):
        if cname.endswith("_presence"):
            cfg = cfg | {"filter_subjects": [*cfg["filter_subjects"], "presence.bridge.home.v1"]}
        await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.{stream}.{cname}", {"stream_name": stream, "config": cfg})
    hu = {"durable_name": f"{name}_hu_home", "deliver_subject": f"deliver.{name}.hu.home", "ack_policy": "none",
          "deliver_policy": "new", "filter_subjects": ["bus.hu.home.*", "bus.ans.home.*"], "metadata": {"agent": name}}
    await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.BUS.{name}_hu_home", {"stream_name": "BUS", "config": hu})
    inner = Recording(FakeRegistrar())
    inner.registrar.session = inner.registrar.info
    port = NatsPort(NatsSettings(servers=(rig.url,), home="home"), ("home",),  # type: ignore[arg-type]
                    bus_options={"heartbeat_sec": 0.2})
    port._nonces = approvals.NonceStore(keystore.HostFile(tmp_path / "login"))
    sent: list[Obj] = []

    class Conn:
        async def notify(self, _method: str, params: Obj) -> None:
            sent.append(params)

    pusher = channel.Pusher()
    pusher.connection = Conn()  # type: ignore[assignment]
    monkeypatch.delenv("CB_RESPONSIBLE_HUMAN", raising=False)
    monkeypatch.setattr(server, "_get_client", lambda: port)
    monkeypatch.setattr(promptrelay, "_relay", permission.Relay())
    monkeypatch.setattr(promptrelay, "_pusher", pusher)
    monkeypatch.setattr(ownerkeys, "overlay", lambda base, now=None: pinned_state(anchor="alice"))
    server.wire_nats(port)
    asked: list[Obj] = []

    async def bridge(msg: Any) -> None:
        body = json.loads(msg.data)
        asked.append(body["payload"])
        result = {"v": 1, "post": POST} if body["payload"]["op"] == "prompt" else {"v": 1, "posted": True}
        await rig.admin.publish(f"deliver.{name}.req.{body['request']}", json.dumps(
            {"v": 1, "request": body["request"], "kind": body["kind"], "part": 1, "last": True, "result": result}).encode())
    sub = await rig.admin.subscribe(f"req.permission.{name}", cb=bridge)
    await server_has_subs(rig.admin)
    await _record(rig, "alice", {"home": WORK})
    await port.start(rig.logins["alice"], owner="alice")
    try:
        bus = port._bus
        assert bus is not None
        monkeypatch.setattr(bus, "attestation_of", lambda agent: Attestation("alice", "alice", (("alice", "alice"),), False, 1e12))
        now = int(time.time())
        await rig.admin.publish("presence.bridge.home.v1", json.dumps(
            {"v": 1, "home": "home", "people": True, "iat": now, "exp": now + 180, "pieces": [10, 14]}).encode())
        await rig.admin.flush()
        await until(lambda: 14 in bus.bridge_pieces("home"), what="the bridge's signal naming piece 14")
        await promptrelay._permission_request(dict(BASH))
        assert asked[0]["allow"] == "signed"
        good = signed(asked[0], KEY, signer="alice", agent=name) | {"agent": name}
        for body in ({k: v for k, v in good.items() if k != "proof"}, good):
            await rig.admin.publish("bus.ans.home.alice", json.dumps(body).encode())
        await rig.admin.flush()
        await until(lambda: len(asked) == 2, what="the line under the prompt")
        assert sent == [{"request_id": ID, "behavior": "allow"}]
        assert (asked[1]["close"], asked[1]["outcome"]) == (True, "allowed")
    finally:
        await sub.unsubscribe()
        await port.stop()
