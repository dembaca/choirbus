"""RT-6.13 step 2, RT-6.43 step 15 (#1680): the form of a permission prompt's direct message. The console's page
reads the tool and the command of an answered prompt back from the record's copy of it (promptRecord.ts), so a change
of the form here needs the page's too: both are held to tests/vectors/permission-dm.json."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from choirbus import permission

VECTORS = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "permission-dm.json").read_text())
CASES = VECTORS["cases"]
HOST = [c for c in CASES if "older" not in c]
OLDER = [c for c in CASES if c.get("older") is True]  # "json": no host writes it any more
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


@pytest.mark.parametrize("command", VECTORS["not_inline"], ids=ascii)
def test_what_neither_side_takes_as_inline_code(command: str) -> None:
    """The page's `inline` is held to the same list: it and `_inline` rest on two Unicode tables."""
    assert not permission._inline(command)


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
    for tool in OTHERS:  # no whole preview for `Bash` here, so it shows as the others do
        for words in ("Sends a word", ""):
            assert _dm(tool, words, how=False).splitlines()[1:5] == ["```", words, "```", "```"]


def _bash(args: Any, description: str = "Say it", **kw: Any) -> str:
    preview = args if isinstance(args, str) else json.dumps(args)
    return _dm("Bash", description, preview, how=False, **kw)


def test_a_bash_command_stands_by_itself_and_the_agents_words_only_in_code() -> None:
    args = {"command": "ls -la", "description": "Say it"}
    assert _bash(args).split("\n")[1:] == ["", "Command:", "", "`ls -la`", "", "Agent intent:", "```", "Say it", "```"]
    assert _bash(args, "").split("\n")[1:] == ["", "Command:", "", "`ls -la`", "", "Other arguments:", "```",
                                               '{"description": "Say it"}', "```"]
    assert _bash({"command": "ls"}, "").split("\n")[1:] == ["", "Command:", "", "`ls`"]


def test_every_other_argument_of_a_command_is_shown() -> None:
    text = _bash({"command": "ls", "dangerouslyDisableSandbox": True, "timeout": 5000, "run_in_background": False})
    assert '{"dangerouslyDisableSandbox": true, "timeout": 5000, "run_in_background": false}' in text


def test_a_long_description_beside_the_command_is_not_repeated() -> None:
    words = "w " * 300
    text = _bash({"command": "ls", "description": words}, words)
    assert "Other arguments:" not in text and words in text


@pytest.mark.parametrize("args", [
    {"q": 1}, {"command": 7}, {"command": ""}, {"command": None}, '{"command": "ls', "ls -la", '["ls"]',
    {"command": "a\x01b"}, {"command": "a\rb"}, {"command": "a\x1b[2K"}, {"command": "a\x7fb"}, {"command": "a\u202eb"},
    {"command": "a\u200bb"}, {"command": "a\u2028b"}, {"command": "a\ue000"}, {"command": "a\ud800"},
    {"command": "a\ufe0fb"}, {"command": "a\U000e0100b"}, {"command": "a\u034fb"}, {"command": "a\u180eb"},
    {"command": "a\u115fb"}, {"command": "a\u3164b"}, {"command": "a\u2424b"}, {"command": "a\u2800b"},
    {"command": "a\ufffcb"}, {"command": "a\tb"}, {"command": "a\u00a0b"}, {"command": "a\u3000b"},
    {"command": "a\u2003b"}])
def test_what_is_no_plain_command_shows_as_json_as_before(args: Any) -> None:
    text = _bash(args)
    assert "Command:" not in text and text.split("\n")[1:4] == ["```", "Say it", "```"]


@pytest.mark.parametrize("command,line", [
    ("a", "`a`"), ("echo `x`", "`` echo `x` ``"), ("`x", "`` `x ``"), ("a ``` b", "````a ``` b````"),
    ("a" + " " * 9 + "b", "`a" + " " * 9 + "b`"), ("ä 漢 😀 | > # <!-- ~~~", "`ä 漢 😀 | > # <!-- ~~~`")])
def test_a_visible_command_is_inline_code(command: str, line: str) -> None:
    assert _bash({"command": command}).split("\n")[4] == line


@pytest.mark.parametrize("command", [
    "a\nb", " a", "a ", "   ", "a" + " " * 10 + "b", "a ``` \n ````"])
def test_any_other_command_is_a_code_block(command: str) -> None:
    assert f"Command:\n\n{permission._fenced(command)}\n" in _bash({"command": command})


def _note(lines: int, longest: int) -> str:
    return f"Block above: {lines} line(s), longest {longest} characters; it can scroll sideways."


@pytest.mark.parametrize("command,note", [
    ("x " * 30 + "y", None), (" " + "x" * 39, None), (" " + "x" * 40, _note(1, 41)), ("ab\nc", _note(2, 2)),
    (" " + "\u6f22" * 20, _note(1, 21))], ids=ascii)
def test_the_approval_shows_whether_the_whole_command_is_in_view(command: str, note: str | None) -> None:
    """RT-6.13 step 2: the approval shows whether the whole command is in view."""
    lines = _bash({"command": command}, "").split("\n")[1:]
    assert [line for line in lines if line.startswith("Block above:")] == ([note] if note else [])
    if note:
        assert lines[-2:] == ["", note]


def test_the_whole_command_in_view_2() -> None:
    lines = _bash({"command": "a\tb; " + "x" * 40}).split("\n")
    assert lines[-1] == _note(1, len(lines[-3])) and lines[-2] == "```"
    assert "Block above:" not in _bash({"command": "a\tb"}) + _dm("mcp__x__y", "", '{"q": "' + "x " * 40 + '"}')


@pytest.mark.parametrize("command,shown", [
    ("a\tb", r'{"command": "a\tb"}'), ("a\u00a0b", r'{"command": "a\u00a0b"}'), ("a\u3000b", r'{"command": "a\u3000b"}'),
    ("a\\t\tb", r'{"command": "a\\t\tb"}'), ("a\\u00a0\u00a0", r'{"command": "a\\u00a0\u00a0"}')], ids=ascii)
def test_the_whole_command_in_view_3(command: str, shown: str) -> None:
    assert _bash({"command": command}, "").split("\n")[5] == shown


def test_a_command_with_a_hash_has_the_hosts_word_on_it() -> None:
    assert f"`a # b`\n\n{permission.HASH_NOTE}\n\nAgent intent:" in _bash({"command": "a # b"})
    assert permission.HASH_NOTE not in _bash({"command": "ab"}, "# words")


@pytest.mark.parametrize("args,words", [
    ({"command": "x" * 40000}, "d"), ({"command": "😀" * 12000}, "😀" * 9000), ({"command": "`" * 12000}, "d"),
    ({"command": "a\n" * 9000}, "d"), ({"command": "ls", "timeout": ["a"] * 9000}, "d"), ({"command": "ls"}, "d" * 20000)])
def test_a_command_prompt_too_long_for_the_dm_says_that_it_is_cut(args: Any, words: str) -> None:
    text = _dm("Bash", words, json.dumps(args, ensure_ascii=False))
    assert permission.CUT in text and len(text) <= 16000 and text.endswith("the first answer wins.")
    assert len(json.dumps(text, ensure_ascii=False).encode()) <= permission.TEXT_BYTES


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
