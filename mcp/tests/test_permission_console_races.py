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
from prompt_host import BASH, ID, KEY, POST, Host, deny, pinned_state, ref_of, signed
from test_natsbus import Rig, _api, _consumer_specs, until
from test_permission_prompt_vectors import VECTORS, ids
from test_planb_piece1 import _record
from test_planb_piece6 import Recording

from choirbus import approvals, channel, keystore, ownerkeys, permission, server, trust
from choirbus.nats_port import NatsPort
from choirbus.natsbus import Attestation, NatsSettings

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
        while not self.reached.is_set():
            await asyncio.sleep(0.005)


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
    await server._permission_request(dict(BASH))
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
        server._relay.pending.clear()
        raise approvals.SignedObjectError("signature", "x")

    host.patch.setattr(approvals, "verify_verdict", verify)
    await host.answered(signed(asked))
    assert host.claude == [] and host.bridge.notes == []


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
    await waiting[0]
    assert host.claude == ([told] if told else [])


async def test_an_answer_under_a_known_post_waits_for_no_other_prompt() -> None:
    """The people's other messages come behind it, so a second prompt whose request is out holds up nothing."""
    relay = permission.Relay()
    first, second = relay.add("abcde", "Bash"), relay.add("fghij", "Bash")
    first.post_id = POST
    await asyncio.wait_for(relay.settled(POST), 0.5)
    waiting = asyncio.create_task(relay.settled("q" * 26))
    await asyncio.sleep(0.01)
    first.asked.set()
    await asyncio.sleep(0.01)
    assert not waiting.done()
    second.asked.set()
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


@pytest.mark.parametrize(("how", "told"), [({"text": f"yes {ID}"}, "allow"), ({"text": f"no {ID}", "root": POST}, "deny"),
                                           ({"text": f"yes {ID}", "root": POST}, None), ({"emoji": "+1"}, None),
                                           ({"emoji": "-1"}, None)])
async def test_after_a_lost_answer_the_dm_counts_by_the_id_it_names(host: Host, how: Obj, told: str | None) -> None:
    """Nobody knows the prompt's post: a yes under some post, or a reaction on one, does not count."""
    host.pins, host.bridge.lost = trust.UNPINNED, True
    await host.asks()
    await host.dm(**how)
    assert host.claude == ([told] if told else [])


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
    host.patch.setattr(server, "_relay", permission.Relay())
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
    while host.is_open():
        await asyncio.sleep(0.005)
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
    server._relay.pending.clear()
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
    monkeypatch.setattr(server, "_relay", permission.Relay())
    monkeypatch.setattr(server, "_pusher", pusher)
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
    await rig.admin.flush()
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
        await server._permission_request(dict(BASH))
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
