"""What a person reads when the server set an ask's class or action in place of the declared one (#1379,
RT-6.11 step 9): the first paragraph of the ask's context, so the post, the bridge's copy and the console
show it without a new key, and the card's digest, which a signed approval binds, covers it."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from test_ask_forward import _forward
from test_a_refused_answer_is_told import _ask_still_open, _the_notice
from test_ask_human import ASK, BOT, _Client
from test_console_answer import ASK_ID
from test_nats_port import ME
from test_signed_approval_answer import OWNER, _approval, _send, _world

from choirbus import askclass, askroute, asks, natsbus, server, stats, trust

MERGE = 'Action set by the server: merge (from "Merge" in the ask; the agent said write).'
WRITE = {"ask_class": "effect", "action": "write", "object": "PR 27"}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> _Client:
    c = _Client()
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    monkeypatch.setattr(stats, "bot_id", lambda: BOT)
    monkeypatch.setattr(trust, "pinned", lambda: True)
    return c


async def _ask(need: str, **kw: Any) -> dict[str, Any]:
    out = json.loads(await server.ask_human(need=need, human="dembaca", **kw))
    assert isinstance(out, dict)
    return out


def _context(post: dict[str, Any]) -> str:
    fields = {f["title"]: f["value"] for f in post["props"]["attachments"][0]["fields"]}
    return str(fields.get("Context", ""))


def _open(mm: str = ASK) -> natsbus.OpenAsk:
    (ask,) = [a for a in server._open_asks() if a.mm == mm]
    return ask


async def test_the_post_and_the_card_say_first_what_the_server_set(client: _Client) -> None:
    await _ask("Merge PR 27?", context="The review is done.", **WRITE)
    assert _context(client.posted[0]) == f"{MERGE}\n\nThe review is done."
    assert asks.card(BOT, ASK)["context"] == f"{MERGE}\n\nThe review is done."
    card = json.loads(natsbus.ask_card_bytes_v3(_open()))
    assert card["action"] == "merge" and card["context"].startswith(MERGE)
    assert len(card) == 14  # v3's keys and no other: every console that reads v3 takes it


async def test_an_ask_without_a_context_has_the_note_alone(client: _Client) -> None:
    await _ask("Merge PR 27?", **WRITE)
    assert _context(client.posted[0]) == MERGE


@pytest.mark.parametrize("kw", [{"ask_class": "approach"}, {}])
async def test_a_lifted_question_says_so(client: _Client, kw: dict[str, str]) -> None:
    await _ask("Merge PR 27?", kind="question", **kw)
    assert _context(client.posted[0]) == ('Class and action set by the server: effect, merge (from "Merge" in the ask; '
                                          "the agent said approach, no action).")


async def test_an_effect_lifted_to_host_names_both_declared_words(client: _Client) -> None:
    await _ask("Set the new password?", ask_class="effect", action="write")
    assert _context(client.posted[0]) == ('Class and action set by the server: host, secret (from "password" in the ask; '
                                          "the agent said effect, write).")


@pytest.mark.parametrize("kw", [
    {"need": "Merge PR 27?", "ask_class": "effect", "action": "merge"},
    {"need": "Which color?", "kind": "question"},
    {"need": "Label issue 5?", "ask_class": "effect", "action": "write"}])
async def test_an_ask_the_server_left_as_declared_stays_as_it_is(client: _Client, kw: dict[str, str]) -> None:
    await _ask(context="Ready.", **kw)
    assert _context(client.posted[0]) == "Ready."


async def test_the_note_stands_before_the_rest_of_a_long_question(client: _Client) -> None:
    await _ask("Merge PR 27? " + "It is ready and reviewed. " * 12, context="More.", **WRITE)
    got = _context(client.posted[0])
    assert got.startswith(f"{MERGE}\n\n") and got.endswith("\n\nMore.") and got.count(MERGE) == 1


async def test_a_queued_ask_carries_it_once(client: _Client) -> None:
    await _ask("Which color?", kind="question")
    assert (await _ask("Merge PR 27?", context="Ready.", **WRITE))["queued"]
    client.post_id = "c" * 26
    await server._post_queued(client, await server.identity.self_me(client), "dembaca", {ASK})
    assert _context(client.posted[-1]) == f"{MERGE}\n\nReady."
    assert _open("c" * 26).context == f"{MERGE}\n\nReady."


async def test_an_ask_queued_by_an_older_version_is_posted_without_it(client: _Client) -> None:
    asks.enqueue(BOT, "dembaca", {
        "need": "Merge PR 27?", "context": "Ready.", "recommendation": "", "decision": "", "where": "",
        "blocking": False, "answers": [], "who": "dembaca", "link": "", "kind": "approval", "only_human": False,
        "typed": {"class": "effect", "action": "merge", "object": "", "scope": ""}})
    await server._post_queued(client, await server.identity.self_me(client), "dembaca", set())
    assert _context(client.posted[-1]) == "Ready."


async def test_a_forwarded_question_has_none(monkeypatch: pytest.MonkeyPatch, client: _Client) -> None:
    await _forward(monkeypatch, client, context="Ready.")
    assert all("set by the server" not in json.dumps(p["props"]) for p in client.posted)


async def test_the_note_counts_in_the_length_and_is_never_cut(client: _Client) -> None:
    need = "Merge PR 27?"
    room = natsbus.ASK_CARD_TEXT_MAX - len(need) - len(MERGE) - 2
    out = await _ask(need, context="x" * (room + 1), **WRITE)
    assert out["posted"] is False and f"over {natsbus.ASK_CARD_TEXT_MAX}" in out["hint"] and not client.posted
    await _ask(need, context="x" * room, **WRITE)
    ask = _open()
    assert ask.context == f"{MERGE}\n\n{'x' * room}"  # the full card
    assert natsbus.clean_ask(ask).context.startswith(f"{MERGE}\n\nx")  # the record, cut to its bound


def test_the_word_in_the_note_is_short_and_plain() -> None:
    for text in ("send **`@all`** [x](//y) ~t :+1: _z_ slack", "send " + "z" * 38 + " slack"):
        named = askroute.named(text)
        declared = askclass.Typed("approach")
        note = askclass.set_note(declared, named, text).person
        word = note.split('"')[1]
        assert len(word) <= askclass.WORD_MAX + 1 and not set(word) & set("@`*_[]<>~:/#|\\\n")
        assert note.count('"') == 2 and len(note) < 200


DELETE = 'The ask also names a delete ("delete its branch"), which stands only in its text; the ask\'s action is merge.'


@pytest.mark.parametrize("kw,line", [
    ({"ask_class": "effect", "action": "merge"}, DELETE),
    (WRITE, f"{MERGE} {DELETE}"),
    ({"kind": "question"}, 'Class and action set by the server: effect, merge (from "Merge" in the ask; '
                           f"the agent said approach, no action). {DELETE}"),
    ({}, DELETE)])
async def test_a_second_act_that_deletes_is_named(client: _Client, kw: dict[str, str], line: str) -> None:
    """A specific declared action, a weak one, a lifted question and an approval without a class (#1379)."""
    await _ask("Merge PR 27 and delete its branch?", context="Ready.", **kw)
    assert _context(client.posted[0]) == f"{line}\n\nReady."
    assert json.loads(natsbus.ask_card_bytes_v3(_open()))["context"].startswith(line)


@pytest.mark.parametrize("need,kw", [
    ("Delete the branch?", {}), ("Merge PR 27 (keeps the deleted rows)?", {"ask_class": "effect", "action": "merge"}),
    ("Merge PR 27, which removes the old flag?", {}), ("Delete the merged branch?", WRITE | {"action": "delete"})])
async def test_no_line_where_the_action_is_the_delete_or_none_is_asked_for(
        client: _Client, need: str, kw: dict[str, str]) -> None:
    await _ask(need, context="Ready.", **kw)
    assert _context(client.posted[0]) == "Ready."


@pytest.mark.parametrize("kw", [
    {"need": "PR 27 is green. I also delete the branch. Go?", "decision": "I merge PR 27."},
    {"need": "Merge PR 27?", "object": "PR 27, then delete the branch"},
    {"need": "Merge PR 27?", "scope": "PR 27; den Branch löschen"}])
async def test_a_delete_beside_the_question_or_in_the_object_is_named_too(client: _Client, kw: dict[str, str]) -> None:
    await _ask(ask_class="effect", action="merge", **kw)
    assert _context(client.posted[0]).startswith('The ask also names a delete ("')


async def test_a_queued_ask_names_the_delete_too(client: _Client) -> None:
    await _ask("Which color?", kind="question")
    assert (await _ask("Merge PR 27 and delete its branch?", ask_class="effect", action="merge"))["queued"]
    client.post_id = "c" * 26
    await server._post_queued(client, await server.identity.self_me(client), "dembaca", {ASK})
    assert _context(client.posted[-1]) == DELETE


def test_the_words_of_the_delete_are_short_and_plain() -> None:
    note = server._class_note("approval", "effect", "merge", (
        "Merge PR 5 and delete **`@all`** [x](//y) ~t :+1: _z_ " + "w" * 60 + "?",), ()).person
    words = note.split('"')[1]
    assert note.count('"') == 2 and len(words) <= askclass.WORD_MAX + 1 and not set(words) & set("@`*_[]<>~:/#|\\\n")


@pytest.mark.parametrize("case", [("Merge PR 27?", MERGE), ("Merge PR 27 and delete its branch?", DELETE)])
async def test_a_signature_binds_the_note(client: _Client, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                               case: tuple[str, str]) -> None:
    """From ask_human's own card through the digest and the host's check: a yes signed over the card with
    the note approves; one signed over the same card without it does not. That one is the `card` rule of RT-6.56
    step 5b (#1881): told once as a notice, `refused: card`, never `signed`; it is no answer and the ask stays open."""
    need, said = case
    await _ask(need, context="Ready.", **WRITE)
    card = asks.card(BOT, ASK)
    ask = _open()
    assert card["context"].startswith(MERGE) and card["context"].endswith(f"{said}\n\nReady.")
    typed = {"class": ask.cls, "action": ask.action, "object": ask.object, "scope": ask.scope}
    w = _world(monkeypatch, tmp_path, typed)
    asks.resolve(ME, ASK_ID)
    asks.add(ME, ASK_ID, OWNER, ASK_ID, title="Merge PR 27?", answers=["go", "no-go"], at=time.time(),
             card=card | {"context": "Ready."}, typed=typed)
    try:
        await w.inbox.ensure_connected()
        bare, bare_env = _approval(w)
        asks.resolve(ME, ASK_ID)
        asks.add(ME, ASK_ID, OWNER, ASK_ID, title="Merge PR 27?", answers=["go", "no-go"], at=time.time(),
                 card=card, typed=typed)
        sha, env = _approval(w)
        assert sha != bare
        await _send(w, "go", bare, bare_env)
        ((e, item),) = await w.items()
        _the_notice(e, item, "card")
        _ask_still_open()
        await _send(w, "go", bare, bare_env, seq=902)  # the same once more: a repeat, told no second time
        assert await w.items(timeout=0.3) == []
        await _send(w, "go", sha, env, seq=901)
        ((e, item),) = await w.items()
        assert item["signed"] is True and "refused" not in item and server._ask_answer(e, item)
    finally:
        await w.inbox.close()
