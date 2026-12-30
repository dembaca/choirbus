"""Plan B gate 6 PR 2c (#244, the cutover plan (removed; ADR-032) section 3; RT-6.26 step 10, RT-6.38):
where records only hold, a mandate for another home's crown finds its holder through the
crown record the bridge signs for that home (`GET <records base>/crowns/<channel id>`, typ
mm-agent-crown2+jwt, the same key as the mandate record). A sound record lists the candidates
in the RT-6.38 order; the holder is the one every server of that home sees (lease.holder_order,
RT-6.53 step 1, ADR-030 point 1: no reader's own trust enters), and only that name's posts over
NATS are mandated, after this session's own peer check (a foreign holder is never mandated);
none, a refused, stale or unreadable record or an empty list: no holder. Without
CB_RECORDS_URL nothing is read (OTHER_HOME). A read is kept at most CROWN_CACHE_SEC; no
read goes to Mattermost."""

import json
import time

import pytest

from choirbus import attest, lease, mandate, owners, release
from choirbus.mmjson import post_of
from choirbus.model import CrownNotKnown

from fakes import WORK
from test_ask_mode_signed import _key, _sign
from test_mandate import HUB, MINE, NOW_MS, _event, _items
from test_mandate_signed import record
from records_url_rig import _adapter, bridge  # noqa: F401 — the fixture
from test_mandate import HOLDER_NAME, OTHER_NAME
from records_url_rig import _chat


