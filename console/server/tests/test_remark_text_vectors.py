"""The text of a person's remark, cleaned as both sides of the console clean it (RT-6.43
step 14, RT-6.11 step 14, ADR-031 point 7): tests/vectors/remark-text.json, which the page reads too
(console/web/src/ui/remarkTextVectors.test.ts). The server cleans a remark's text in `remarks.clean`
(over `natsbus._CARD_CONTROL`) and the page in `cleanRemark` before it sends it: one row is a row
both sides pass, so a rule that drifts on one side alone is seen. The limit the page counts against
(`REMARK_MAX_BYTES`) is the server's own (`natsbus.REMARK_TEXT_MAX`), and the rows at it and past it
say so.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from choirbus import natsbus

from console_server import remarks

ROOT = Path(__file__).resolve().parents[3]
VECTORS = json.loads((ROOT / "tests" / "vectors" / "remark-text.json").read_text(encoding="utf-8"))
ROWS = VECTORS["rows"]


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r["name"])
def test_a_text_is_cleaned_and_counted_as_the_vectors_say(row: dict[str, Any]) -> None:
    """The page's cleanRemark gives this text for the input, the server's clean agrees, and its size
    in bytes of UTF-8 is the one the row states."""
    text = remarks.clean(row["input"])
    assert text == row["text"]
    assert len(text.encode("utf-8")) == row["bytes"]
    # the page sends its cleaned text and the server cleans it again: a second cleaning is a no-op,
    # so the bytes the page counted are the bytes that go out
    assert remarks.clean(text) == text


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r["name"])
def test_the_size_limit_is_the_one_the_rows_pin(row: dict[str, Any]) -> None:
    """REMARK_TEXT_MAX against the rows on both sides of it: the page's REMARK_MAX_BYTES is this one
    number, so a text the page lets out is one the server takes."""
    assert (row["bytes"] <= natsbus.REMARK_TEXT_MAX) is row["fits"]
