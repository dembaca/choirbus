"""RT-6.13 step 2: no preview of a permission prompt holds the event loop (#1380), and what the faster code says of
paths and sizes is what the slower one said."""
from __future__ import annotations

import json
import time
from typing import Any

import pytest

from choirbus import permission


def _took(preview: str) -> float:
    start = time.monotonic()
    assert permission.prompt({"request_id": "abcde", "tool_name": "mcp__x__y", "description": "d", "input_preview": preview})
    return time.monotonic() - start


def test_no_preview_takes_long_to_show() -> None:
    """Objects in one another under a key that names a path took twice as long with each level, blanks and escaped
    quotes the square of their number; the DM is written in the event loop, where no time limit reaches."""
    nested: dict[str, Any] = {"x": 1}
    for _ in range(200):
        nested = {"path": nested}
    for preview in (json.dumps(nested), " " * 60000, json.dumps({"path": "a", "b": " " * 60000}), '\\"' * 30000):
        assert _took(preview) < 0.5, preview[:12]


@pytest.mark.parametrize("start", ['{"password": "hunter"', '{"file_path": ".env", "x": "hunter"', '{"path": "a", "content": "hunter"'])
@pytest.mark.parametrize("filling", [" " * 12000, "\n" * 13000])
def test_a_long_preview_that_is_no_json_never_shows(start: str, filling: str) -> None:
    """No key is looked for in it, and its size leaves out the blanks around the mark: it is not short for that."""
    text = f"{start}{filling} ⋯ 5 code points elided ⋯"
    shown = permission.preview("mcp__x__y", text, False)
    assert shown.startswith("‹input not shown: ") and "hunter" not in shown
    assert "hunter" not in permission.prompt({"request_id": "abcde", "tool_name": "mcp__x__y", "input_preview": text})


@pytest.mark.parametrize("value, is_path", [
    ({}, True), ({"x": 1}, True), ({"x": "b c"}, True), ({"path": "a"}, False), ({"x": {"path": "a"}}, False), ({"x": "/a"}, False),
    ({"path": {"x": 1}}, False), ({"path": {"path": {"x": 1}}}, False), ({"path": 5}, False), ({"files": 5}, True), ({"path": ["b"]}, False),
    ({"path": [5]}, False), ({"path": None}, True)])
def test_an_object_under_a_path_is_in_doubt_only_when_it_names_none(value: Any, is_path: bool) -> None:
    assert permission._is_path(permission._Node("path", value)) is is_path


def test_the_size_of_a_value_leaves_out_the_blanks_around_the_marks() -> None:
    mark = "⋯ 10 code points elided ⋯"
    for text, size in (("a  b", 4), (f"ab  {mark}\n cd", 14), (f" a {mark} b {mark} c ", 25), (mark, 10), (f"{mark}{mark}", 20)):
        assert permission._chars(text) == size, text
