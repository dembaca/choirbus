"""RT-6.13 step 11, ADR-022's amendment of 2026-12-23 (#1380): a permission prompt answered in the console, at the
wired host (prompt_host.Host): what counts and what does not, on every host and by every way, and what goes over the
wire. The races are in test_permission_console_races.py."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from prompt_host import BASH, HOME, ID, KEY, OTHER_KEY, OWNER, POST, WRITE, Host, deny, pinned_state, ref_of, signed
from test_permission_prompt_vectors import CHAINS, VECTORS, ids, raw_of
from test_planb_piece7 import ALL_PIECES

from choirbus import (
    approvallevel,
    approvals,
    natsbus,
    permission,
    promptoffer,
    requests,
    secret_scan,
    promptrelay, session_file,
    signedobj,
    stats,
    trust,
)

Obj = dict[str, Any]


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Host:
    return Host(monkeypatch, tmp_path)


# --- an allow counts by its signature alone -----------------------------------------------------

async def test_a_signed_allow_releases_the_call_once(host: Host) -> None:
    asked = await host.asks()
    assert asked["allow"] == "signed" and asked["call"] == '{"command":"rm -rf build"}'
    await host.answered(signed(asked))
    assert host.claude == ["allow"] and not host.is_open() and host.spent() == 1
    assert host.bridge.told() == [(True, "allowed")]
    assert ("verdict sent", "allow by ann, in the console") in host.log


def _without(body: Obj, *keys: str) -> Obj:
    return {k: v for k, v in body.items() if k not in keys}


def _broken(body: Obj) -> Obj:
    raw = bytearray(signedobj.unb64u(body["proof"]))
    raw[-40] ^= 1
    return body | {"proof": signedobj.b64u(bytes(raw))}


def _of_another_prompt(asked: Obj) -> Obj:
    """A good signature, made for the same call in another prompt: only the salt differs."""
    return signed(asked | {"salt": signedobj.b64u(bytes(16))})


# How an "Allow" without a valid signature can come: the console's bodies and the DM's three.
UNSIGNED: dict[str, Callable[[Obj], Obj]] = {
    "no proof": lambda a: _without(signed(a), "proof"),
    "an empty proof": lambda a: signed(a) | {"proof": ""},
    "null as the proof": lambda a: signed(a) | {"proof": None},
    "a proof with a changed byte": lambda a: _broken(signed(a)),
    "another prompt's proof": _of_another_prompt,
    "another call's proof": lambda a: signed(a | {"call": '{"command":"ls"}'}),
    "a key that is not pinned": lambda a: signed(a, OTHER_KEY),
    "a proof for another tool": lambda a: signed(a, tool="Write"),
    "a proof of another agent's prompt": lambda a: signed(a, agent="agent-b"),
    "a proof of an answer to an ask": lambda a: signed(a, kind="signed-approval"),
    "a proof that ran out": lambda a: signed(a, iat=int(time.time()) - 700, exp=int(time.time()) - 100),
}
IN_THE_DM: dict[str, Obj] = {
    "yes in the DM": {"text": f"yes {ID}"}, "yes under the prompt": {"text": f"yes {ID}", "root": POST},
    "a thumbs-up": {"emoji": "+1"}}


def _level(host: Host, level: str) -> None:
    async def current() -> approvallevel.Level:
        return approvallevel.Level(level=level, home=HOME, until=4_000_000_000, iat=1)
    host.patch.setattr(approvallevel, "current", current)


@pytest.mark.parametrize("way", [*UNSIGNED, *IN_THE_DM])
@pytest.mark.parametrize("level", signedobj.APPROVAL_LEVELS)
@pytest.mark.parametrize("params", [BASH, WRITE], ids=["offered for a signature", "for the terminal"])
async def test_an_allow_without_a_valid_signature_never_counts_on_a_host_that_pins(
        host: Host, params: Obj, level: str, way: str) -> None:
    """Rule 1: at every level of "Signed approvals", by every way, whatever the prompt offers."""
    _level(host, level)
    asked = await host.asks(params)
    if way in UNSIGNED:
        await host.answered(UNSIGNED[way](asked))
    else:
        await host.dm(**IN_THE_DM[way])
    assert host.claude == [] and host.is_open() and host.spent() == 0
    assert all(not closes for closes, _ in host.bridge.told())


@pytest.mark.parametrize("params", [WRITE, BASH | {"input_preview": "{}"},
                                    BASH | {"input_preview": '{"command": "cat .env"}'}])
async def test_a_good_signature_does_not_count_for_a_prompt_that_was_not_offered(host: Host, params: Obj) -> None:
    asked = await host.asks(params)
    assert asked["allow"] == "terminal"
    await host.answered(signed(asked))
    assert host.claude == [] and host.is_open() and host.spent() == 0
    assert host.bridge.told() == [(False, "refused")]


@pytest.mark.parametrize("way", [*UNSIGNED, "a good proof"])
async def test_a_verdict_from_the_console_allows_nothing_on_a_host_without_pins(host: Host, way: str) -> None:
    """Rule 1: `allow` counts in the console by its signature alone, and here nobody's key is known."""
    host.pins = trust.UNPINNED
    asked = await host.asks()
    assert asked["allow"] == "plain"
    await host.answered(UNSIGNED.get(way, signed)(asked))
    assert host.claude == [] and host.is_open() and host.spent() == 0