@pytest.fixture(autouse=True)
def _no_key_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host of these tests pins no key of the owner's, and none ever was: the bridge's
    record counts as before (the standing's own tests live in test_mandate_person.py)."""
    async def never(now: float) -> bool:
        return False

    monkeypatch.setattr(mandate, "_person_side", never)

HUB_NAME = "agent-hubco-ddddddddddddddddddddddddd"  # the NATS name holding ~hub's crown
KID = "Vkdap1RjR0wChd9d"


FOREIGN_NAME = "agent-carol-eeeeeeeeeeeeeeeeeeeeeeeee"  # a foreign owner's agent on ~hub
FOREIGN = "for @carol · trusts @carol · via agent-registrar"


def cand(name=HUB_NAME, owner="anchor-dembaca", since=NOW_MS - 5_000) -> dict:
    return {"name": name, "owner": owner, "since_ms": since}


def crown(*, channel=HUB, home="hub", candidates=None, truncated=False,
          typ=attest.CROWN_TYP, iat=None, life=120, key=None, **over) -> str:
    """A crown record as the bridge signs it: fresh, 120 s, by default one peer candidate."""
    iat = int(time.time()) if iat is None else iat
    claims = {"channel_id": channel, "home": home,
              "candidates": [cand()] if candidates is None else candidates,
              "truncated": truncated, "iat": iat, "exp": iat + life} | over
    header = {"alg": "EdDSA", "typ": typ, "kid": KID}
    return _sign(json.dumps(header).encode(), json.dumps(claims).encode(), key)


def _nats_post(user: str, seq: int = 7):
    return post_of({"id": f"n1:agents:{seq}", "user_id": user, "channel_id": WORK, "root_id": "",
                    "message": "TASK · fix login · @agent-me", "create_at": NOW_MS})


def _no_channel_reads(c):
    async def refuse(*_a, **_k):
        raise AssertionError("no Mattermost channel read under records only")
    c.get_channel = refuse
    c.get_channel_id = refuse
    c.pinned_posts = refuse


@pytest.fixture
def hub(monkeypatch):
    """A mandate in this home (~agents) for ~hub's crown, the bridge's address set."""
    monkeypatch.setenv(release.RECORDS_ENV, "https://bridge.example")
    c = _chat(monkeypatch, own=False)
    c.mandate_records[WORK] = record(home=HUB, home_name="hub")
    c._agents |= {HUB_NAME}
    c.descriptions[HUB_NAME] = MINE
    c.crown_records[HUB] = crown()
    _no_channel_reads(c)
    c.t = time.time()  # this test's clock: the records are signed now, not at import
    return c


REG = f"registrar-{NOW_MS - 60_000}"


async def test_a_sound_crown_record_names_the_holder_whose_nats_post_is_mandated(hub):
    """RT-6.26 step 10: the record's holder is the holder; its TASK over NATS is mandated,
    another name's is not (this home's own crown holder included)."""
    items = await _items(_event(_nats_post(HUB_NAME, 7), "mention"),
                         _event(_nats_post(OTHER_NAME, 8), "mention"),
                         _event(_nats_post(HOLDER_NAME, 9), "mention"))
    assert [i.get("mandated") for i in items] == [REG, None, None]
    info = await mandate.info(hub)  # the events' clock: the kept read serves
    assert info["holder"] == HUB_NAME and "why" not in info
    assert info["role"] == "coordinator of ~hub"  # named by the record's home_name
    assert hub.fetched_crowns == [HUB] and hub.pinned_reads == 0


async def test_without_home_name_the_home_is_named_by_its_id(hub):
    hub.mandate_records[WORK] = record(home=HUB)
    m, _ = await mandate.current(hub, hub.t)
    assert m is not None and m.home == HUB


def test_a_mandate_records_home_name_is_optional_and_checked():
    payload = {"channel_id": WORK, "home": HUB, "set_by": "dembaca", "set_by_id": "h" * 26,
               "set_at_ms": 1, "iat": 1, "exp": 2}
    assert attest._mandate_record(payload, KID).home_name == ""
    assert attest._mandate_record(payload | {"home_name": "chat-next"}, KID).home_name == "chat-next"
    assert attest._mandate_record(payload | {"home_name": "Chat Next"}, KID) == "bad claims"


async def test_an_empty_candidate_list_is_no_holder(hub):
    hub.crown_records[HUB] = crown(candidates=[])
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == ("", "the crown of ~hub is not held")
    [item] = await _items(_event(_nats_post(HUB_NAME), "mention"))
    assert "mandated" not in item


def _old_claims() -> str:
    """The first form's claims (one holder) signed under the new typ: never read as a list."""
    iat = int(time.time())
    claims = {"channel_id": HUB, "home": "hub", "holder": HUB_NAME, "owner": "anchor-dembaca",
              "since_ms": NOW_MS, "iat": iat, "exp": iat + 120}
    header = {"alg": "EdDSA", "typ": attest.CROWN_TYP, "kid": KID}
    return _sign(json.dumps(header).encode(), json.dumps(claims).encode(), None)


# The tokens are made when the test runs, not at collection: a record lives 120 s, and on a
# slow runner more than that may pass between collecting and running a case.
@pytest.mark.parametrize("make,why", [
    (lambda: crown(typ=attest.MANDATE_TYP), "wrong typ"),
    (lambda: crown(key=_key(b"\x02" * 32)), "bad signature"),
    (lambda: crown(iat=int(time.time()) - 600), "expired"),
    (lambda: crown(channel=WORK), "channel_id mismatch"),
    (lambda: "not.a.jws", "malformed"),
    # The first, one-holder form: refused by its typ, and its claims under the new typ.
    (lambda: crown(typ="mm-agent-crown+jwt"), "wrong typ"),
    (_old_claims, "bad claims"),
    (lambda: crown(candidates={"name": HUB_NAME}), "bad claims"),  # not a list
    (lambda: crown(candidates=[cand(f"agent-{i:02d}", since=NOW_MS + i) for i in range(17)]),
     "bad claims"),  # more than 16
    (lambda: crown(candidates=[HUB_NAME]), "bad claims"),  # not an object
    (lambda: crown(candidates=[cand() | {"extra": 1}]), "bad claims"),
    (lambda: crown(candidates=[{"name": HUB_NAME, "owner": "anchor-dembaca"}]), "bad claims"),
    (lambda: crown(candidates=[cand("has space")]), "bad claims"),
    (lambda: crown(candidates=[cand(owner="Anchor Dembaca")]), "bad claims"),
    (lambda: crown(candidates=[cand(owner=None)]), "bad claims"),
    (lambda: crown(candidates=[cand(since=0)]), "bad claims"),  # a candidate has its claim time
    (lambda: crown(candidates=[cand(since=True)]), "bad claims"),
    (lambda: crown(candidates=[cand(since="1")]), "bad claims"),
    (lambda: crown(candidates=[cand(since=NOW_MS), cand(since=NOW_MS + 1)]), "bad claims"),  # twice
    (lambda: crown(candidates=[cand(since=NOW_MS), cand(FOREIGN_NAME, since=NOW_MS - 1)]),
     "bad claims"),  # out of order
    (lambda: crown(truncated=1), "bad claims"),
    (lambda: crown(truncated=None), "bad claims"),
    (lambda: crown(home="Hub"), "bad claims"),
    (lambda: crown(life=3600), "bad claims"),
])
async def test_a_refused_crown_record_is_no_holder(hub, make, why):
    hub.crown_records[HUB] = make()
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == (
        "", mandate.CROWN_REFUSED.format(home="hub", why=why))
    [item] = await _items(_event(_nats_post(HUB_NAME), "mention"))
    assert "mandated" not in item


async def test_no_crown_record_and_a_failed_read_are_no_holder(hub):
    del hub.crown_records[HUB]
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == ("", mandate.CROWN_NONE.format(home="hub"))
    hub.crown_records[HUB] = ValueError("CB_RECORDS_URL refused")
    assert await mandate.holder(hub, m, now=hub.t + 31) == (
        "", mandate.CROWN_NOT_READ.format(home="hub", why="ValueError"))


async def test_without_the_records_url_nothing_is_read(hub, monkeypatch):
    """RT-6.26 step 10: only the bridge signs crown records; unset, none is read."""
    monkeypatch.delenv(release.RECORDS_ENV)
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == ("", mandate.OTHER_HOME.format(home=m.home))
    info = await mandate.info(hub, hub.t)
    assert info["holder"] is None and "CB_RECORDS_URL" in info["why"]
    assert hub.fetched_crowns == []


async def test_a_foreign_holder_is_never_mandated(hub):
    """The peer check stays the session's own: the record's owner never makes a peer."""
    hub.descriptions[HUB_NAME] = "for @carol · trusts @carol · via agent-registrar"
    [item] = await _items(_event(_nats_post(HUB_NAME), "mention"))
    assert "mandated" not in item
    assert (await mandate.info(hub, hub.t))["holder"] is None


async def test_a_holder_by_anchor_must_have_the_records_owner(hub, monkeypatch):
    _by_anchor(monkeypatch, "anchor-carol", hub)
    [item] = await _items(_event(_nats_post(HUB_NAME), "mention"))
    assert "mandated" not in item
    info = await mandate.info(hub, hub.t)
    assert info["holder"] is None
    assert info["why"] == mandate.CROWN_OWNER_DIFFERS.format(name=HUB_NAME, home="hub")
    hub.crown_records[HUB] = crown(candidates=[cand(owner="anchor-carol")])
    mandate._crowns.clear()
    [item] = await _items(_event(_nats_post(HUB_NAME, 8), "mention"))
    assert item.get("mandated") == REG


async def test_a_holder_whose_record_is_outlived_is_said_to_heal_with_their_next_login(hub, monkeypatch):
    """#1615: the same refusal, with the reason said plainly; still no holder and no mandate."""
    _by_anchor(monkeypatch, "anchor-carol", hub)
    monkeypatch.setattr(hub, "record_outlived", lambda name: name == HUB_NAME, raising=False)
    info = await mandate.info(hub, hub.t)
    assert info["holder"] is None
    assert info["why"] == mandate.CROWN_RECORD_OUTLIVED.format(name=HUB_NAME, home="hub")
    [item] = await _items(_event(_nats_post(HUB_NAME), "mention"))
    assert "mandated" not in item


async def test_a_read_is_kept_at_most_30_seconds(hub):
    m, _ = await mandate.current(hub, hub.t)
    assert (await mandate.holder(hub, m, now=hub.t))[0] == HUB_NAME
    hub.crown_records[HUB] = crown(candidates=[])
    assert (await mandate.holder(hub, m, now=hub.t + 29))[0] == HUB_NAME
    assert hub.fetched_crowns == [HUB]
    assert await mandate.holder(hub, m, now=hub.t + 30) == ("", "the crown of ~hub is not held")
    assert hub.fetched_crowns == [HUB, HUB]
    assert mandate.CROWN_CACHE_SEC == 30


async def test_an_expired_kept_record_counts_nothing(hub):
    """The kept token is verified at every use: past its exp (and the skew) no holder."""
    m, _ = await mandate.current(hub, hub.t)
    hub.crown_records[HUB] = crown(iat=int(hub.t) - 170)
    mandate._crowns.clear()
    assert (await mandate.holder(hub, m, now=hub.t))[0] == HUB_NAME
    assert (await mandate.holder(hub, m, now=hub.t + 15))[1] == mandate.CROWN_REFUSED.format(
        home="hub", why="expired")


# --- the adapter's read: the bridge only, never Mattermost ------------------------------

async def test_the_adapter_reads_the_crown_record_from_the_bridge(monkeypatch, bridge):  # noqa: F811
    monkeypatch.setenv(release.RECORDS_ENV, bridge.url)
    c = _adapter(token="t" * 26)
    assert await c.crown_record(HUB) is None  # the bridge's 404
    bridge.records[("crowns", HUB)] = "cr.o.wn"
    assert await c.crown_record(HUB) == "cr.o.wn"
    assert [p for p, _ in bridge.seen] == [f"/register/v1/crowns/{HUB}"] * 2
    assert all("authorization" not in h for _, h in bridge.seen)
    await c.close()


@pytest.mark.parametrize("setting", ["", "http://bridge.example"])
async def test_an_unset_or_refused_setting_reads_no_crown_record(monkeypatch, bridge, setting):  # noqa: F811
    monkeypatch.setenv(release.RECORDS_ENV, setting)
    c = _adapter()
    with pytest.raises(ValueError):
        await c.crown_record(HUB)
    assert bridge.seen == []
    await c.close()


async def test_the_bridges_503_is_unknown_not_nobody_and_read_again_soon(hub):
    """The bridge's 503 `not known yet` (it has not read the crown claims): no holder with a
    reason of its own, kept only CROWN_RETRY_SEC, never as `nobody`."""
    hub.crown_records[HUB] = CrownNotKnown("not known yet")
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == ("", mandate.CROWN_NOT_KNOWN.format(home="hub"))
    hub.crown_records[HUB] = crown()
    assert (await mandate.holder(hub, m, now=hub.t + 4))[1] == mandate.CROWN_NOT_KNOWN.format(home="hub")
    assert (await mandate.holder(hub, m, now=hub.t + 5))[0] == HUB_NAME
    assert hub.fetched_crowns == [HUB, HUB]


async def test_the_adapter_raises_crown_not_known_on_the_bridges_503(monkeypatch, bridge):  # noqa: F811
    monkeypatch.setenv(release.RECORDS_ENV, bridge.url)
    bridge.raw[f"/register/v1/crowns/{HUB}"] = (503, {"Content-Type": "application/json"},
                                                 b'{"error":"not known yet"}')
    c = _adapter()
    with pytest.raises(CrownNotKnown):
        await c.crown_record(HUB)
    await c.close()


def _by_anchor(monkeypatch, anchor: str, client=None):
    """Every agent, this session included, owned by `anchor` alone (compared by anchor), and
    this session's own anchors that one: a peer by the home's rule and by owners.peer."""
    async def known(_client, _name, *, at=None):
        return owners.Owner(owner=anchor, trusts=frozenset(), cut=False, by_anchor=True, home_owner=anchor)

    async def peer(_client, _name):
        return True

    async def own_anchors(_self):
        return frozenset({anchor})
    monkeypatch.setattr(owners, "known", known)
    monkeypatch.setattr(mandate, "_peer", peer)
    if client is not None:
        monkeypatch.setattr(type(client), "own_anchors", own_anchors)


async def test_a_dotted_owner_anchor_is_mandated_when_peer_and_anchor_match(hub, monkeypatch):
    """The bridge signs the decoded anchor, `first.last`: with the session's own peer check
    and the agent's anchor equal to it, the holder's post is mandated."""
    _by_anchor(monkeypatch, "andreas.dembach", hub)
    hub.crown_records[HUB] = crown(candidates=[cand(owner="andreas.dembach")])
    [item] = await _items(_event(_nats_post(HUB_NAME), "mention"))
    assert item.get("mandated") == REG
    assert (await mandate.info(hub))["holder"] == HUB_NAME


async def test_an_empty_owner_is_never_a_peer(hub, monkeypatch):
    """A candidate without a provable owner (`owner` ""): the record verifies and, alone in the
    list, the home's rule elects it (nobody has an owner), but it is never a peer - not
    mandated, and bus_info calls it foreign."""
    _by_anchor(monkeypatch, "", hub)
    hub.crown_records[HUB] = crown(candidates=[cand(owner="")])
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == (HUB_NAME, "")
    [item] = await _items(_event(_nats_post(HUB_NAME), "mention"))
    assert "mandated" not in item
    info = await mandate.info(hub)
    assert info["holder"] is None
    assert info["why"] == f"{HUB_NAME} is foreign, or not shown to be a peer: never mandated"


async def test_a_failed_refresh_drops_the_kept_record_while_unexpired(hub):
    """After 30 s the kept record is read again; a failed read gives no holder, even though
    the old token would still verify (it is not kept past its read's 30 s)."""
    m, _ = await mandate.current(hub, hub.t)
    assert (await mandate.holder(hub, m, now=hub.t))[0] == HUB_NAME
    hub.crown_records[HUB] = ValueError("bridge down")
    assert await mandate.holder(hub, m, now=hub.t + 30) == (
        "", mandate.CROWN_NOT_READ.format(home="hub", why="ValueError"))
    assert hub.fetched_crowns == [HUB, HUB]


# --- the candidate list: the home-wide rule, lease.holder_order (RT-6.53 step 1) -----------

def _two(hub, first, second):
    """A record with `first` then `second` ((name, owner, description) each), both agents."""
    for name, _, desc in (first, second):
        hub._agents |= {name}
        hub.descriptions[name] = desc
    hub.crown_records[HUB] = crown(candidates=[cand(first[0], first[1], NOW_MS - 60_000),
                                               cand(second[0], second[1], NOW_MS - 5_000)])


PEER = (HUB_NAME, "anchor-dembaca", MINE)
OWNERLESS = "unbound · via agent-registrar"  # a description that names no owner
ALIEN = (FOREIGN_NAME, "carol", FOREIGN)


async def test_a_foreign_earliest_candidate_holds_and_is_never_mandated(hub):
    """RT-6.53 steps 1 and 2, RT-6.26 step 4: the earliest candidate with an owner holds for
    every reader, an agent of a foreign owner circle too (before ADR-030 nobody held). To this
    session it is a foreign holder: neither its post nor the peer's after it is mandated."""
    _two(hub, ALIEN, PEER)
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == (FOREIGN_NAME, "")
    items = await _items(_event(_nats_post(FOREIGN_NAME, 7), "mention"),
                         _event(_nats_post(HUB_NAME, 8), "mention"))
    assert [i.get("mandated") for i in items] == [None, None]
    # ADR-030's test per right: the holder's TASK reaches this agent as a foreign request
    assert items[0].get("foreign") is True and not items[0]["from_trusted_human"]
    info = await mandate.info(hub, hub.t)
    assert info["holder"] is None and info["why"].startswith(f"{FOREIGN_NAME} is foreign")


async def test_a_peer_first_then_a_foreign_one_holds_for_the_peer(hub):
    """RT-6.53 step 1: a foreign candidate behind the holder blocks nobody (before ADR-030 it
    stopped the crown wherever it stood): the peer holds, and its post is mandated."""
    _two(hub, PEER, ALIEN)
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == (HUB_NAME, "")
    items = await _items(_event(_nats_post(FOREIGN_NAME, 7), "mention"),
                         _event(_nats_post(HUB_NAME, 8), "mention"))
    assert [i.get("mandated") for i in items] == [None, REG]


async def test_the_records_no_owner_never_beats_the_readers_own_read(hub):
    """The record says the first candidate has no owner, this session reads a foreign one:
    they disagree on who comes first, so no holder (never skipped)."""
    _two(hub, (FOREIGN_NAME, "", FOREIGN), PEER)
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == (
        "", mandate.CROWN_OWNER_DIFFERS.format(name=FOREIGN_NAME, home="hub"))


async def test_an_owner_the_reader_cannot_see_is_no_holder(hub):
    """The reverse: the record names an owner, this session reads the agent owner-less (its
    bus has not seen that agent's attestation yet, say): no holder, never skipped."""
    _two(hub, (FOREIGN_NAME, "carol", OWNERLESS), PEER)
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == (
        "", mandate.CROWN_OWNER_DIFFERS.format(name=FOREIGN_NAME, home="hub"))


async def test_an_ownerless_first_candidate_is_skipped_for_the_peer(hub):
    """A candidate without an owner on both sides stands only where nobody has one: the peer
    after it holds, and only its post is mandated."""
    _two(hub, (FOREIGN_NAME, "", OWNERLESS), PEER)
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == (HUB_NAME, "")
    items = await _items(_event(_nats_post(FOREIGN_NAME, 7), "mention"),
                         _event(_nats_post(HUB_NAME, 8), "mention"))
    assert [i.get("mandated") for i in items] == [None, REG]
    assert (await mandate.info(hub, hub.t))["holder"] == HUB_NAME


@pytest.mark.parametrize("order", [("a", "p"), ("p", "a")])
async def test_two_trust_lists_give_one_holder(hub, monkeypatch, order):
    """A trusts X and Z, P trusts X, this session trusts X (all compared by anchor): the first
    claim holds whichever it is, as lease.holder_order gives it to every server of the home
    (RT-6.53 step 1); whether this session follows it is its own peer check (step 2)."""
    names = {"a": "agent-a-" + "a" * 26, "p": "agent-p-" + "p" * 26}
    circles = {names["a"]: owners.Owner(owner="x", trusts=frozenset({"x", "z"}), cut=False, by_anchor=True, home_owner="x"),
               names["p"]: owners.Owner(owner="x", trusts=frozenset({"x"}), cut=False, by_anchor=True, home_owner="x")}
    me_owner = owners.Owner(owner="x", trusts=frozenset({"x"}), cut=False, by_anchor=True, home_owner="x")

    async def known(_client, name, *, at=None):
        return circles.get(name, me_owner)

    async def own_anchors(_self):
        return frozenset({"x"})
    monkeypatch.setattr(owners, "known", known)
    monkeypatch.setattr(type(hub), "own_anchors", own_anchors)
    seq = [names[k] for k in order]
    hub.crown_records[HUB] = crown(candidates=[cand(n, "x", NOW_MS - 60_000 + i) for i, n in enumerate(seq)])
    m, _ = await mandate.current(hub, hub.t)
    got = await mandate.holder(hub, m, now=hub.t)
    assert got == (seq[0], "") and lease.holder_order(seq, circles).ids[0] == seq[0]
    assert lease.holder_is(names["a"], "me", circles[names["a"]], {"dembaca"}, frozenset({"x"})) == lease.HOLDER_FOREIGN
    assert lease.holder_is(names["p"], "me", circles[names["p"]], {"dembaca"}, frozenset({"x"})) == lease.HOLDER_PEER


async def test_a_cut_list_is_no_holder_only_where_the_rule_needs_what_was_cut(hub):
    """More than 16 qualified: the record lists the first 16 and says so. The holder is the
    first visible candidate with an owner (a candidate behind the cut could only come later);
    only where no visible candidate has one could the holder be behind the cut: CROWN_CUT."""
    peers = [f"agent-dembaca-{i:02d}" for i in range(attest.CROWN_MAX_CANDIDATES)]
    hub._agents |= set(peers)
    for n in peers:
        hub.descriptions[n] = MINE
    listed = [cand(n, "anchor-dembaca", NOW_MS - 60_000 + i) for i, n in enumerate(peers)]
    hub.crown_records[HUB] = crown(candidates=listed, truncated=True)
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == (peers[0], "")
    # Cut, and only owner-less agents visible: one behind the cut may have an owner.
    for n in peers:
        hub.descriptions[n] = OWNERLESS
    hub.crown_records[HUB] = crown(candidates=[cand(n, "", NOW_MS - 60_000 + i)
                                               for i, n in enumerate(peers)], truncated=True)
    mandate._crowns.clear()
    assert (await mandate.holder(hub, m, now=hub.t))[1] == mandate.CROWN_CUT.format(home="hub", max=16)
    # Cut, with a foreign agent visible first: it holds, whatever was cut.
    hub._agents |= {FOREIGN_NAME}
    hub.descriptions[FOREIGN_NAME] = FOREIGN
    for n in peers:
        hub.descriptions[n] = MINE
    hub.crown_records[HUB] = crown(candidates=[cand(FOREIGN_NAME, "carol", NOW_MS - 70_000), *listed[:15]],
                                   truncated=True)
    mandate._crowns.clear()
    assert await mandate.holder(hub, m, now=hub.t) == (FOREIGN_NAME, "")


def test_equal_claim_times_are_in_order():
    """since_ms is non-decreasing: equal claim times (the sequence and the name order them at
    the bridge) are sound."""
    payload = {"channel_id": HUB, "home": "hub", "truncated": False, "iat": 1, "exp": 2,
               "candidates": [cand(FOREIGN_NAME, "", 5), cand(HUB_NAME, "anchor-dembaca", 5)]}
    rec = attest._crown_record(payload, KID)
    assert isinstance(rec, attest.CrownRecord)
    assert [c.name for c in rec.candidates] == [FOREIGN_NAME, HUB_NAME] and not rec.truncated


async def test_no_holder_while_the_readers_bus_is_not_synced(hub, monkeypatch):
    """As the home's own view (none while unsynced), the reader judges another home's
    candidates only while its own bus is synced: its owner reads may be stale before."""
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("unknown", None, "not synced"))
    m, _ = await mandate.current(hub, hub.t)
    assert await mandate.holder(hub, m, now=hub.t) == (
        "", mandate.CROWN_NOT_SYNCED.format(why="not synced", home="hub"))
    [item] = await _items(_event(_nats_post(HUB_NAME), "mention"))
    assert "mandated" not in item


