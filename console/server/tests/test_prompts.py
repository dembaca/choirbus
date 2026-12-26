"""The permission prompts the console shows, read only (RT-6.43, the permission prompts amendment of
ADR-015): the bridge's record decoded strictly, kept per (owner token, agent), shown only to the
person the subject names and only while the agent's attestation names that person as owner."""
from __future__ import annotations

import json

import pytest

from console_server import prompts
from console_server.prompts import PromptBook, Refused, decode_record, rows, visible

CONSUMER = "person-dion_u" + "a" * 55 + "_prompts"
SUBJECT = "prompt.alice.agent1"
NOW = 1_700_000_000.0


def rec(*ps: dict, iat: int = int(NOW), exp: int = int(NOW) + 1800, **more) -> bytes:
    return json.dumps({"v": 1, "prompts": list(ps), "iat": iat, "exp": exp, **more}).encode()


def pr(pid: str = "abcde", text: str = "Bash: ls", state: str = "open", **more) -> dict:
    return {"id": pid, "text": text, "asked": int(NOW) - 60, "state": state, **more}


def ack(seq: int, at: float = NOW) -> str:
    return f"$JS.ACK.PROMPTS.{CONSUMER}.1.{seq}.{seq}.{int(at * 1e9)}.0"


def test_a_good_record_decodes_and_names_its_owner_and_agent():
    tok, agent, obj = decode_record(SUBJECT, rec(pr(), pr("abcdf", state="answered", closed=1, cut=True)))
    assert (tok, agent) == ("alice", "agent1") and len(obj["prompts"]) == 2


@pytest.mark.parametrize("bad", [
    b"[]", b"{}", b"not json",
    json.dumps({"v": 2, "prompts": [], "iat": 1, "exp": 2}).encode(),
    json.dumps({"v": 1, "prompts": [], "iat": 1, "exp": 2, "extra": 1}).encode(),
    json.dumps({"v": 1, "prompts": [], "iat": -1, "exp": 2}).encode(),
    json.dumps({"v": 1, "prompts": [], "iat": True, "exp": 2}).encode(),
    json.dumps({"v": 1, "prompts": [], "iat": 1, "exp": 2, "more": "x"}).encode(),
    rec(pr("ABCDE")), rec(pr("abcdl")), rec(pr("abcd")),           # an id of Claude Code's alphabet only
    rec(pr(), pr()),                                                # a repeated id
    rec(pr(state="denied")), rec(pr(text="x" * 501)), rec({**pr(), "asked": -1}),
    rec({**pr(), "closed": "x"}), rec({**pr(), "cut": 1}), rec({**pr(), "agent": "x"}),
    rec(*[pr(f"abcd{c}") for c in "abcdefgmn"]),                    # nine prompts
    b"{" * 5000,
])
def test_a_record_outside_the_rules_is_refused(bad):
    with pytest.raises(Refused):
        decode_record(SUBJECT, bad)


@pytest.mark.parametrize("subject", ["prompt.alice", "prompts.alice.agent1", "prompt.alice.agent1.x",
                                     "prompt..agent1", "prompt.a.b.c", "prompt.al ice.agent1"])
def test_a_subject_outside_the_shape_is_refused(subject):
    with pytest.raises(Refused):
        decode_record(subject, rec())


def test_the_book_keeps_the_newest_record_and_counts_refusals():
    counted: list[int] = []
    book = PromptBook(count=lambda: counted.append(1))
    assert book.on_delivery(SUBJECT, rec(pr()), ack(5), CONSUMER)
    assert not book.on_delivery(SUBJECT, rec(pr("abcdf")), ack(4), CONSUMER)   # older
    assert book.on_delivery(SUBJECT, rec(pr("abcdf")), ack(6), CONSUMER)
    assert not book.on_delivery(SUBJECT, b"x", ack(7), CONSUMER) and counted == [1]
    assert not book.on_delivery(SUBJECT, rec(), "not.an.ack", CONSUMER)
    assert not book.on_delivery(SUBJECT, rec(), ack(8).replace("PROMPTS", "ASKCARDS"), CONSUMER)
    assert [p["id"] for p in book.of("alice", NOW)["agent1"]["prompts"]] == ["abcdf"]


def test_a_record_is_fresh_while_exp_is_ahead_and_it_was_stored_at_most_thirty_minutes_ago():
    book = PromptBook()
    book.on_delivery(SUBJECT, rec(pr(), exp=int(NOW) + 60), ack(1), CONSUMER)
    assert "agent1" in book.of("alice", NOW + 59)
    assert "agent1" not in book.of("alice", NOW + 61)              # exp is over
    long_ = PromptBook()
    long_.on_delivery(SUBJECT, rec(pr(), exp=int(NOW) + 7200), ack(1), CONSUMER)
    assert "agent1" in long_.of("alice", NOW + prompts.FRESH_SEC)
    assert "agent1" not in long_.of("alice", NOW + prompts.FRESH_SEC + 1)   # stored too long ago
    assert "agent1" not in book.of("bob", NOW)                      # another owner token: nothing


