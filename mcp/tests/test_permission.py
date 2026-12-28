"""RT-6.13: Claude Code permission prompts relayed to the responsible human."""

import asyncio
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

import anyio
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.shared.memory import create_client_server_memory_streams
from mcp.shared.message import SessionMessage
from mcp_types import JSONRPCNotification, JSONRPCRequest
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS

from choirbus.mmjson import post_of
from choirbus.model import Me
from choirbus import channel, permission, requests, promptrelay, server


BOT = "b" * 26
HUMAN = "h" * 26
OTHER = "o" * 26
PROMPT = "p" * 26
DM = "d" * 26
REQUEST = {"request_id": "abcde", "tool_name": "Bash",
           "description": "Comment on PROJ-1", "input_preview": '{"command": "jira comment PROJ-1"}'}


@pytest.mark.parametrize("message,verdict", [
    ("yes abcde", ("allow", "abcde")),
    ("  Y ABCDE ", ("allow", "abcde")),
    ("no abcde", ("deny", "abcde")),
    ("n abcde", ("deny", "abcde")),
    ("yes", None),
    ("yes abcdl", None),  # never an l in Claude Code's ids
    ("approve it", None),
    ("> yes abcde", None),  # a quote is not the human's own answer
    ("yes abcde please", None),
])
def test_reply_format(message, verdict):
    assert permission.parse(message) == verdict


def test_what_is_not_ascii_in_a_tool_name_is_written_as_its_escape():
    text = permission.prompt(REQUEST | {"tool_name": "Ba\u3164s\u115fh\u00e9"})
    assert "**Permission for `Ba\\u3164s\\u115fh\\u00e9`?**" in text.splitlines()[0]
    assert "Command:" not in text  # not the Bash form: it is another tool


@pytest.mark.parametrize("name", ["Bash\u3164", "Wr\u3164ite"])
def test_file_content_stays_hidden_under_a_name_that_filters_to_another(name):
    preview = json.dumps({"file_path": "/x/.netrc", "content": "machine host password s3cret"})
    text = permission.prompt(REQUEST | {"tool_name": name, "input_preview": preview})
    assert "s3cret" not in text and "chars" in text


def test_prompt_shows_untrusted_text_as_code():
    """RT-6.13 step 2: description and preview come from the model's tool call;
    no backtick run inside them can close the block."""
    text = permission.prompt(REQUEST | {"tool_name": "Bash**`x", "input_preview": "a ```` b"})
    assert "`Bash**`x`" not in text and "`Bash\\u002a\\u002a\\u0060x`" in text
    assert "`````\na ```` b\n`````" in text  # not JSON: the call's text in a block, as before
    assert "yes abcde" in text and "no abcde" in text
    long = permission.prompt(REQUEST | {"input_preview": "x" * 20000})
    assert len(long) < 13000 and "⋯ cut" in long


def _sent(text):
    """The request that carries the text, as the bridge reads it: the longest home, person and name."""
    payload = {"op": "prompt", "channel": "c" * 64, "id": "abcde", "to": "t" * 128, "name": "n" * 64, "text": text}
    return json.loads(requests._body("0" * 16, "permission", payload))["payload"]["text"]


@pytest.mark.parametrize("sign", ["x", "ä", "漢", "😀"])
def test_a_long_prompt_outside_ascii_goes_out_whole(sign):
    """RT-6.13 step 2: with escapes 12000 such characters were 72 KB, over the bridge's 64 KiB, and no DM went out."""
    text = permission.prompt(REQUEST | {"input_preview": sign * permission.PREVIEW_CHARS})
    assert sign * permission.PREVIEW_CHARS in text and "⋯ cut" not in text
    assert _sent(text) == text


@pytest.mark.parametrize("what", [
    {"input_preview": "\x01" * 12000}, {"input_preview": "`" * 12000}, {"input_preview": '"' * 40000},
    {"description": "d" * 20000}, {"description": "😀" * 9000, "input_preview": "😀" * 12000},
    {"description": "\x01" * 16000, "input_preview": "\x01" * 12000}, {"tool_name": "t" * 20000},
    {"description": "`" * 9000, "input_preview": "`" * 9000, "tool_name": "T" * 9000}])
def test_a_prompt_the_bridge_would_refuse_goes_out_cut_and_says_so(what):
    text = permission.prompt(REQUEST | what)
    assert len(text) <= 16000 and _sent(text) == text
    for part in what.values():
        assert part in text or "⋯ cut" in text
    assert text.count("⋯ cut") >= 1 and "`abcde`" in text.splitlines()[0]
    assert text.endswith("the first answer wins.") and len(text) > 5000  # as much as fits


def test_a_cut_part_never_looks_whole():
    """Each part that is cut says so itself, the one that is not does not."""
    text = permission.prompt(REQUEST | {"description": "d" * 20000})
    head, description = text.split("```\n")[0], text.split("```")[1]
    assert "cut" not in head and "`jira comment PROJ-1`" in head and description.endswith("⋯ cut\n")


def test_half_of_a_surrogate_pair_does_not_lose_the_prompt():
    """UTF-8 has no form for one: it is written as its escape, as every unseen character is."""
    text = permission.prompt(REQUEST | {"description": "a\ud800b\udc00", "input_preview": "\ud83d\ude00\ud83d"})
    got = _sent(text)
    assert "a\\ud800b\\udc00" in got and "\\ud83d\\ude00\\ud83d" in got and "`abcde`" in got


