"""RT-6.13, ADR-022's amendment of 2026-12-23 (#1380), points 1, 2, 5 and 13: what a host offers for a permission
prompt. The call written out again and the offers are the vectors of tests/vectors/permission-call.json; every
request made here is held to the contract's own strict reader (test_permission_prompt_vectors.read_prompt)."""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from test_permission_prompt_vectors import CHAINS, VECTORS, read_prompt, read_verdict

from choirbus import approvals, keystore, permission, promptoffer, requests, shellpaths, signedobj, trust
from choirbus.promptoffer import Asked, Offer, Unreadable

CALLS = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "permission-call.json").read_text())
OWNER, NOW = "ann.k", CHAINS["now"]
Obj = dict[str, Any]
BASE = {"op": "prompt", "channel": "projekt-x", "id": "abcde", "to": OWNER, "name": "ann", "text": "🔒 the DM"}


def _pin(**kw: Any) -> trust.Pin:
    key = CHAINS["pins"]["keys"][0]
    return trust.Pin(**({"anchor": OWNER, "name": "ann", "keys": (key,), "until": NOW + 86400, "confirmed": NOW - 86400,
                         "approves": frozenset({key["cred"]})} | kw))


def _state(*pins: trust.Pin, **kw: Any) -> trust.State:
    p = CHAINS["pins"]
    return trust.State(**({"pinned": True, "pins": pins, "rp": p["rp_id"], "origin": p["origin"],
                           "removed": MappingProxyType({})} | kw))


PINNED = Asked(OWNER, OWNER, _state(_pin()), NOW)
UNPINNED = Asked(OWNER, OWNER, trust.UNPINNED, NOW)


def _taken_by_the_contract(body: Obj, sent: Offer) -> None:
    """The contract's reader takes the request as the host means it; the digest is of the texts in it."""
    taken, dropped = read_prompt(json.dumps(body, ensure_ascii=False).encode())
    bad_tool = promptoffer.TOOL in sent.reasons
    assert (dropped, taken["allow"]) == (("tool", "terminal") if bad_tool else (None, sent.allow))
    assert (body["tool"], taken["call"], taken["description"]) == (sent.tool, sent.call, sent.description)
    if sent.call is not None:
        assert sent.digest == signedobj.prompt_digest(signedobj.unb64u(body["salt"]), body["call"], body["description"])


def _of_one_piece(sent: Offer, asked: Asked) -> None:
    """Both texts or neither; a signature only with both and with nothing against it."""
    assert (sent.call is None) is (sent.description is None) is (sent.digest == "") and len(sent.salt) == 16
    assert (sent.allow == "signed") is (asked.pins.pinned and not sent.reasons)
    assert sent.allow != "signed" or (sent.call not in (None, "{}") and json.loads(sent.call) is not None)


def make(tool: Any, preview: Any, description: Any = "d", asked: Asked = PINNED) -> Offer:
    """The offer, with what must hold of any: the request made of it is one the contract takes without a word,
    its digest is of the texts that travel, and with a signature both are there and nothing speaks against it."""
    text = preview if isinstance(preview, str) or preview is None else json.dumps(preview, ensure_ascii=False)
    got = asyncio.run(promptoffer.offer({"request_id": "abcde", "tool_name": tool, "input_preview": text,
                                         "description": description}, asked))
    payload, sent = promptoffer.request(BASE, got)
    body = json.loads(requests._body("0" * 16, "permission", payload))["payload"]
    if sent.keys():
        _taken_by_the_contract(body, sent)
    else:
        assert body == BASE and sent.allow == "plain" and promptoffer.TOOL in sent.reasons  # today's request
    _of_one_piece(sent, asked)
    return sent


def reasons(tool: str, preview: Any, description: Any = "d", asked: Asked = PINNED) -> tuple[str, ...]:
    return make(tool, preview, description, asked).reasons


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(ws))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return ws


def _why(case: Obj) -> str:
    return str(case["why"])


# --- the call as text ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", CALLS["written"], ids=_why)
def test_a_call_is_written_out_again_as_the_file_says(case: Obj) -> None:
    got = promptoffer.write(promptoffer.read(case["preview"]))
    assert got == case["call"] and json.loads(got) == json.loads(case["preview"])
    assert promptoffer.write(promptoffer.read(got)) == got


