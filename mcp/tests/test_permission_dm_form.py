"""RT-6.13 step 2, RT-6.43 step 15 (#1680): the form of a permission prompt's direct message. The console's page
reads the tool and the command of an answered prompt back from the record's copy of it (promptRecord.ts), so a change
of the form here needs the page's too: both are held to tests/vectors/permission-dm.json."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from choirbus import permission

CASES = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "permission-dm.json").read_text())["cases"]
HOST = [c for c in CASES if "older" not in c]
OLDER = [c for c in CASES if "older" in c]
SERVERS, OTHERS = ("mcp__x__y", "mcp__x__Bash"), ("Bash", "WebFetch", "Write", "mcp_x", "Mcp__x__y", "xmcp__y")


def _why(case: dict[str, Any]) -> str:
    return str(case["why"])


def _dm(tool: str, description: str, preview: str = '{"q": 1}', **kw: Any) -> str:
    params = {"request_id": "abcde", "tool_name": tool, "description": description, "input_preview": preview}
    return permission.prompt(params, **kw)


@pytest.mark.parametrize("case", HOST, ids=_why)
def test_the_host_writes_the_text_the_page_reads(case: dict[str, Any]) -> None:
    text = permission.prompt(case["params"], pinned=case["pinned"], how=case["how"])
    assert text[:case.get("cut")] == case["text"]


@pytest.mark.parametrize("case", OLDER, ids=_why)
def test_a_host_before_0_133_0_wrote_the_help_text_above_the_call(case: dict[str, Any]) -> None:
    """The one difference: a block more, below the head."""
    head, rest = permission.prompt(case["params"], pinned=case["pinned"], how=case["how"]).split("\n", 1)
    text = "\n".join([head, permission._fenced(case["params"]["description"]), rest])
    assert text[:case.get("cut")] == case["text"]


def test_only_the_help_text_of_an_mcp_servers_tool_is_left_out() -> None:
    for tool in SERVERS:
        assert _dm(tool, "Sends a word") == _dm(tool, "") and "Sends a word" not in _dm(tool, "Sends a word")
        assert _dm(tool, "", how=False).splitlines()[1:] == ["```", '{"q": 1}', "```"]
    for tool in OTHERS:
        for words in ("Sends a word", ""):
            assert _dm(tool, words, how=False).splitlines()[1:5] == ["```", words, "```", "```"]


def test_a_description_among_the_arguments_is_no_help_text() -> None:
    assert '"description": "a new page"' in _dm("mcp__x__y", "help", '{"description": "a new page"}')


def test_a_long_help_text_no_longer_shortens_the_call() -> None:
    call = json.dumps({f"k{i}": "v" * 150 for i in range(70)})
    text = _dm("mcp__x__y", "help " * 9000, call)
    assert call in text and permission.CUT not in text


@pytest.mark.parametrize("call", [
    {f"k{i}": "v" * 150 for i in range(100)}, {"list": ["a"] * 9000}, {"\x01" * 150 + str(i): "\x01" * 150 for i in range(60)}])
def test_a_call_too_long_for_the_dm_says_that_it_is_cut(call: dict[str, Any]) -> None:
    """Without the block above it too: the last words in the call's block, and the line on how to answer stays."""
    text = _dm("mcp__x__y", "help", json.dumps(call))
    assert text.count(permission.CUT) == 1 and f"{permission.CUT}\n```\n" in text
    assert text.endswith("the first answer wins.") and len(text) <= 16000


def test_a_value_shown_as_its_size_and_a_call_not_shown_say_so_too() -> None:
    assert '{"q": "‹6000 chars›"}' in _dm("mcp__x__y", "help", json.dumps({"q": "w " * 3000}))
    assert "‹input not shown: 18007 chars›" in _dm("mcp__x__y", "help", '{"q": "' + "w " * 9000)