@pytest.mark.parametrize("way", IN_THE_DM)
async def test_a_yes_in_the_dm_counts_on_a_host_without_pins_as_before(host: Host, way: str) -> None:
    host.pins = trust.UNPINNED
    await host.asks()
    await host.dm(**IN_THE_DM[way])
    assert host.claude == ["allow"] and host.bridge.told() == [(True, "allowed")]


@pytest.mark.parametrize("way", [*IN_THE_DM, "a good proof"])
async def test_a_prompt_of_a_pinned_host_allows_nothing_once_the_pin_is_gone(host: Host, way: str) -> None:
    asked = await host.asks()
    host.pins = trust.UNPINNED
    await (host.answered(signed(asked)) if way == "a good proof" else host.dm(**IN_THE_DM[way]))
    assert host.claude == [] and host.is_open()


@pytest.mark.parametrize("change", ["the owner's pin ended", "another person pinned", "no fresh attestation",
                                    "another owner attested", "the pins are not read"])
async def test_the_signer_is_judged_as_the_answer_comes(host: Host, change: str) -> None:
    asked = await host.asks()
    att = host.fake.attestations["agent-a"]
    if change == "no fresh attestation":
        host.fake.attestations.clear()
    elif change == "another owner attested":
        host.fake.attestations["agent-a"] = natsbus.Attestation("bob", "bob", ((OWNER, "ann"), ("bob", "bob")), att.cut, att.exp)
    else:
        host.pins = {"the owner's pin ended": pinned_state(until=int(time.time()) - 1),
                     "another person pinned": pinned_state(anchor="bob"),
                     "the pins are not read": trust.State(True, (), problem="not read yet")}[change]
    await host.answered(signed(asked))
    assert host.claude == [] and host.is_open() and host.spent() == 0 and host.bridge.told() == []


@pytest.mark.parametrize("sender", ["bob", "Ann~k", "ANN~K", "-", "ann-k"])
async def test_only_the_owners_own_anchor_answers_and_nobody_else_hears_a_word(host: Host, sender: str) -> None:
    """Anchors compare exactly, in the pin's spelling; the token's `~` is read back as a dot, nothing else."""
    asked = await host.asks()
    for body in (signed(asked), deny(ref_of(asked)), deny()):
        await host.answered(body, sender=sender)
    assert host.claude == [] and host.is_open() and host.bridge.notes == [] and host.spent() == 0


async def test_the_port_judges_the_sender_itself(host: Host) -> None:
    """Behind the relay's own look at the sender: the check gets the subject's anchor, never the prompt's."""
    asked = await host.asks()
    prompt = promptrelay._relay.get(ID)
    assert prompt is not None
    proof = signedobj.unb64u(signed(asked)["proof"])
    with pytest.raises(signedobj.SignedObjectError) as e:
        host.port.permission_verify(proof, ID, OWNER, prompt.offer, "bob")
    assert e.value.rule == "signer" and host.spent() == 0
    assert host.port.permission_verify(proof, ID, OWNER, prompt.offer, OWNER).signer == OWNER