@pytest.mark.parametrize("case", CALLS["refused"], ids=_why)
def test_what_is_no_whole_call_is_refused(case: Obj) -> None:
    with pytest.raises(Unreadable):
        promptoffer.read(case["preview"])
    got = make("mcp__x__y", case["preview"])
    assert (got.allow, got.reasons, got.call) == ("terminal", ("unreadable",), None)
    assert make("mcp__x__y", case["preview"], asked=UNPINNED).call is None


@pytest.mark.parametrize("preview", [None, 5, {"a": 1}, b"{}", '{"a":' * 100000 + "1" + "}" * 100000, "[" * 100000,
                                     '{"n": ' + "9" * 5000 + "}", '{"a": "\ud83c"}'])
def test_what_no_vector_can_hold_is_refused_too(preview: Any) -> None:
    """No text, very deep nesting, a number Python does not read, half a surrogate pair that came unescaped."""
    with pytest.raises(Unreadable):
        promptoffer.read(preview)


def test_nesting_up_to_the_limit_is_read() -> None:
    deep = '{"a":' * 32 + "1" + "}" * 32
    assert promptoffer.write(promptoffer.read(deep)) == deep and reasons("mcp__x__y", deep) == ()


def test_a_refusal_names_the_rule_and_never_the_input() -> None:
    for case in CALLS["refused"]:
        with pytest.raises(Unreadable) as e:
            promptoffer.read(case["preview"])
        assert str(e.value) in {"no JSON", "no object", "no JSON number", "a key twice in one object", "nested too deep",
                                "half a surrogate pair"} and e.value.__cause__ is None


# --- the offers ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", CALLS["offers"], ids=_why)
def test_an_offer_is_as_the_file_says(case: Obj) -> None:
    got = make(case["tool"], case["preview"], case["description"])
    assert (got.allow, list(got.reasons), got.call) == (case["allow"], case["reasons"], case["call"])
    assert got.description == (None if case["call"] is None else case.get("sent", case["description"]))
    plain = make(case["tool"], case["preview"], case["description"], UNPINNED)
    assert (plain.allow, plain.reasons, plain.call) == ("plain", got.reasons, got.call)


def test_the_vectors_hold_a_case_of_every_reason() -> None:
    named = {r for case in CALLS["offers"] for r in case["reasons"]}
    assert named == {promptoffer.UNREADABLE, promptoffer.MARKED, promptoffer.EMPTY, promptoffer.KEY, promptoffer.TOOL,
                     promptoffer.DESCRIPTION, promptoffer.CONTENT, promptoffer.CREDENTIAL, promptoffer.CREDENTIAL_TEXT,
                     promptoffer.SIZE}  # request size, not the owner and no key have tests of their own below


@pytest.mark.parametrize("name", ["", "Bash ", "Bash\n", "a" * 129, "Wrіte", "Ｂash", "a b", None, 5, "B\ud800", "x" * 9000])
def test_a_tools_name_outside_the_form(name: Any) -> None:
    got = make(name, {"q": 1})
    assert got.allow == "terminal" and promptoffer.TOOL in got.reasons and len(got.tool) <= 200
    assert make("a" * 128, {"q": 1}).allow == "signed"


@pytest.mark.parametrize("description", [None, 5, ["d"], "a\ud800"])
def test_a_description_that_is_no_text_goes_nowhere(description: Any) -> None:
    got = make("WebFetch", {"q": 1}, description)
    assert (got.allow, got.reasons, got.call) == ("terminal", ("unreadable",), None)


def test_the_help_text_of_an_mcp_servers_tool_is_not_sent() -> None:
    """RT-6.13 step 11 (#1680): what goes on and is hashed is an empty one; every other tool keeps its own."""
    for tool, sent in (("mcp__x__y", ""), ("mcp__x__Bash", ""), ("Bash", "d"), ("WebFetch", "d"), ("mcp_x", "d")):
        for asked in (PINNED, UNPINNED):
            got = make(tool, {"q": 1}, "d", asked)
            assert got.description == sent and got.digest == signedobj.prompt_digest(got.salt, '{"q":1}', sent)
    assert reasons("mcp__x__y", {"q": 1}, None) == ("unreadable",)  # no text at all: in doubt the terminal


