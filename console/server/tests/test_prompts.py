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


def ack(seq: int) -> str:
    return f"$JS.ACK.PROMPTS.{CONSUMER}.1.{seq}.{seq}.1700000000000000000.0"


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
    assert book.on_delivery(SUBJECT, rec(pr()), ack(5), CONSUMER, NOW)
    assert not book.on_delivery(SUBJECT, rec(pr("abcdf")), ack(4), CONSUMER, NOW)   # older
    assert book.on_delivery(SUBJECT, rec(pr("abcdf")), ack(6), CONSUMER, NOW)
    assert not book.on_delivery(SUBJECT, b"x", ack(7), CONSUMER, NOW) and counted == [1]
    assert not book.on_delivery(SUBJECT, rec(), "not.an.ack", CONSUMER, NOW)
    assert not book.on_delivery(SUBJECT, rec(), ack(8).replace("PROMPTS", "ASKCARDS"), CONSUMER, NOW)
    assert [p["id"] for p in book.of("alice", NOW)["agent1"]["prompts"]] == ["abcdf"]


def test_a_record_is_fresh_while_exp_is_ahead_and_it_was_stored_at_most_thirty_minutes_ago():
    book = PromptBook()
    book.on_delivery(SUBJECT, rec(pr(), exp=int(NOW) + 60), ack(1), CONSUMER, NOW)
    assert "agent1" in book.of("alice", NOW + 59)
    assert "agent1" not in book.of("alice", NOW + 61)              # exp is over
    long_ = PromptBook()
    long_.on_delivery(SUBJECT, rec(pr(), exp=int(NOW) + 7200), ack(1), CONSUMER, NOW)
    assert "agent1" in long_.of("alice", NOW + prompts.FRESH_SEC)
    assert "agent1" not in long_.of("alice", NOW + prompts.FRESH_SEC + 1)   # stored too long ago
    assert "agent1" not in book.of("bob", NOW)                      # another owner token: nothing


def _rows(book, owner="alice", token="alice"):
    return rows(book, token=token, now=NOW, owner_of=lambda a: owner, home_of=lambda a: "home",
                name_of=lambda a: "Agent One")


def test_rows_show_open_prompts_first_and_only_for_the_attested_owner():
    book = PromptBook()
    book.on_delivery(SUBJECT, rec(pr("abcde", state="answered", closed=2), pr("abcdf")), ack(1), CONSUMER, NOW)
    got = _rows(book)
    assert [(r["id"], r["state"]) for r in got] == [("abcdf", "open"), ("abcde", "answered")]
    assert got[0]["agent"] == "agent1" and got[0]["home"] == "home" and "DM" in got[0]["where"]
    assert _rows(book, owner="bob") == []                # the attestation names someone else
    assert _rows(book, token="") == []                   # no anchor yet / no subject token


def test_the_text_is_plain_with_visible_marks():
    assert visible("a\nb") == "a\nb"
    assert visible("x\x1b[31my") == "x‹U+001B›[31my"
    assert visible("a‮b​c") == "a‹U+202E›b‹U+200B›c"
    assert visible("tab\there") == "tab‹U+0009›here"