async def test_a_prompt_that_went_to_another_trusted_person_is_not_answered_in_the_console(host: Host) -> None:
    host.pins = trust.UNPINNED
    host.fake.attestations["agent-a"] = natsbus.Attestation(OWNER, "ann", ((OWNER, "ann"), ("bob", "bob")), False, 1e12)
    host.patch.setenv("CB_RESPONSIBLE_HUMAN", "bob")
    asked = await host.asks()
    assert asked["to"] == "bob"
    for sender in ("ann~k", "bob"):
        await host.answered(deny(ref_of(asked)), sender=sender)
    assert host.claude == [] and host.is_open()


async def test_a_verdict_for_another_home_or_agent_is_none_of_this_host(host: Host) -> None:
    asked = await host.asks()
    host.fake.carries.add("projekt-y")
    await host.answered(signed(asked), home="projekt-y")
    await host.answered(deny(), home="projekt-y")
    await host.answered(deny(agent="agent-b"))
    assert host.claude == [] and host.is_open() and host.log[-1][0] == "dm posted"


# --- a no ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", VECTORS["prompt_refs"]["denies"]["cases"], ids=ids)
async def test_a_deny_does_at_the_host_what_the_contract_says(host: Host, case: Obj) -> None:
    mine = VECTORS["prompt_refs"]["denies"]
    host.patch.setattr(promptoffer.secrets, "token_bytes", lambda n: signedobj.unb64u(mine["salt"]))
    if case["allow"] == "plain":
        host.pins = trust.UNPINNED
    asked = await host.asks(WRITE if case["allow"] == "terminal" else BASH)
    assert (asked["allow"], asked["salt"]) == (case["allow"], mine["salt"])
    await host.answered(raw_of(case), sender=case["sender"].replace(".", "~"))
    assert host.claude == (["deny"] if case["effect"] == "denied" else [])
    assert host.bridge.told() == ([(True, "denied")] if case["effect"] == "denied" else [])


@pytest.mark.parametrize("body", ["a signed allow", "a deny", "a deny that names a prompt"])
@pytest.mark.parametrize("pinned", [True, False])
async def test_without_piece_14_nothing_from_the_console_reaches_claude_code(host: Host, pinned: bool, body: str) -> None:
    """Such a prompt was not offered there, so whoever answers it there saw no such thing."""
    host.fake.pieces = ALL_PIECES
    if not pinned:
        host.pins = trust.UNPINNED
    asked = await host.asks()
    told = {"tool": "Bash", "salt": signedobj.b64u(bytes(16)), "call": '{"command":"rm -rf build"}'}
    await host.answered({"a signed allow": signed(asked | told), "a deny": deny(),
                         "a deny that names a prompt": deny("0" * 64)}[body])
    assert host.claude == [] and host.is_open() and host.bridge.notes == [] and host.spent() == 0
    assert host.log[-1] == ("verdict refused", "the prompt was not offered to the console")


async def test_a_deny_for_a_prompt_whose_offer_had_no_keys_does_not_count_either(host: Host) -> None:
    host.pins = trust.UNPINNED
    await host.asks(BASH | {"tool_name": "Bäsh"})
    await host.answered(deny())
    assert host.claude == [] and host.is_open()


# --- the body -----------------------------------------------------------------------------------

@pytest.mark.parametrize("case", VECTORS["verdicts"]["cases"], ids=ids)
def test_a_verdicts_body_is_read_as_the_contract_says(case: Obj) -> None:
    raw = raw_of(case)
    if case["rule"] == "ok":
        got, body = natsbus.decode_console_verdict(raw), json.loads(raw)
        assert (got.agent, got.request, got.behavior) == (body["agent"], body["request"], case["behavior"])
        assert (got.proof, got.prompt_ref) == (signedobj.unb64u(body.get("proof", "")), body.get("prompt_ref", ""))
        return
    with pytest.raises(natsbus.MessageError) as e:
        natsbus.decode_console_verdict(raw)
    assert "eyJ2" not in str(e.value) and "1e29d970" not in str(e.value)


@pytest.mark.parametrize("behavior", ["allow_always", "Deny", "", None, True, ["deny"]])
def test_a_body_that_neither_allows_nor_denies_is_none(behavior: object) -> None:
    with pytest.raises(natsbus.MessageError):  # without a proof: the rule for one says nothing of it
        natsbus.decode_console_verdict(json.dumps(deny(behavior=behavior)).encode())