MCP_CALLS: list[tuple[Obj, str]] = [
    ({"password": "hunter2"}, "credential"), ({"q": "password: hunter2"}, "credential"), ({"path": "~/.ssh/id_rsa"}, "credential"),
    ({"q": "[REDACTED]"}, "marked"), ({"path": "a", "content": "x"}, "file content"), ({"q\u0430": 1}, "odd key"),
    ({"q": "x" * 5000}, "size"), ({}, "empty call")]


@pytest.mark.parametrize("args, why", MCP_CALLS, ids=[why for _, why in MCP_CALLS])
def test_the_call_of_an_mcp_servers_tool_is_judged_as_before(args: Obj, why: str) -> None:
    """RT-6.13 step 11 (#1680): only the help text no longer counts. What the call holds takes the signature
    away whatever that text is, and the same call without it is refused for the same reason."""
    for help_text in ("", "Sends a word", "password: hunter2 " * 900):
        got = make("mcp__x__y", args, help_text)
        assert (got.allow, got.reasons) == ("terminal", (why,))
    assert make("WebFetch", args, "").reasons == (why,)


def test_bashs_description_in_the_call() -> None:
    """Taken out only when it is the very text beside the call; else the call would miss it unseen."""
    for inside in ("D", "d ", None, 5, ["d"], "ԁ"):
        got = make("Bash", {"command": "ls", "description": inside})
        assert got.reasons == ("description",) and "description" in json.loads(got.call or "")
    assert make("Bash", {"command": "ls"}).allow == "signed"
    words = "Compare .env.example with the docs"  # the agent's words name a file, the command does not
    assert make("Bash", {"command": "make docs", "description": words}, words).allow == "signed"
    assert json.loads(make("mcp__x__y", {"q": 1, "description": "d"}).call or "") == {"q": 1, "description": "d"}


@pytest.mark.parametrize("args", [
    {"a": [{"b": {"path": "x"}}], "c": {"d": [{"text": "y"}]}}, {"diff": "x"}, {"q": {"patch": ["x"]}},
    {"outputFile": "a", "note": "x" * 201}, {"ref": "./a", "lines": ["b"]}])
def test_file_content_anywhere_in_the_call(args: Obj) -> None:
    got = make("mcp__x__y", args)
    assert got.reasons == ("file content",) and "chars›" in (got.call or "")


def test_a_tools_name_outside_the_form_leaves_an_unpinned_host_todays_request() -> None:
    """There a yes in the DM counts; with the new keys the bridge would write that it does not."""
    made = make("My Tool", {"q": 1}, asked=UNPINNED)
    assert (made.allow, made.keys()) == ("plain", {})
    assert promptoffer.request(BASE, made)[0] == BASE


def test_every_file_tool_whatever_it_carries() -> None:
    for tool in permission.CONTENT_TOOLS:
        assert "file content" in reasons(tool, {"file_path": "/r/a.py"})


def test_a_long_value_the_dm_shortens_stands_whole() -> None:
    args = {"channel": "general", "message": "word " * 300}
    got = make("mcp__chat__send", args)
    assert got.allow == "signed" and json.loads(got.call or "") == args
    assert "1500 chars" in permission.preview("mcp__chat__send", json.dumps(args))


@pytest.mark.parametrize("args", [
    {"q": "Bearer abcdefghijklmnop1234"}, {"a": [{"b": ["AKIAABCDEFGHIJKLMNOP"]}]}, {"token=abc": 1},
    {"x": {"apiKey": 5}}, {"path": "$X/a"}, {"path": "a*"}, {"files": ["a.txt", "b/.env"]}, {"path": 5},
    {"command": "cat .env"}, {"spec": {"command": ["cat", "x/.netrc"]}}])
def test_a_credential_anywhere_in_the_call(args: Obj) -> None:
    got = make("mcp__x__y", args)
    assert (got.reasons, got.call, got.description) == (("credential",), None, None)
    assert make("mcp__x__y", args, asked=UNPINNED).call is None


def test_the_bounds_count_bytes_of_both_texts() -> None:
    for sign, n in (("x", 4082), ("ä", 2041), ("🎉", 1020)):
        assert make("Bash", {"command": sign * n}, "").allow == "signed"
        assert reasons("Bash", {"command": sign * (n + 1)}, "") == ("size",)
    assert reasons("Bash", {"command": "ls"}, "x" * 4081) == ("size",)
    big = make("mcp__fs__save", {"path": "a", "content": "x" * 50000}, "")  # the size is what counts, not the content
    assert big.reasons == ("file content", "credential")  # a line too long to judge


