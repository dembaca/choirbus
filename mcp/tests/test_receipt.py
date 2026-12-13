"""The 👑's receipts and the claim over a missing one (ADR-007 steps 3 to 5,
amendment step 2, phase E): RT-6.12 step 7 (the 👀 at the take-up, the ⏳
during a turn), RT-6.6 step 10 (the marker, the watch, the claim, crown_taken,
the yield) and RT-6.25 step 6 (a question without a receipt goes to the human
after MM_ACK_WAIT_SEC)."""

import asyncio
import json
import time

import pytest

from choirbus import a2a, crownlog, gate, lease, life, receipt
from choirbus.mmjson import post_of
from choirbus.gate import AGENT, OTHER, TRUSTED
from choirbus.model import ChannelUser, Mark

from fakes import WORK, FakeChat

ME = "m" * 26       # this agent
HOLDER = "k" * 26   # the home's 👑
NEXT = "n" * 26     # another member, younger than this one
HUMAN = "h" * 26
PID = "p" * 26
SEEN, WAITS = a2a.receipt_reaction(Mark.SEEN), a2a.receipt_reaction(Mark.WAITS)
MARKED = f"coordinator · working · {lease.RECEIPT_MARK} · proj · ~agents"


class Chat(FakeChat):
    """FakeChat that records the reactions it puts on posts."""

    def __init__(self, **kw):
        super().__init__(uid=ME, username="agent-me", agents={ME, HOLDER, NEXT},
                         names={HUMAN: "dembaca", HOLDER: "agent-coord", ME: "agent-me"}, **kw)
        self.reacted: list[tuple[str, str]] = []

    async def add_reaction(self, post_id, emoji):
        self.reacted.append((post_id, emoji))

    def agent(self, uid, name, created, emoji="hammer_and_wrench", text="working · proj · ~agents",
              expires_in=150):
        status = {"emoji": emoji, "text": text, "duration": "date_and_time",
                  "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + expires_in))}
        self.members = [m for m in self.members if m.id != uid] + [
            ChannelUser(uid, name, created, custom_status=status)]
        self.presence[uid] = "online"


@pytest.fixture
def chat(monkeypatch):
    monkeypatch.setenv("CB_MM_BOT_USER_ID", ME)
    monkeypatch.delenv("CB_ACK_WAIT_SEC", raising=False)
    monkeypatch.delenv("CB_LEASE_SEC", raising=False)
    return Chat()


def _crown_log() -> list[tuple[str, str]]:
    f = crownlog.log_path()
    return [(e["event"], e["way"]) for e in map(json.loads, f.read_text().splitlines())] if f and f.exists() else []


def _post(message="please look at the build", user=HUMAN, pid=PID, **raw):
    return post_of({"id": pid, "message": message, "user_id": user, "channel_id": WORK,
                    "create_at": int(time.time() * 1000), **raw})


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


def _hold():
    lease._save_coord(ME, int(time.time()) + 150, 0, 0)


# --- the holder's side (RT-6.12 step 7) --------------------------------------------------

async def test_the_holder_sets_the_eyes_at_the_take_up_not_at_arrival(chat, monkeypatch):
    """RT-6.12 step 7: a post that wakes the 👑, pushed while no turn runs, gets
    the 👀 when the agent takes it up (a tool call, a turn's start)."""
    monkeypatch.setattr(receipt, "pushes", lambda: True)
    _hold()
    await receipt.arrived(chat, _post(), ME, False)
    await _settle()
    assert chat.reacted == []
    life.take_up()
    await _settle()
    assert chat.reacted == [(PID, SEEN)]


async def test_during_a_turn_the_hourglass_at_once_and_the_eyes_with_the_next_turn(chat, monkeypatch):
    """RT-6.12 step 7 (decided 2026-11-12): every waking post that comes while a
    turn runs gets ⏳ at once; a tool call of that turn does not take it up,
    the turn's end does."""
    monkeypatch.setattr(receipt, "pushes", lambda: True)
    _hold()
    life.turn(True)
    await receipt.arrived(chat, _post(), ME, False)
    await _settle()
    assert chat.reacted == [(PID, WAITS)]
    life.take_up()
    await _settle()
    assert chat.reacted == [(PID, WAITS)]
    life.turn(False)
    await _settle()
    assert chat.reacted == [(PID, WAITS), (PID, SEEN)]


async def test_without_a_channel_the_return_of_wait_for_events_delivers(chat):
    """RT-6.12 step 7: without pushes a take-up delivers nothing; the post
    wait_for_events returns gets the 👀 (the Stop hook's drain, a listen
    window). The ⏳ comes during a turn there too."""
    _hold()
    life.turn(True)
    await receipt.arrived(chat, _post(), ME, False)
    life.turn(False)
    await _settle()
    assert chat.reacted == [(PID, WAITS)]
    receipt.delivered([PID, "x" * 26])
    await _settle()
    assert chat.reacted == [(PID, WAITS), (PID, SEEN)]


async def test_a_failed_receipt_is_tried_once_more(chat, monkeypatch):
    """The amendment's open question: the holder retries the reaction once."""
    calls = []

    async def flaky(post_id, emoji):
        calls.append(emoji)
        if len(calls) == 1:
            raise OSError("socket")
    monkeypatch.setattr(chat, "add_reaction", flaky)
    _hold()
    await receipt.arrived(chat, _post(), ME, False)
    receipt.delivered([PID])
    await _settle()
    assert calls == [SEEN, SEEN]


# --- who owes the receipt (#813, RT-6.12 step 7) ----------------------------------------

async def test_the_addressee_owes_the_eyes_for_a_mention_without_the_crown(chat):
    """Blind spot 1: a post that names this agent is its to receipt, whoever holds the crown."""
    await receipt.arrived(chat, _post("@agent-me which branch?"), ME, False, False, "mention")
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [(PID, SEEN)]


async def test_a_mention_in_a_guest_channel_is_receipted_too(chat):
    """Blind spot 4: not only the home; a guest channel's mention is the addressee's."""
    await receipt.arrived(chat, _post("@agent-me look", channel_id="g" * 26), ME, False, False, "mention")
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [(PID, SEEN)]


async def test_a_reply_in_the_agents_own_thread_is_its_to_receipt(chat):
    """Blind spot 2: the thread's agent sets the 👀 for a reply that names nobody."""
    await receipt.arrived(chat, _post("thanks, go on", root_id="r" * 26), ME, False, True)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [(PID, SEEN)]
    receipt.reset()
    chat.reacted.clear()
    await receipt.arrived(chat, _post("thanks, go on", root_id="r" * 26), ME, False, False)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == []  # not its thread, no crown: nothing owed


async def test_the_holder_owes_nothing_for_a_reply_in_another_agents_thread(chat, monkeypatch):
    """Blind spot 2: a human's reply in a reachable peer's thread is that agent's; the 👑 would
    show a 👀 for a post it was never given."""
    async def theirs(client, root, uid):
        return True
    monkeypatch.setattr(gate, "other_agents_thread", theirs)
    _hold()
    await receipt.arrived(chat, _post("and the tests?", root_id="r" * 26), ME, False)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == []


async def test_the_awaited_taker_owes_the_eyes_in_the_window_without_a_crown(chat, monkeypatch):
    """Blind spot 3 (#618): no one holds the crown, the taker a release named is woken for a
    person's plain post and owes its receipt, so the push `for_crown` never goes unreceipted."""
    monkeypatch.setattr(lease, "wakes_as_crown", lambda uid: True)
    await receipt.arrived(chat, _post(), ME, False)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [(PID, SEEN)]


DM_FROM = "alice" + "a" * 20  # a NATS agent's name
DM_ID = "n1:@dm:41"


async def test_a_dm_from_a_nats_agent_gets_its_eyes(chat):
    """#890 (RT-6.12 step 7): a DM from a NATS agent is owed its 👀 by the addressee (the reaction
    goes on the DM lane); ⏳ at once while a turn runs, as for any post."""
    life.turn(True)
    await receipt.arrived(chat, _post("please look", user=DM_FROM, pid=DM_ID, channel_id=""), ME, False,
                          False, "dm", True)
    await _settle()
    assert chat.reacted == [(DM_ID, WAITS)]
    life.turn(False)
    receipt.delivered([DM_ID])
    await _settle()
    assert chat.reacted == [(DM_ID, WAITS), (DM_ID, SEEN)]


async def test_a_dm_without_a_nats_route_owes_nothing(chat):
    """#890: a DM of a Mattermost bot (relayed, its sender no NATS name) or a group DM (no NATS
    id) has no way to carry the reaction back: nothing is owed, no failed call is counted."""
    await receipt.arrived(chat, _post("hi", user="b" * 26, pid=DM_ID, channel_id=""), ME, False,
                          False, "dm", True)
    await receipt.arrived(chat, _post("hi", user=DM_FROM, pid="g" * 26, channel_id=""), ME, False,
                          False, "dm", True)
    receipt.delivered([DM_ID, "g" * 26])
    await _settle()
    assert chat.reacted == [] and receipt.info()["owed"] == 0


async def test_a_dm_and_an_fyi_in_the_own_thread_owe_nothing(chat):
    """5c: an fyi post wakes only whom it names."""
    await receipt.arrived(chat, _post("@agent-me hi"), ME, False, False, "dm")
    await receipt.arrived(chat, _post("ACK on it", pid="q" * 26, root_id="r" * 26, kind="ack",
                                      props={"a2a": {"kind": "ACK", "intent": "fyi"}}), ME, False, True)
    receipt.delivered([PID, "q" * 26])
    await _settle()
    assert chat.reacted == []


async def test_the_holder_owes_one_receipt_not_two_in_another_agents_thread(chat, monkeypatch):
    """1: a thread another agent started and the holder posted in: a human's reply is that agent's
    (as wake_reason), so the holder owes none even though the thread is also its own."""
    async def theirs(client, root, uid):
        return True
    monkeypatch.setattr(gate, "other_agents_thread", theirs)
    _hold()
    await receipt.arrived(chat, _post("and the tests?", root_id="r" * 26), ME, False, True)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == []


async def test_the_taker_keeps_its_window_receipts_when_its_take_lands(chat, monkeypatch):
    """3 (#618): posts owed in the window before the take are kept when the hold begins; only the
    holder's own set of an earlier hold is forgotten."""
    monkeypatch.setattr(lease, "wakes_as_crown", lambda uid: True)
    await receipt.arrived(chat, _post(), ME, False)               # the window: no crown yet
    await receipt.arrived(chat, _post("@agent-me x", pid="m" * 26), ME, False, False, "mention")
    lease.hold_began()
    receipt.delivered([PID, "m" * 26])
    await _settle()
    assert sorted(p for p, _ in chat.reacted) == sorted([PID, "m" * 26])
    receipt.reset()
    chat.reacted.clear()
    _hold()
    await receipt.arrived(chat, _post(), ME, False)               # the holder's own set
    lease.hold_began()
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == []


async def test_the_self_yield_counts_only_the_crowns_posts(chat, monkeypatch):
    """4: a mention in a guest channel with no 👀 is no reason for the holder to yield the crown."""
    monkeypatch.setattr(life, "ack_wait_sec", lambda: 0)
    _hold()
    await receipt.arrived(chat, _post("@agent-me look", channel_id="g" * 26), ME, False, False, "mention")
    assert not await receipt.silent_holder(chat, ME)
    await receipt.arrived(chat, _post(pid="c" * 26), ME, False)  # another post: each is receipted once
    assert await receipt.silent_holder(chat, ME)


async def test_a_holder_busy_in_a_long_turn_does_not_yield_over_its_own_waits(chat, monkeypatch):
    """#845, RT-6.38 step 5: a person's post comes during a turn and gets the ⏳; the read back
    through the bridge's history cannot show a bot's reaction (FakeChat returns none, as the
    bridge does), so the holder judges its receipt from what its own server set: no yield while
    the turn runs, however long it takes; a post whose ⏳ failed is still a missing receipt."""
    monkeypatch.setattr(life, "ack_wait_sec", lambda: 0)
    monkeypatch.setattr(receipt, "pushes", lambda: True)
    _hold()
    life.turn(True)
    await receipt.arrived(chat, _post(), ME, False)
    await _settle()
    assert chat.reacted == [(PID, WAITS)]
    assert not await receipt.silent_holder(chat, ME)
    assert not await receipt.silent_holder(chat, ME)  # and again on the next beat

    async def refused(post_id, emoji):
        raise RuntimeError("503")
    monkeypatch.setattr(chat, "add_reaction", refused)
    await receipt.arrived(chat, _post(pid="q" * 26), ME, False)
    await _settle()
    assert await receipt.silent_holder(chat, ME)  # no ⏳ on it: that one is a missing receipt
    life.turn(False)


async def test_a_dm_that_names_the_agent_is_no_mention_for_a_receipt(chat):
    """A: the inbox classifies a DM with an @-mention as `mention` (the mention is checked first),
    so the channel type decides: a DM's reaction is refused over NATS, nothing is owed."""
    from choirbus.websocket_inbox import classify_post
    post = _post("@agent-me hi")
    kind = classify_post(post, bot_user_id=ME, bot_username="agent-me", channel_type="D")
    assert kind == "mention"
    await receipt.arrived(chat, post, ME, False, False, kind, True)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == []


async def test_the_holder_yields_over_a_routed_question_nobody_receipted(chat, monkeypatch):
    """B (RT-6.25, RT-6.38 step 5): a question routed to the holder names it, in its home: a
    mention for the receipt, and still one the self-yield counts."""
    monkeypatch.setattr(life, "ack_wait_sec", lambda: 0)
    _hold()
    await receipt.arrived(chat, _post("@agent-me which branch?"), ME, False, False, "mention")
    assert await receipt.silent_holder(chat, ME)


async def test_a_receipt_that_fails_twice_is_counted_and_shown_in_bus_info(chat, monkeypatch, caplog):
    """Blind spot 10: never silent: a warning, and `receipts` in bus_info says how many failed."""
    async def refused(post_id, emoji):
        raise OSError("refused")
    monkeypatch.setattr(chat, "add_reaction", refused)
    _hold()
    await receipt.arrived(chat, _post(), ME, False)
    with caplog.at_level("WARNING", logger="choirbus.receipt"):
        receipt.delivered([PID])
        await _settle()
    assert receipt.info()["failed"] == 1 and "OSError" in receipt.info()["last_failure"]
    assert any("not set" in r.getMessage() and r.levelname == "WARNING" for r in caplog.records)


@pytest.mark.parametrize("message, cls, wakes", [
    ("please look at the build", OTHER, True),        # a human's plain post
    ("@agent-coord which branch?", AGENT, True),     # a mention, a routed question too
    ("@agent-x take the build", TRUSTED, False),     # for the agent it names
    ("@channel standup", TRUSTED, False),            # for everyone
    ("DONE with the build", AGENT, False),           # an agent's post naming nobody
])
def test_what_wakes_the_holder(message, cls, wakes):
    """RT-6.12 step 3, RT-6.6 step 5: the posts that ask for a receipt."""
    assert receipt.wakes_holder(_post(message), cls, HOLDER, "agent-coord", WORK) is wakes


def test_a_quiet_line_and_another_channel_wake_nobody():
    usage = _post("ctx 86%", props={"a2a": {"kind": a2a.CROWN_TAKEN}})
    assert not receipt.wakes_holder(usage, AGENT, HOLDER, "agent-coord", WORK)
    assert not receipt.wakes_holder(_post(channel_id="z" * 26), OTHER, HOLDER, "agent-coord", WORK)


# --- the others' watch (RT-6.6 step 10) ---------------------------------------------------

# --- the claim, crown_taken and the yield (RT-6.6 step 10) -----------------------------------

def _home(chat, holder_text=MARKED):
    chat.agent(HOLDER, "agent-coord", 1000, "crown", holder_text)
    chat.agent(ME, "agent-me", 2000)
    chat.agent(NEXT, "agent-next", 3000)


async def test_the_holders_status_is_the_crowns_without_a_marker(chat):
    """RT-6.38: the bridge shows the crown of a home over NATS by the claims, with no receipt marker."""
    _hold()
    await lease.set_status(chat, "working")
    assert chat.status["emoji"] == "crown" and lease.RECEIPT_MARK not in chat.status["text"].split(" · ")
    assert lease.entry({"text": chat.status["text"]}).status == "working"


def _own_line(holder=HOLDER):
    return {"id": "r" * 26, "user_id": ME, "channel_id": WORK, "create_at": int(time.time() * 1000) + 1000,
            "message": "taken over", "props": {"a2a": {"kind": a2a.CROWN_TAKEN, "holder": holder}}}


# --- a question to the 👑 (RT-6.25 step 6, ADR-007 step 5) --------------------------------

# --- #893: a broadcast is receipted by each agent it wakes ---------------------------------

async def test_a_broadcast_gets_a_receipt_from_each_agent_it_wakes(chat):
    """#893 (RT-6.12 step 7): `@channel`, `@here`, `@all` and a post `to all` wake every agent of
    the home (wake_reason), so the agent owes its 👀 for it, as for a mention."""
    await receipt.arrived(chat, _post("@channel standup now"), ME, False, False, receipt.BROADCAST)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [(PID, SEEN)]


# --- #891: owed receipts survive a restart (RT-6.12 step 7, RT-6.2 step 9) ----------------

async def test_owed_receipts_are_kept_and_given_back_after_a_restart(chat, monkeypatch):
    """#891: a post owed a receipt is kept in `receipts-<key>.env`; a new server of the session
    (a restart, `--resume`) takes it back and sets the 👀 at the next take-up."""
    monkeypatch.setattr(receipt, "pushes", lambda: True)
    _hold()
    await receipt.arrived(chat, _post(), ME, False)
    from choirbus import session_file
    f = session_file.state_dir() / f"receipts-{session_file.state_key(ME)}.env"
    assert f.read_text().split()[0] == PID
    receipt.reset()  # the old server is gone: its memory with it
    assert receipt.info()["owed"] == 0
    receipt.restore(chat, ME)
    assert receipt.info()["owed"] == 1
    life.take_up()
    await _settle()
    assert chat.reacted == [(PID, SEEN)]
    assert not f.exists()  # given: nothing is owed any more


async def test_a_restored_post_is_not_owed_twice_when_it_comes_again(chat):
    """#891: the read mark replays a post the old server did not hand over; it keeps its one
    receipt, no second ⏳."""
    life.turn(True)
    await receipt.arrived(chat, _post("@agent-me look"), ME, False, False, "mention")
    await _settle()
    assert chat.reacted == [(PID, WAITS)]
    receipt.reset()
    receipt.restore(chat, ME)
    await receipt.arrived(chat, _post("@agent-me look"), ME, False, False, "mention")
    await _settle()
    assert chat.reacted == [(PID, WAITS)] and receipt.info()["owed"] == 1


async def test_a_stale_or_garbled_line_is_not_restored(chat):
    """#891: only a line of a post id and a time within KEEP_SEC comes back; nothing raises."""
    from choirbus import session_file
    f = session_file.state_dir() / f"receipts-{session_file.state_key(ME)}.env"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(f"{PID} {int(time.time()) - receipt.KEEP_SEC - 10:.0f}\nnot a line\n{'a' * 80} {int(time.time())}\n"
                 f"fresh1 {int(time.time())}\n")
    receipt.restore(chat, ME)
    assert receipt.info()["owed"] == 1


# --- #892: an edit that newly wakes an agent is receipted once ----------------------------

async def test_an_edit_that_names_the_agent_gets_one_receipt(chat):
    """#892 (RT-6.12 step 3 and 7): the inbox passes an edited post it queues as a mention; it is
    receipted once, however often it arrives."""
    for _ in range(2):
        await receipt.arrived(chat, _post("@agent-me which branch?"), ME, False, False, "mention", False)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [(PID, SEEN)]
    chat.reacted.clear()
    await receipt.arrived(chat, _post("hello all", pid="q" * 26), ME, False, False, "", False)
    assert receipt.info()["owed"] == 0  # an edit that names nobody owes nothing


async def test_a_gated_edit_gets_no_receipt(chat):
    """#892, RT-6.16: an edit the server gates (a post it starts nothing for) is neither receipted
    nor owed."""
    await receipt.arrived(chat, _post("@agent-me which branch?"), ME, True, False, "mention", False)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [] and receipt.info()["owed"] == 0


# --- #894: a turn that never ends ---------------------------------------------------------

async def test_a_turn_without_a_stop_hook_gets_its_eyes_after_the_quiet_period(chat, monkeypatch):
    """#894 (RT-6.12 step 7): the Stop hook never ran, so ⏳ stayed; the heartbeat's `sweep` takes
    the post up once the agent showed no sign for TURN_QUIET_SEC, but not before."""
    monkeypatch.setattr(receipt, "pushes", lambda: True)
    life.turn(True)
    await receipt.arrived(chat, _post("@agent-me look"), ME, False, False, "mention")
    await _settle()
    receipt.sweep()
    await _settle()
    assert chat.reacted == [(PID, WAITS)]  # a turn that runs: nothing yet
    monkeypatch.setattr(life, "_sign", time.time() - receipt.TURN_QUIET_SEC - 1)
    receipt.sweep()
    await _settle()
    assert chat.reacted == [(PID, WAITS), (PID, SEEN)]
    receipt.sweep()
    await _settle()
    assert len(chat.reacted) == 2  # once


async def test_the_sweep_does_nothing_without_pushes_or_outside_a_turn(chat, monkeypatch):
    """#894: `sweep` takes a post up only with pushes (a confirmed channel) and only while a turn
    runs: without pushes the 👀 waits for wait_for_events (`delivered`), and a turn that ended
    needs no sweep."""
    life.turn(True)
    await receipt.arrived(chat, _post("@agent-me look"), ME, False, False, "mention")
    await _settle()
    monkeypatch.setattr(life, "_sign", time.time() - receipt.TURN_QUIET_SEC - 1)
    receipt.sweep()  # no pushes: nothing taken up
    await _settle()
    assert chat.reacted == [(PID, WAITS)]
    monkeypatch.setattr(receipt, "pushes", lambda: True)
    life.turn(False)  # the turn ended (its own take-up gives the 👀), then a later sweep adds none
    await _settle()
    seen = list(chat.reacted)
    receipt.sweep()
    await _settle()
    assert chat.reacted == seen


async def test_a_broadcast_in_the_lobby_or_gated_gets_no_receipt(chat):
    """#893 review: `@channel` wakes the lobby's agents too, but only the home's agents receipt it
    (in the lobby every project's agent would answer), and a gated broadcast wakes nobody."""
    await receipt.arrived(chat, _post("@channel standup now", channel_id="l" * 26), ME, False, False,
                          receipt.BROADCAST)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [] and receipt.info()["owed"] == 0
    await receipt.arrived(chat, _post("@channel standup now"), ME, True, False, receipt.BROADCAST)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [] and receipt.info()["owed"] == 0