async def test_a_verdict_never_goes_on_as_an_answer_to_an_ask(host: Host, caplog: pytest.LogCaptureFixture) -> None:
    """Good, malformed or another agent's: neither a reaction nor a hint at another session's ask."""
    asked = await host.asks()
    answers: list[Any] = []
    host.bus.on_answer = answers.append
    kept: list[Any] = []
    host.patch.setattr(host.port, "_keep_foreign", kept.append)
    await host.answered(signed(asked))
    assert host.claude == ["allow"] and "malformed" not in caplog.text  # no reader of answers saw it
    for body in (signed(asked) | {"ask": 7}, deny(agent="agent-b"), _without(signed(asked), "proof"),
                 *(raw_of(c) for c in VECTORS["verdicts"]["cases"] if c["rule"] != "kind")):
        await host.answered(body)
    assert answers == [] and kept == []


# --- in doubt the terminal ----------------------------------------------------------------------

@pytest.mark.parametrize("fault", ["an error", "no answer in time", "no thread", "no word", "another prompt's word"])
async def test_a_check_that_fails_refuses(host: Host, fault: str) -> None:
    """Rule 2: whatever goes wrong while the signature is checked, no allow goes out."""
    asked, release = await host.asks(), threading.Event()
    host.patch.setattr(permission, "VERDICT_SEC", 0.1)
    host.patch.setattr(permission, "verdict_checks", threading.BoundedSemaphore(1))
    if fault == "no thread":
        permission.verdict_checks.acquire()

    def verify(*_a: Any, **_k: Any) -> Any:
        if fault == "an error":
            raise OSError("rm -rf build")
        if fault == "no answer in time":
            release.wait(10)
        return None if fault == "no word" else approvals.VerifiedVerdict(OWNER, "zzzzz", KEY.cred)

    host.patch.setattr(approvals, "verify_verdict", verify)
    try:
        await host.answered(signed(asked))
    finally:
        release.set()
    assert host.claude == [] and host.is_open() and host.bridge.told() == [(False, "refused")]
    assert "rm -rf" not in str(host.log)


async def test_a_file_system_that_hangs_leaves_the_prompt_to_the_terminal(host: Host) -> None:
    release = threading.Event()
    host.patch.setattr(permission, "_checks", threading.BoundedSemaphore(4))
    host.patch.setattr(permission, "CHECK_SEC", 0.1)
    host.patch.setattr(permission, "_resolved", lambda path: str(release.wait(10)))
    try:
        asked = await host.asks(BASH | {"tool_name": "mcp__fs__stat", "input_preview": '{"path": "/mnt/dead/a"}'})
    finally:
        release.set()
    assert asked["allow"] == "terminal" and "call" not in asked


async def test_a_host_that_pins_while_the_offer_is_made_offers_the_terminal(host: Host) -> None:
    host.pins, real = trust.UNPINNED, promptoffer.offer

    async def offer(*a: Any) -> promptoffer.Offer:
        made = await real(*a)
        host.pins = pinned_state()
        return made

    host.patch.setattr(promptoffer, "offer", offer)
    asked = await host.asks()
    assert asked["allow"] == "terminal"
    await host.dm(f"yes {ID}")
    assert host.claude == []


async def test_a_text_that_does_not_fit_the_request_stays_here_and_is_not_offered(host: Host) -> None:
    """What is registered is the offer as it went out, not as it was made."""
    host.patch.setattr(requests, "fits", lambda kind, payload: "call" not in payload)
    asked = await host.asks()
    assert asked["allow"] == "terminal" and "call" not in asked
    await host.answered(signed(asked | {"call": '{"command":"rm -rf build"}', "description": BASH["description"]}))
    assert host.claude == [] and host.spent() == 0


# --- the wire -----------------------------------------------------------------------------------

TEXT = ("🔐 **Permission for `Bash`?** · id `abcde`\\n```\\nRemove the build folder\\n```\\n```\\n"
        '{\\"command\\": \\"rm -rf build\\", \\"description\\": \\"Remove the build folder\\"}\\n```\\n')