@pytest.mark.parametrize("sign,shown", [
    ("\x01", "\\u0001"), ("\r", "\\u000d"), ("\x7f", "\\u007f"), ("\x85", "\\u0085"), ("\u202e", "\\u202e"),
    ("\u2066", "\\u2066"), ("\u200b", "\\u200b"), ("\u200d", "\\u200d"), ("\ufeff", "\\ufeff"), ("\u2028", "\\u2028"),
    ("\u2029", "\\u2029"), ("\ue000", "\\ue000"), ("\u0378", "\\u0378"), ("\U000e0041", "\\udb40\\udc41"),
    ("\ufe00", "\\ufe00"), ("\ufe0f", "\\ufe0f"), ("\U000e0100", "\\udb40\\udd00"), ("\U000e01ef", "\\udb40\\uddef"),
    ("\u034f", "\\u034f"), ("\u180e", "\\u180e"), ("\u180f", "\\u180f"), ("\u115f", "\\u115f"), ("\u3164", "\\u3164"),
    ("\uffa0", "\\uffa0"), ("\ufff0", "\\ufff0"), ("\U000e0fff", "\\udb43\\udfff"), ("\u2424", "\\u2424"),
    ("\u2800", "\\u2800"), ("\ufffc", "\\ufffc")])
def test_an_unseen_character_is_written_as_its_escape(sign, shown):
    """RT-6.13 step 2 (#1804): invisible and bidi characters, in the description and in the call."""
    for preview in (json.dumps({"q": f"c{sign}d"}, ensure_ascii=False), f"e{sign}f"):
        text = permission.prompt(REQUEST | {"tool_name": "WebFetch", "description": f"a{sign}b",
                                            "input_preview": preview}, how=False)
        assert f"a{shown}b" in text and sign not in text.replace("\n", "")
        assert shown in text.split("```")[3] or sign == "\r"  # dumped as \r already


def test_the_hosts_list_holds_the_bridges():
    go = (Path(__file__).resolve().parents[2] / "services/bridge/internal/linkguard/odd.go").read_text()
    held = re.search(r"var hidden = regexp\.MustCompile\(`\[(.*)\]`\)", go)[1]
    spans = re.findall(r"\\x\{([0-9a-f]+)\}(?:-\\x\{([0-9a-f]+)\})?", held)
    bridges = {n for low, high in spans for n in range(int(low, 16), int(high or low, 16) + 1)}
    odd = re.compile(f"[{permission._ODD}]")
    assert bridges == {n for n in range(sys.maxunicode + 1) if odd.match(chr(n))}


def test_line_breaks_tabs_and_visible_characters_stay():
    words = "a\n\tb ä 漢 😀 \u00a0 \u0301"
    text = permission.prompt(REQUEST | {"tool_name": "WebFetch", "description": words, "input_preview": words})
    assert text.count(words) == 2


@pytest.mark.parametrize("kind", requests.KINDS)
def test_a_request_of_every_kind_is_the_same_json_as_before(kind):
    payload = {"text": "ä漢😀\u2028\x00\x7f\"\\", "n": [1, None, True]}
    body = requests._body("0" * 16, kind, payload)
    assert json.loads(body) == {"v": 1, "request": "0" * 16, "kind": kind, "payload": payload}
    assert "ä漢😀".encode() in body and b"\\u00e4" not in body


def test_on_a_pinned_host_the_prompt_invites_a_no_and_no_yes():
    """RT-6.13 steps 2 and 10: a yes there approves nothing (ADR-022 point 5), a no refuses."""
    text = permission.prompt(REQUEST, pinned=True)
    assert "`no abcde`" in text and "👎" in text and "terminal" in text
    assert "yes abcde" not in text and "👍" not in text
    plain = permission.prompt(REQUEST)
    assert plain.endswith("Reply `yes abcde` or `no abcde`, or 👍 / 👎 on this post. "
                          "The terminal can answer too; the first answer wins.")
    assert plain.splitlines()[:-1] == text.splitlines()[:-1]


def _shown(tool, args):
    return json.loads(permission.preview(tool, json.dumps(args)))


def test_bash_command_goes_in_full():
    """RT-6.13 step 2: no decision without the command, however long; Claude
    Code's masking of secrets stays as it came."""
    cmd = "curl -H 'Authorization: [REDACTED]' https://x.example/" + "a/" * 400
    assert _shown("Bash", {"command": cmd, "description": "fetch"}) == {
        "command": cmd, "description": "fetch"}
    assert permission.preview("Bash", "ls -la") == "ls -la"  # not JSON: as it came


def test_file_content_stays_in_the_terminal():
    """RT-6.13 step 2: tools that carry file content show the path and sizes,
    never the content, however short."""
    assert _shown("Write", {"file_path": "/r/a.py", "content": "API=1\nB=2\n"}) == {
        "file_path": "/r/a.py", "content": "‹10 chars, 2 lines›"}
    assert _shown("Edit", {"file_path": "/r/a.py", "old_string": "x", "replace_all": True,
                           "new_string": "ab ⋯ 4000 code points elided ⋯ cd"}) == {
        "file_path": "/r/a.py", "old_string": "‹1 chars›", "replace_all": True,
        "new_string": "‹4004 chars›"}
    assert _shown("MultiEdit", {"file_path": "/r/a.py", "edits": [
        {"old_string": "a", "new_string": "bb"}]})["edits"] == [
        {"old_string": "‹1 chars›", "new_string": "‹2 chars›"}]
    assert _shown("NotebookEdit", {"notebook_path": "/n.ipynb", "cell_type": "code",
                                   "new_source": "x = 1"}) == {
        "notebook_path": "/n.ipynb", "cell_type": "code", "new_source": "‹5 chars›"}