# --- the reader against the home's rule, view by view (Fable's L2 on #395) ---------------

_X = frozenset({"x"})
_P = owners.Owner(owner="x", trusts=_X, cut=False, by_anchor=True)  # a peer: x trusts x
_A = owners.Owner(owner="x", trusts=frozenset({"x", "z"}), cut=False, by_anchor=True, home_owner="x")  # trusts z too
_F = owners.Owner(owner="carol", trusts=frozenset({"carol"}), cut=False, by_anchor=True)
_N = owners.Owner(owner="", trusts=frozenset(), cut=False, by_anchor=True)  # no owner
_ME = "agent-me-" + "m" * 26


def _n(k: str) -> str:
    return f"agent-{k}-" + k * 26


# (case, [(key, the reader's read, the record's owner)], my owner, my names, my anchors,
#  truncated, the holder's key or "", the reason)
_VIEWS = [
    ("foreign first", [("f", _F, "carol"), ("p", _P, "x")], _P, {"dembaca"}, _X, False, "f", ""),
    ("foreign after a peer", [("p", _P, "x"), ("f", _F, "carol")], _P, {"dembaca"}, _X, False, "p", ""),
    ("owner-less then a peer", [("n", _N, ""), ("p", _P, "x")], _P, {"dembaca"}, _X, False, "p", ""),
    ("two trust lists", [("a", _A, "x"), ("p", _P, "x")], _P, {"dembaca"}, _X, False, "a", ""),
    ("no own anchors", [("p", _P, "x")], _P, {"dembaca"}, None, False, "p", ""),
    ("an empty own-anchor list", [("p", _P, "x")], _P, {"dembaca"}, frozenset(), False, "p", ""),
    ("this session without an owner", [("p", _P, "x")], _N, {"dembaca"}, _X, False, "p", ""),
    ("an owner not readable yet", [("p", None, "x"), ("q", _P, "x")], _P, {"dembaca"}, _X, False, "p", ""),
    ("the owner split off, a cut list", [("f", _F, "carol"), ("p", _P, "x")], _P, set(), _X, True, "f", ""),
    ("the owner split on, a cut list", [("p", _P, "x"), ("q", _P, "x")], _P, {"dembaca"}, _X, True, "p", ""),
    ("a cut list without an owner", [("n", _N, ""), ("o", _N, "")], _P, {"dembaca"}, _X, True, "",
     mandate.CROWN_CUT),
    ("an owner that differs behind the holder", [("p", _P, "x"), ("q", _P, "")], _P, {"dembaca"}, _X, False,
     "p", ""),  # behind the holder: it decides nothing
    ("an owner that differs ahead of a peer", [("q", _P, ""), ("p", _P, "x")], _P, {"dembaca"}, _X, False,
     "", mandate.CROWN_OWNER_DIFFERS),  # who comes first is in dispute: fails closed
]


