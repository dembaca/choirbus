"""RT-6.11 step 12, RT-6.56, ADR-025's amendment "Signed approvals" points 3, 6 and 7 (#1379): the owner's
signed setting lets an unsigned yes approve. The host decides as the ask goes out and again as the answer
comes, the stricter counts, and everything else stays as on a host that pins keys. End to end: ask_human, the
wire, the bridge's reaction and reply, the console's answer, over the owner's own signed records."""
from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from test_nats_port import ME
from waiver_world import GO, HOST, IMPACT, OWNER, ROUTINE, Host, counts

from choirbus import a2a, approvallevel, askclass, askhint, asks, channel, follow, gate, server, session_file, trust, waiver
from choirbus.nats_port import person_id

ENOUGH = "Your approval here is enough. It approves only: "
OFF = "Your approval here is enough, without a signature."
PLAIN = "👍 = go · 👎 = no-go · or reply in this thread"
SIGN = "console's Asks page with their passkey"


@pytest_asyncio.fixture
async def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Host]:
    h = Host(monkeypatch, tmp_path)
    await h.inbox.ensure_connected()
    yield h
    await h.inbox.close()


def _yes(ident: str) -> waiver.Answer:
    return waiver.Answer(ident, person_id(OWNER), "reaction", {"answer": "yes"})


def _refused(item: dict[str, Any], hint: str = SIGN) -> bool:
    """As an unsigned yes on any pinned host: not the agent's go, and never shown as one."""
    assert item["unsigned"] is True and item["not_approver"] is True and hint in item["unsigned_hint"], item
    assert "signature_waived" not in item and "signed" not in item and not counts(item)
    assert [a[0] for a in asks.waiting(ME)] and asks.held_asks(ME)      # it stays open and is reminded
    return True


# --- the four levels ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("level", ["all", "most", "host", "none"])
@pytest.mark.parametrize(("ask", "first"), [(ROUTINE, 1), (IMPACT, 2), (HOST, 3)], ids=["routine", "impact", "host"])
async def test_each_level_lets_through_its_classes_alone(host: Host, level: str, ask: dict[str, str], first: int) -> None:
    number, loose = host.setting(level), ["all", "most", "host", "none"].index(level) >= first
    ident = await host.ask(**ask)
    wire = host.fake.sent[-1][4]
    assert ("x_ask_signed" in wire) is not loose and ("signature" in host.out) is loose
    line = OFF if level == "none" else ENOUGH + (ask["object"] if first == 1 else f"{ask['action']} {ask['object']}")
    assert host.answer_line() == (f"{PLAIN}\n{line}" if loose else PLAIN)
    item = await host.react(ident)
    if loose:
        _waived(ident, item, f"{['routine', 'impact', 'host'][first - 1]} at level {level}, setting {number}")
    else:
        assert _refused(item)


def _waived(ident: str, item: dict[str, Any], mark: str) -> None:
    """The agent's go, marked as one without a signature, never as a signed one; the ask waits no longer."""
    assert counts(item) and item["chosen"] == "go" and "signed" not in item
    assert item["signature_waived"] == mark
    tag = channel.notification(item)["meta"]
    assert tag["signature_waived"] == item["signature_waived"] and "signed" not in tag and "unsigned" not in tag
    assert asks.waiting(ME) == [] and asks.held_asks(ME) == {} and asks.chosen_answers(ME)[ident] == "go"


@pytest.mark.parametrize(("cls", "action"), [(c, a) for c in ("effect", "host") for a in askclass.ACTIONS[c]])
async def test_every_action_at_every_level(host: Host, cls: str, action: str) -> None:
    impact = cls == "effect" and action not in ("run", "write", "delete")
    for level, enough in (("all", False), ("most", False), ("host", impact), ("none", True)):
        host.setting(level)
        ident = await host.ask(need="The change as agreed?", ask_class=cls, action=action, object="the change")
        assert (ENOUGH in host.answer_line() or OFF in host.answer_line()) is enough, level
        assert counts(await host.react(ident)) is enough, level
        asks.resolve(ME, ident)


async def test_a_console_answer_without_a_signature_counts_like_the_reaction(host: Host) -> None:
    host.setting("host")
    await host.ask(**IMPACT)
    item = await host.console()
    assert item and counts(item) and item["via"] == "console" and "signed" not in item and item["signature_waived"]