def test_other_tools_show_short_values_and_size_long_ones():
    """RT-6.13 step 2: an MCP tool's short arguments are what the human decides
    on; a long or multi-line string may be a file's content."""
    assert _shown("mcp__jira__comment", {"issue": "PROJ-1", "body": "Done.",
                                         "text": "x" * 201, "note": "a\nb"}) == {
        "issue": "PROJ-1", "body": "Done.", "text": "‹201 chars›", "note": "‹3 chars, 2 lines›"}


def test_a_preview_cut_inside_its_structure_shows_no_content():
    """RT-6.13 step 2: Claude Code cuts each top-level field, so an array can
    arrive unparseable: only Bash shows it then, or a short one."""
    cut = '{"file_path": "/r/a.py", "edits": [{"old_string": "k ⋯ 9000 code points elided ⋯'
    shown = permission.preview("MultiEdit", cut)
    assert shown.startswith("file_path: /r/a.py ‹input not shown:") and "old_string" not in shown
    assert "‹input not shown" in permission.preview("mcp__x__y", '{"a": [1, ⋯ 900 code points elided ⋯')
    assert permission.preview("mcp__x__y", "short, not JSON") == "short, not JSON"


# --- file content of any other tool, and files that usually hold credentials (#1393) -------

FILE = "a.txt"  # a path that holds no credentials
LINES = [f"line {n} " + "x" * 40 for n in range(20)]


@pytest.mark.parametrize("args, shown", [
    ({"path": "a.env", "lines": ["A=1", "B=hunter2"]}, {"path": "a.env", "lines": "‹2 items, 12 chars›"}),
    ({"path": "a.env", "content": "A=hunter2"}, {"path": "a.env", "content": "‹9 chars›"}),
    ({"path": FILE, "k" * 201: "v"}, {"path": FILE, "‹201 chars›": "v"}),
])
def test_the_three_cases_of_the_issue(args, shown):
    """RT-6.13 step 2: an array's lines, a short content and a long key."""
    assert _shown("mcp__fs__write", args) == shown


@pytest.mark.parametrize("args", [
    {"issue": "PROJ-1", "body": "Done.", "labels": ["a", "b"], "notify": True, "n": 3, "parent": None},
    {"channel": "dev", "message": "/deploy now? It is $5 [really]"},
    {"issue": "PROJ-1", "body": "/assign me"},  # a slash command under a content key is no path
    {"url": "https://x.example/a", "prompt": "what does it say?"},
    {"paths": [f"/r/src/module{n}/file{n}.py" for n in range(20)]},  # paths alone, however many
    {"path": "/r", "pattern": "x.y", "limit": 5},
])
def test_a_call_without_file_content_is_shown_whole(args):
    """RT-6.13 step 2: an issue comment or a message looks as before."""
    assert _shown("mcp__x__y", args) == args


def test_the_checks_answer_for_other_callers():
    """The two checks alone, as a caller other than the DM asks them."""
    comment, note = {"issue": "PROJ-1", "body": "Done."}, {"path": FILE, "body": "Done."}
    assert not permission.file_content("mcp__x__y", comment) and permission.file_content("mcp__x__y", note)
    assert permission.file_content("Write", {}) and not permission.file_content("Bash", note)
    assert not permission.credential_call("mcp__x__y", note)
    assert permission.credential_call("mcp__x__y", {"path": ".env"}) and permission.credential_call("Write", {})


def test_a_long_comment_without_a_path_leaves_the_rest_readable():
    """Also one whose line secret_scan cannot judge (over 4096 bytes of UTF-8)."""
    for body in ("x" * 201, "語" * 1500):
        assert _shown("mcp__x__y", {"issue": "PROJ-1", "body": body, "labels": ["a"]}) == {
            "issue": "PROJ-1", "body": f"‹{len(body)} chars›", "labels": ["a"]}


@pytest.mark.parametrize("key", ["file_path", "path", "filePath", "outputFile", "FILENAME", "file_name",
                                 "workdir", "directory", "folder", "source", "destination", "dest", "Target"])
def test_a_key_that_names_a_path(key):
    assert _shown("mcp__x__y", {key: "notes", "body": "x"}) == {key: "notes", "body": "‹1 chars›"}


@pytest.mark.parametrize("value", ["/r/a", "~/a", "./a", "../a", "file:///r/a", "C:\\a", "d:/a"])
def test_a_value_that_looks_like_a_path(value):
    assert _shown("mcp__x__y", {"where": value, "body": "x"}) == {"where": value, "body": "‹1 chars›"}


@pytest.mark.parametrize("key", ["content", "old_string", "new_string", "new_source", "text", "body", "data",
                                 "new_text", "old_text", "new_str", "old_str", "lines", "insert",
                                 "replacement", "newText", "oldStr", "new-string", "Content", "patch", "diff", "file_text", "contents"])
def test_a_key_that_names_content(key):
    assert _shown("mcp__x__y", {"path": FILE, key: "x = 1"}) == {"path": FILE, key: "‹5 chars›"}


@pytest.mark.parametrize("key", ["patch", "diff"])
def test_a_patch_is_file_content_without_a_path(key):
    assert _shown("mcp__x__y", {key: "-a +b"}) == {key: "‹5 chars›"}
    assert _shown("mcp__x__y", {key: 3, "minor": 1}) == {key: 3, "minor": 1}  # a version's


