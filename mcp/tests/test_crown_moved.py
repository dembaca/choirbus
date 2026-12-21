# ruff: noqa: F811 — pytest fixtures imported from test_lease, named as parameters
"""Every move of the crown is told, and release names whom it hands to (ADR-007 amendment 2
points 2 and 3, #539; RT-6.6 steps 4 and 11, RT-6.38 steps 4, 5 and 12; crownmove.py, lease.py).

Over NATS on the fake bus of test_crown_nats.py, in a Mattermost home on the fake Mattermost of
test_lease.py: a move without a take or handover posts one `crown_moved` line and gives both
agents their event (to_me true and false); a mirror armed again, an unknown view and a
`crown_taken` takeover post no second line; a `crown_moved` post written by another agent moves
nothing and gives no event; `release(to=)`, `release` with a pending take and `release` after a
move each hand to the agent the answer names, the earliest take first; a hand-back to an agent
that is no standing, reachable peer of the home goes to the election.
"""

import time
from typing import Any

import pytest
from test_crown_nats import (
    BOT, BOT_A, HOME, NAME_A, NAME_B, NAME_ME, PREFIX, TAG, World, _take, _three, _two, bot, claimant,
)
from test_lease import OLDER, UID, _status_text, client, me, mm  # noqa: F401 — fixtures
from test_stall import Client as StallClient
from test_stall import post as stall_post

from fakes import FakeEvents
from choirbus import a2a, crownmove, lease, natsbus, receipt, server
from choirbus.model import Mark, Me
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox

