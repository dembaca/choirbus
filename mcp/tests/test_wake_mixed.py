"""RT-6.6 step 5, RT-6.53 step 6, RT-6.22: who wakes in a channel with guests, bridge bots and
sleeping agents (dembaca's ~leitstand-dev observations, n1:ai-agent-bus-dev:26108)."""
from types import SimpleNamespace

import pytest

from choirbus import channel, gate, lease, tasks

# A NATS name (25 characters of base32) and a bridge bot of a readable name.
NATS = "nriwimhwj7eylemrvrwv7xwyh"
ME, PEER, SLEEPER, GUEST, FOREIGN = "m" * 25, "p" * 25, "s" * 25, "g" * 25, "f" * 25


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv("MM_AGENT_PREFIX", raising=False)
    tasks.note_agents(())
    monkeypatch.setattr(gate, "_reach", None)
    yield
    tasks.note_agents(())


def test_a_bridge_bot_alias_or_nats_name_is_a_mention():
    """RT-6.6 step 5: any name of the bus's agents counts, not only the registrar's `agent-`;
    a person's name does not."""
    assert tasks.mentions("@agent-x please") == ["agent-x"]
    assert tasks.mentions(f"@{NATS} please") == [NATS]
    assert tasks.mentions("@cb-xkop please, @dembaca fyi") == []
    tasks.note_agents({"nats-dembaca-choirbus-xkop", "xkop"}, ["cb-"])
    assert tasks.mentions("@cb-xkop please, @dembaca fyi") == ["cb-xkop"]
    assert tasks.mentions("@nats-dembaca-choirbus-xkop and @XKOP.") == ["nats-dembaca-choirbus-xkop", "xkop"]
    assert tasks.mentions("mail a@cb-xkop.example") == []


def test_the_crown_is_not_woken_for_a_post_naming_a_bridge_bot():
    """RT-6.6 step 5: a person's plain post that @-names an agent by its bridge bot is that
    agent's; the crown gets it in the digest, no for_crown."""
    tasks.note_agents((), ["cb-"])
    item = {"kind": "watched_channel", "from_trusted_human": True,
            "post": {"id": "p", "message": "@cb-xkop can you rebase?"}}
    assert channel.wake_reason(item, coordinator=True, in_my_thread=False) == ""
    plain = {**item, "post": {"id": "q", "message": "can someone rebase?"}}
    assert channel.wake_reason(plain, coordinator=True, in_my_thread=False) == channel.CROWN


def _row(name, *, status="working", silent=0, home="home", guest=False, names=()):
    return {"id": name, "username": f"cb-{name[:4]}", "names": [name, f"cb-{name[:4]}", *names],
            "reachable": True, "status": status, "silent": silent, "home": home if not guest else "",
            "guest": guest, "crown": False, "nats": True}


ROWS = [_row(ME), _row(PEER), _row(SLEEPER, status="idle"), _row("q" * 25, silent=1700000000),
        _row(GUEST, guest=True, names=("guesty",))]


@pytest.fixture
def rows(monkeypatch):
    async def read(_client, _cid, _name=""):
        return ROWS

    monkeypatch.setattr(lease, "_rows", read)
    monkeypatch.setattr(lease, "_beats", lambda _c: True)

    async def foreign(_client, ids, **_kw):
        return {FOREIGN: "alice"} if FOREIGN in ids else {}

    monkeypatch.setattr(gate.owners, "foreign", foreign)

    async def cid():
        return "home-id"

    return SimpleNamespace(work_channel_id=cid, work_channel_name="home")


@pytest.mark.anyio
async def test_thread_agents_are_the_awake_ones_guests_included(rows):
    """RT-6.6 step 5, RT-6.22: home agents and guests alike, but neither 💤 idle nor silent."""
    got = await lease.thread_agents(rows)
    assert set(got) == {ME, PEER, GUEST}
    assert {"cb-gggg", "guesty", GUEST} <= got[GUEST]


def _facts(monkeypatch, author, named=(), posters=()):
    async def facts(_client, _root, want=()):
        return gate._Root(author=author, by_agent=True, named=tuple(named), posters=set(posters))

    monkeypatch.setattr(gate, "thread_facts", facts)


@pytest.mark.anyio
async def test_a_sleeping_agents_thread_is_the_crowns_again(rows, monkeypatch):
    """RT-6.6 step 5: the crown keeps out of an awake peer's thread, not out of a 💤 one's."""
    _facts(monkeypatch, PEER)
    assert await gate.other_agents_thread(rows, "r", ME) is True
    _facts(monkeypatch, SLEEPER)
    assert await gate.other_agents_thread(rows, "r", ME) is False


@pytest.mark.anyio
async def test_a_guests_thread_is_the_guests(rows, monkeypatch):
    """RT-6.22, RT-6.6 step 5: a guest of the same owner in this channel answers in its own
    thread, also when a person's root names it by its readable name and it posted there."""
    _facts(monkeypatch, GUEST)
    assert await gate.other_agents_thread(rows, "r", ME) is True

    async def me_name(_client):
        return "cb-mmmm"

    monkeypatch.setattr(gate.identity, "self_name", me_name)
    gate._reach = None
    _facts(monkeypatch, "human")

    async def facts(_client, _root, want=()):
        return gate._Root(author="human", by_agent=False, named=("guesty",), posters={GUEST})

    monkeypatch.setattr(gate, "thread_facts", facts)
    assert await gate.other_agents_thread(rows, "r", ME) is True


def test_a_sleeping_claimant_is_no_circle_agent():
    """RT-6.53 step 6: a person's plain post goes to the first awake agent of their circle."""
    circle = frozenset({"anna"})
    view = lease.CrownView(me=ME, holder="h" * 25, claimants=(SLEEPER, PEER),
                           circles=((SLEEPER, circle), (PEER, circle)))
    assert lease.plain_post_wakes(view, lease.PERSON + "anna") == SLEEPER
    assert lease.plain_post_wakes(view, lease.PERSON + "anna", asleep={SLEEPER}) == PEER
    assert lease.plain_post_wakes(view, lease.PERSON + "anna", asleep={SLEEPER, PEER}) == "h" * 25