def test_nested_objects_and_arrays():
    """RT-6.13 step 2: a path and content in different branches, an array added up."""
    assert _shown("mcp__x__y", {"where": {"filename": FILE}, "ops": [
        {"op": "add", "edits": [{"oldText": "a", "newText": "bb", "note": "c", "all": True}]}]}) == {
        "where": {"filename": FILE}, "ops": [
            {"op": "add", "edits": [{"oldText": "‹1 chars›", "newText": "‹2 chars›", "note": "‹1 chars›",
                                     "all": True}]}]}
    size = sum(map(len, LINES))
    assert _shown("mcp__x__y", {"path": FILE, "rows": LINES}) == {
        "path": FILE, "rows": f"‹20 items, {size} chars›"}
    assert _shown("mcp__x__y", {"path": FILE, "rows": [LINES[:10], LINES[10:]]})["rows"] == [
        f"‹10 items, {sum(map(len, part))} chars›" for part in (LINES[:10], LINES[10:])]
    assert _shown("mcp__x__y", {"path": FILE, "rows": [{"t": line} for line in LINES]})["rows"] == [
        {"t": f"‹{len(line)} chars›"} for line in LINES]
    assert _shown("mcp__x__y", {"path": FILE, "bytes": [65] * 150})["bytes"] == "‹150 items, 300 chars›"
    comments = ["// " + line for line in LINES]  # lines that start like a path
    assert "line 1" not in json.dumps(_shown("mcp__x__y", {"path": FILE, "rows": comments}))


def test_long_keys_of_one_size_stay_apart():
    shown = _shown("mcp__x__y", {"path": FILE, "a" * 201: 1, "b" * 201: 2, "c" * 200: 3})
    assert shown == {"path": FILE, "‹201 chars›": 1, "‹201 chars›+": 2, "c" * 200: 3}


CREDENTIAL_FILES = [
    ".env", ".env.local", "prod.env", ".envrc", ".netrc", ".npmrc", ".pypirc", ".pgpass", ".my.cnf",
    ".git-credentials", ".htpasswd", "credentials.json", "secret.yml", "kubeconfig", "prod.tfvars",
    "terraform.tfstate.backup", "id_rsa", "id_ecdsa_sk", "id_ed25519.pub", "tls.pem", "tls.key", "a.p12", "a.pfx",
    "a.jks", "a.keystore", "a.kdbx", "a.gpg", "a.asc", "a.creds", "a.nk", "a.seed", ".ssh/config",
    ".gnupg/x", ".aws/config", ".azure/x", ".kube/config", ".docker/config.json", ".config/gcloud/x",
    ".config/gh/hosts.yml", "secrets/a.txt"]


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(ws))
    return ws


def test_every_listed_name_and_folder_has_a_case():
    from fnmatch import fnmatchcase
    for name in permission.CREDENTIAL_NAMES:
        assert any(fnmatchcase(f, name) for f in CREDENTIAL_FILES), name
    for folder in permission.CREDENTIAL_FOLDERS:
        assert any(f.startswith(folder + "/") for f in CREDENTIAL_FILES), folder


@pytest.mark.parametrize("name", CREDENTIAL_FILES)
def test_a_file_that_usually_holds_credentials(name, workspace):
    """RT-6.13 step 2: by name or folder, in any case, as written and through a link."""
    for path in (name, f"/r/{name}", name.upper(), "C:\\r\\" + name.replace("/", "\\"), f"file:///r/{name}"):
        assert permission.credential_path(path), path
    target = workspace.parent / "elsewhere" / name
    target.parent.mkdir(parents=True)
    target.write_text("x")
    (workspace / "plain.txt").symlink_to(target)
    for path in ("plain.txt", "./plain.txt", str(workspace / "plain.txt")):
        assert permission.credential_path(path), path
    assert _shown("mcp__x__y", {"path": "plain.txt", "key": "PW", "value": "hunter2", "line": 4711,
                                "append": True, "tags": ["a", "b"], "opt": None}) == {
        "path": "plain.txt", "key": "‹2 chars›", "value": "‹7 chars›", "line": "‹4 chars›",
        "append": True, "tags": "‹2 items, 2 chars›", "opt": None}


def test_a_link_to_a_credential_folder_and_the_bus_own_state(workspace):
    (workspace.parent / ".ssh").mkdir()
    (workspace / "dir").symlink_to(workspace.parent / ".ssh")
    assert permission.credential_path("dir/new-file")
    own = permission.session_file.state_dir()
    assert permission.credential_path(str(own / "login" / "x")) and permission.credential_path(str(own))
    assert not permission.credential_path(f"{own}-docs/x")


@pytest.mark.parametrize("path", [None, 5, {"a": "b"}, "$HOME/x", "${X}/a", "%APPDATA%/a", "src/*.py", "a?.txt",
                                  "`x`", "/r/a ⋯ 9 code points elided ⋯ b", "/r/[REDACTED]", "a\x00b",
                                  "(value unserializable)", "file:///r/%2Eenv", "file://[x/a"])
def test_a_path_that_cannot_be_read_as_one_is_in_doubt(path):
    assert permission.credential_path(path)


@pytest.mark.parametrize("path", ["", "a.py", "/r/src/environment.py", "~/notes.md", "docs/keys.md",
                                  "file:///r/a%20b.md", ".config/other/x", "monkey", "config.yml", "notes.txt"])
def test_a_path_that_is_no_credential_file(path, workspace):
    """`config.yml` and `notes.txt` may hold a password: on no list, knowingly missed."""
    assert not permission.credential_path(path)