async def test_a_no_and_a_remark_are_what_they_were(host: Host) -> None:
    host.setting("none")
    ident = await host.ask(**IMPACT)
    remark = await host.react(ident, "eyes")
    no = await host.react(ident, "-1")
    assert no["chosen"] == "no-go" and "signature_waived" not in no and "signature_waived" not in remark
    assert remark["answer"] is None and "unsigned" not in remark


# --- twice, and the stricter counts -----------------------------------------------------------------------------

@pytest.mark.parametrize(("before", "after"), [
    ("none", "all"), ("none", "most"), ("host", "most"), ("host", "all"), ("all", "none"), ("all", "host"), ("most", "none")])
async def test_a_setting_changed_between_ask_and_answer_never_loosens(host: Host, before: str, after: str) -> None:
    host.setting(before)
    ident = await host.ask(**IMPACT)
    host.setting(after)
    assert _refused(await host.react(ident))


async def test_of_two_loose_levels_the_stricter_says_what_counts(host: Host) -> None:
    host.setting("none")
    ident = await host.ask(**IMPACT)
    host.setting("host")
    assert _refused(await host.reply(ident), "not a reply")
    assert (await host.react(ident))["signature_waived"].startswith("impact at level host")
    asks.resolve(ME, ident)
    ident = await host.ask(**IMPACT)                                        # out at host, now off: still no reply
    host.setting("none")
    assert _refused(await host.reply(ident), "not a reply")


async def test_the_agent_is_told_why_the_promise_of_the_ask_no_longer_holds(host: Host) -> None:
    host.setting("host")
    ident = await host.ask(**IMPACT)
    host.setting("all")
    hint = (await host.react(ident))["unsigned_hint"]
    assert "went out needing no signature" in hint and "the signed setting says so" in hint
    assert [h.ask for h in askhint.BOOK.items()] == [ident]                  # the bridge and the console say where to sign


async def test_a_setting_that_ended_in_between_counts_no_more(host: Host) -> None:
    host.setting("none", until=int(time.time()) + 2)
    ident = await host.ask(**IMPACT)
    assert host.out["signature"]
    time.sleep(max(0, approvallevel._newest(host.state, int(time.time()))[0].obj["until"] - time.time()) + 0.05)
    assert _refused(await host.react(ident)) and "ended on" in (await host.react(ident, "white_check_mark"))["unsigned_hint"]


async def test_after_a_restart_the_ask_keeps_its_level_and_waits_for_the_carrier(host: Host) -> None:
    host.setting("host")
    ident = await host.ask(**IMPACT)
    host.restart(read=False)                                                 # the server is back, the carrier not read
    assert _refused(await host.react(ident))
    host.read()
    assert counts(await host.react(ident, "white_check_mark"))
    assert (await host.console(proof=True) or {})["signed"] is True          # a signature counts at every level


async def test_a_file_without_the_line_needs_a_signature(host: Host) -> None:
    """Written by an older host, or damaged: what the ask went out with is not known."""
    host.setting("none")
    ident = await host.ask(**IMPACT)
    text = asks._path(ME).read_text()
    (line,) = [x for x in text.splitlines() if x.startswith("UNSIGNED=")]
    for other in ("", f"UNSIGNED={ident} impact\n", f"UNSIGNED={ident} impact later 5\n", f"UNSIGNED={ident} other none 5\n",
                  f"UNSIGNED={ident} impact none x\n", f"UNSIGNED={ident} impact none 5 6\n",
                  f"UNSIGNED={ident} impact most 5\n"):                    # a level that never let its class through
        session_file.write_private(asks._path(ME), text.replace(line + "\n", other))
        assert (await waiver.at_answer(ME, _yes(ident))).waiver is None, other
    assert _refused(await host.react(ident))


def test_without_a_certain_home_no_ask_stands_in_it() -> None:
    nowhere = approvallevel.Level("none")
    assert not waiver._in_home(nowhere, "") and not waiver._in_home(nowhere, "home")


@pytest.mark.parametrize("what", ["lost", "denied", "no home", "another home"])
async def test_in_doubt_at_the_answer_it_needs_a_signature(host: Host, what: str) -> None:
    host.setting("none")
    ident = await host.ask(**IMPACT)
    if what == "lost":
        follow.lost()
    elif what == "denied":
        follow.carrier(False)
    host.home = {"no home": "", "another home": "other"}.get(what, "home")
    if what == "another home":
        host.setting("none", default="none")                                 # that home is loose too
    assert _refused(await host.react(ident))