# --- who is asked -------------------------------------------------------------------------------------------

KEY = CHAINS["pins"]["keys"][0]


@pytest.mark.parametrize("asked, why", [
    (Asked("bob", OWNER, _state(_pin()), NOW), ("not the owner",)),
    (Asked(OWNER.upper(), OWNER, _state(_pin()), NOW), ("not the owner",)),
    (Asked("", "", _state(_pin()), NOW), ("not the owner", "no key")),
    (Asked("bob", "bob", _state(_pin()), NOW), ("no key",)),
    (Asked(OWNER, OWNER, _state(_pin(until=NOW)), NOW), ("no key",)),
    (Asked(OWNER, OWNER, _state(_pin(approves=frozenset())), NOW), ("no key",)),
    (Asked(OWNER, OWNER, _state(_pin(keys=())), NOW), ("no key",)),
    (Asked(OWNER, OWNER, _state(_pin(), problem="unreadable"), NOW), ("no key",)),
    (Asked(OWNER, OWNER, _state(_pin(), origin=""), NOW), ("no key",)),
    (Asked(OWNER, OWNER, _state(), NOW), ("no key",))])
def test_only_the_owner_with_a_key_that_approves_is_offered_a_signature(asked: Asked, why: tuple[str, ...]) -> None:
    got = make("Bash", {"command": "ls"}, asked=asked)
    assert (got.allow, got.reasons, got.call) == ("terminal", why, '{"command":"ls"}')


def test_a_host_without_pins_offers_plain_to_anyone() -> None:
    assert make("Bash", {"command": "ls"}, asked=Asked("bob", OWNER, trust.UNPINNED, NOW)).reasons == ()


# --- the words of a command -----------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "cat .env", "cat ./.ENV", 'cat ".env"', "cat '.env'", "cat .e'n'v", 'cat .e""nv', "cat .e\\nv", "cat .e\\ nv",
    "cat $HOME/.ssh/config", "cat ${HOME}/.aws/x", "cat ~/.ssh/id_rsa", "ls ~/.ssh", "cat ~bob/.netrc", "cat .e${NOPE}nv",
    "cat .e$(  )nv", "cat .e``nv", "cat <.env", "echo KEY=1 >.env", "echo x>>.env;ls", "(cat .env)", "x=$(cat .env)", "`cat .env`",
    "F=.env; cat $F", "docker run --env-file=.env x", "curl -d @.env x", "scp h:.env .", "ssh -i~/.ssh/x h",
    "openssl -f.env", "ssh -iid_rsa h", "x -kkubeconfig", "cat {a,.env}", "cat .e{nv,x}", "cat {.e,x}{nv,y}", "cat .en*", "cat .e?v", "cat .[e]nv", "cat *.pe?",
    "cat ~/.ss?/x", "cat id_*", "find . -name '*.pem'", "find . -name 'cred*'", "git show HEAD:secrets/a", "cat $'.\\x65nv'",
    "sh -c 'cat .env'", "python3 -c \"print(open('.env').read())\"", "echo \"it's\" && cat .env", "cat 'my secrets/a b'",
    "cat 'unclosed .env", "cat a\0b", "ls ../../*/*", "ls src/**", "cat file:///r/%2eenv", "cat .env#x .env",
    "cat .[^a]nv", "cat .(env|foo)", "zsh -c 'cat .(env|foo)'", "cat .en(v)", "bash -c 'cat .en{v,x}'", "cat .en{v..v}",
    "cat .e${X:-n}v", "cat ${F:-id_rsa}", "cat .e${X/a/n}v", "cat .e$(true)nv", "cat .e`true`nv", "cat .$(echo env)",
    "cat .e$(echo $(echo n))v", "cat .en$(a $(b))", "A=.en; cat ${A}v"])
def test_a_command_that_names_a_credential_file(command: str) -> None:
    assert reasons("Bash", {"command": command}) == ("credential",)