HOW = {False: "Reply `yes abcde` or `no abcde`, or 👍 / 👎 on this post. The terminal can answer too; the first answer wins.",
       True: "To deny it, reply `no abcde`, or 👎 on this post. To allow it, answer at the terminal: this host pins "
             "your key, so a yes here does not count. The first answer wins."}


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize("pieces", [ALL_PIECES, frozenset({10})])
async def test_without_piece_14_the_wire_is_byte_for_byte_as_before(host: Host, pinned: bool, pieces: frozenset[int]) -> None:
    """Rule 4: the request as the host sent it before this step (taken from 8e563ee3c), and no new key in a line."""
    host.fake.pieces = pieces
    if not pinned:
        host.pins = trust.UNPINNED
    asked = await host.asks()
    assert requests._encoded("r" * 16, "permission", asked).decode() == (
        '{"v":1,"request":"rrrrrrrrrrrrrrrr","kind":"permission","payload":{"op":"prompt","channel":"projekt-x",'
        f'"id":"abcde","to":"ann.k","name":"ann","text":"{TEXT}{HOW[pinned]}"}}}}')
    await host.dm(f"yes {ID}")
    await host.answered(deny())
    await host.asks()
    await host.turn_ends()
    assert {tuple(n) for n in host.bridge.notes} == {("op", "channel", "id", "text", "close", "ok")}


async def test_a_refused_signature_is_told_to_no_bridge_without_piece_14(host: Host) -> None:
    """It would post a line for every one."""
    asked = await host.asks()
    host.fake.pieces = ALL_PIECES
    await host.answered(_broken(signed(asked)))
    assert host.bridge.notes == [] and host.is_open()


async def test_with_the_new_keys_the_text_ends_before_the_line_the_bridge_writes(host: Host) -> None:
    asked = await host.asks()
    assert list(asked) == ["op", "channel", "id", "to", "name", "text", "tool", "salt", "allow", "call", "description"]
    assert json.dumps(asked["text"], ensure_ascii=False) == f'"{TEXT}'[:-2] + '"'
    host.pins = trust.UNPINNED
    asked = await host.asks(BASH | {"tool_name": "Bäsh"})  # no keys to send: today's request with its line
    assert "allow" not in asked and asked["text"].endswith(HOW[False])


async def test_a_bridge_that_loses_piece_14_meanwhile_gets_todays_request(host: Host) -> None:
    real = promptoffer.offer

    async def offer(*a: Any) -> promptoffer.Offer:
        host.fake.pieces = ALL_PIECES
        return await real(*a)

    host.patch.setattr(promptoffer, "offer", offer)
    asked = await host.asks()
    assert "allow" not in asked and asked["text"].endswith(HOW[True])


async def test_the_line_under_an_unsigned_yes_names_the_console_where_it_can_be_signed(host: Host) -> None:
    await host.asks()
    await host.dm(f"yes {ID}")
    await host.asks(WRITE)
    await host.dm(f"yes {ID}")
    first, second = (n["text"] for n in host.bridge.notes)
    assert "Allow it at the terminal, or on the console's Asks page, or deny it" in first
    assert "Allow it at the terminal, or deny it" in second


# --- the logs -----------------------------------------------------------------------------------

