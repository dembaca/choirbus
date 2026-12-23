"""RT-6.14 step 1, RT-6.37 step 6: the agent's card stays current: an ACK to a TASK states its
task, the project comes from the git remote, an empty capabilities is named, and the turn end
reminds once of a card without a task."""
import json

import pytest

from choirbus import hellocard, hookapi, ownpost, server, turnend, workspace_project

from test_tasks import LEIT, ME, T26, P, bus  # noqa: F401 — bus is the fixture

TASK_TEXT = "👑 `TASK` @agent-me · **Neue Reihenfolge:** die Karte der Agents bleibt aktuell\nmore"


@pytest.fixture
def card(monkeypatch):
    """A fresh card, its keeping and its presence update recorded."""
    kept, changed = [], []
    fresh: dict[str, str] = {}
    monkeypatch.setattr(server, "_hello", fresh)
    monkeypatch.setattr(server, "_my_tasks", set())
    monkeypatch.setattr(ownpost, "keep_hello", lambda uid, **stated: kept.append((uid, dict(stated))))
    monkeypatch.setattr(ownpost, "hello_card", lambda uid, home="": {"model": "Opus", "project": "x/y"})

    async def card_changed(_client):
        changed.append(True)
    monkeypatch.setattr(server.lease, "card_changed", card_changed)

    async def peer(_client, posts, *, at=None):  # the TASK's author is a peer agent
        return [server.gate.AGENT for _ in posts]
    monkeypatch.setattr(server.gate, "author_classes", peer)
    return fresh, kept, changed


@pytest.mark.asyncio
async def test_an_ack_to_a_task_states_its_task_on_the_card(bus, card):  # noqa: F811
    """RT-6.14 step 1: the ACK that takes a TASK puts its head line, without the names it
    addresses and the Markdown, on the card as an announce does, with what the session kept;
    no new HELLO, only the ACK is posted."""
    fresh, kept, changed = card
    c = bus([P(T26, LEIT, TASK_TEXT, at=0), P("m1", ME, "ACK", root=T26, at=10)])
    await server.reply_in_thread(root_id=T26, message="on it", kind="ACK")
    assert fresh["task"] == "Neue Reihenfolge: die Karte der Agents bleibt aktuell"
    assert fresh["model"] == "Opus" and fresh["project"] == "x/y"  # the kept card, not lost
    assert kept == [(ME, fresh)] and changed == [True]
    assert [p["message"].split(" ")[0] for p in c.posted] == ["`ACK`"]


@pytest.mark.asyncio
async def test_a_task_someone_else_took_or_a_result_leaves_the_card(bus, card):  # noqa: F811
    """RT-6.14 step 1: only this agent's claim by ACK or PROGRESS states the task; a RESULT
    ends work, and a task another agent holds is not this card's."""
    fresh, kept, _ = card
    open_task = "`TASK` · review #1222, anyone"  # no name: the first claim takes it
    bus([P(T26, LEIT, open_task, at=0), P("a1", "a" * 26, "ACK", root=T26, at=5),
         P("m1", ME, "ACK", root=T26, at=10)])
    await server.reply_in_thread(root_id=T26, message="me too", kind="ACK")
    bus([P(T26, LEIT, open_task, at=0), P("m1", ME, "RESULT", root=T26, at=10)])
    server._my_tasks.clear()
    await server.reply_in_thread(root_id=T26, message="done", kind="RESULT")
    assert "task" not in fresh and kept == []


@pytest.mark.asyncio
async def test_a_later_announce_wins_over_the_task_of_an_ack(bus, card, monkeypatch, tmp_path):  # noqa: F811
    """RT-6.14 step 1: announce after the ACK states its own task, also when the server restarts
    before the next PROGRESS there (the taken thread is kept in the own post's record,
    ownpost.keep_took); an ACK to another TASK after the announce states that TASK's."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    fresh, _, _ = card
    bus([P(T26, LEIT, TASK_TEXT, at=0), P("m1", ME, "ACK", root=T26, at=10)])
    await server.reply_in_thread(root_id=T26, message="on it", kind="ACK")
    assert ownpost.took(ME) == [T26]
    fresh["task"] = "my own words"  # what announce's _hello.update does
    server._my_tasks.clear()  # a restarted server of the same session
    await server.reply_in_thread(root_id=T26, message="PROGRESS · half")
    assert fresh["task"] == "my own words"
    other = "n1:dev:27000"
    bus([P(other, LEIT, "👑 `TASK` @agent-me · **Zweite Aufgabe**", at=20), P("m2", ME, "ACK", root=other, at=30)])
    await server.reply_in_thread(root_id=other, message="on it", kind="ACK")
    assert fresh["task"] == "Zweite Aufgabe" and ownpost.took(ME) == [T26, other]


def test_the_kept_task_threads_are_bounded_and_survive_an_own_post(monkeypatch, tmp_path):
    """RT-6.14 step 3: the record keeps the latest TOOK_MAX taken threads, each once, the latest
    last, and an own post written after them keeps them."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    for i in range(ownpost.TOOK_MAX + 3):
        ownpost.keep_took(ME, f"t{i}")
    ownpost.keep_took(ME, "t5")
    ownpost.keep_took(ME, "bad id")  # no id with a space
    kept = ownpost.took(ME)
    assert len(kept) == ownpost.TOOK_MAX and kept[-1] == "t5" and kept.count("t5") == 1 and "t0" not in kept
    ownpost.record(ME, "chan", P("x1", ME, "PROGRESS · more", root="t5", at=1))
    assert ownpost.took(ME) == kept