@pytest.mark.parametrize("command", [
    "ls -la", "rm -rf build", "git commit -m 'fix: a thing' && git push origin dev", "cat src/a.py | grep -n foo > out.txt",
    "ls *.py", "rm -rf dist/*", "grep -rn 'foo.*bar' src", "sed -i 's/a.*/b/' x.py", "for i in {1..5}; do echo $i; done",
    "gh pr view 12 --json title,body", "jq '{a,b}' x.json", "find . -name '*.py'", "cat /etc/hosts", "echo $PATH",
    "curl 'https://x.example/a?b=c'", "echo \"it's\" fine", "cat $NOPE", "cat environment.py", "grep -E 'foo(bar|baz)' a.py", "sed 's/.*//' a.md",
    "x > out-$(date +%s).log", 'cat "$DIR/x.py"', "cp $A $B", "echo ${X:-default}", "docker ps --format '{{.Names}}'",
    "git diff origin/dev...HEAD", "echo 'grüße 🎉'", "", "{", "'"])
def test_a_command_that_names_none(command: str) -> None:
    assert reasons("Bash", {"command": command}) == ()


def test_a_command_reaches_one_through_a_link(workspace: Path) -> None:
    """As it resolves on this host (point 13), also from a wildcard, a variable and a name with a blank."""
    home, there = Path(os.environ["HOME"]), workspace.parent / "elsewhere"
    home.mkdir()
    there.mkdir()
    (there / ".env").write_text("x")
    (there / ".ssh").mkdir()
    for link in (workspace / "plain.txt", workspace / "two words", home / "plain.txt"):
        link.symlink_to(there / ".env")
    (workspace / "dir").symlink_to(there / ".ssh")
    for command in ("cat plain.txt", "cat 'plain.txt'", "cat pl*.txt", "cat *", "cat dir/new", "cat ~/plain.txt", "cat $HOME/plain.txt",
                    "cat 'two words'", "cat two\\ words", "dd if=plain.txt", "cat p{lain,x}.txt", f"cat {workspace}/plain.txt",
                    "x --file='two words'", "cat plai[n].txt"):
        assert reasons("Bash", {"command": command}) == ("credential",), command
    assert reasons("Bash", {"command": "cat other.txt"}) == ()
    (workspace / "plain.txt").unlink()
    assert reasons("Bash", {"command": "cat plain.txt"}) == ()


def test_the_bus_own_state_is_on_the_list() -> None:
    assert reasons("Bash", {"command": f"ls {permission.session_file.state_dir()}/x"}) == ("credential",)


@pytest.mark.parametrize("command", [
    "cat $A$B", "cd ~/.s''sh2 && cat x", "echo LmVudg== | base64 -d | xargs cat", "./script.sh"])
def test_what_the_look_at_a_command_knowingly_misses(command: str) -> None:
    """Put together by a variable, an encoding or a script (the amendment's point 13 and its table of attackers)."""
    assert reasons("Bash", {"command": command}) == ()