@pytest.mark.parametrize("case,cands,mine,names,anchors,cut,want,why", _VIEWS, ids=[v[0] for v in _VIEWS])
async def test_the_reader_finds_the_home_wide_holder(hub, monkeypatch, case, cands, mine, names, anchors,
                                                     cut, want, why):
    """RT-6.53 step 1: the reader's holder is lease.holder_order over the record's owners, the
    same whatever the reader's own owner, trusted humans or anchors (only the cross-check of the
    candidates up to the holder reads its own view of them)."""
    reads = {_n(k): o for k, o, _ in cands} | {_ME: mine}

    async def known(_client, name, *, at=None):
        return reads[name]

    async def in_doubt(_client):
        return (names, _ME) if names else (set(), "")

    async def own_anchors(_self):
        return anchors
    monkeypatch.setattr(owners, "known", known)
    monkeypatch.setattr(owners, "names_in_doubt", in_doubt)
    monkeypatch.setattr(type(hub), "own_anchors", own_anchors)
    hub.crown_records[HUB] = crown(candidates=[cand(_n(k), rec, NOW_MS - 60_000 + i)
                                               for i, (k, _, rec) in enumerate(cands)], truncated=cut)
    m, _ = await mandate.current(hub, hub.t)
    name, reason, _ = await mandate._record_holder(hub, m, attest.verify_crown(
        hub.crown_records[HUB], attest.pinned(), channel_id=HUB)[0])
    fmt = {"home": "hub", "max": 16, "name": _n("q")}
    assert (name, reason) == ((_n(want) if want else ""), why.format(**fmt) if why else "")
    # The home's own servers over the record's owners, whoever reads: the same holder.
    if not why:
        order = [_n(k) for k, _, _ in cands]
        circles = {_n(k): owners.Owner(owner=rec, trusts=frozenset(), cut=False, by_anchor=True, home_owner=rec)
                   for k, _, rec in cands}
        assert lease.holder_order(order, circles).ids[0] == name