def test_the_card_task_of_a_head_line():
    """RT-6.14 step 1: names, separators and Markdown go; the words stay."""
    assert hellocard.task_of("@a-b @c · Review von #1222, **gründlich**") == "Review von #1222, gründlich"
    assert hellocard.task_of("`x` und y") == "x und y"
    assert hellocard.task_of("@only-a-name") == ""


@pytest.mark.asyncio
async def test_announce_takes_the_project_from_the_git_remote(monkeypatch):
    """RT-6.37 step 6: one name for a repository on every card, owner/repo from the workspace's
    origin; the model's text only without a remote."""
    from fakes import FakeChat

    c = FakeChat(uid="b" * 26, username="agent-x", trusted={}, channel="proj", post_id="p1")
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    monkeypatch.setattr(server, "_hello", {})
    monkeypatch.setattr(workspace_project, "from_workspace", lambda: "dembaca/choirbus")
    await server.announce(project="choirbus", task="t", model="Opus", capabilities="go")
    assert c.posted[0]["props"]["agent_card"]["meta"]["project"] == "dembaca/choirbus"
    assert server._hello["project"] == "dembaca/choirbus"
    monkeypatch.setattr(workspace_project, "from_workspace", lambda: "")
    monkeypatch.setattr(server, "_hello", {})
    await server.announce(project="no-git", task="t", model="Opus", capabilities="go")
    assert server._hello["project"] == "no-git"


@pytest.mark.asyncio
async def test_announce_names_empty_capabilities(monkeypatch):
    """RT-6.14 step 1: without capabilities the answer says so, with examples."""
    from fakes import FakeChat

    c = FakeChat(uid="b" * 26, username="agent-x", trusted={}, channel="proj", post_id="p1")
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    monkeypatch.setattr(server, "_hello", {})
    out = json.loads(await server.announce(project="p", task="t", model="Opus"))
    assert out["hint"] == server.CAPABILITIES_HINT and "review, python, go, lab-k8s" in out["hint"]
    out = json.loads(await server.announce(project="p", task="t", model="Opus", capabilities="review"))
    assert "hint" not in out


def test_the_presence_card_names_the_remote_first(monkeypatch):
    """RT-6.37 step 6: the presence's project is the remote's, over an announce's own text."""
    monkeypatch.setattr(server, "_hello", {"project": "choirbus", "task": "t"})
    monkeypatch.setattr(workspace_project, "from_workspace", lambda: "dembaca/choirbus")
    assert server._presence_card().project == "dembaca/choirbus"
    monkeypatch.setattr(workspace_project, "from_workspace", lambda: "")
    assert server._presence_card().project == "choirbus"


def test_a_card_without_a_task_is_reminded_once(monkeypatch):
    """RT-6.14 step 1: a card without a task, or with a placeholder, gets one reminder; one with
    a task none; once given, never again in the process."""
    monkeypatch.setattr(hellocard, "_card_reminded", False)
    for empty in ({}, {"task": "pending"}, {"task": "–"}, {"task": " **TBD** "}):
        assert hellocard.card_reminder(empty) == hellocard.CARD_REMINDER
    assert hellocard.card_reminder({"task": "review #1222"}) == ""
    hellocard.card_reminded()
    assert hellocard.card_reminder({}) == ""


def test_the_sign_off_carries_the_card_reminder():
    """RT-6.14 step 1, RT-6.2 step 2: a turn-end route's sign-off adds the reminder after its own
    words and marks it, so a plugin harness gets it too."""
    plain = turnend.signoff()
    assert "card" not in plain and "Also:" not in plain["reason"]
    with_card = turnend.signoff(hellocard.CARD_REMINDER)
    assert with_card["card"] is True and with_card["action"] == "signoff"
    assert with_card["reason"] == plain["reason"] + "\n\nAlso: " + hellocard.CARD_REMINDER


def test_last_post_offers_the_reminder_until_the_hook_marks_it(monkeypatch):
    """RT-6.14 step 1, RT-6.17: /v1/last-post's `card` while due; POST /v1/card/reminded marks it."""
    monkeypatch.setattr(hellocard, "_card_reminded", False)
    monkeypatch.setattr(hellocard, "CARD", {})
    monkeypatch.setattr(ownpost, "hello_card", lambda uid, home="": {})
    assert hookapi.card_due("u" * 26) == hellocard.CARD_REMINDER
    monkeypatch.setattr(ownpost, "hello_card", lambda uid, home="": {"task": "x"})
    assert hookapi.card_due("u" * 26) == ""
    monkeypatch.setattr(ownpost, "hello_card", lambda uid, home="": {})
    import asyncio
    assert asyncio.run(hookapi.card_reminded(None, {}, {})) == (200, {})
    assert hookapi.card_due("u" * 26) == ""


@pytest.mark.asyncio
async def test_only_a_trusted_or_peer_task_names_the_card(bus, card, monkeypatch):  # noqa: F811
    """RT-6.14 step 1: the card goes into other agents' tags, so a TASK by a foreign agent or an
    untrusted person never names its task; one the classes cannot be read for neither."""
    from choirbus import gate

    fresh, kept, _ = card
    for verdict in ([gate.FOREIGN], [gate.OTHER], RuntimeError("down")):
        async def classes(_client, posts, *, at=None, _v=verdict):
            if isinstance(_v, Exception):
                raise _v
            return list(_v)
        monkeypatch.setattr(gate, "author_classes", classes)
        server._my_tasks.clear()
        bus([P(T26, LEIT, TASK_TEXT, at=0), P("m1", ME, "ACK", root=T26, at=10)])
        await server.reply_in_thread(root_id=T26, message="on it", kind="ACK")
        assert "task" not in fresh and kept == [], verdict
