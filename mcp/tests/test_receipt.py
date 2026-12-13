"""The 👑's receipts and the claim over a missing one (ADR-007 steps 3 to 5,
amendment step 2, phase E): RT-6.12 step 7 (the 👀 at the take-up, the ⏳
during a turn), RT-6.6 step 10 (the marker, the watch, the claim, crown_taken,
the yield) and RT-6.25 step 6 (a question without a receipt goes to the human
after MM_ACK_WAIT_SEC)."""

import asyncio
import json
import time

import pytest

from choirbus import a2a, askroute, crownlog, gate, lease, life, receipt
from choirbus.mmjson import post_of
from choirbus.gate import AGENT, OTHER, TRUSTED
from choirbus.model import ChannelUser, Mark, Reaction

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


def _holder_seen(marked=True):
    lease._holder_id, lease._holder_name, lease._holder_marked = HOLDER, "agent-coord", marked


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
    _holder_seen()
    await receipt.arrived(chat, _post("@agent-me which branch?"), ME, False, False, "mention")
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [(PID, SEEN)] and receipt.due() == 0  # no watch of the holder's either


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


async def test_a_dm_and_an_fyi_in_the_own_thread_owe_nothing(chat):
    """5a, 5c: a DM's reaction is refused over NATS; an fyi post wakes only whom it names."""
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


async def test_a_peer_does_not_take_the_crown_over_another_agents_thread(chat, monkeypatch):
    """2: the watch of the holder's receipt is the same rule: no 👀 from the holder for a human's
    reply in another agent's thread is no reason for a claim."""
    async def theirs(client, root, uid):
        return True
    monkeypatch.setattr(gate, "other_agents_thread", theirs)
    _holder_seen()
    await receipt.arrived(chat, _post("and the tests?", root_id="r" * 26), ME, False)
    assert receipt.due() == 0
    await receipt.arrived(chat, _post("plain"), ME, False)
    assert receipt.due() > 0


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

async def test_a_member_watches_a_post_for_a_marked_holder_only(chat):
    """Decided 2026-11-12: a holder without the marker (an older plugin) is
    judged as before; a post the member gates starts nothing."""
    _holder_seen(marked=False)
    await receipt.arrived(chat, _post(), ME, False)
    assert receipt.due() == 0
    _holder_seen()
    await receipt.arrived(chat, _post(), ME, True)
    assert receipt.due() == 0
    await receipt.arrived(chat, _post(), ME, False)
    assert receipt.due() == pytest.approx(time.time() + 45, abs=2)


async def test_with_trusted_humans_an_untrusted_post_starts_no_watch(chat):
    """RT-6.16: its own trust decides whether the post counts as a wake."""
    chat.trusted = {HUMAN: "dembaca"}
    _holder_seen()
    await receipt.arrived(chat, _post(user="v" * 26), ME, False)
    assert receipt.due() == 0
    await receipt.arrived(chat, _post(), ME, False)
    assert receipt.due() > 0


async def test_the_holders_reaction_heard_ends_the_watch(chat):
    """A post answered with a receipt costs the others no read."""
    _holder_seen()
    await receipt.arrived(chat, _post(), ME, False)
    receipt.heard(Reaction(user_id=HUMAN, post_id=PID, emoji_name=SEEN))
    assert receipt.due() > 0
    receipt.heard(Reaction(user_id=HOLDER, post_id=PID, emoji_name=WAITS))
    assert receipt.due() == 0


async def test_without_a_receipt_two_looks_then_the_claim_at_the_slot(chat, monkeypatch):
    """ADR-007 step 3: a look after the wait, one more 10 s later, then the
    claim at this agent's slot; a receipt found at a look ends it."""
    claims, slot = [], [2]

    async def take_over(client, holder, pid):
        claims.append((holder, pid))
        return True

    async def slot_over(client, holder):
        return slot[0]
    monkeypatch.setattr(lease, "take_over", take_over)
    monkeypatch.setattr(lease, "slot_over", slot_over)
    _holder_seen()
    await receipt.arrived(chat, _post(), ME, False)
    w = receipt._watch[PID]
    w.due = 0
    assert not await receipt.check(chat)
    assert w.step == 1 and w.due == pytest.approx(w.at + 55)
    w.due = 0
    assert not await receipt.check(chat)
    assert w.step == 2 and w.due == pytest.approx(w.at + 45 + 2 * lease.SLOT_SEC)
    w.due = 0
    assert await receipt.check(chat)
    assert claims == [(HOLDER, PID)] and receipt.due() == 0
    # A late 👀 found at the slot's look ends the watch without a claim.
    await receipt.arrived(chat, _post(), ME, False)
    w = receipt._watch[PID]
    w.step, w.slot, w.due = 2, 2, 0
    chat.reacts[PID] = [{"user_id": HOLDER, "post_id": PID, "emoji_name": SEEN}]
    assert not await receipt.check(chat) and len(claims) == 1 and receipt.due() == 0