def test_credentials_leave_only_the_paths_and_sizes():
    args = {"uri": "file:///r/.env", "outputFile": "b.txt", "mode": "append", "value": "hunter2"}
    assert _shown("mcp__x__y", args) == {
        "uri": "file:///r/.env", "outputFile": "b.txt", "mode": "‹6 chars›", "value": "‹7 chars›"}
    assert permission.credential_call("mcp__x__y", args)
    assert _shown("mcp__x__y", {"path": ["/My Docs/.env"], "v": "x"}) == {
        "path": ["/My Docs/.env"], "v": "‹1 chars›"}
    # also where the path sits in an array's objects
    assert _shown("mcp__x__y", {"files": [{"uri": "file:///r/.env", "v": "x"}]}) == {
        "files": [{"uri": "file:///r/.env", "v": "‹1 chars›"}]}
    # a path under the wider keys that itself looks like a credential
    assert _shown("mcp__x__y", {"source": "https://u:hunter2@x.example/a"})["source"] == "‹29 chars›"


def test_a_value_that_looks_like_a_credential():
    """RT-6.13 step 2: secret_scan's rules for files. Without a path that value alone is hidden,
    beside any path every value but the paths."""
    for value in ("password: hunter2", "AKIA" + "A" * 16, "Bearer " + "a1" * 10):
        size = f"‹{len(value)} chars›"
        args = {"title": "Login", "repo": "x/y", "issue": 7, "body": value, "labels": ["bug", value]}
        assert _shown("mcp__x__y", args) == args | {"body": size, "labels": ["bug", size]}
        assert permission.credential_call("mcp__x__y", args)
        assert _shown("mcp__x__y", {"path": FILE, "k": "v", "note": value}) == {
            "path": FILE, "k": "‹1 chars›", "note": size}
    commit = "0123456789abcdef0123456789abcdef01234567"  # a long run alone is none
    assert _shown("mcp__x__y", {"commit": commit}) == {"commit": commit}
    # a line too long to judge counts beside a path
    assert _shown("mcp__x__y", {"path": FILE, "x": "語" * 1500, "k": "v"})["k"] == "‹1 chars›"


@pytest.mark.parametrize("key", [
    "password", "passwd", "passphrase", "secret", "token", "api_key", "private_key", "credential",
    "credentials", "db_password", "clientSecret", "APIKey", "X-Api-Key", "smtp.passwd", "ACCESS_TOKEN",
    "page_token"])
def test_a_key_that_names_a_secret(key):
    """RT-6.13 step 2: what lies under it is hidden, with or without a path, for every tool but Bash."""
    assert _shown("mcp__x__y", {"user": "u", key: "x1"}) == {"user": "u", key: "‹2 chars›"}
    assert _shown("mcp__x__y", {"user": "u", key: 4711}) == {"user": "u", key: "‹4 chars›"}
    assert _shown("mcp__x__y", {"path": FILE, "user": "u", key: "x1"}) == {
        "path": FILE, "user": "u", key: "‹2 chars›"}
    assert _shown("Write", {"file_path": FILE, key: "x1"}) == {"file_path": FILE, key: "‹2 chars›"}
    assert _shown("Bash", {"command": "ls", key: "x1"}) == {"command": "ls", key: "x1"}
    assert permission.credential_call("mcp__x__y", {key: 4711})
    assert not permission.credential_call("Bash", {"command": "ls", key: "x1"})


def test_a_key_that_only_holds_a_secrets_word():
    args = {"max_tokens": 100, "token_count": 3, "secret_name": "db", "key": "PROJ-1", "monkey": "x",
            "password_hint": "h", "public_key": "k", "api_keys": 2}
    assert _shown("mcp__x__y", args) == args
    assert not permission.credential_call("mcp__x__y", args)


def test_every_leaf_under_a_secret_key_is_hidden():
    """RT-6.13 step 2: an object keeps its keys, an array of plain values is one size, a path
    there is hidden too; true, false and null stay."""
    assert _shown("mcp__x__y", {"credentials": {
        "user": "u", "path": "/r/a", "pin": 12, "on": True, "none": None, "codes": ["a", "bc"],
        "more": [{"v": "abc"}, ["d"]]}, "token": ["/a", "/b"], "secret": True, "password": None}) == {
        "credentials": {"user": "‹1 chars›", "path": "‹4 chars›", "pin": "‹2 chars›", "on": True, "none": None,
                        "codes": "‹2 items, 3 chars›", "more": [{"v": "‹3 chars›"}, "‹1 items, 1 chars›"]},
        "token": "‹2 items, 4 chars›", "secret": True, "password": None}
    assert not permission.credential_call("mcp__x__y", {"secret": True, "password": None})


def test_paths_in_arrays_and_objects():
    """RT-6.13 step 2: `files` and `paths` name paths, `profile` does not; an object is judged by its
    own keys, a count is no path."""
    assert _shown("mcp__x__y", {"files": ["src/a.py"], "content": "A=1"})["content"] == "‹3 chars›"
    names = [f"src/module{n}/file{n}.py" for n in range(20)]
    assert _shown("mcp__x__y", {"files": names}) == {"files": names}
    assert _shown("mcp__x__y", {"paths": ["a.txt", ".env"], "v": "x"})["v"] == "‹1 chars›"
    assert _shown("mcp__x__y", {"files": [{"path": "a.md", "content": "x"}], "message": "docs"}) == {
        "files": [{"path": "a.md", "content": "‹1 chars›"}], "message": "docs"}
    for args in ({"profile": "dev", "body": "Done."}, {"awsProfiles": ["dev"], "body": "Done."},
                 {"max_files": 10, "include_files": True, "query": "x"}):
        assert _shown("mcp__x__y", args) == args
    for odd in (5, {"a.md": "x"}):  # no string where one path is expected: in doubt
        assert _shown("mcp__x__y", {"file": odd, "v": "x"})["v"] == "‹1 chars›"


