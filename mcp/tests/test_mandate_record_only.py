"""Plan B gate 6 PR 2b (#244, the cutover plan (removed; ADR-032) section 3; RT-6.26 step 10): in a home
where records only hold - plan B pieces 4 and 5 on - only the signed mandate record counts,
no pinned post is read (no `pinned_posts` call), without pinned keys there is no mandate,
and the holder is the NATS name that holds the home's own crown: its posts over NATS are
marked `mandated`, a post by another name is not. A mandate for another home's crown has
no holder here without CB_RECORDS_URL (the bridge's crown record: test_crown_record_holder.py). Plan B
is the only plan (ADR-032): records only hold in every home, there is no old path left."""

import pytest

from choirbus import attest, lease, mandate
from choirbus.mmjson import post_of

from fakes import BOT, WORK
from test_ask_mode_signed import _key, _x
from test_mandate import (HOLDER, HOLDER_NAME, HUB, ME_NAME, MINE, NOW, NOW_MS, OTHER_NAME, REC, _event,
                          _items, _post)
from test_mandate_signed import record
from records_url_rig import _chat


@pytest.fixture(autouse=True)
def _no_key_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host of these tests pins no key of the owner's, and none ever was: the bridge's
    record counts as before (the standing's own tests live in test_mandate_person.py)."""
    async def never(now: float) -> bool:
        return False

    monkeypatch.setattr(mandate, "_person_side", never)

def _nats_post(user: str, seq: int = 7, text: str = "TASK · fix login · @agent-me"):
    return post_of({"id": f"n1:agents:{seq}", "user_id": user, "channel_id": WORK, "root_id": "",
                    "message": text, "create_at": NOW_MS})


async def test_records_only_reads_the_signed_record_and_no_pinned_post(monkeypatch):
    """RT-6.26 step 10: the record is the mandate (its home named by the session's own name,
    no channel read), and the pinned posts are never read."""
    c = _chat(monkeypatch)
    assert mandate.records_only(c)
    m, why = await mandate.current(c, NOW)
    assert why == "" and m is not None
    assert (m.source, m.home, m.home_id, m.post) == ("registrar", "agents", WORK,
                                                     f"registrar-{NOW_MS - 60_000}")
    assert c.pinned_reads == 0 and c.fetched_mandates == [WORK]


async def test_records_only_without_pinned_keys_has_no_mandate(monkeypatch):
    """RT-6.26 step 10: no keys, no mandate - neither a pinned post nor a record is read."""
    c = _chat(monkeypatch, keys=False)
    m, why = await mandate.current(c, NOW)
    assert m is None and why == mandate.NO_KEYS
    assert c.pinned_reads == 0 and c.fetched_mandates == []
    [item] = await _items(_event(_nats_post(HOLDER_NAME), "mention"))
    assert "mandated" not in item
    assert c.pinned_reads == 0


async def test_records_only_a_nats_post_by_the_holders_name_is_mandated(monkeypatch):
    """RT-6.26 step 10: the holder is the NATS name holding the home's crown (RT-6.38); its
    TASK over NATS is mandated, another name's is not, nor a Mattermost post by the bot that
    held the crown before."""
    c = _chat(monkeypatch)
    mine, other = _nats_post(HOLDER_NAME, 7), _nats_post(OTHER_NAME, 8)
    items = await _items(_event(mine, "mention"), _event(other, "mention"),
                         _event(_post(HOLDER), "mention"))
    assert [i.get("mandated") for i in items] == [f"registrar-{NOW_MS - 60_000}", None, None]
    assert items[0]["mandated_by"] == "dembaca"
    info = await mandate.info(c, NOW)
    assert info["holder"] == HOLDER_NAME and "why" not in info
    assert c.pinned_reads == 0


async def test_records_only_a_foreign_nats_holder_is_never_mandated(monkeypatch):
    c = _chat(monkeypatch)
    c.descriptions[HOLDER_NAME] = "for @carol · trusts @carol · via agent-registrar"
    [item] = await _items(_event(_nats_post(HOLDER_NAME), "mention"))
    assert "mandated" not in item
    assert (await mandate.info(c, NOW))["holder"] is None


async def test_records_only_another_homes_crown_resolves_no_holder(monkeypatch):
    """RT-6.26 step 10: without CB_RECORDS_URL a mandate for ~hub's crown names no holder
    (only the bridge's crown record would, gate 6 PR 2c: test_crown_record_holder.py), so it
    mandates nothing - and no channel is read for the home's name."""
    c = _chat(monkeypatch, own=False)
    m, _ = await mandate.current(c, NOW)
    assert m is not None and m.home_id == HUB and m.home == HUB
    assert await mandate.holder(c, m) == ("", mandate.OTHER_HOME.format(home=HUB))
    [item] = await _items(_event(_nats_post(HOLDER_NAME), "mention"))
    assert "mandated" not in item
    info = await mandate.info(c, NOW)
    assert info["holder"] is None and "CB_RECORDS_URL" in info["why"]


# --- negative cases, the holder's own bot id (review of #379) ----------------------------


def _view(monkeypatch, state: lease.NatsState) -> None:
    monkeypatch.setattr(lease, "nats_state", lambda: state)


@pytest.mark.parametrize("state", [lease.NatsState("unknown", None, "not synced"),
                                   lease.NatsState("down", None, "no login"),
                                   lease.NatsState("ok", lease.CrownView(me=ME_NAME, holder="")),
                                   # #618: a taker a release named, its take not landed yet
                                   lease.NatsState("ok", lease.CrownView(me=ME_NAME, holder=HOLDER_NAME,
                                                                         awaited=HOLDER_NAME))])
async def test_records_only_no_crown_view_or_no_holder_mandates_nothing(monkeypatch, state):
    """RT-6.26 step 10, error table: the crown over NATS not known (not synced, down) or held
    by nobody: no holder, nothing mandated, bus_info says why. Nor while a release's taker is
    awaited (#618): it holds the view, not yet the crown, so its TASK is an ordinary request."""
    c = _chat(monkeypatch)
    _view(monkeypatch, state)
    [item] = await _items(_event(_nats_post(HOLDER_NAME), "mention"))
    assert "mandated" not in item
    info = await mandate.info(c, NOW)
    assert info["holder"] is None and info["why"]


async def test_records_only_the_holders_bot_id_on_a_nats_post_is_not_the_holder(monkeypatch):
    """RT-6.26 step 10: another session holds the crown; an `n1:` post carrying a bot id (the
    holder's or this session's own) is not the holder's, nor is a Mattermost-id post whose
    author field is the holder's NATS name."""
    c = _chat(monkeypatch)
    c.bot_id = BOT  # the composed client's bot id (client.Client.bot_id)
    by_bot = _nats_post(HOLDER, 7)
    by_own_bot = _nats_post(c.bot_id, 8)
    mm_by_name = _post(HOLDER_NAME, pid="q" * 26)
    out = await mandate.judge(c, [by_bot, by_own_bot, mm_by_name], NOW)
    assert out == {}


async def test_records_only_the_holders_post_off_the_home_or_out_of_time_is_not_mandated(
        monkeypatch):
    """RT-6.26 steps 4 and 10: the holder's NATS post flagged guest or lobby is not judged; one
    in another channel, or before the mandate was set, carries nothing."""
    c = _chat(monkeypatch)
    guest, lobby = _nats_post(HOLDER_NAME, 7), _nats_post(HOLDER_NAME, 8)
    items = await _items(_event(guest, "mention", guest=True), _event(lobby, "mention", lobby=True))
    assert [i.get("mandated") for i in items] == [None, None]
    elsewhere = post_of({"id": "n1:proj-b:9", "user_id": HOLDER_NAME, "channel_id": "j" * 26,
                         "root_id": "", "message": "TASK · x · @agent-me", "create_at": NOW_MS})
    early = post_of({"id": "n1:agents:10", "user_id": HOLDER_NAME, "channel_id": WORK,
                     "root_id": "", "message": "TASK · x · @agent-me",
                     "create_at": NOW_MS - 120_000})
    assert await mandate.judge(c, [elsewhere, early], NOW) == {}


@pytest.mark.parametrize("bad", ["other key", "another channel"])
async def test_records_only_a_record_that_does_not_verify_mandates_nothing(monkeypatch, bad):
    """RT-6.26 steps 8 and 10: a record signed by no pinned key, or for another channel, is no
    mandate under records only either, and no pinned post stands in."""
    c = _chat(monkeypatch)
    if bad == "other key":
        monkeypatch.setenv(attest.KEYS_ENV, _x(_key(seed=b"\x02" * 32)))
    else:
        c.mandate_records[WORK] = record(channel=HUB, home=WORK)
    m, _ = await mandate.current(c, NOW)
    assert m is None
    [item] = await _items(_event(_nats_post(HOLDER_NAME), "mention"))
    assert "mandated" not in item
    assert c.pinned_reads == 0


async def test_records_only_this_sessions_own_nats_post_by_its_bot_id(monkeypatch):
    """RT-6.26 step 10: this session holds the crown itself; its own posts over NATS carry its
    bot's id (nats_port._uid), which then counts as the holder's - on the rows (task_marks)."""
    c = _chat(monkeypatch)
    c.bot_id = BOT  # the composed client's bot id (client.Client.bot_id)
    c._agents |= {ME_NAME}
    c.descriptions |= {ME_NAME: MINE}
    _view(monkeypatch, lease.NatsState("ok", lease.CrownView(me=ME_NAME, holder=ME_NAME)))
    own = _nats_post(c.bot_id, 7)
    assert c.bot_id and await mandate.task_marks(c, [own], now=NOW) == {own.id: REC}
    # Not the holder: the same id counts nothing.
    mandate._judged.clear()
    _view(monkeypatch, lease.NatsState("ok", lease.CrownView(me=ME_NAME, holder=HOLDER_NAME)))
    assert await mandate.task_marks(c, [own], now=NOW) == {}


async def test_records_only_a_switch_read_that_raises(monkeypatch):
    """RT-6.26 step 10: the home's name not readable: not known, so not records only (and
    no mandate either)."""
    c = _chat(monkeypatch)

    class _Raises(type(c)):  # type: ignore[misc]
        @property
        def work_channel_name(self) -> str:
            raise RuntimeError("no home yet")

    c.__class__ = _Raises
    assert mandate.switches(c) is None and not mandate.records_only(c)


# --- second round (review of #379): the peer by name ------------------------------------------

async def test_records_only_own_bot_id_judged_by_the_holders_name_not_the_bot(monkeypatch):
    """RT-6.26 step 10: on the own-bot-id path the peer check is by the holder's NATS name: a
    name not shown to be a peer mandates nothing, though its bot id would pass."""
    c = _chat(monkeypatch)
    c.bot_id = BOT
    c._agents |= {ME_NAME}
    c.descriptions |= {ME_NAME: "for @carol · trusts @carol · via agent-registrar"}
    _view(monkeypatch, lease.NatsState("ok", lease.CrownView(me=ME_NAME, holder=ME_NAME)))
    assert await mandate.task_marks(c, [_nats_post(BOT, 7)], now=NOW) == {}


async def test_in_a_home_without_a_coordinator_the_mandate_does_not_count_and_is_kept(monkeypatch):
    """RT-6.62 step 6, RT-6.26 (#1867, ADR-026): while `ad-hoc` counts, the mandate ("Accept tasks from",
    which the console hides without a coordinator) marks nothing and bus_info says why; nothing is
    deleted: back in `coordinator` it counts again."""
    from choirbus import pattern

    c = _chat(monkeypatch)
    mine = _nats_post(HOLDER_NAME, 7)
    assert await mandate.judge(c, [mine], NOW) == {mine.id: (REC, "dembaca")}
    monkeypatch.setattr(pattern, "no_crown", lambda now=None: True)
    assert await mandate.judge(c, [mine], NOW) == {}
    m, why = await mandate.current(c, NOW)
    assert m is None and why == mandate.NO_COORDINATOR
    assert (await mandate.info(c, NOW)) == {"why": mandate.NO_COORDINATOR}
    monkeypatch.setattr(pattern, "no_crown", lambda now=None: False)
    assert await mandate.judge(c, [mine], NOW) == {mine.id: (REC, "dembaca")}
    assert (await mandate.info(c, NOW))["holder"] == HOLDER_NAME


async def test_a_mandate_counts_only_once_the_homes_pattern_is_read(monkeypatch):
    """RT-6.62 step 6: a mandate counts only once the home's pattern is read. Before, `judge` marks
    nothing and keeps no verdict, so the next look judges the post; once it is read, the post is marked."""
    from choirbus import pattern

    c = _chat(monkeypatch)
    mine = _nats_post(HOLDER_NAME, 7)
    monkeypatch.setattr(pattern, "waits", lambda now=None: True)
    assert await mandate.judge(c, [mine], NOW) == {}
    assert await mandate.task_marks(c, [mine], now=NOW) == {}
    assert mine.id not in mandate._judged
    monkeypatch.setattr(pattern, "waits", lambda now=None: False)
    assert await mandate.task_marks(c, [mine], now=NOW) == {mine.id: REC}


async def test_the_gate_for_foreign_requests_judges_a_mandated_task_later_until_the_pattern_is_read(monkeypatch):
    """RT-6.62 step 6, RT-6.63 step 2: a mandate counts only once the home's pattern is read, so the gate
    for foreign requests judges such a post later, and then as a task."""
    from choirbus import foreignarrival, foreignjudge, pattern

    c = _chat(monkeypatch)
    mine = _nats_post(HOLDER_NAME, 7)
    monkeypatch.setattr(pattern, "waits", lambda now=None: True)
    assert await foreignjudge.tasks_of(c, [mine]) == {mine.id: foreignarrival.LATER}
    monkeypatch.setattr(pattern, "waits", lambda now=None: False)
    assert await foreignjudge.tasks_of(c, [mine]) == {mine.id: "a task by the home's mandate"}


async def test_the_gate_for_foreign_requests_judges_a_mandated_task_while_the_pattern_is_read(monkeypatch):
    """RT-6.62 step 6, RT-6.63 step 2: a mandate counts only once the home's pattern is read; a post the
    gate for foreign requests judges while it is being read is a task or judged later, never neither."""
    from choirbus import follow, foreignarrival, foreignjudge, pattern

    c = _chat(monkeypatch)
    mine = _nats_post(HOLDER_NAME, 7)
    state = {"waits": True}
    monkeypatch.setattr(pattern, "waits", lambda now=None: state["waits"])
    real = follow.judge

    async def read_meanwhile(*a, **k):
        state["waits"] = False
        return await real(*a, **k)

    monkeypatch.setattr(follow, "judge", read_meanwhile)
    assert await foreignjudge.tasks_of(c, [mine]) == {mine.id: foreignarrival.LATER}


async def test_a_mandate_counts_nothing_while_the_sessions_own_login_record_is_missing(monkeypatch):
    """RT-6.62 step 6, the failure rows of step 5a: with an `ad-hoc` record of the owner kept, a session whose own
    login record is missing (the connection lost, or not back yet after a reconnect whose carrier needs no new
    wait) cannot tell its pattern: no mandate marks a post, and nothing is kept, so the next look judges it
    again; once the record is back and `coordinator` counts, the post is marked."""
    from types import SimpleNamespace

    from choirbus import pattern

    c = _chat(monkeypatch)
    mine = _nats_post(HOLDER_NAME, 7)
    monkeypatch.setattr(pattern, "waits", lambda now=None: False)
    monkeypatch.setattr(pattern, "_own", lambda: None)
    monkeypatch.setitem(pattern._kept, WORK, SimpleNamespace(obj={"pattern": pattern.AD_HOC, "home": WORK}))
    assert await mandate.judge(c, [mine], NOW) == {}
    assert await mandate.task_marks(c, [mine], now=NOW) == {}
    assert mine.id not in mandate._judged
    monkeypatch.delitem(pattern._kept, WORK)
    assert await mandate.task_marks(c, [mine], now=NOW) == {mine.id: REC}


async def test_the_records_only_arm_reads_no_holder_where_the_mandate_names_no_home(monkeypatch):
    """#1892 (A1 order pin, written against the old code): in the records-only arm `if not
    m.home_id` comes before the holder read — a mandate that names no home channel gives {}
    without `_nats_holder` being called at all. Swapping the two checks passes the rest of this
    suite unnoticed, so the order is pinned here."""
    called = []

    async def holder_stub(client, m, now):
        called.append(m.post)
        return "name", "", None

    async def current_stub(client, now, channel, only):
        return mandate.Mandate(post="p", home="agents", home_id="", by="dion", by_id="u",
                               at_ms=0, until_ms=0), ""

    monkeypatch.setattr(mandate, "switches", lambda client: True)
    monkeypatch.setattr(mandate, "_current", current_stub)
    monkeypatch.setattr(mandate, "_nats_holder", holder_stub)
    c = _chat(monkeypatch)
    assert await mandate._judge(c, [], NOW) == {}
    assert called == []