async def test_a_receipt_at_the_first_look_starts_nothing(chat, monkeypatch):
    async def never(*a):
        raise AssertionError("no claim")
    monkeypatch.setattr(lease, "take_over", never)
    _holder_seen()
    await receipt.arrived(chat, _post(), ME, False)
    chat.reacts[PID] = [{"user_id": HOLDER, "post_id": PID, "emoji_name": WAITS}]
    receipt._watch[PID].due = 0
    assert not await receipt.check(chat) and receipt.due() == 0


# --- the claim, crown_taken and the yield (RT-6.6 step 10) -----------------------------------

def _home(chat, holder_text=MARKED):
    chat.agent(HOLDER, "agent-coord", 1000, "crown", holder_text)
    chat.agent(ME, "agent-me", 2000)
    chat.agent(NEXT, "agent-next", 3000)


async def test_the_holders_status_is_the_crowns_without_a_marker(chat):
    """RT-6.38: the bridge shows the crown of a home over NATS by the claims, with no receipt marker."""
    _hold()
    await lease.set_status(chat, "working")
    assert chat.status["emoji"] == "crown" and not lease.sets_receipts(chat.status["text"])
    assert lease.entry({"text": chat.status["text"]}).status == "working"


async def test_the_claim_over_a_missing_receipt_posts_crown_taken(chat):
    """ADR-007 steps 3 and 4: the oldest that stands claims although the
    holder's crown is live, and posts the fyi line naming the post."""
    _home(chat)
    assert await lease.slot_over(chat, HOLDER) == 1
    assert await lease.take_over(chat, HOLDER, PID)
    assert lease.crown_held(ME) and chat.status["emoji"] == "crown"
    assert _crown_log() == [("gained", "receipt")]  # RT-6.6 step 11
    line = chat.posted[-1]
    assert line["message"].endswith(f"taken over by `agent-me`: no {lease.RECEIPT_MARK} for `{PID}` within 45 s")
    assert line["props"]["a2a"]["kind"] == a2a.CROWN_TAKEN and line["props"]["a2a"]["holder"] == HOLDER
    assert line["props"]["a2a"]["intent"] == a2a.FYI and line["channel_id"] == WORK
    # The new holder does not yield to the older holder it took the crown from.
    await lease.command(chat, "tick")
    assert lease.crown_held(ME)


async def test_no_claim_over_an_unmarked_holder_or_beside_a_second_crown(chat):
    """Decided 2026-11-12: an older plugin's holder is judged as before; and a
    crown an earlier slot took leaves nothing to claim."""
    _home(chat, holder_text="coordinator · working · proj · ~agents")
    assert await lease.slot_over(chat, HOLDER) == 0
    assert not await lease.take_over(chat, HOLDER, PID)
    _home(chat)
    chat.agent(NEXT, "agent-next", 3000, "crown", MARKED)
    assert not await lease.take_over(chat, HOLDER, PID)
    assert not lease.crown_held(ME) and chat.posted == []


async def test_no_claim_over_a_silent_holder_within_its_last_lease(chat):
    """RT-6.6 steps 1 and 10 (#64): a silent holder within its last crown lease wears 👑
    without the receipt marker: the peers see the crown held, nobody claims over a missing
    👀, and a question to it is judged by its 👀 alone."""
    _home(chat, holder_text="coordinator · silent · no sign since 14:05Z · ~agents")
    rows = await lease._rows(chat, WORK)
    assert next(r for r in rows if r["id"] == HOLDER)["crown"]
    assert await lease.slot_over(chat, HOLDER) == 0
    assert not await lease.take_over(chat, HOLDER, PID)
    assert await lease.receipt_holder(chat, "agent-coord") == (HOLDER, "silent")
    assert not lease.crown_held(ME) and chat.posted == []


async def test_the_old_holder_yields_to_a_crown_taken_heard(chat):
    """ADR-007 step 4: a crown_taken naming this holder, from an agent that
    wears a crown, makes it yield at its next tick and not claim for one crown
    lease, as after the silent drop (decided 2026-11-12), not a release's two."""
    chat.agent(HOLDER, "agent-new", 3000, "crown", MARKED)
    chat.agent(ME, "agent-me", 1000, "crown", MARKED)
    _hold()
    taken = _post("taken over", user=HOLDER, props={"a2a": {"kind": a2a.CROWN_TAKEN, "holder": ME}})
    await receipt.arrived(chat, taken, ME, False)
    assert lease.ousted_pending()
    await lease.command(chat, "tick")
    assert not lease.crown_held(ME)
    assert _crown_log()[-1] == ("lost", "taken_over")  # RT-6.6 step 11, `by` the taker's id
    until = lease._coord(ME)["YIELD_UNTIL"]
    assert time.time() + lease.crown_lease_sec() - 5 <= until <= time.time() + lease.crown_lease_sec()


