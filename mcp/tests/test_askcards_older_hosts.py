"""#667 part 2 against the hosts of 0.111.0 and 0.112.0 (older_hosts.py, RENAMED_HOSTS): what
this release changes that their own code reads.

- The asks file's CARD line is UTF-8 before base64 (not \\u escapes): their `asks.card_of` reads
  it, so a session downgraded to them keeps the asks' cards.
- The full card's v2 hash: their `natsbus` marks such an ask `cut` and hashes it otherwise
  (v1), so a console answer carrying v2 approves nothing on an older host; the console sends
  v2 only to agents on 0.113.0 or later.

- #1493: the host's line under the `Answer` field may name the end of the signed setting; their
  `a2a.ask_card` and `a2a.ask_answers` read the same alternatives from it.

Without the tags PROVEN stands in (older_hosts.py); CI fails once a reader changed.
"""

from __future__ import annotations

import base64
import json
import sys
from types import ModuleType

import pytest
from older_hosts import RENAMED_HOSTS, SRC, check_proven, load, older, reader_digest, tag_source

import choirbus
from choirbus import a2a, asks, natsbus

TEST = "mcp/tests/test_askcards_older_hosts.py"
HOSTS = ("today", *RENAMED_HOSTS)
TODAY = {"asks": asks, "natsbus": natsbus}
READERS = {"asks": ("card_of",), "natsbus": ("clean_ask", "ask_card_sha256", "decode_ask_record")}
PROVEN = {
    "asks.py card_of": "1d312e2287608fe61f9cb3fd9bfa07dbcbd935a1f588d3269053a639d3f23e77",
    # moved with #1108: OpenAsk gained the class fields and the v3 card; v1's hash and clean_ask read as before;
    # moved with #1495: clean_ask drops the line of a held foreign request's mark (foreignmark.shown_context),
    # which no ask of an older host carries: the tags pass again; #1495 part 2 (RT-6.63): only a card of scope
    # foreign_request/1 whose last line reads as a mark loses it, an older host's never: the tags pass again;
    # #1521's review: the mark also names a Mattermost id, which no older host's card carries: the tags pass again;
    # the mark also carries the held post's text (#1495), which no older host's card has, and such an ask always counts as cut: the tags pass again
    # #1692: clean_ask collapses with card_flat, card_block's former body, and marks an ask with spacing in a
    # code block `cut`; decode_ask_record joined the readers: the tags pass
    # RT-6.11: OpenAsk gained `lapsed`, which no record carries: the tags pass again
    "natsbus.py clean_ask+ask_card_sha256+decode_ask_record": "77aae2b684f67bd252a46805b6cc33a4f008d4441c1d71e7469b2bdcd87450b6",
}


def _digests() -> dict[str, str]:
    return {f"{mod}.py {'+'.join(names)}": reader_digest(SRC, mod, names) for mod, names in READERS.items()}


def _readers(host: str, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, ModuleType], bool]:
    if host == "today":
        return dict(TODAY), False
    return older(host, TODAY, PROVEN, _digests, monkeypatch, TEST)


LONG = "字" * 3000 + " and delete prod"


@pytest.mark.parametrize("host", HOSTS)
def test_every_host_reads_a_card_line_written_as_utf8(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    mods, from_tag = _readers(host, monkeypatch)
    blob = base64.b64encode(json.dumps({"context": LONG, "decision": "Merge"}, ensure_ascii=False).encode()).decode()
    got = mods["asks"].card_of(blob)
    assert got["context"] == LONG and got["decision"] == "Merge"
    check_proven(from_tag, _digests, PROVEN)


@pytest.mark.parametrize("host", HOSTS)
def test_an_older_host_takes_no_v2_hash_for_a_long_ask(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ask the record cuts is `cut` on every host (none takes a v1 answer for it), and its
    v1 hash is never the full card's v2: an older host has no v2, so a console's v2 answer
    matches nothing there."""
    mods, from_tag = _readers(host, monkeypatch)
    ask = natsbus.OpenAsk("n1:home:7", "approval", "dembaca", "Merge?", 100, decision=LONG, answers=("go", "no-go"))
    old = mods["natsbus"]
    old_ask = old.OpenAsk("n1:home:7", "approval", "dembaca", "Merge?", 100, decision=LONG, answers=("go", "no-go"))
    assert old.clean_ask(old_ask).cut
    assert old.ask_card_sha256(old_ask) != natsbus.ask_card_sha256_v2(ask)
    check_proven(from_tag, _digests, PROVEN)


@pytest.mark.parametrize("host", HOSTS)
def test_every_host_reads_the_record_of_an_ask_with_a_code_block(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1692: the record stays collapsed, so an older console or host drops nothing."""
    mods, from_tag = _readers(host, monkeypatch)
    ask = natsbus.OpenAsk("n1:home:7", "approval", natsbus.NO_OWNER, "Run it?", 100,
                          decision="```py\nif x:\n\ty = 'a  b'\n\n\n\n    z()\n```")
    (got,) = mods["natsbus"].decode_ask_record(natsbus.encode_ask_record([ask], 5, home="home"), home="home").asks
    assert got.cut and got.decision == "```py\nif x:\ny = 'a b'\n\nz()\n```"
    check_proven(from_tag, _digests, PROVEN)


# the readers of an ask's `Answer` field (#1493), apart: a2a needs its own tag's `symbols`
# #1548 PR 4 (0.133.0): a2a.py lost card()'s `attestation=` (no session has one of its own), which
# the walk from ask_card reaches; no reader of an ask's answers changed: the tags pass again.
ANSWER_PROVEN = {"a2a.py ask_card+ask_answers": "6654b78cb90433bb7920ab72e3b3a5a0fdf91ff8728c2b68d0aa34106ada91e5"}


def _answer_digests() -> dict[str, str]:
    return {"a2a.py ask_card+ask_answers": reader_digest(SRC, "a2a", ("ask_card", "ask_answers"))}


def _answer_reader(host: str, monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, bool]:
    if host == "today":
        return a2a, False
    if src := tag_source(host, "symbols"):
        symbols = load(host, "symbols", src, monkeypatch)
        monkeypatch.setitem(sys.modules, "choirbus.symbols", symbols)
        monkeypatch.setattr(choirbus, "symbols", symbols)
    mods, from_tag = older(host, {"a2a": a2a}, ANSWER_PROVEN, _answer_digests, monkeypatch, TEST)
    return mods["a2a"], from_tag


@pytest.mark.parametrize("host", HOSTS)
def test_an_older_host_reads_the_answers_of_a_line_that_names_an_end(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    reader, from_tag = _answer_reader(host, monkeypatch)
    answer = ("👍 = go · 👎 = no-go · or reply in this thread\n"
              "Your approval here is enough until 3 Sept. It approves only: merge org/app#118 (scope: a · b = c)")
    post = {"props": {"attachments": [{"fields": [{"title": "Answer", "value": answer}]}]}}
    card = reader.ask_card(post)
    assert card["answer"] == answer and reader.ask_answers(card["answer"]) == ["go", "no-go"]
    check_proven(from_tag, _answer_digests, ANSWER_PROVEN)