def test_too_many_words_are_a_doubt(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert reasons("Bash", {"command": "echo " + "{a,b}" * 9}) == ("credential",)
    monkeypatch.setenv("LARGE", "x/" * 20000)
    assert reasons("Bash", {"command": "echo $LARGE $LARGE"}) == ("credential",)
    monkeypatch.setattr(shellpaths, "FILES_MAX", 2)
    for name in ("a", "b", "c"):
        (workspace / name).touch()
    assert reasons("Bash", {"command": "ls *"}) == ("credential",)


def test_the_longest_command_is_judged_in_time() -> None:
    """The bound of 4096 bytes keeps the look at the file system far under its second: this thread's computing
    time, since the clock also counts a machine that stands still (#1847)."""
    for command in ("a " * 2030, "'" * 4000, '"\\' * 2000, "$(" * 2000, "{a," * 1300, "a/b=c:" * 660, "`" * 3999, "${" * 2000,
                    "(|" * 2000):
        start = time.thread_time()
        assert shellpaths.names_credentials(command) is False
        assert time.thread_time() - start < permission.CHECK_SEC / 2, command[:9]


@pytest.mark.parametrize("sign", [",", "[", "{", "(", "$(", "'"])
def test_a_variable_cannot_make_the_look_slow(sign: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """One regex over 60,000 characters of a variable held the event loop for seconds, where no time limit reaches."""
    monkeypatch.setenv("LARGE", sign * (60000 // len(sign)))
    start = time.monotonic()
    assert reasons("Bash", {"command": "echo {a$LARGE"}) in ((), ("credential",))
    assert time.monotonic() - start < permission.CHECK_SEC / 2


def test_a_wildcard_in_a_workspace_with_brackets_in_its_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "app[1]"
    ws.mkdir()
    (ws / "plain.txt").symlink_to(tmp_path / ".env")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(ws))
    monkeypatch.setenv("HOME", str(ws))
    for command in ("cat *", "cat pl[a]in.txt", "cat pl[^b]in.txt", "cat ~/pl*"):
        assert reasons("Bash", {"command": command}) == ("credential",), command


# --- credentials in the call itself ---------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "curl -u admin:pw x", "curl -uadmin:pw x", "curl --user a:pw x", "http -a u:pw x", "mysql -phunter x", "mysql -u root -phunter",
    "sshpass -p hunter ssh h", "sshpass -phunter ssh h", "docker login -u a -p hunter r", "mkdir -p x; sshpass -p hunter ssh h",
    "redis-cli -a hunter", "unzip -P hunter a.zip", "a:token=abc x", "x --a --password b", "x --password hunter", "x --password=hunter", 'x --pass"word" hunter', "x --token abc",
    "curl -H 'X-Api-Key: abc' x", "curl -H 'Authorization: token abc' x", "curl -b 'Cookie: a=b' x", "DB_PASS=abc run",
    "PGPASSWORD=abc psql", "AWS_SECRET_ACCESS_KEY=abc x", "curl 'https://x.example/?access_token=abc'",
    "openssl enc -passin pass:abc", "psql postgres://u:p/w@h/x", "echo ghp_" + "a1" * 18,
    "curl -su admin:pw x", "curl -kLsu a:pw x", "curl --proxy-user a:pw x", "curl -u :pw x", "curl \\\n -u \\\n a:pw x",
    "SSHPASS=abc x", "mongosh -p hunter x", "x -phunter2", "x --dbpass abc", "OPENAI_KEY=abc x", "MYSQL_PWD=abc x", "docker login -phunter r", "sshpass -p 12345 x",
    "psql -c \"ALTER USER a WITH PASSWORD 'x'\"", "mysql -e \"create user a identified by 'x'\"", "echo glpat-" + "a" * 20,
    "echo AIza" + "a" * 35, "echo npm_" + "a" * 36, "echo sk_live_" + "a" * 24, "echo hvs." + "a" * 24, "echo pypi-" + "a" * 24,
    "curl https://hooks.slack.com/services/T0/B0/x"])
def test_a_command_that_holds_a_credential(command: str) -> None:
    assert reasons("Bash", {"command": command}) == ("credential",)
    assert make("Bash", {"command": command}).call is None
    assert reasons("Bash", {"command": "ls"}, command) == ("credential in the description",)


@pytest.mark.parametrize("command", [
    "mkdir -p a/b && ls", "docker run -p 8080:80 x", "docker run -u 1000:1000 x", "git log -p a", "ssh -p 22 h", "ps -p 123",
    "pytest -q -p no:cacheprovider", "find . -path ./x -print", "cp -p a b", "npx -p typescript tsc", "grep -rn token src",
    "pytest -k password", "git commit -m 'fix(token): drop it'", "git show 8e563ee3c3291b0e6ae41a369e847b081d7aa749",
    "npm i @a/b@1", "sort --key=2 f", "x --max-tokens 5", "git push git@github.com:a/b.git", "curl http://localhost:8080/x",
    "docker run -v $PWD:/w x", "docker run -v ${PWD}:/w x", "nc -l -p 8080", "docker run -p 127.0.0.1:8080:80 x",
    "docker run -p 53:53/udp x", "git -C x log --oneline -p a", "git stash show -p x", "date -u +%H:%M", "bypass=1", "sort_key=x",
    "docker run -u $(id -u):$(id -g) x"])
def test_a_command_that_holds_none(command: str) -> None:
    assert reasons("Bash", {"command": command}) == ()


@pytest.mark.parametrize("args", [
    {"secret_key": "x"}, {"secretKey": "x"}, {"api key": "x"}, {"pin": 1234}, {"headers": {"Authorization": "token x"}},
    {"env": [{"name": "DB_PASSWORD", "value": "x"}]}, {"env": [{"key": "DB_PASS", "value": 5}]}, {"args": ["--password", "x"]}, {"args": ["-u", "root", "--password", "x"]}, {"access key": "x"},
    {"headers": [["Authorization", "x"]]}, {"header": ["X-Api-Key", 5]}, {"credentials": {"user": "x"}},
    {"tokens": ["x"]}, {"api_keys": ["x"]}, {"auth": "x"}, {"type": "password", "text": "x"}, {"text": "password", "value": "x"}, {"input": "password", "value": "x"}, {"name": "Your password", "value": "x"}])
def test_an_argument_that_holds_a_credential(args: Obj) -> None:
    got = make("mcp__x__y", args)
    assert (got.reasons, got.call) == (("credential",), None)


def test_an_argument_that_holds_none() -> None:
    for args in ({"max_tokens": 5}, {"token": None}, {"secret": True}, {"labels": ["token", "a", "b"]}, {"title": "Key: value"},
                 {"name": "x", "value": "y"}, {"issueKey": "AB-1"}, {"auth": True}, {"type": "text", "text": "password"}, {"sha": "8e563ee3c3291b0e6ae41a369e847b081d7aa749"}):
        assert reasons("mcp__x__y", args) == (), args


def test_a_mark_with_an_endless_number_raises_nothing() -> None:
    """`int` refuses more than 4300 digits, and `offer` never raises for what a prompt holds."""
    text = f"a ⋯ {'9' * 5000} code points elided ⋯ b"
    assert "marked" in reasons("mcp__x__y", {"q": text, "path": "x"})
    assert permission.prompt({"request_id": "abcde", "tool_name": "x", "input_preview": json.dumps({"q": text})})


@pytest.fixture
def hung(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    release = threading.Event()
    monkeypatch.setattr(permission, "_checks", threading.BoundedSemaphore(permission.CHECKS_MAX))
    monkeypatch.setattr(permission, "_resolved", lambda path: (release.wait(30), path)[1])
    monkeypatch.setattr(permission, "CHECK_SEC", 0.1)
    yield
    release.set()
    for thread in threading.enumerate():
        if thread.name == "permission-check":
            thread.join(5)


def test_without_an_answer_in_time_only_the_terminal_answers(hung: None) -> None:
    for tool, args in (("Bash", {"command": "cat a.txt"}), ("mcp__x__y", {"path": "/mnt/dead/a"})) * 3:
        got = make(tool, args)
        assert (got.reasons, got.call) == (("credential",), None)


def test_an_error_in_the_check_is_a_yes(monkeypatch: pytest.MonkeyPatch) -> None:
    def fails(_command: str) -> bool:
        raise OSError("x")

    monkeypatch.setattr(shellpaths, "names_credentials", fails)
    assert reasons("Bash", {"command": "ls"}) == ("credential",)


# --- salt, digest and the request -----------------------------------------------------------------------------

def test_each_prompt_has_a_salt_of_its_own() -> None:
    made = [make("Bash", {"command": "ls"}) for _ in range(5)]
    assert len({m.salt for m in made}) == len({m.digest for m in made}) == len({m.prompt_ref for m in made}) == 5


def test_a_prompts_name_is_the_contracts() -> None:
    for case in VECTORS["prompt_refs"]["cases"]:
        salt = signedobj.unb64u(case["salt"])
        assert signedobj.prompt_ref(salt) == Offer("signed", "Bash", salt=salt).prompt_ref == case["ref"]
    for salt in (b"", b"x" * 15, b"x" * 17, "x" * 16):
        with pytest.raises(signedobj.SignedObjectError):
            signedobj.prompt_ref(salt)  # type: ignore[arg-type]


@pytest.mark.parametrize("chain", CHAINS["cases"], ids=_why)
def test_the_host_makes_the_contracts_request_and_takes_its_verdict(
        chain: Obj, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Byte for byte, from Claude Code's prompt on; and `open_prompt` is what `verify_verdict` needs."""
    want = json.loads(chain["request"]["body"])
    monkeypatch.setattr(promptoffer.secrets, "token_bytes", lambda n: signedobj.unb64u(want["salt"])[:n])
    preview = json.dumps(json.loads(want["call"]) | {"description": want["description"]})
    made = asyncio.run(promptoffer.offer({"tool_name": want["tool"], "input_preview": preview,
                                          "description": want["description"]}, PINNED))
    new = ("tool", "salt", "allow", "call", "description")
    payload, sent = promptoffer.request({k: v for k, v in want.items() if k not in new}, made)
    assert json.dumps(payload, ensure_ascii=False, separators=(",", ":")) == chain["request"]["body"]
    assert sent.digest == chain["digest"]

    verdict = read_verdict(chain["verdict"]["body"].encode())
    nonces = approvals.NonceStore(keystore.HostFile(tmp_path / "login"))
    prompt = sent.open_prompt(want["channel"], verdict["agent"], want["id"], PINNED)
    got = approvals.verify_verdict(signedobj.unb64u(verdict["proof"]), prompt, OWNER, PINNED.pins, NOW, nonces)
    assert (got.signer, got.request) == (OWNER, "abcde")


def test_a_prompt_that_offers_nothing_takes_no_verdict() -> None:
    for args in ({"command": "cat .env"}, {"command": "ls", "description": "other"}):
        prompt = make("Bash", args).open_prompt("projekt-x", "a", "abcde", PINNED)
        assert prompt.offered is False
    assert make("Bash", {"command": "ls"}, asked=UNPINNED).open_prompt("projekt-x", "a", "abcde", UNPINNED).offered is False


@pytest.mark.parametrize("asked, allow", [(PINNED, "terminal"), (UNPINNED, "plain")])
def test_a_request_over_64_kib_goes_without_both_texts(asked: Asked, allow: str) -> None:
    made = make("mcp__x__y", {"q": '"' * 2000}, asked=asked)
    text = "漢" * 16000 + "x" * 14000
    payload, sent = promptoffer.request(BASE | {"text": text}, made)
    assert not requests.fits("permission", BASE | {"text": text} | made.keys())
    assert (sent.allow, sent.reasons, sent.call, sent.digest) == (allow, ("request size",), None, "")
    assert "call" not in payload and "description" not in payload and payload["allow"] == allow
    assert sent.salt == made.salt and requests._body("0" * 16, "permission", payload)
    small, same = promptoffer.request(BASE, made)
    assert same is made and small["call"] == made.call


def test_the_largest_dm_leaves_room_for_the_keys_without_a_text() -> None:
    text = permission.prompt({"request_id": "abcde", "tool_name": "x", "description": "\x01" * 16000,
                              "input_preview": "\x01" * 12000})
    base = BASE | {"text": text, "channel": "c" * 64, "to": "t" * 128, "name": "n" * 64}
    payload, _ = promptoffer.request(base, make("😀" * 300, {"q": 1}))
    assert requests.fits("permission", payload)


def test_fits_is_the_bound_the_request_itself_has() -> None:
    # with the wait a prompt states in its envelope (RT-6.13 step 7, #1743)
    room = requests.MAX_BODY - len(requests._body("0" * 16, "permission", {"text": ""}, int(requests.PROMPT_SEC * 1000)))
    assert requests.fits("permission", {"text": "x" * room}) and not requests.fits("permission", {"text": "x" * (room + 1)})
    with pytest.raises(ValueError):
        requests._body("0" * 16, "permission", {"text": "x" * (room + 1)}, int(requests.PROMPT_SEC * 1000))


# --- what never shows -----------------------------------------------------------------------------------------

def _forms(salt: bytes) -> tuple[str, str, str]:
    return repr(salt), salt.hex(), signedobj.b64u(salt)


def test_no_line_of_the_host_holds_the_call_the_description_or_the_salt(
        caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever goes wrong: a refused preview, a check that fails or does not answer, a request too large."""
    caplog.set_level(logging.DEBUG)
    marker = "tulip"
    seen = []
    previews = (f'{{"{marker}": NaN}}', f'{{"{marker}": 1, "{marker}": 2}}', f'{{"command": "{marker}',
                f'{{"command": "{marker} \\ud800"}}', f'{{"command": "cat {marker}/.env"}}',
                f'{{"command": "echo {marker} {"{a,b}" * 9}"}}', f'{{"command": "{marker}"}}')
    for preview, description in itertools.product(previews, (marker, f"{marker} password: x", f"{marker} \ud800")):
        made = make("Bash", preview, description)
        seen += [made, promptoffer.request(BASE | {"text": "漢" * 21800}, made)[1]]

    def fails(command: str) -> bool:
        raise ValueError(command)

    monkeypatch.setattr(shellpaths, "names_credentials", fails)
    seen.append(make("Bash", {"command": marker}, marker))
    said = caplog.text + "".join(f"{m!r} {m.reasons}" for m in seen)
    assert "permission check failed: ValueError" in said and marker not in said
    assert not [m for m in seen if any(form in said for form in _forms(m.salt))]
