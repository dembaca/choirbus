"""The crown belongs to its home (ADR-002, RT-6.6 step 5, RT-6.26 step 9; #258).

An agent has one home, the one its port names; no channel id in its environment
makes another (CB_MM_PROJECT_CHANNEL_ID is read by nothing since 0.131.0, #1130). The crown file records the home it was claimed in
(CROWN_HOME); a crown recorded for another channel is none here. Never a 👑
prefix or props.a2a.crown outside the home, no ask-mode acknowledgement or
mandate hint there, and bus_info names the home whose crown it is. The
regular case, the crown in its home, keeps prefix, acknowledgement and duties.
"""

import json
import time

import pytest
from fakes import BOT, WORK
from test_ask_route import _Client, _switch
from test_homes import Home
from test_mandate_signed import _pinned_post, chat, pinned  # noqa: F401 — fixtures

from choirbus import askroute, attach, departed, lease, mandate, server
from choirbus.lease import crown_held as real_crown_held

A = "a" * 26       # the home, ~chat-next
B = "z" * 26       # another team channel, ~ai-agent-bus-dev
LOBBY = "l" * 26
CROWN = "\U0001F451"


@pytest.fixture(autouse=True)
def _a_session_over_nats(monkeypatch):
    """bus_info reads a session over NATS (ADR-032): a double that is no NatsPort counts as one."""
    from choirbus import compose

    monkeypatch.setattr(compose, "has_nats_side", lambda client: True)



def _claim(home: str | None = WORK, uid: str = BOT) -> None:
    """A live crown, claimed in `home` (None: a file from before #258, no CROWN_HOME)."""
    lease._save_coord(uid, int(time.time()) + 600, 0, 0, home)


def _crowned(post: dict) -> bool:
    return post["message"].startswith(CROWN) or bool(
        ((post.get("props") or {}).get("a2a") or {}).get("crown"))















# --- the crown bound to its home -------------------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_WORKDIR", "/work/proj")
    for var in ("MM_AGENT_PREFIX", "CB_MM_BOT_USERNAME", "MM_REG_BOT_NAME", "CB_LEASE_SEC"):
        monkeypatch.delenv(var, raising=False)
    lease._TYPES.clear()
    c = Home(username="agent-me")
    c.agent(BOT, "agent-me", 2000)
    return c


async def test_with_crown_leaves_a_post_plain_unless_the_caller_says_here(home):
    """ADR-002 (#258): with_crown no longer assumes the home."""
    _claim()
    assert lease.with_crown("x", BOT) == "x"
    assert lease.with_crown("x", BOT, here=True).startswith(CROWN)


async def test_posts_outside_the_home_carry_no_crown(home):
    """RT-6.6 step 5, ADR-002: home A, a post in B and a reply in B's thread are
    plain; in the home the 👑 shows."""
    _claim()
    home.posts = [{"id": "r" * 26, "channel_id": B}]
    await server.post_as_bot(home, "STATUS · building", channel_id=B)
    await server.post_as_bot(home, "STATUS · building", root_id="r" * 26)
    await server.post_as_bot(home, "STATUS · building")
    in_b, reply_b, at_home = home.posted
    assert not _crowned(in_b) and not _crowned(reply_b)
    assert at_home["message"].startswith(CROWN + " ") and at_home["props"]["a2a"]["crown"]


@pytest.mark.parametrize("lost", [True, False])
@pytest.mark.parametrize("reply", [False, True])
async def test_a_crown_lost_during_the_upload_marks_neither_text_nor_props(home, monkeypatch, reply, lost):
    """RT-6.6 step 3 (#1830): the 👑 in the text and `props.a2a.crown` come from one check, after the files are taken."""
    _claim()
    home.posts = [{"id": "r" * 26, "channel_id": WORK}]
    take = attach.take

    def taken(files, target):
        if lost:
            lease._save_coord(BOT, 0, 0, 0, WORK)
        return take(files, target)

    monkeypatch.setattr(attach, "take", taken)
    monkeypatch.setitem(attach._pending, "f" * 26, attach.Upload("f" * 26, "a.txt", WORK, 1, time.time()))
    if reply:
        await server.reply_as_bot(home, "r" * 26, "STATUS · building", files=["f" * 26])
    else:
        await server.post_as_bot(home, "STATUS · building", files=["f" * 26])
    [post] = home.posted
    assert post["message"].startswith(CROWN) == (not lost)
    assert bool(((post["props"] or {}).get("a2a") or {}).get("crown")) == (not lost)