def _rows(book, owner="alice", token="alice"):
    return rows(book, token=token, now=NOW, owner_of=lambda a: owner, home_of=lambda a: "home",
                name_of=lambda a: "Agent One")


def test_rows_show_open_prompts_first_and_only_for_the_attested_owner():
    book = PromptBook()
    book.on_delivery(SUBJECT, rec(pr("abcde", state="answered", closed=2), pr("abcdf")), ack(1), CONSUMER)
    got = _rows(book)
    assert [(r["id"], r["state"]) for r in got] == [("abcdf", "open"), ("abcde", "answered")]
    assert got[0]["agent"] == "agent1" and got[0]["home"] == "home" and "DM" in got[0]["where"]
    assert _rows(book, owner="bob") == []                # the attestation names someone else
    assert _rows(book, token="") == []                   # no anchor yet / no subject token


def test_the_text_is_plain_with_visible_marks():
    assert visible("a\nb") == "a\nb"
    assert visible("x\x1b[31my") == "x‹U+001B›[31my"
    assert visible("a‮b​c") == "a‹U+202E›b​c"  # only the defusing space stays
    assert visible("tab\there") == "tab‹U+0009›here"


# The operator's own record carries the anchor in subject form ("." as "~"): the review of #986
# found `owner_token` turning such an anchor into "-", so a login with a dot saw no prompt.
def _view_of(anchor: str | None):
    from console_server.nats_read import View
    from test_asks_stats import NOW as T, B, fleet_with
    v = View("presence")
    v.fleet = fleet_with()
    v.anchor = lambda: anchor               # type: ignore[method-assign]
    v.bus = lambda: {"state": "reading"}    # type: ignore[method-assign]
    return v, T, B


def _deliver(v, subject: str, now: float, seq: int = 1) -> None:
    v.prompt_book.on_delivery(subject, rec(pr(), iat=int(now), exp=int(now) + 600),
                              ack(seq, now), CONSUMER)


def test_an_operator_with_a_dot_in_the_login_sees_the_prompts_of_the_own_agent_through_the_view():
    v, now, agent = _view_of("carol~x")
    _deliver(v, f"prompt.carol~x.{agent}", now)
    got = v.prompts()["prompts"]
    assert [p["id"] for p in got] == ["abcde"] and got[0]["agent"] == agent


def test_a_prompt_carries_the_agents_readable_name_to_show_and_its_id_as_the_key():
    """RT-6.43 step 15 (#1680): the alias of the fresh attest record, else the name shown as before."""
    from test_fleet import aliased
    v, now, agent = _view_of("carol~x")
    _deliver(v, f"prompt.carol~x.{agent}", now)
    (before,) = v.prompts()["prompts"]
    assert (before["agent"], before["name"]) == (agent, v.fleet.shown_name(agent))
    for seq, (alias, name) in enumerate([("nats-alice-docs-4f2k", "nats-alice-docs-4f2k"), ("Not A Name!", before["name"])], 60):
        subject, body = aliased(agent, alias, exp=now + 600, owner="carol.x")
        assert v.fleet.on_delivery(subject, body, f"$JS.ACK.PRESENCE.console.1.{seq}.{seq}.{int(now * 1e9)}.0",
                                   "PRESENCE", "console")
        (row,) = v.prompts()["prompts"]
        assert (row["agent"], row["name"]) == (agent, name)


def test_the_view_shows_nothing_to_another_login_or_without_a_record_of_the_own_anchor():
    v, now, agent = _view_of("dion")                 # agent B is carol's
    _deliver(v, f"prompt.carol~x.{agent}", now)
    assert v.prompts()["prompts"] == []
    for anchor in (None, "-"):
        w, now, agent = _view_of(anchor)
        _deliver(w, f"prompt.carol~x.{agent}", now)
        assert w.prompts()["prompts"] == []


def test_a_prompts_prefix_other_than_the_default_is_warned_about(caplog):
    assert not prompts.warn_prefix({})
    assert not prompts.warn_prefix({"CB_AUTH_PROMPTS_PREFIX": "prompt"})
    with caplog.at_level("WARNING"):
        assert prompts.warn_prefix({"CB_AUTH_PROMPTS_PREFIX": "perm", "CB_BRIDGE_PROMPTS_PREFIX": "x"})
    assert "CB_AUTH_PROMPTS_PREFIX" in caplog.text and "CB_BRIDGE_PROMPTS_PREFIX" in caplog.text


def test_a_record_that_arrives_before_any_presence_is_stamped_by_the_stream_not_hidden():
    """The review of #986: stamped with a clock that reads 0.0 until the first presence delivery,
    a record arriving first looked stale; the delivery's own timestamp is the stamp."""
    book = PromptBook()
    book.on_delivery(SUBJECT, rec(pr()), ack(1), CONSUMER)
    assert "agent1" in book.of("alice", NOW + 5)


def test_a_defused_mention_keeps_its_zero_width_space_and_other_marks_stay_visible():
    assert visible("@\u200bchannel") == "@\u200bchannel"
    assert visible("a\u202eb") == "a‹U+202E›b"