async def test_a_holder_with_a_dead_socket_reads_crown_taken_from_the_home(chat):
    """ADR-007 step 4, decided 2026-11-12: a second crown shows, so the holder
    reads the home's posts; only a crowned agent's line counts."""
    chat.agent(HOLDER, "agent-new", 3000, "crown", MARKED)
    chat.agent(ME, "agent-me", 1000, "crown", MARKED)
    _hold()
    chat.posts = [{"id": "q" * 26, "user_id": NEXT, "channel_id": WORK, "create_at": int(time.time() * 1000),
                   "message": "taken over", "props": {"a2a": {"kind": a2a.CROWN_TAKEN, "holder": ME}}}]
    await lease.command(chat, "tick")
    assert lease.crown_held(ME)  # NEXT wears no crown: the older keeps it
    chat.posts[0]["user_id"] = HOLDER
    await lease.command(chat, "tick")
    assert not lease.crown_held(ME)


def _own_line(holder=HOLDER):
    return {"id": "r" * 26, "user_id": ME, "channel_id": WORK, "create_at": int(time.time() * 1000) + 1000,
            "message": "taken over", "props": {"a2a": {"kind": a2a.CROWN_TAKEN, "holder": holder}}}


async def test_a_crown_taken_by_an_agent_that_does_not_stand_ousts_nobody(chat):
    """ADR-001, RT-6.6 step 10: an unbound bot wearing a crown cannot make a
    bound holder yield with a crown_taken; two crowns are judged as before."""
    chat.trusted = {HUMAN: "dembaca"}
    chat.descriptions = {ME: "for @dembaca · trusts @dembaca · via agent-registrar",
                         HOLDER: "via agent-registrar"}
    chat.native_owners = {ME: "dembaca", HOLDER: ""}
    chat.agent(HOLDER, "agent-new", 3000, "crown", MARKED)
    chat.agent(ME, "agent-me", 1000, "crown", MARKED)
    _hold()
    rows = lease._at_home(await lease._rows(chat, WORK), "agents")
    assert (await lease._election(chat, rows)).ids == [ME]  # the unbound crown does not stand
    line = {"id": "q" * 26, "user_id": HOLDER, "channel_id": WORK, "create_at": int(time.time() * 1000),
            "message": "taken over", "props": {"a2a": {"kind": a2a.CROWN_TAKEN, "holder": ME}}}
    chat.posts = [line]
    await receipt.arrived(chat, post_of(line), ME, False)
    await lease.command(chat, "tick")
    assert lease.crown_held(ME)


async def test_a_failed_crown_taken_is_posted_again_while_the_old_crown_shows(chat, monkeypatch):
    """RT-6.6 step 10: the claimer's tick finds no line of its own naming the
    old holder, whose crown still shows: it posts the line again, once."""
    _home(chat)
    real, fails = chat.post, [OSError("down")]

    async def flaky(message, **kw):
        if fails:
            raise fails.pop()
        return await real(message, **kw)
    monkeypatch.setattr(chat, "post", flaky)
    assert await lease.take_over(chat, HOLDER, PID)
    assert chat.posted == []
    await lease.command(chat, "tick")
    assert lease.crown_held(ME) and len(chat.posted) == 1
    assert chat.posted[0]["props"]["a2a"]["holder"] == HOLDER and PID in chat.posted[0]["message"]
    chat.posts = [_own_line()]
    await lease.command(chat, "tick")
    assert len(chat.posted) == 1


async def test_the_exemption_from_the_two_crown_rule_is_bounded(chat):
    """RT-6.6 step 10: an old holder that did not yield within a tick and a
    crown lease is judged by the two-crown rule again: the older keeps it."""
    _home(chat)
    assert await lease.take_over(chat, HOLDER, PID)
    chat.posts = [_own_line()]
    await lease.command(chat, "tick")
    assert lease.crown_held(ME)
    lease._crown_since = time.time() - lease.heartbeat_sec() - lease.crown_lease_sec() - 1
    await lease.command(chat, "tick")
    assert not lease.crown_held(ME)


async def test_a_crown_taken_heard_wakes_the_heartbeat_at_once():
    """RT-6.6 step 10: ousted() ends the heartbeat's wait, so the tick that
    yields comes at once, not after a beat."""
    pause = asyncio.create_task(lease._pause(60))
    await asyncio.sleep(0)
    lease.ousted(HOLDER, time.time())
    await asyncio.wait_for(pause, 1)


