"""RT-6.36 step 10: the server's bus words are the list the bridge holds its own to
(tests/vectors/bus-words.json, services/bridge/internal/mirror/answercard_test.go), so the
answer card leaves out the same leading words the server writes."""
from __future__ import annotations

import json
from pathlib import Path

from choirbus import a2a, questions

VECTOR = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "bus-words.json").read_text())


def test_the_bus_words_are_the_vectors() -> None:
    assert list(a2a.WORDS) == VECTOR["words"]


def test_the_words_that_use_no_answer_up_are_the_cards() -> None:
    """RT-6.14 step 2: the server's `ANSWER` and the bridge's answer card go by one list."""
    assert questions.WORK == set(VECTOR["work"])