async def test_in_doubt_as_the_ask_goes_out_it_needs_a_signature(host: Host) -> None:
    host.setting("none", default="none")
    host.home = "other"                                                      # attested for another home than it posts to
    ident = await host.ask(**IMPACT)
    assert host.answer_line() == PLAIN and "x_ask_signed" in host.fake.sent[-1][4]
    host.home = "home"
    assert _refused(await host.react(ident))


async def test_a_pin_that_goes_in_between_leaves_nothing_to_judge_by(host: Host) -> None:
    host.setting("none")
    ident = await host.ask(**IMPACT)
    host.state = trust.UNPINNED
    item = await host.react(ident)
    assert item["not_approver"] is True and item["unsigned_hint"] == server.WAS_PINNED_HINT and "signature_waived" not in item


# --- what counts as the yes ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("level", ["most", "host", "none"])
async def test_a_reply_in_words_counts_at_off_alone(host: Host, level: str) -> None:
    host.setting(level)
    ident = await host.ask(**ROUTINE)
    item = await host.reply(ident, "yes, and the other one too")
    if level == "none":
        assert counts(item) and item["signature_waived"] and asks.waiting(ME) == []
        return
    assert _refused(item, "yes reaction on the ask itself") and askhint.BOOK.items() == []  # nothing to sign


async def test_a_number_or_an_answer_that_is_no_yes_does_not_count(host: Host) -> None:
    host.setting("none")
    ident = await host.ask(**IMPACT)
    assert _refused(await host.react(ident, "one"), "yes reaction on the ask itself")


@pytest.mark.parametrize("level", ["most", "none"])
async def test_a_proof_is_checked_at_every_level_and_a_failed_one_approves_nothing(host: Host, level: str) -> None:
    """A signed approval for another card fails the `card` rule (RT-6.56 step 5b, #1881): told once as a notice,
    `refused: card`. At no level, `none` included, does it turn into an answer that counts without a signature: it
    is never `signed`, never `signature_waived` and no answer to the ask, which stays open for the valid one."""
    host.setting(level)
    ident = await host.ask(**ROUTINE)
    event, notice = await host.console_told(proof=True, spoilt=True) or (None, {})
    assert notice["refused"] == "card" and notice["refused_hint"] == server.REFUSED_HINTS["card"], notice
    assert not {"signed", "signature_waived", "unsigned", "unsigned_hint", "expired"} & set(notice) and not counts(notice)
    assert not server._ask_answer(event, notice) and not server._may_approve(ME, ident, gate.TRUSTED, notice)
    (record,) = server._open_asks()
    assert not record.answered and asks.is_open(ME, ident)
    assert [a[0] for a in asks.waiting(ME)] == [ident] and askhint.BOOK.items() == []
    assert await host.console_told(proof=True, spoilt=True) is None  # the same once more: a repeat, not told again
    event, item = await host.console_told(proof=True) or (None, {})
    assert item["signed"] is True and not {"signature_waived", "refused"} & set(item)
    assert counts(item) and server._ask_answer(event, item)


async def test_an_answer_after_a_day_approves_nothing(host: Host) -> None:
    host.setting("none")
    ident = await host.ask(**IMPACT)
    item = await host.react(ident, at=time.time() + asks.APPROVAL_SEC + 5)
    assert item["expired"] is True and "signature_waived" not in item and _refused(item)


async def test_a_resolved_ask_takes_no_answer(host: Host) -> None:
    host.setting("none")
    ident = await host.ask(**IMPACT)
    asks.resolve(ME, ident)
    assert "UNSIGNED=" not in (asks._path(ME).read_text() if asks._path(ME).exists() else "")
    assert (await waiver.at_answer(ME, _yes(ident))).waiver is None
    assert "signature_waived" not in await host.reply(ident)


# --- only the pinned owner's ------------------------------------------------------------------------------------------