async def test_a_crown_recorded_for_another_channel_is_none_here(home):
    """RT-6.6, ADR-002 (#258): a crown claimed while the home was B is no crown
    in A: no prefix anywhere, no routes, no crown_until for the hooks."""
    _claim(B)
    await lease.home_id(home)
    assert lease.crown_home(BOT) == B and not lease.crown_held(BOT)
    assert lease.crown_until(BOT) == 0
    for channel_id in ("", WORK, B):
        assert not await lease.crown_here(home, BOT, channel_id)
        assert not await lease.coordinates_in(home, BOT, channel_id)
    await server.post_as_bot(home, "STATUS · building", channel_id=B)
    await server.post_as_bot(home, "STATUS · building")
    assert not any(_crowned(p) for p in home.posted)


async def test_the_beat_drops_a_crown_of_another_channel_and_records_the_home(home):
    """RT-6.6 steps 1 and 6 (#258): the beat records CROWN_HOME; a crown
    recorded for another channel is dropped, not renewed."""
    _claim(None)  # a file from before: the lease alone, the beat adds the home
    assert lease.crown_held(BOT)
    await lease.set_status(home, "bus")
    assert lease.crown_home(BOT) == WORK and lease.crown_held(BOT)
    _claim(B)
    await lease.set_status(home, "bus")
    assert lease._coord(BOT).get("CROWN_UNTIL") == 0 and not lease.crown_held(BOT)


async def test_departed_answers_outside_the_home_without_the_crown(home):
    """RT-6.21, ADR-002: the departed note in B's thread is plain, in the home 👑."""
    _claim()
    from choirbus.mmjson import post_of
    for channel_id, crowned in ((B, False), (WORK, True)):
        home.posted.clear()
        await departed.tell(home, post_of({"id": "p" * 26, "channel_id": channel_id}), BOT,
                            [departed.Elsewhere("agent-x", "")])
        assert _crowned(home.posted[0]) is crowned


# --- bus_info ---------------------------------------------------------------------------------

async def _bus_info(monkeypatch, c) -> dict:
    async def none(client):
        return []
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server, "_guest_names", none)
    monkeypatch.setattr(server, "_own_channels", none)
    return json.loads(await server.bus_info())


async def test_bus_info_names_the_home_whose_crown_it_is(monkeypatch):
    """RT-6.6, ADR-002: `crown` is `~<home>` in the home, false for a crown
    recorded for another channel, false without one."""
    class _Info(_Client):
        trusted_source = "CB_TRUSTED_HUMANS"
        channel_name = "agents"
        work_channel_name = "agents"

        async def username(self, uid):
            return self.names.get(uid, "")
    c = _Info()
    assert (await _bus_info(monkeypatch, c))["crown"] is False
    me = (await c.get_me()).id
    _claim(uid=me)
    assert (await _bus_info(monkeypatch, c))["crown"] == "~agents"
    _claim(B, uid=me)
    assert (await _bus_info(monkeypatch, c))["crown"] is False


# --- the duties: the answer to an ask-mode post (#1867) and the mandate post -------------------

async def test_a_switch_in_another_channel_gets_no_acknowledgement():
    """RT-6.25 step 8, RT-6.6, ADR-002: a trusted human's `ask-mode …` post in B is not the
    home's; the holder of A's crown says nothing there."""
    c = _Client()
    _claim()
    assert await askroute.observe(c, _switch(channel_id=B), BOT) is False
    assert c.posted == []


async def test_a_switch_in_the_home_is_acknowledged_by_its_crown():
    """RT-6.25 step 8, regular case: the 👑 of the home answers that there is no ask mode any
    more (#1867), with the prefix."""
    c = _Client()
    _claim()
    assert await askroute.observe(c, _switch(), BOT) is True
    [ack] = c.posted
    assert ack["message"].startswith(CROWN + " There is no ask mode any more")


async def test_a_crown_of_another_channel_does_not_acknowledge_in_the_home():
    """RT-6.25 step 8, ADR-002 (#258): the server's, but no answer."""
    c = _Client()
    _claim(B)
    assert await askroute.observe(c, _switch(), BOT) is True
    assert c.posted == []


async def test_a_mandate_post_in_another_channel_gets_no_hint(chat, monkeypatch):  # noqa: F811
    """RT-6.26 step 8, RT-6.26 step 9, ADR-002: the hint only from the home's crown, in the home."""
    monkeypatch.setattr(lease, "crown_held", real_crown_held)
    _claim()
    assert await mandate.observe(chat, _pinned_post(channel_id=B), BOT) is False
    assert chat.posted == []
    _claim(B)
    assert await mandate.observe(chat, _pinned_post(), BOT) is True
    assert chat.posted == []
    _claim()
    assert await mandate.observe(chat, _pinned_post(), BOT) is True
    [hint] = chat.posted
    assert hint["message"].startswith(CROWN + " ") and "mandates nothing" in hint["message"]