def test_the_file_tools_are_at_least_as_strict():
    """RT-6.13 step 2: the path whole; short fields as sizes beside credentials or without a path."""
    assert _shown("NotebookEdit", {"notebook_path": "/r/a.ipynb", "cell_type": "code", "new_source": "x"}) == {
        "notebook_path": "/r/a.ipynb", "cell_type": "code", "new_source": "‹1 chars›"}
    path = "/r/" + "a" * 300 + "/.env"
    assert _shown("Write", {"file_path": path, "content": "A=1", "mode": "x"}) == {
        "file_path": path, "content": "‹3 chars›", "mode": "‹1 chars›"}
    assert _shown("Write", {"content": "A=1", "mode": "x"}) == {"content": "‹3 chars›", "mode": "‹1 chars›"}


@pytest.mark.parametrize("args", [
    {"note": "ideas/plan.md", "content": "A=1"},        # a path under an unknown key, not like one
    {"attachments": ["src/a.py"], "content": "A=1"},    # so too in an array
    {"title": "Plan", "content": "A=1"},                # a tool that names no path
    {"path": FILE, "payload": "A=1"},                   # short, under a key that names no content
    {"path": FILE, "rows": ["A=1", "B=2"]},             # so too an array that is short in all
    {"path": FILE, "vars": {f"K{n}": "v" * 20 for n in range(20)}},  # an object is not added up
    {"apikey": "hunter2", "pin": 4711},                 # a secret under a key on no list
    {"name": "API_TOKEN", "value": "hunter2"},          # a key and its value in two fields
    {"path": ".env", "value": "/hunter2"},              # a value that starts like a path passes for one
])
def test_what_the_check_knowingly_misses(args):
    """RT-6.13 step 2 names these: shown whole."""
    assert _shown("mcp__x__y", args) == args


# --- the look at the file system has a deadline (#1393) ------------------------------------

@pytest.fixture
def hung(monkeypatch):
    """A resolver that hangs, as on a dead network mount, until the test ends; its calls."""
    release, calls = threading.Event(), []
    monkeypatch.setattr(permission, "_checks", threading.BoundedSemaphore(permission.CHECKS_MAX))

    def resolver(path):
        calls.append(path)
        release.wait(30)
        return path

    monkeypatch.setattr(permission, "_resolved", resolver)
    monkeypatch.setattr(permission, "CHECK_SEC", 0.2)
    yield calls
    release.set()
    for thread in threading.enumerate():
        if thread.name == "permission-check":
            thread.join(5)


def _params(**args):
    return REQUEST | {"tool_name": "mcp__fs__write", "input_preview": json.dumps(args)}


@pytest.mark.anyio
async def test_a_path_that_hangs_counts_as_a_credential_file_and_the_loop_stays_free(hung):
    """RT-6.13 step 2: the DM goes out with sizes after the deadline; other work goes on."""
    params, ticks = _params(path="/mnt/dead/a.txt", mode="add"), 0

    async def tick():
        nonlocal ticks
        while True:
            await anyio.sleep(0.01)
            ticks += 1

    async with anyio.create_task_group() as group:
        group.start_soon(tick)
        with anyio.fail_after(5):
            hidden = await permission.credential_prompt(params)
        group.cancel_scope.cancel()
    assert hidden and ticks >= 5 and hung == ["/mnt/dead/a.txt"]
    text = permission.prompt(params, credential=hidden)
    assert "/mnt/dead/a.txt" in text and "‹3 chars›" in text and hung == ["/mnt/dead/a.txt"]


@pytest.mark.anyio
async def test_hung_checks_do_not_pile_up(hung):
    """At most CHECKS_MAX threads; a call with no path, a Bash call and a listed name need none."""
    for _ in range(permission.CHECKS_MAX + 3):
        assert await permission.credential_prompt(_params(path="/mnt/dead/a.txt"))
    assert len(hung) == permission.CHECKS_MAX
    assert sum(t.name == "permission-check" for t in threading.enumerate()) == permission.CHECKS_MAX
    assert not await permission.credential_prompt(_params(issue="PROJ-1", body="Done."))
    assert not await permission.credential_prompt(REQUEST | {"input_preview": '{"path": "/mnt/dead/a"}'})


@pytest.mark.anyio
async def test_a_check_gives_its_place_back(monkeypatch):
    def fails():
        raise ValueError("x")

    for _ in range(permission.CHECKS_MAX + 2):
        assert not await permission.credential_prompt(_params(path=FILE))
        assert await permission.in_time(fails)  # in doubt yes


