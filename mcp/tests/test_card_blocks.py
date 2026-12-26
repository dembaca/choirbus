"""#1692, RT-6.11: a fenced code block of an ask is signed character for character; the ask's
record stays collapsed, so an older console reads it, and such an ask is `cut`."""

from __future__ import annotations

import json
import random
from dataclasses import replace
from pathlib import Path

import pytest

from choirbus import asks, natsbus, server

ASK = natsbus.OpenAsk(mm="n1:home:7", kind="approval", human=natsbus.NO_OWNER, title="Run it?",
                      asked=100, answered=False, full=True)
SCRIPT = "Run:\n```py\nif x:\n    y = 'a  b'\n\n\n\tz()\n```\nthen  stop"
SIGNED = "Run:\n```py\nif x:\n    y = 'a  b'\n\n\n\tz()\n```\nthen stop"


def block(text: str, limit: int = 10**9) -> str:
    got = natsbus.card_block(text, limit)
    assert got is not None
    return got


@pytest.mark.parametrize(("given", "want"), [
    (SCRIPT, SIGNED),
    ("a   b\n\n\n\n c ", "a b\n\nc"),
    ("~~~\n  a  \n~~~", "~~~\n  a  \n~~~"),
    ("  ```sh\n  ls   -l\n  ```", "```sh\n  ls   -l\n  ```"),
    # never closed: to the end
    ("```\n a\n\n\n  b\n\n", "```\n a\n\n\n  b"),
    # a shorter fence, another mark or words after it close nothing
    ("````\n ``` \n~~~~\n```` x\n  y\n````\n  z  z", "````\n ``` \n~~~~\n```` x\n  y\n````\nz z"),
    # indented four or more, with spaces or a tab: no fence, and collapsing makes none of it
    ("    ```\n  a  b", "    ```\na b"),
    ("a\n\t~~~\n  a  b", "a\n    ~~~\na b"),
    # a control character before the fence is out before the fence is looked for
    ("\x00```\n a  b\n```", "```\n a  b\n```"),
    # other spaces one for one, control and direction characters out, tabs kept
    ("```\n\u00a0a\u3000\u2003b\u202ec\x00\td\x1b\x0c\u2028\n```", "```\n a  b c \td   \n```"),
    ("a\u00a0\u00a0b\tc", "a b c"),
    ("```x`\n  a", "```x`\na"),
    ("```\r\n a\r b\r\n```", "```\n a\n b\n```"),
])
def test_what_the_full_card_keeps(given: str, want: str) -> None:
    assert block(given) == want
    assert block(want) == want


# the same vectors as the console's test reads (console/web/src/ui/codeBlocks.test.tsx)
VECTORS = json.loads((Path(__file__).parents[2] / "tests/vectors/code-blocks.json").read_text())


def blocks_of(card: str) -> list[dict[str, object]]:
    """The code blocks of a card as card_block finds them, without their fence lines."""
    out: list[dict[str, object]] = []
    fence, body = "", []
    for line in card.split("\n"):
        if fence and natsbus._closes_fence(line, fence):
            out.append({"body": "\n".join(body), "closed": True})
            fence = ""
        elif fence:
            body.append(line)
        elif fence := natsbus._fence_of(line):
            body = []
    if fence:
        out.append({"body": "\n".join(body), "closed": False})
    return out


@pytest.mark.parametrize("v", VECTORS["cards"], ids=lambda v: v["why"])
def test_the_shared_card_vectors(v: dict[str, object]) -> None:
    given, card = str(v["given"]), str(v["card"])
    assert block(given) == card
    assert block(card) == card
    assert blocks_of(card) == v["blocks"]


def test_the_shared_fence_vectors() -> None:
    for line, marker in VECTORS["fences"]:
        assert natsbus._fence_of(line) == marker, repr(line)
    for opening, line, closes in VECTORS["closes"]:
        assert natsbus._closes_fence(line, natsbus._fence_of(opening)) == closes, repr((opening, line))


def test_it_is_idempotent_also_cut() -> None:
    pieces = ["`", "```", "~~~", " ", "    ", "\t", "\n", "\r", "a", "x`", "\x00", "\u00a0", "\u200b", "\u202e"]
    rnd = random.Random(1692)
    for _ in range(20_000):
        text = "".join(rnd.choice(pieces) for _ in range(rnd.randint(0, 24)))
        for limit in (10**9, rnd.randint(0, 24)):
            once = block(text, limit)
            assert block(once, limit) == once, repr((text, limit))
            assert len(once) <= limit
        # what an older host's card carries (collapsed) is left as it is: a console decodes it
        flat = natsbus.card_flat(text, 10**9)
        assert flat is not None and block(flat) == flat, repr(text)


def test_the_record_stays_collapsed_and_the_ask_is_cut() -> None:
    ask = replace(ASK, context=SCRIPT, recommendation=SCRIPT, decision=SCRIPT)
    rec = natsbus.clean_ask(ask)
    assert rec.cut
    for text in (rec.context, rec.recommendation, rec.decision):
        assert text == natsbus.card_flat(SCRIPT, 10**9) and "\n    " not in text
        # what a console before #1692 checks: its normalisation leaves the record as it is
        assert natsbus.card_flat(text, 10**9) == text
        assert block(text) == text
    assert json.loads(natsbus.ask_card_bytes_v2(ask))["decision"] == SIGNED
    assert natsbus.ask_card_sha256_v2(ask) != natsbus.ask_card_sha256_v2(
        replace(ask, decision=SCRIPT.replace("    y", "y")))


@pytest.mark.parametrize("decision", ["Merge  it\n\n\n\nnow ", "```sh\nmake\n```\n\ndone"])
def test_an_ask_without_spacing_in_a_block_is_not_cut(decision: str) -> None:
    assert not natsbus.clean_ask(replace(ASK, decision=decision)).cut


def test_the_agents_own_decision_is_the_signed_one() -> None:
    asks.add("bot", "p1", "eva", card={"decision": "```\n\u00a0a  \u200bb\n```"})
    assert asks.signed_decision("bot", "p1") == "```\n a   b\n```"
    assert asks.signed_decision("bot", "p2") == ""


def test_an_ask_is_bounded_as_its_card_carries_it() -> None:
    """A tab-indented ``` line grows to four spaces in the card: the length counts that too."""
    decision = "x\n" + "\t```\n" * 2500  # 12 500 characters as written
    assert len(decision) < natsbus.ASK_CARD_TEXT_MAX
    assert "characters long" in server._card_too_long("Run it?", "", "", decision, "", [])