async def test_the_successor_of_a_silent_holder_names_the_silence(chat):
    """ADR-007 amendment step 1: the claim at the slot after a silent holder
    dropped its crown posts crown_taken naming the silence."""
    _home(chat, holder_text="crown")
    await lease.command(chat, "tick")
    chat.agent(HOLDER, "agent-coord", 1000, "zzz", "silent · no sign since 14:05Z · ~agents")
    lease._look_at = time.time() - 1
    assert await lease.look(chat)
    line = chat.posted[-1]
    assert line["message"].endswith("taken over by `agent-me`: `agent-coord` silent since 14:05Z")
    assert line["props"]["a2a"]["holder"] == HOLDER


# --- a question to the 👑 (RT-6.25 step 6, ADR-007 step 5) --------------------------------

@pytest.mark.parametrize("state, reactions, missing", [
    ("marked", [], True),
    ("marked", [WAITS], False),
    ("marked", [SEEN], False),
    ("silent", [WAITS], True),   # a silent holder's ⏳ counts no more
    ("silent", [SEEN], False),
    ("", [], False),             # an older plugin's holder, or gone: as before
])
async def test_a_question_without_a_receipt_is_missing(chat, monkeypatch, state, reactions, missing):
    async def holder(client, name):
        return (HOLDER if state else ""), state
    monkeypatch.setattr(lease, "receipt_holder", holder)
    chat.reacts[PID] = [{"user_id": HOLDER, "post_id": PID, "emoji_name": e} for e in reactions]
    chat.reacts[PID].append({"user_id": HUMAN, "post_id": PID, "emoji_name": SEEN})
    assert await receipt.missing(chat, PID, "agent-coord") is missing


async def test_the_question_goes_to_the_human_after_the_ack_wait(chat, monkeypatch):
    """RT-6.25 step 6: no receipt after MM_ACK_WAIT_SEC, the human now; looked
    at once, before that the next look is at the wait's end."""
    called = []

    async def fallback(client, question, human, coord):
        called.append(question)
        return "f" * 26

    async def holder(client, name):
        return HOLDER, "marked"
    monkeypatch.setattr(askroute, "fallback", fallback)
    monkeypatch.setattr(lease, "receipt_holder", holder)
    monkeypatch.setattr(askroute, "_answered", lambda *a: asyncio.sleep(0, result=False))
    monkeypatch.setattr(askroute.asks, "questions_open", lambda uid: [(PID, 1000.0, "agent-coord", "dembaca")])
    monkeypatch.setattr(askroute.asks, "open_to", lambda uid, human: False)
    assert await askroute.tick(chat, ME, 1010) == pytest.approx(35)
    assert called == []
    await askroute.tick(chat, ME, 1046)
    assert called == [PID]


async def test_an_unresolved_trusted_list_still_starts_no_watch_for_an_untrusted_post(chat, monkeypatch):
    """ADR-016, RT-6.16: MM_TRUSTED_HUMANS configured but none resolved (an
    outage): the post of someone not trusted still starts no watch."""
    monkeypatch.setenv("CB_TRUSTED_HUMANS", "dembaca")
    chat.trusted = {}
    _holder_seen()
    await receipt.arrived(chat, _post(user="v" * 26), ME, False)
    assert receipt.due() == 0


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


async def test_a_restarted_holder_still_counts_its_own_waits_as_a_receipt(chat, monkeypatch):
    """#845: the ⏳ the old server set on a person's post counts for the new one too, so a holder
    restarted in a long turn does not read silent over a receipt the bridge's history hides."""
    monkeypatch.setattr(life, "ack_wait_sec", lambda: 0)
    _hold()
    life.turn(True)
    await receipt.arrived(chat, _post(), ME, False)
    await _settle()
    receipt.reset()  # the server restarts
    receipt.restore(chat, ME)
    receipt._crown_owed.add(PID)  # the crown's post, as `arrived` marks it
    assert not await receipt.silent_holder(chat, ME)
    life.turn(False)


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
    receipted once, however often it arrives, and a holder's watch is never set for it."""
    _holder_seen()
    for _ in range(2):
        await receipt.arrived(chat, _post("@agent-me which branch?"), ME, False, False, "mention", False, True)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [(PID, SEEN)] and receipt.due() == 0
    chat.reacted.clear()
    await receipt.arrived(chat, _post("hello all", pid="q" * 26), ME, False, False, "", False, True)
    assert receipt.due() == 0 and receipt.info()["owed"] == 0  # an edit that names nobody: no watch either


async def test_a_gated_edit_gets_no_receipt(chat):
    """#892, RT-6.16: an edit the server gates (a post it starts nothing for) is neither receipted
    nor owed."""
    await receipt.arrived(chat, _post("@agent-me which branch?"), ME, True, False, "mention", False, True)
    receipt.delivered([PID])
    await _settle()
    assert chat.reacted == [] and receipt.info()["owed"] == 0 and receipt.due() == 0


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