async def _judged(ident: str, author: str, kind: str = "reaction", cls: str = gate.TRUSTED, **item: Any) -> dict[str, Any]:
    """server._judge_unsigned on an answer whose author the server took for `cls`."""
    got = {"kind": kind, "emoji": "+1", **({"answer": "yes"} if kind == "reaction" else {})} | item
    await server._judge_unsigned(ME, ident, cls, SimpleNamespace(kind=kind, post=SimpleNamespace(user_id=author)), got)
    return got


@pytest.mark.parametrize("author", [person_id("bob"), "m" * 26, OWNER, "", person_id("")])
async def test_another_trusted_persons_yes_counts_at_no_level(host: Host, author: str) -> None:
    """Also the owner's own Mattermost account seen without the bridge, which has no `hu:` name."""
    host.setting("none")
    ident = await host.ask(**IMPACT)
    for kind in ("reaction", "watched_channel"):
        got = await _judged(ident, author, kind)
        assert got["unsigned"] is True and got["not_approver"] is True and "signature_waived" not in got
    assert (await _judged(ident, person_id(OWNER)))["signature_waived"]


@pytest.mark.parametrize("kind", ["reaction", "watched_channel"])
async def test_without_a_usable_owner_an_answer_without_an_author_never_counts(
        host: Host, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """`_owner()` is "" then, as the author is; the level alone, were it still read as loose, must not let it through."""
    host.setting("none")
    ident = await host.ask(**IMPACT)
    level = await approvallevel.current()

    async def loose(*_a: Any, **_k: Any) -> approvallevel.Level:
        return level

    monkeypatch.setattr(approvallevel, "current", loose)
    monkeypatch.setattr(trust, "trusted", lambda now=None: {})
    assert level.level == "none" and waiver._owner() == ""
    answer = waiver.Answer(ident, "", kind, {"answer": "yes"})
    assert await waiver.at_answer(ME, answer) == waiver.NO_WAIVER
    got = await _judged(ident, "", kind)
    assert got["unsigned"] is True and got["not_approver"] is True and "signature_waived" not in got


async def test_strangers_agents_and_a_person_who_may_not_approve_stay_what_they_are(host: Host) -> None:
    host.setting("none")
    ident = await host.ask(**IMPACT)
    item = await host.react(ident, by="mallory")
    assert item["from_trusted_human"] is False and "signature_waived" not in item
    for cls in (*gate.AGENTS, gate.OTHER):
        assert "signature_waived" not in await _judged(ident, person_id(OWNER), cls=cls)
    got = await _judged(ident, person_id(OWNER), not_approver=True)
    assert got["not_approver"] is True and "signature_waived" not in got
    assert [a[0] for a in asks.waiting(ME)] == [ident]


async def test_an_ask_to_someone_else_promises_nothing(host: Host) -> None:
    host.setting("none")
    ident = await host.ask(**IMPACT, human="bob")
    assert host.answer_line().endswith("in this thread") and "x_ask_signed" in host.fake.sent[-1][4]
    assert "UNSIGNED=" not in asks._path(ME).read_text() and _refused(await host.react(ident))


# --- never outside the home, never another path ------------------------------------------------------------------------------

@pytest.mark.parametrize("ident", ["n1:guest:7", "n1:lobby:7", "n1:@dm:7", "n1:homes:7", "8xqk3b1zwtrd5mfy6nqpe4hc1o"])
async def test_an_ask_that_does_not_stand_in_the_home_needs_a_signature(host: Host, ident: str) -> None:
    host.setting("none", default="none")
    asks.add(ME, ident, OWNER, ident, answers=GO, typed={"class": "effect", "action": "merge"}, unsigned="impact none 5")
    got = await _judged(ident, person_id(OWNER))
    assert got["unsigned"] is True and "signature_waived" not in got
    assert waiver.open_asks(ME, await approvallevel.current()) == []


@pytest.mark.parametrize("mark", ["guest", "lobby", "dm"])
async def test_a_reply_from_outside_the_home_counts_for_nothing(host: Host, mark: str) -> None:
    host.setting("none")
    ident = await host.ask(**IMPACT)
    got = await (_judged(ident, person_id(OWNER), "dm") if mark == "dm" else
                 _judged(ident, person_id(OWNER), "watched_channel", **{mark: True}))
    assert got["unsigned"] is True and "signature_waived" not in got


async def test_a_reply_in_a_thread_of_two_asks_names_neither(host: Host) -> None:
    host.setting("none")
    ident = await host.ask(**IMPACT)
    asks.add(ME, "n1:home:900", OWNER, ident, answers=GO, typed={"class": "host", "action": "run"})
    assert (await _judged(ident, person_id(OWNER), "watched_channel"))["unsigned"] is True


async def test_a_permission_prompt_is_never_loosened(host: Host) -> None:
    host.setting("none")
    assert host.port.permission_approves(OWNER) is False and host.port.permission_refuses(OWNER) is True
    asks.add(ME, "p" * 26)                                                   # a prompt's line in the asks file: to nobody
    assert waiver.open_asks(ME, await approvallevel.current()) == []


# --- without a setting, without pins ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("level", ["", "all"])
@pytest.mark.parametrize("ask", [ROUTINE, IMPACT, HOST])
async def test_without_a_loose_setting_the_wire_is_as_before(host: Host, level: str, ask: dict[str, str]) -> None:
    """Byte for byte what 0.132.0's parent put on the wire (taken from be795d0be)."""
    if level:
        host.setting(level)
    await host.ask(**ask)
    kind, home, text, root, props = host.fake.sent[-1]
    props = {k: v for k, v in props.items() if k != "x_nats_nonce"}
    assert (kind, home, text, root) == ("post", "home", "🙋 @dembaca", None)
    assert props == {
        "x_a2a_v": 1, "x_a2a_kind": "ask", "x_a2a_state": "input-required", "x_a2a_intent": "reply",
        "x_ask_card": '[{"color":"#e8a317","fallback":"dembaca: ' + ask["need"] + '","title":"' + ask["need"]
                      + '","fields":[{"title":"From","value":"@meonnatsmmmmmmmmmmmmmmmmm","short":true},'
                      '{"title":"Blocking","value":"no","short":true},'
                      '{"title":"Answer","value":"👍 = go · 👎 = no-go · or reply in this thread","short":false}]}]',
        "x_ask_answers": '["go","no-go"]', "x_ask_to": "dembaca", "x_ask_signed": "1"}
    assert "signature" not in host.out and "UNSIGNED=" not in asks._path(ME).read_text()


async def test_a_question_is_untouched(host: Host) -> None:
    host.setting("none")
    ident = await host.ask(need="Which name do you prefer?", kind="question", answers=["a", "b"])
    assert "Your approval" not in host.answer_line() and "UNSIGNED=" not in asks._path(ME).read_text()
    assert "signature_waived" not in await host.react(ident)


async def test_a_host_without_pins_is_never_asked(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    host.state = trust.UNPINNED

    async def never(now: float | None = None) -> Any:
        raise AssertionError("asked for a level on a host without pins")

    monkeypatch.setattr(approvallevel, "current", never)
    ident = await host.ask(**IMPACT)
    assert host.answer_line() == PLAIN and "x_ask_signed" not in host.fake.sent[-1][4] and "signature" not in host.out
    item = await host.react(ident)
    assert counts(item) and "signature_waived" not in item
    host.state = trust.State(True, (), problem="the owner's key list is not read yet")  # pinned since: no promise was made
    assert (await _judged(ident, person_id(OWNER)))["unsigned"] is True


# --- the queue, the presence ------------------------------------------------------------------------------------------------------------

async def test_a_queued_ask_is_judged_as_it_is_posted(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    host.setting("host")
    monkeypatch.setattr(server, "_get_inbox", lambda: host.inbox)
    first = await host.ask(**IMPACT)
    await server.ask_human(**IMPACT | {"need": "Merge PR 119?", "object": "org/app#119"}, answers=GO, human=OWNER)
    await server.ask_human(**ROUTINE, answers=GO, human=OWNER)
    (entry, old) = asks.queued(ME)
    assert (entry["approval"], old["approval"]) == ("impact", "routine")
    asks._write(ME, *asks._read(ME), queue=[entry, {k: v for k, v in old.items() if k != "approval"}])  # an older host's
    asks.resolve(ME, first)
    second = await server._post_queued(server._get_client(), await server.identity.self_me(server._get_client()), OWNER)
    assert host.answer_line().endswith(ENOUGH + "merge org/app#119") and second in asks.unsigned_enough(ME)
    asks.resolve(ME, str(second))
    third = await server._post_queued(server._get_client(), await server.identity.self_me(server._get_client()), OWNER)
    assert host.answer_line() == PLAIN and third not in asks.unsigned_enough(ME)  # its class is not known: Host


async def test_where_counts_for_the_approval_class_alone(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """As the ask is posted and in the queue; the ask's class, its action and what is refused stay as they were."""
    host.setting("host")
    monkeypatch.setattr(server, "_get_inbox", lambda: host.inbox)
    go = IMPACT | {"need": "Go ahead?"}
    first = await host.ask(**go, where="sudo softwareupdate on your laptop")
    assert host.answer_line() == PLAIN and "x_ask_signed" in host.fake.sent[-1][4] and first not in asks.unsigned_enough(ME)
    assert (host.out["class"], host.out["action"]) == ("effect", "merge") and "class_set" not in host.out
    await server.ask_human(**go, where="the settings page", answers=GO, human=OWNER)
    await server.ask_human(**go, where="PR 118", scope="into dev", answers=GO, human=OWNER)
    assert [e["approval"] for e in asks.queued(ME)] == ["host", "impact"]
    asks.resolve(ME, first)
    client = server._get_client()
    second = await server._post_queued(client, await server.identity.self_me(client), OWNER)
    assert host.answer_line() == PLAIN
    asks.resolve(ME, str(second))
    await server._post_queued(client, await server.identity.self_me(client), OWNER)
    assert host.answer_line().endswith(ENOUGH + "merge org/app#118 (scope: into dev)")


async def test_the_open_asks_for_which_an_unsigned_approval_is_enough(host: Host) -> None:
    host.setting("host")
    first = await host.ask(**IMPACT)
    second = await host.ask(**IMPACT, human="bob")                           # needs a signature
    level = await approvallevel.current()
    assert waiver.open_asks(ME, level) == [first] and second != first
    assert waiver.open_asks(ME, level, at=time.time() + asks.APPROVAL_SEC + 5) == []
    host.setting("most")
    assert waiver.open_asks(ME, await approvallevel.current()) == []
    host.setting("none")
    assert waiver.open_asks(ME, await approvallevel.current()) == [first]
    await host.react(first)
    assert waiver.open_asks(ME, await approvallevel.current()) == []         # answered


IMPACT_TYPED = askclass.Typed("effect", "merge", "org/app#118")


# --- the end in the line (#1493) --------------------------------------------------------------------------------

_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sept Oct Nov Dec".split()


@pytest.mark.parametrize("level", ["host", "none"])
async def test_the_line_names_an_end_at_most_seven_days_ahead(host: Host, level: str) -> None:
    until = int(time.time()) + 6 * 86400
    number = host.setting(level, until=until)
    ident = await host.ask(**IMPACT)
    day = time.localtime(until)
    lead = f"Your approval here is enough until {day.tm_mday} {_MONTHS[day.tm_mon - 1]}"
    line = f"{lead}, without a signature." if level == "none" else f"{lead}. It approves only: merge org/app#118"
    assert host.answer_line() == f"{PLAIN}\n{line}"
    # the asks file keeps what it did before: an older host reading it sees the same form
    assert asks.unsigned_enough(ME)[ident] == f"impact {level} {number}"
    # what reads the Answer field of an ask reads the same alternatives
    post = host.posted()
    (card,) = post["attachments"]
    answer = next(f["value"] for f in card["fields"] if f["title"] == "Answer")
    assert a2a.ask_answers(answer) == list(GO)
    assert counts(await host.react(ident))


@pytest.mark.parametrize("left", [8 * 86400, 30 * 86400])
async def test_the_line_of_a_later_end_is_as_before(host: Host, left: int) -> None:
    host.setting("host", until=int(time.time()) + left)
    await host.ask(**IMPACT)
    assert host.answer_line() == f"{PLAIN}\n{ENOUGH}merge org/app#118"


def test_no_day_for_a_missing_or_passed_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(waiver.time, "time", lambda: 1_800_000_000.0)
    for until in (0, 1_800_000_000 - 1, 1_800_000_000, 1_800_000_000 + 7 * 86400 + 1):
        got = waiver.Waiver("impact", "host", 1, until)
        assert waiver.line(got, IMPACT_TYPED) == "\nYour approval here is enough. It approves only: merge org/app#118"
    assert " until " in waiver.line(waiver.Waiver("impact", "host", 1, 1_800_000_000 + 7 * 86400), IMPACT_TYPED)