CROWN = a2a.symbol(Mark.CROWN)


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The events crownmove hands the agent (the server's sink), each with its text."""
    got: list[dict[str, Any]] = []
    monkeypatch.setattr(crownmove, "sink", lambda text, fields: got.append({"text": text, **fields}))
    return got


def _posts(monkeypatch: pytest.MonkeyPatch, port: Any) -> list[dict[str, Any]]:
    """What the server posts in the home through `port`."""
    got: list[dict[str, Any]] = []

    async def post(message: str, *, channel_id: str | None = None, root_id: str | None = None,
                   props: dict[str, Any] | None = None, file_ids: Any = ()) -> Any:
        got.append({"message": message, "props": props or {}})

    async def get_me() -> Me:
        return Me(id=BOT, username="agent-me")

    monkeypatch.setattr(port, "post", post)
    if not hasattr(port, "inner"):  # the Mattermost adapter: crown_taken names this bot
        monkeypatch.setattr(port, "get_me", get_me)
    return got


def _moved(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [p for p in posts if p["props"].get("a2a", {}).get("kind") == a2a.CROWN_MOVED]


@pytest.fixture
async def w() -> World:
    world = World()
    world.attest_all()
    await world.prime()
    claimant(world.fake, NAME_ME, 5, bot_id=BOT)
    return world


# --- point 2 over NATS (RT-6.38 steps 1, 2 and 5; RT-6.6 step 11) -----------------------------------

async def test_a_move_by_the_claim_order_posts_one_line_and_tells_the_new_holder(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 1, RT-6.6 step 11: agent-a held the crown, its presence ran out, the claim
    order gives it to this agent with no take of its own: one fyi line that mentions neither
    agent, props kind crown_moved with from, to and why, and this agent's event (to_me)."""
    posts = _posts(monkeypatch, w.port)
    await _two(w, me_first=False)
    await w.tick()
    assert w.view().holder == NAME_A and told == [] and posts == []  # type: ignore[union-attr]
    w.fake.presence[NAME_A] = "offline"
    await w.tick()
    assert lease.crown_held(NAME_ME)
    [line] = _moved(posts)
    assert line["message"] == f"{CROWN} moved from {NAME_A} to {NAME_ME}: lapsed" and "@" not in line["message"]
    assert line["props"]["a2a"] | {"v": 0} == {"v": 0, "kind": "crown_moved", "intent": "fyi",
                                                "from": NAME_A, "to": NAME_ME, "why": "lapsed"}
    assert [(e["to_me"], e["from"], e["why"]) for e in told] == [(True, NAME_A, "lapsed")]
    await w.tick()
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert len(_moved(posts)) == 1 and len(told) == 1  # once


async def test_the_crown_beat_tells_a_move_too(w: World, told: list[dict[str, Any]],
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 5 (the checks on every crown beat), point 2: the beat that first sees the view
    name this agent posts the line (it reads the roster for the old holder's row), not the tick."""
    posts = _posts(monkeypatch, w.port)
    await _two(w, me_first=False)
    await w.tick()
    bot(w.inner, BOT_A, "agent-a", 2000, tag=TAG[NAME_A])
    # over NATS the presence card states the silence (#848): no status text does
    silent = natsbus.PresenceCard(silent=int(time.time()) - 60)
    monkeypatch.setattr(w.fake, "card_of", lambda n: silent if n == NAME_A else natsbus.PresenceCard(),
                        raising=False)
    w.fake.claims[HOME][NAME_A] = (50, w.fake.server_now)
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert [p["message"] for p in _moved(posts)] == [f"{CROWN} moved from {NAME_A} to {NAME_ME}: silent"]
    assert [(e["to_me"], e["why"]) for e in told] == [(True, "silent")]


async def test_a_new_claim_of_the_old_holder_is_a_move_by_the_claim_order(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 1, point 2: agent-a's new claim (a yield, a release; not the 23 h renewal, which
    keeps its place since 0.131.0) moves behind this one's; it is still a reachable candidate, so
    the why is the claim order."""
    posts = _posts(monkeypatch, w.port)
    await _two(w, me_first=False)
    await w.tick()
    w.fake.claims[HOME][NAME_A] = (50, w.fake.server_now)  # a new claim, behind
    await w.tick()
    assert [p["message"] for p in _moved(posts)] == [f"{CROWN} moved from {NAME_A} to {NAME_ME}: claim order"]
    assert [(e["to_me"], e["why"]) for e in told] == [(True, "claim order")]


async def test_the_old_holder_is_told_after_its_claim_moved_behind_but_posts_nothing(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """Point 2, RT-6.38 steps 1 and 5: the old holder's server sees in its own view that another
    holds the crown, by no release of its own (its claim moved behind, as by a yield; its 23 h
    renewal keeps the place since 0.131.0): its agent gets the event (to_me false), no line."""
    posts = _posts(monkeypatch, w.port)
    await _two(w, me_first=True)
    await w.tick()
    assert lease.crown_held(NAME_ME)
    await lease._claim_again(w.port, HOME)  # type: ignore[arg-type] — a plain claim moves behind (a yield)
    w.fake.presence[NAME_A] = "online"
    await w.tick()
    await w.tick()
    assert w.view().holder == NAME_A  # type: ignore[union-attr]
    assert [(e["to_me"], e["from"], e["to"], e["why"]) for e in told] == [(False, NAME_ME, NAME_A, "claim order")]
    assert "intent" in told[0] and posts == []
    assert crownmove.went_to() == crownmove.Agent(NAME_A, NAME_A)


async def test_a_holder_that_yields_itself_is_told_why(w: World, told: list[dict[str, Any]]) -> None:
    """RT-6.38 step 5, point 2: the self-yield of a 💤 holder is its server's, not its agent's
    release: the agent is told, why idle."""
    await _two(w, me_first=True)
    await w.tick()
    await lease.set_status(w.port, "idle")  # type: ignore[arg-type]
    await w.tick()  # it claims again: moved behind
    await w.tick()
    assert [(e["to_me"], e["why"]) for e in told] == [(False, "idle")]


def _cards(monkeypatch: pytest.MonkeyPatch, w: World, states: dict[str, str]) -> None:
    """The presence cards' state words of the peers (`idle`, `working` …); others state none."""
    monkeypatch.setattr(w.fake, "card_of", lambda n: natsbus.PresenceCard(state=states.get(n)), raising=False)


async def test_an_idle_holder_keeps_the_crown_while_every_peer_is_idle(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 5, #1028: over NATS every live peer's presence is `online`, so the card's state
    word tells an idle peer: a 💤 holder yields only to an awake one; with every peer 💤 it keeps
    the crown (no move, no line), instead of handing it down the claim order."""
    posts = _posts(monkeypatch, w.port)
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    assert lease.crown_held(NAME_ME)
    _cards(monkeypatch, w, {NAME_A: "idle", NAME_B: "idle"})
    await lease.set_status(w.port, "idle")  # type: ignore[arg-type] — 💤: not reachable
    claims = len(w.fake.claimed_homes)
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    await w.tick()
    assert len(w.fake.claimed_homes) == claims and w.view().holder == NAME_ME  # type: ignore[union-attr]
    assert told == [] and _moved(posts) == []
    _cards(monkeypatch, w, {NAME_A: "idle", NAME_B: "working"})  # agent-b wakes: now it yields, once
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert len(w.fake.claimed_homes) == claims + 1


async def test_an_idle_session_the_claims_pass_through_tells_no_move(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 5, #1028: a 💤 session that comes first in the claim order while a peer is awake
    yields at the same beat; it posts no `moved` line and keeps the holder it saw last, so the
    awake one tells the one move, from the old holder, why idle."""
    posts = _posts(monkeypatch, w.port)
    await _three(w, {NAME_A: 5, NAME_ME: 6, NAME_B: 7})
    await w.tick()
    assert w.view().holder == NAME_A  # type: ignore[union-attr]
    _cards(monkeypatch, w, {NAME_A: "idle", NAME_B: "working"})
    await lease.set_status(w.port, "idle")  # type: ignore[arg-type]
    claims = len(w.fake.claimed_homes)
    w.fake.claims[HOME][NAME_A] = (20, w.fake.server_now)  # agent-a yielded: this one comes first
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert len(w.fake.claimed_homes) == claims + 1  # it yields at once
    assert _moved(posts) == [] and [e for e in told if e["to_me"]] == []
    assert crownmove.came_from() is None


async def test_a_peer_that_yielded_while_idle_is_left_why_idle(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """Point 2, #1028: over NATS the old holder's row is reachable (its presence is `online`); its
    card's 💤 `idle` makes the why idle, not the claim order."""
    posts = _posts(monkeypatch, w.port)
    await _two(w, me_first=False)
    await w.tick()
    _cards(monkeypatch, w, {NAME_A: "idle"})
    w.fake.claims[HOME][NAME_A] = (50, w.fake.server_now)  # agent-a's self-yield
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert [p["message"] for p in _moved(posts)] == [f"{CROWN} moved from {NAME_A} to {NAME_ME}: idle"]
    assert [(e["to_me"], e["why"]) for e in told] == [(True, "idle")]


async def test_a_release_or_a_step_aside_is_no_move(w: World, told: list[dict[str, Any]],
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Point 2: the agent's own release (and a step aside for a handover) is told by its answer."""
    posts = _posts(monkeypatch, w.port)
    await _two(w, me_first=True)
    await w.tick()
    assert (await lease.command(w.port, "release")).startswith("released")  # type: ignore[arg-type]
    await w.tick()
    assert w.view().holder == NAME_A and told == [] and posts == []  # type: ignore[union-attr]


async def test_a_mirror_armed_again_or_an_unknown_view_posts_nothing(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 2, point 2: a mirror that ran out while the view still names this agent is
    armed again, and a view unknown for a while, then known again with the same holder: no move."""
    posts = _posts(monkeypatch, w.port)
    await _two(w, me_first=True)
    await w.tick()
    lease._save_coord(NAME_ME, int(time.time()) - 1, 0, 0)  # the mirror ran out (a late wake)
    await w.tick()
    assert lease.crown_held(NAME_ME)
    w.fake.synced = False
    await w.tick()
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    w.fake.synced = True
    await w.tick()
    assert posts == [] and told == []


# --- point 2 in a Mattermost home (RT-6.6 steps 2, 10 and 11) -----------------------------------------

def _row(mm: Any, uid: str, name: str, created: int, emoji: str, text: str, **kw: Any) -> None:
    mm.agent(uid, name, created, emoji, **kw)
    _status_text(mm, uid, text)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "_header_line", {})


# --- told, never believed (point 2) --------------------------------------------------------------------

async def test_a_crown_moved_post_by_another_agent_moves_nothing_and_gives_no_event(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """Point 2: any agent of the home can write the props; no server acts on them. The post is
    QUIET (no push, no digest), its item is a post's, never a crown_moved event, and the crown
    and this server's record of moves stay as its own view has them."""
    await _two(w, me_first=False)
    await w.tick()
    fake = stall_post(1, "b" * 26, f"{CROWN} moved from {NAME_A} to {NAME_ME}: lapsed", 1, kind=a2a.CROWN_MOVED)
    assert fake.kind == a2a.CROWN_MOVED and a2a.CROWN_MOVED in a2a.QUIET
    await receipt.arrived(w.port, fake, BOT, False)  # type: ignore[arg-type]
    await w.tick()
    assert not lease.crown_held(NAME_ME) and w.view().holder == NAME_A  # type: ignore[union-attr]
    assert told == [] and crownmove.came_from() is None
    inbox = WebSocketInbox(client=StallClient(), source=FakeEvents())
    monkeypatch.setattr(server, "_inbox", inbox)
    monkeypatch.setattr(server, "_client", StallClient())
    monkeypatch.setattr(server, "_adopt_tried", True)  # no session take-over in this test (an earlier test may name the client)
    [item] = await server._event_items([ClassifiedEvent(kind="watched_channel", post=fake)])
    assert item["kind"] == "watched_channel" and item.get("quiet") is True and "to_me" not in item


async def test_the_event_reaches_the_agent_as_the_servers_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point 2: the server's sink queues the event in the inbox like a stall (RT-6.19): kind
    crown_moved with to_me, from, to and why; to_me wakes the new holder, the old holder's is fyi."""
    inbox = WebSocketInbox(client=StallClient(), source=FakeEvents())
    monkeypatch.setattr(server, "_inbox", inbox)
    monkeypatch.setattr(server, "_get_inbox", lambda: inbox)
    monkeypatch.setattr(server, "_client", StallClient())
    monkeypatch.setattr(server, "_adopt_tried", True)  # no session take-over in this test (an earlier test may name the client)
    monkeypatch.setattr(crownmove, "sink", server._crown_moved_event)
    a, b = crownmove.Agent(NAME_A, "agent-a"), crownmove.Agent(NAME_ME, "agent-me")
    crownmove.tell(to_me=True, old=a, new=b, why="lapsed")
    crownmove.tell(to_me=False, old=b, new=a, why="idle")
    items = await server._event_items(await inbox.wait_for_events(timeout_sec=0.1))
    assert [(i["kind"], i["to_me"], i["from"], i["to"], i["why"], i.get("intent")) for i in items] == [
        ("crown_moved", True, "agent-a", "agent-me", "lapsed", None),
        ("crown_moved", False, "agent-me", "agent-a", "idle", "fyi")]
    from choirbus import channel

    assert channel.wakes(items[0], coordinator=True, in_my_thread=False)
    assert not channel.wakes(items[1], coordinator=False, in_my_thread=False)
    assert channel.notification(items[0])["meta"]["from"] == "agent-a"


# --- point 3 over NATS (RT-6.38 steps 4 and 12) ---------------------------------------------------------

async def test_release_to_names_the_agent_it_hands_to(w: World) -> None:
    """Point 3, RT-6.38 step 12: release(to=) claims again naming that agent."""
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    out = await lease.command(w.port, "release", PREFIX + NAME_B)  # type: ignore[arg-type]
    assert out.startswith(f"released, handed to {PREFIX}{NAME_B}: ")
    assert w.fake.claim_marks[-1] == (False, NAME_B)


async def test_release_hands_to_the_earliest_pending_take(w: World) -> None:
    """Point 3: without `to`, a pending take comes first; of two, the earlier claim marked take."""
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    _take(w, NAME_B, 20)
    _take(w, NAME_A, 21)
    out = await lease.command(w.port, "release")  # type: ignore[arg-type]
    assert out == f"released, handed to {PREFIX}{NAME_B}: its take is pending, so the crown passes to it"
    assert w.fake.claim_marks[-1] == (False, NAME_B)


async def test_release_after_a_move_hands_back_to_the_agent_it_moved_from(
        w: World, told: list[dict[str, Any]]) -> None:
    """Point 3: this agent got the crown by a move from agent-a (its renewal); release without `to`
    hands it back to agent-a, reachable and standing; the bus records the handover from the holder."""
    await _two(w, me_first=False)
    await w.tick()
    w.fake.claims[HOME][NAME_A] = (50, w.fake.server_now)
    await w.tick()
    assert crownmove.came_from() == crownmove.Agent(NAME_A, NAME_A)
    out = await lease.command(w.port, "release")  # type: ignore[arg-type]
    assert out.startswith(f"released, handed to {PREFIX}{NAME_A}: it held the crown before it moved to you")
    assert w.fake.claim_marks[-1] == (False, NAME_A)
    assert w.fake.handovers[HOME] == (NAME_ME, NAME_A, w.fake.server_now)


@pytest.mark.parametrize("case", ["idle", "gone"])
async def test_a_hand_back_to_an_agent_that_does_not_fit_goes_to_the_claim_order(
        w: World, told: list[dict[str, Any]], case: str) -> None:
    """Point 3: the agent it moved from is idle (its presence away: not reachable) or gone (no fresh presence, so
    no standing candidate): the release names nobody, the claim order (the election) decides."""
    await _two(w, me_first=False)
    await w.tick()
    w.fake.claims[HOME][NAME_A] = (50, w.fake.server_now)
    await w.tick()
    assert crownmove.came_from() is not None
    if case == "idle":
        w.fake.presence[NAME_A] = "away"
    else:
        w.fake.presence[NAME_A] = "offline"
    out = await lease.command(w.port, "release")  # type: ignore[arg-type]
    assert not out.startswith("released, handed to"), out
    assert w.fake.claim_marks[-1] == (False, "")


async def test_release_to_an_agent_that_is_no_standing_member_goes_to_the_claim_order(w: World) -> None:
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    out = await lease.command(w.port, "release", "agent-zz")  # type: ignore[arg-type]
    assert out == "released; agent-zz is no reachable member of this home that stands: the claim order decides"
    assert w.fake.claim_marks[-1] == (False, "")


async def test_the_agent_handed_back_to_marks_its_take_once(w: World, told: list[dict[str, Any]]) -> None:
    """Point 3, RT-6.38 step 12: the crown moved from this agent to agent-a; agent-a's release
    names it (the bus records it from the holder): this server marks a take of its own, once, so
    the claims ahead of it step aside. The same from another agent marks nothing."""
    await _two(w, me_first=True)
    await w.tick()
    lease._save_coord(NAME_ME, int(time.time()) + 600, 0, 0)
    await lease._claim_again(w.port, HOME)  # type: ignore[arg-type] — a plain claim moves behind (a yield)
    w.fake.presence[NAME_A] = "online"
    await w.tick()
    await w.tick()
    assert crownmove.went_to() == crownmove.Agent(NAME_A, NAME_A)
    marks = len(w.fake.claim_marks)
    w.fake.handovers[HOME] = (NAME_B, NAME_ME, w.fake.server_now)  # not the agent it moved to
    await w.tick()
    assert len(w.fake.claim_marks) == marks
    w.fake.handovers[HOME] = (NAME_A, NAME_ME, w.fake.server_now)
    assert lease._nats_arm_due(NAME_ME)  # the heartbeat ticks at once for it
    await w.tick()
    assert w.fake.claim_marks[marks:] == [(True, "")]
    await w.tick()
    assert w.fake.claim_marks[marks:] == [(True, "")]  # once
    assert w.view().take_pending  # type: ignore[union-attr]


# --- point 3 in a Mattermost home (RT-6.6 step 4) -------------------------------------------------------


def test_a_hand_mark_the_named_agent_does_not_take_ends_after_a_heartbeat_and_a_beat() -> None:
    """fcae45's read of 8fef8d30: the named agent takes at its next tick or not at all (a restart
    lost its record); the mark holds a free crown back no longer than that tick and a crown beat."""
    now = time.time()
    span = lease._hand_mark_sec()
    assert span == lease.heartbeat_sec() + lease.crown_beat_sec() < 600
    text = f"working · handed to agent-named until {time.strftime('%H:%M:%SZ', time.gmtime(now + span))}"
    assert lease._handed_shown(text, now) == "agent-named"
    assert lease._handed_shown(text, now + span + 1) == ""


async def test_a_server_the_crown_moved_from_ticks_every_beat_for_a_while(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point 3 (RT-6.6 step 4): after the crown moved from this agent, its heartbeat ticks at each
    crown beat for HANDOVER_KEEP_SEC, so it takes a hand-back within the beat its peers wait."""
    assert not lease._hand_back_watch()
    crownmove.saw(crownmove.Agent(UID, "agent-me"))
    assert crownmove.lost(UID, crownmove.Agent(OLDER, "agent-old"))
    assert lease._hand_back_watch() and not lease._hand_back_watch()  # once per crown beat
    monkeypatch.setattr(lease, "_hand_watched", 0.0)
    monkeypatch.setattr(crownmove, "_went_at", time.monotonic() - lease.HANDOVER_KEEP_SEC - 1)
    assert not lease._hand_back_watch()


async def _claim_as(w: World, name: str, **kw: Any) -> None:
    """Another agent's claim on the fake bus, as its server publishes it (the bus records a
    handover when it was first)."""
    me_name, marks = w.fake.name, list(w.fake.claim_marks)
    w.fake.name = name
    await w.fake.claim(HOME, **kw)
    w.fake.name, w.fake.claim_marks = me_name, marks


async def test_a_handover_past_a_third_claim_tells_no_move(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """The crown's review of 8fef8d30, finding 2 (RT-6.38 step 12, point 2): agent-a holds, this
    agent's claim is next, agent-b's take is pending behind it; agent-a's release names agent-b.
    This agent is first in the claim order, but agent-b holds the view from the release on (#588):
    no line and no event while the handover is pending; it steps aside, agent-b still holds, and
    that handover is never told as a move, also later."""
    posts = _posts(monkeypatch, w.port)
    await _three(w, {NAME_A: 5, NAME_ME: 6, NAME_B: 7})
    await w.tick()
    assert w.view().holder == NAME_A  # type: ignore[union-attr]
    _take(w, NAME_B, 20)
    await _claim_as(w, NAME_A, to=NAME_B)
    assert w.view().holder == NAME_B and w.view().handover is not None  # type: ignore[union-attr]
    assert w.view().candidates[0] == NAME_ME  # type: ignore[union-attr] — the claim order alone
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    await w.tick()  # it steps aside
    assert w.view().holder == NAME_B  # type: ignore[union-attr]
    await w.tick()
    w.fake.server_now += natsbus.HANDOVER_SEC + 1  # the handover no longer counts
    await w.tick()
    assert posts == [] and told == []


async def test_a_hand_back_is_no_move_and_does_not_bounce(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """The crown's review of 8fef8d30, finding 3 (point 3, RT-6.38 step 12): the crown moved from
    this agent to agent-a (its claim moved behind); agent-a's release hands it back through the claims
    (a claim with `to`, recorded from the holder): this agent is first at once. No line, no event,
    and agent-a is no previous holder: this agent's later plain release does not hand it back."""
    posts = _posts(monkeypatch, w.port)
    await _two(w, me_first=True)
    await w.tick()
    await lease._claim_again(w.port, HOME)  # type: ignore[arg-type] — a plain claim moves behind (a yield)
    w.fake.presence[NAME_A] = "online"
    await w.tick()
    await w.tick()
    assert w.view().holder == NAME_A and len(told) == 1  # type: ignore[union-attr] — to_me false
    await _claim_as(w, NAME_A, to=NAME_ME)  # agent-a's release names this agent
    assert w.view().holder == NAME_ME and w.view().handed_by == NAME_A  # type: ignore[union-attr]
    await w.tick()
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert lease.crown_held(NAME_ME)
    assert _moved(posts) == [] and len(told) == 1 and crownmove.came_from() is None
    out = await lease.command(w.port, "release")  # type: ignore[arg-type]
    assert out == "released" and w.fake.claim_marks[-1] == (False, "")


async def test_a_handover_taker_that_holds_is_the_holder_seen_last(monkeypatch: pytest.MonkeyPatch) -> None:
    """The crown's read of 0d9aa031 (RT-6.38 step 12): agent-a released naming agent-b, whose take
    landed; while that handover counts, a third agent tells nothing but records agent-b as the holder
    it saw last. If the crown then comes to it, the move names agent-b, and a later release hands it
    back to agent-b, not to agent-a."""
    crownmove.reset()
    _to_tell: list[Any] = []
    monkeypatch.setattr(lease, "_to_tell", _to_tell)
    await lease._nats_moves(None, "u" * 26, lease.CrownView(me=NAME_ME, holder=NAME_A))  # type: ignore[arg-type]
    assert crownmove.seen().key == NAME_A  # type: ignore[union-attr]
    handover = (NAME_A, NAME_B, 0.0)
    await lease._nats_moves(None, "u" * 26,  # type: ignore[arg-type]
                            lease.CrownView(me=NAME_ME, holder=NAME_A, handover=handover))
    assert crownmove.seen().key == NAME_A  # type: ignore[union-attr]  # not taken yet
    await lease._nats_moves(None, "u" * 26,  # type: ignore[arg-type]
                            lease.CrownView(me=NAME_ME, holder=NAME_B, handover=handover))
    assert crownmove.seen().key == NAME_B and _to_tell == []  # type: ignore[union-attr]
    monkeypatch.setattr(lease, "_nats_source", None)
    await lease._nats_moves(None, "u" * 26, lease.CrownView(me=NAME_ME, holder=NAME_ME))  # type: ignore[arg-type]
    assert [old.key for _, _, old, _, _ in _to_tell] == [NAME_B]
    assert crownmove.came_from().key == NAME_B  # type: ignore[union-attr]


async def test_the_awake_session_tells_one_move_from_the_holder_before_the_idle_ones(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """#1028, as the awake session sees it over beats: agent-b holds, goes 💤 and yields; agent-a,
    💤 too, holds for a beat and yields; this one, awake, gains it. Agent-a is no holder to
    remember (it was not awake while this one was), so the one line names agent-b, why idle."""
    posts = _posts(monkeypatch, w.port)
    await _three(w, {NAME_B: 5, NAME_A: 6, NAME_ME: 7})
    await lease.set_status(w.port, "working")  # type: ignore[arg-type]
    await w.tick()
    assert w.view().holder == NAME_B  # type: ignore[union-attr]
    _cards(monkeypatch, w, {NAME_A: "idle", NAME_B: "idle"})
    w.fake.claims[HOME][NAME_B] = (20, w.fake.server_now)  # agent-b's self-yield
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert w.view().holder == NAME_A and told == [] and posts == []  # type: ignore[union-attr]
    w.fake.claims[HOME][NAME_A] = (21, w.fake.server_now)  # agent-a's, at its next beat
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert [p["message"] for p in _moved(posts)] == [f"{CROWN} moved from {NAME_B} to {NAME_ME}: idle"]
    assert [(e["to_me"], e["from"]) for e in told] == [(True, NAME_B)]


async def test_the_old_holder_is_told_the_move_to_the_awake_one_not_to_the_idle_one_between(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """#1028, as the old holder sees it: 💤, it yields; agent-a, 💤, holds for a beat before agent-b,
    awake, gains it. Its event names agent-b, the agent that holds, once."""
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    assert lease.crown_held(NAME_ME)
    _cards(monkeypatch, w, {NAME_A: "idle", NAME_B: "working"})
    await lease.set_status(w.port, "idle")  # type: ignore[arg-type]
    await lease.nats_beat(w.port)  # type: ignore[arg-type] — it yields
    w.fake.claims[HOME][NAME_ME] = (20, w.fake.server_now)
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert w.view().holder == NAME_A and told == []  # type: ignore[union-attr]
    w.fake.claims[HOME][NAME_A] = (21, w.fake.server_now)  # agent-a yields too
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert [(e["to_me"], e["from"], e["to"]) for e in told] == [(False, NAME_ME, NAME_B)]


async def test_a_silent_holder_in_its_grace_is_remembered_so_the_lines_agree(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """#1037: a silent holder keeps the crown one crown lease (#64), so it is no holder the claims
    only pass through, unlike a 💤 idle one: the awake session remembers it, and its line names it,
    as the silent one's own line did."""
    posts = _posts(monkeypatch, w.port)
    await _three(w, {NAME_B: 5, NAME_A: 6, NAME_ME: 7})
    await lease.set_status(w.port, "working")  # type: ignore[arg-type]
    await w.tick()
    assert w.view().holder == NAME_B  # type: ignore[union-attr]
    silent = natsbus.PresenceCard(state="working", silent=int(time.time()) - 60)
    monkeypatch.setattr(w.fake, "card_of", lambda n: silent if n == NAME_A else natsbus.PresenceCard(),
                        raising=False)
    w.fake.claims[HOME][NAME_B] = (20, w.fake.server_now)  # agent-b yields to agent-a, silent
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert w.view().holder == NAME_A and posts == []  # type: ignore[union-attr]
    w.fake.claims[HOME][NAME_A] = (21, w.fake.server_now)  # its grace over, agent-a yields
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert [p["message"] for p in _moved(posts)] == [f"{CROWN} moved from {NAME_A} to {NAME_ME}: silent"]


async def test_a_non_holder_reads_the_roster_only_when_the_holder_changed(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1037: at each crown beat a session that does not hold reads no roster while the holder it
    saw last still holds; a new holder is read once."""
    await _two(w, me_first=False)
    await w.tick()
    reads: list[int] = []
    kept = lease._rows

    async def rows(*a: Any, **k: Any) -> Any:
        reads.append(1)
        return await kept(*a, **k)

    monkeypatch.setattr(lease, "_rows", rows)
    for _ in range(3):
        await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert reads == []