def test_a_hung_check_holds_up_no_exit():
    """The loop and the process end while the thread still hangs."""
    code = ("import asyncio, time; from choirbus import permission as p; p.CHECK_SEC = 0.1; "
            "p._resolved = lambda path: time.sleep(60); "
            "print(asyncio.run(p.credential_prompt({'tool_name': 'x', 'input_preview': '{\"path\": \"/a\"}'})))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0 and done.stdout == "True\n"


def test_bash_is_never_judged():
    """RT-6.13 step 2: the command whole, also for a credential file; the rest as before."""
    args = {"command": "echo KEY=hunter2 > .env; cat ~/.ssh/id_rsa # password: x\n", "path": ".env",
            "description": "write", "content": "short", "k" * 201: 5}
    assert _shown("Bash", args) == args
    assert _shown("Bash", {"command": "ls", "description": "x" * 201})["description"] == "‹201 chars›"


def test_a_short_preview_that_does_not_parse_shows_no_file_content():
    """RT-6.13 step 2: Claude Code before 2.1.211 cuts the preview at 200 characters."""
    for cut in ('{"filename": "a.txt", "content": "A=hunter2', '{"filename": "a.txt", "lines": ["A=hunter2',
                '{"filename": "a.txt", "x": "password: hunter2'):
        assert permission.preview("mcp__x__y", cut) == f"filename: a.txt ‹input not shown: {len(cut)} chars›"
    env = '{"path": ".env", "value": "hunter2'
    assert permission.preview("mcp__x__y", env) == f"path: .env ‹input not shown: {len(env)} chars›"
    for cut in ('{"user": "u", "api_key": "hunt', '{"user": "u", "pageToken": 47', '{"credentials": {"user": "u'):
        assert permission.preview("mcp__x__y", cut) == f"‹input not shown: {len(cut)} chars›"
    hidden = '{"credentials": {"path": "/r/a", "x": "'
    assert "/r/a" in permission.preview("mcp__x__y", hidden)  # the text does not show what lies in what
    comment = '{"issue": "PROJ-1", "body": "It is do'
    assert permission.preview("mcp__x__y", comment) == comment


def test_relay_only_with_someone_to_answer(monkeypatch):
    """RT-6.13 step 1: on by default — off only without a trusted human."""
    for v in ("CB_MM_TRUSTED_HUMAN_USER_IDS", "CB_TRUSTED_HUMANS", "CB_MM_OWNER_USER_ID", "CB_OWNER"):
        monkeypatch.delenv(v, raising=False)
    assert not permission.relayed()
    monkeypatch.setenv("CB_TRUSTED_HUMANS", "dembaca")
    assert permission.relayed()


async def _send(stream, msg):
    await stream.send(SessionMessage(message=msg))


async def _recv(stream):
    with anyio.fail_after(5):
        while True:
            item = await stream.receive()
            if isinstance(item, SessionMessage):
                return item.message.model_dump(by_alias=True, exclude_none=True)


@pytest.mark.anyio
async def test_request_reaches_the_server_and_the_verdict_goes_back():
    """RT-6.13 steps 1 and 4 on the wire: the capability is declared, the
    request goes to on_permission, a verdict goes out as its notification."""
    low = MCPServer("t")._lowlevel_server
    opts = low.create_initialization_options(experimental_capabilities={
        channel.CAPABILITY: {}, permission.CAPABILITY: {}})
    pusher = channel.Pusher()
    got = []

    async def on_permission(params):
        got.append(params)

    async with create_client_server_memory_streams() as ((c_read, c_write), (s_read, s_write)):
        async with anyio.create_task_group() as tg:
            async def serve():
                await channel.serve_handshake_only(
                    low, s_read, s_write, lifespan_state={}, init_options=opts, pusher=pusher,
                    on_connected=lambda: asyncio.sleep(3600), on_permission=on_permission)
            tg.start_soon(serve)
            await _send(c_write, JSONRPCRequest(jsonrpc="2.0", id=1, method="initialize", params={
                "protocolVersion": HANDSHAKE_PROTOCOL_VERSIONS[-1], "capabilities": {},
                "clientInfo": {"name": "claude-code", "version": "test"}}))
            init = (await _recv(c_read))["result"]
            assert permission.CAPABILITY in init["capabilities"]["experimental"]
            await _send(c_write, JSONRPCNotification(jsonrpc="2.0", method="notifications/initialized"))
            await _send(c_write, JSONRPCNotification(
                jsonrpc="2.0", method=permission.REQUEST, params=REQUEST))
            with anyio.fail_after(5):
                while not got:
                    await asyncio.sleep(0.01)
            assert got == [REQUEST]
            await pusher.verdict("abcde", "allow")
            sent = await _recv(c_read)
            assert sent["method"] == permission.VERDICT
            assert sent["params"] == {"request_id": "abcde", "behavior": "allow"}
            tg.cancel_scope.cancel()


class _Client:
    def __init__(self, trusted=None):
        self.posted = []
        self.trusted = {HUMAN: "dembaca"} if trusted is None else trusted

    async def get_me(self):
        return Me(id=BOT, username="agent-x")

    async def trusted_humans(self):
        return self.trusted

    async def direct_channel_with(self, user_id):
        return DM if user_id == HUMAN else "nope"

    async def post(self, message, channel_id=None, root_id=None, props=None):
        self.posted.append({"message": message, "channel_id": channel_id, "root_id": root_id})
        return post_of({"id": PROMPT})


class _Conn:
    def __init__(self):
        self.sent = []

    async def notify(self, method, params):
        self.sent.append((method, params))


@pytest.fixture
def relay(monkeypatch):
    monkeypatch.delenv("CB_RESPONSIBLE_HUMAN", raising=False)
    c = _Client()
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(promptrelay, "_relay", permission.Relay())
    pusher = channel.Pusher()
    pusher.connection = _Conn()
    monkeypatch.setattr(promptrelay, "_pusher", pusher)
    return c, pusher.connection


def _item(message, *, kind="dm", trusted=True, **extra):
    item = {"kind": kind, "from_trusted_human": trusted,
            "post": {"id": "r" * 26, "author": "dembaca" if trusted else "agent-y",
                     "message": message}}
    if trusted:
        item["trusted_human"] = "dembaca"
    return item | extra


@pytest.mark.anyio
async def test_no_trusted_responsible_human_keeps_the_terminal(relay, monkeypatch):
    """RT-6.13 error handling: only a trusted human's verdict counts, so a
    responsible human who is not trusted gets nothing."""
    c, _ = relay
    monkeypatch.setenv("CB_RESPONSIBLE_HUMAN", "someone-else")
    await promptrelay._permission_request(REQUEST)
    assert c.posted == [] and promptrelay._relay.pending == {}


@pytest.mark.anyio
async def test_unknown_id(relay):
    """RT-6.13 error handling: in the DM a short reply; in a channel it may be
    another agent's prompt, so it passes on untouched."""
    # RT-6.67 (accepted, #1756, not built): a verdict-shaped text in a DM stays the relay's, never a `dm` event.
    c, conn = relay
    assert await server._push_intercept(_item("yes zzzzz"))
    assert c.posted[-1]["message"] == ("No open permission prompt `zzzzz`: it was answered or closed, "
                                       "or is more than 24 h old.")
    n = len(c.posted)
    assert not await server._push_intercept(_item("yes zzzzz", kind="watched_channel"))
    assert len(c.posted) == n and conn.sent == []


@pytest.mark.anyio
async def test_pusher_hands_intercepted_events_to_nobody():
    """RT-6.13 step 4: an intercepted event neither wakes the agent nor waits for the digest."""
    pusher = channel.Pusher()
    conn = _Conn()
    conn.initialized = anyio.Event()
    conn.initialized.set()
    pusher.connection = conn
    queued = [_item("hello"), _item("yes abcde")]

    async def answer():  # every connection is confirmed by its own check (RT-6.12 step 2)
        while not conn.sent:
            await asyncio.sleep(0.005)
        pusher.confirm(pusher.code)

    async def wait(timeout):
        if queued:
            return [queued.pop()]
        await asyncio.sleep(3600)

    async def intercept(item):
        return item["post"]["message"] == "yes abcde"

    with anyio.move_on_after(0.5):
        async with anyio.create_task_group() as tg:
            tg.start_soon(answer)
            await pusher.run(wait, intercept=intercept, check_after=(0.01,))
    pushed = [p["content"] for _, p in conn.sent if p["meta"]["kind"] != "channel_check"]
    assert pushed == ["hello"] and pusher.held == []


# --- the relay log (RT-6.13 step 6) ------------------------------------------------

SECRET_REQUEST = REQUEST | {
    "description": "DESCRIPTION-TEXT rm the build",
    "input_preview": '{"command": "curl -H TOKEN-IN-COMMAND https://internal.example/PATH-IN-COMMAND"}',
}


@pytest.fixture
def logged(relay, monkeypatch):
    monkeypatch.setattr("choirbus.stats._uid", BOT)  # the log's key (identity.settle sets it)
    return relay


def _lines():
    path = permission.log_path()
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.mark.anyio
async def test_the_log_never_holds_the_description_or_the_input(logged):
    """RT-6.13 step 6: no description, no preview, no command, path or content
    in the log, whichever step wrote the line."""
    await promptrelay._permission_request(SECRET_REQUEST)
    assert await server._push_intercept(_item("yes abcde"))
    await promptrelay._permission_request(SECRET_REQUEST | {"request_id": "fghij", "tool_name": "Write",
                                                       "input_preview": '{"file_path": "/r/.env", "content": "PW=x"}'})
    text = permission.log_path().read_text()
    assert text.count("\n") == 5
    for secret in ("DESCRIPTION-TEXT", "TOKEN-IN-COMMAND", "internal.example", "PATH-IN-COMMAND",
                   "curl", "/r/.env", "PW=x", "jira"):
        assert secret not in text


def test_a_tool_name_cannot_smuggle_text_into_the_log(logged):
    """RT-6.13 step 6: the fields come from Claude Code's request; they are cut
    to a short plain word, never a second line."""
    permission.note("request received", "ab\ncde" + "x" * 50, "Bash\n{\"step\": 1} " + "y" * 200)
    (line,) = _lines()
    assert len(line["id"]) <= 16 and len(line["tool"]) <= 64
    assert "\n" not in json.dumps(line) and line["step"] == "request received"


def test_the_log_keeps_only_its_newest_lines(logged):
    """RT-6.13 step 6: never more than 500 lines; past that the oldest go and
    the newest 400 stay, so a full log is not rewritten by every note."""
    for n in range(permission.LOG_LINES):
        permission.note("request received", f"id{n}", "Bash")
    assert len(_lines()) == permission.LOG_LINES
    permission.note("request received", f"id{permission.LOG_LINES}", "Bash")
    lines = _lines()
    assert len(lines) == permission.LOG_KEEP
    assert lines[0]["id"] == f"id{permission.LOG_LINES - permission.LOG_KEEP + 1}"
    for n in range(permission.LOG_LINES + 1, permission.LOG_LINES + 40):
        permission.note("request received", f"id{n}", "Bash")
    lines = _lines()
    assert len(lines) == permission.LOG_KEEP + 39 and lines[-1]["id"] == f"id{permission.LOG_LINES + 39}"


def test_no_bot_no_log(monkeypatch):
    """RT-6.13 step 6: without a bot id there is no file to name."""
    monkeypatch.setattr("choirbus.stats._uid", "")
    assert permission.log_path() is None
    permission.note("request received", "abcde", "Bash")  # nothing to write, nothing raised
