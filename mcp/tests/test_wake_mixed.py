"""RT-6.6 step 5, RT-6.53 step 6, RT-6.22: who wakes in a channel with guests, bridge bots and
sleeping agents (dembaca's ~leitstand-dev observations, n1:ai-agent-bus-dev:26108)."""
from types import SimpleNamespace

import pytest

from choirbus import channel, gate, lease, tasks
from choirbus.mmjson import post_of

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


def test_a_bot_prefix_without_separator_is_no_catch_all():
    """RT-6.6 step 5: with the bridge's prefix `cb` (it needs no separator), `@cbauer` is a
    person: the post stays the crown's, nobody would answer it otherwise."""
    tasks.note_agents((), ["cb"])
    assert tasks.mentions("hey @cbauer, @cb-xkop") == ["cb-xkop"]


def _task_post(pid, uid, message, root=""):
    return post_of({"id": pid, "user_id": uid, "message": message, "root_id": root,
                    "create_at": 1_000, "type": "", "delete_at": 0})


@pytest.mark.parametrize("named", ["cb-nriw", "nriw-readable"])
def test_a_task_to_a_bot_or_readable_name_is_taken_by_that_agents_ack(named):
    """RT-6.14 step 3, RT-6.6 step 5: the ACK carries the NATS name; a TASK naming the agent by
    its bridge bot or readable name is still its to take, and only its."""
    tasks.note_agents({NATS: NATS, "cb-nriw": NATS, "nriw-readable": NATS, PEER: PEER}, ["cb-"])
    posts = [_task_post("t", PEER, f"TASK · fix it @{named}"),
             _task_post("1", ME, "ACK", root="t"), _task_post("2", NATS, "ACK", root="t")]
    [row] = tasks.build(posts, {}, now_ms=2_000)
    assert (row["agent"], row["status"]) == (NATS, "active")


def test_the_crown_is_not_woken_for_a_post_naming_a_bridge_bot():
    """RT-6.6 step 5: a person's plain post that @-names an agent by its bridge bot is that
    agent's; the crown gets it in the digest, no for_crown."""
    tasks.note_agents((), ["cb-"])
    item = {"kind": "watched_channel", "from_trusted_human": True,
            "post": {"id": "p", "message": "@cb-xkop can you rebase?"}}
    assert channel.wake_reason(item, coordinator=True, in_my_thread=False) == ""
    plain = {**item, "post": {"id": "q", "message": "can someone rebase?"}}
    assert channel.wake_reason(plain, coordinator=True, in_my_thread=False) == channel.CROWN


def _row(name, *, guest=False, names=(), **kw):
    return {"id": name, "username": f"cb-{name[:4]}", "names": [name, f"cb-{name[:4]}", *names],
            "reachable": True, "status": "working", "silent": 0, "home": "" if guest else "home",
            "guest": guest, "crown": False, "nats": True, **kw}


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
    async def facts(_client, _root, want=(), **_):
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

    async def facts(_client, _root, want=(), **_):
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