async def test_no_log_line_holds_the_call_the_description_the_salt_or_the_proof(
        host: Host, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    """Rule 3: every path of this file once, with every logger open and the real relay log."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    session_file.state_dir().mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(stats, "_uid", "m" * 26)
    monkeypatch.setattr(permission, "note", REAL_NOTE)
    params = BASH | {"description": "SAYS-WHAT", "input_preview": '{"command": "THE-CALL"}'}
    secret = {"SAYS-WHAT", "THE-CALL"}
    for step in range(6):
        host.bridge.refuse = "the bridge says no" if step == 4 else ""
        host.bridge.lost = step == 5
        asked = await host.asks(params)
        secret |= {asked["salt"], ref_of(asked), signedobj.unb64u(asked["salt"]).hex()}
        good, bad = signed(asked), _broken(signed(asked))
        for body in (bad, good | {"proof": good["proof"] + "="}, deny("0" * 64), deny("x"), good if step % 2 else deny()):
            await host.answered(body)
            secret |= {body[k] for k in ("proof",) if k in body}
        await host.dm(f"yes {ID}")
        await host.turn_ends()
    host.patch.setattr(promptoffer, "offer", _quotes_the_call)
    await promptrelay._permission_request(params)
    path = permission.log_path()
    assert path is not None
    written = path.read_text() + caplog.text + "".join(str(r.__dict__) for r in caplog.records)
    assert "verdict refused" in written and "in the console" in written and "not relayed" in written
    assert [s for s in secret if s in written] == []
    assert secret_scan.findings(path.read_text()) == []


REAL_NOTE = permission.note


async def _quotes_the_call(params: Obj, _asked: Any) -> promptoffer.Offer:
    raise ValueError(params["input_preview"])


# --- the contract's chains ----------------------------------------------------------------------

def _claude_codes(request: Obj) -> Obj:
    """Claude Code's prompt behind a request of the contract."""
    return {"request_id": request["id"], "tool_name": request["tool"], "description": request["description"],
            "input_preview": request["call"]}


def _as_in_the_file(host: Host, request: Obj) -> None:
    """The file's clock, salt and pins."""
    p = CHAINS["pins"]
    pin = trust.Pin(p["anchor"], "ann", tuple(p["keys"]), CHAINS["now"] + 86400, 1, frozenset(p["approves"]))
    host.pins = trust.State(True, (pin,), p["rp_id"], p["origin"])
    host.patch.setattr(promptoffer.secrets, "token_bytes", lambda n: signedobj.unb64u(request["salt"]))
    host.patch.setattr(time, "time", lambda: float(CHAINS["now"]))


@pytest.mark.parametrize("chain", CHAINS["cases"], ids=ids)
async def test_the_contracts_chain_runs_through_the_wired_host(host: Host, chain: Obj) -> None:
    """Rule 7: from Claude Code's prompt to the verdict it is sent, with the file's own bytes."""
    request = json.loads(chain["request"]["body"])
    _as_in_the_file(host, request)
    asked = await host.asks(_claude_codes(request))
    assert _without(asked, "text") == _without(request, "text")
    token = chain["verdict"]["subject"].split(".")[-1]
    await host.answered(chain["verdict"]["body"].encode(), sender=token)
    assert host.claude == ["allow"] and host.spent() == 1
    (note,) = host.bridge.notes
    expected = json.loads(chain["note"])
    assert _without(note, "text", "ok") == _without(expected, "text") and expected["text"] in note["text"]


@pytest.mark.parametrize("case", CHAINS["spoiled"], ids=ids)
async def test_a_spoiled_chain_ends_at_the_wired_host(host: Host, case: Obj) -> None:
    request = json.loads(CHAINS["cases"][0]["request"]["body"])
    _as_in_the_file(host, request)
    await host.asks(_claude_codes(request))
    if "~" in case["sender"]:  # no subject says so: the bus reads the token back before it hands it on
        host.port._on_console_verdict(natsbus.VerdictEvent(HOME, case["sender"], natsbus.decode_console_verdict(
            case["body"].encode())))
        await host.settle()
    else:
        await host.answered(case["body"].encode(), sender=case["sender"].replace(".", "~"))
    assert host.claude == [] and host.is_open() and host.spent() == 0
    assert host.bridge.told() == ([(False, "refused")] if case["rule"] == "prompt" else [])


async def test_many_signed_answers_at_once_are_bounded_and_a_no_still_counts(host: Host) -> None:
    asked, release = await host.asks(), threading.Event()
    host.patch.setattr(approvals, "verify_verdict", lambda *a, **k: release.wait(10))
    for _ in range(promptrelay.VERDICTS_MAX + 5):
        await host.hears(signed(asked))
    assert len(promptrelay._verdict_tasks["allow"]) == promptrelay.VERDICTS_MAX
    await host.hears(deny())
    for _ in range(20):
        await asyncio.sleep(0)
    assert host.claude == ["deny"]
    release.set()
    await host.settle()
    assert host.claude == ["deny"]


async def test_nobody_else_takes_a_place_of_the_persons_own_answer(host: Host) -> None:
    """Another person's answers, answers to no open prompt and refusals make no task, or take no place."""
    asked = await host.asks()
    other = signed(asked | {"id": "zzzzz"})
    for _ in range(promptrelay.VERDICTS_MAX + 5):
        await host.hears(signed(asked), sender="bob")
        await host.hears(deny(), sender="bob")
        await host.hears(other)
    assert promptrelay._verdict_tasks == {"allow": set(), "deny": set()}
    for _ in range(promptrelay.VERDICTS_MAX + 5):
        await host.hears(deny("0" * 64))  # the owner's own, to an older prompt
    await host.answered(signed(asked))
    assert host.claude == ["allow"]
