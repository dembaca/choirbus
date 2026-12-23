"""RT-6.17, #1335: two Choirbus installations in one folder, seen from the shell. The servers are
real hook APIs on their own loops, asked by the real scripts: a shell that names another console
than the endpoint file's is refused, and while another installation's server runs beside it also
one that names none. A session's own file (with a session id) is untouched."""
import asyncio
import contextlib
import hashlib
import json
import os
import subprocess
import threading
import time

import pytest
from hook_rig import ROOT

from choirbus import consoleid, hookapi

LIB = ROOT / "cli" / "choirbus-lib.sh"
A, B = "https://console-a.example.org", "https://console-b.example.org"

URLS = ["https://Console.Example.org/join/home?owner=x", "  https://console.example.org:443/x  ",
        "HTTPS://console.example.org", "https://console.example.org:0443", "http://h.example:80/",
        "https://h.example:8443/a/join", "https://u:p@h.example/join", "https://[FE80::1]:9/join",
        "https://[::1]", "https://h.example:/join", "https://h.example#frag", "https://h.example?owner=a@b",
        "ftp://h.example", "h.example/join", "https://", "https://bad host/join", "", "${CB_JOIN_URL}"]


def bash(script: str, env: dict[str, str], cwd=None, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", "-c", script, "_", str(LIB), *args], env=env, cwd=cwd,
                          capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("url", URLS)
def test_shell_and_python_normalise_a_console_alike(url, tmp_path):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    r = bash('source "$1"; cb_console_id "$2"', env, None, url)
    assert r.stdout == consoleid.console_id(url)


@pytest.mark.parametrize("extra", [{}, {"CB_JOIN_URL": A + "/join"}, {"CB_SETTINGS_URL": B + "/x?y=1"},
                                   {"CB_JOIN_URL": A, "CB_SETTINGS_URL": B},
                                   {"CB_JOIN_URL": "  ", "CB_SETTINGS_URL": B},
                                   {"CB_JOIN_URL": "${CB_JOIN_URL}", "CB_SETTINGS_URL": B},
                                   {"CB_JOIN_URL": "no url", "CB_SETTINGS_URL": B}])
def test_shell_and_python_read_the_own_console_alike(extra, tmp_path):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), **extra}
    assert bash('source "$1"; cb_own_console', env).stdout == consoleid.own(extra)


class Loop:
    """An event loop on its own thread, so that a server answers while a script waits for it."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(20)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A workspace without a session id and serve(console) → a HookAPI of that installation."""
    state, ws = tmp_path / "s", tmp_path / "ws"
    ws.mkdir()
    for name in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PROJECT_DIR", "CURSOR_PROJECT_DIR", "OPENCODE_SESSION_ID",
                 "PI_SESSION_ID", "CB_SETTINGS_URL", "CB_JOIN_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("CB_WORKSPACE", str(ws))
    monkeypatch.setenv("CB_LOGIN_ISSUER", "https://id.example.org/realms/bus")
    loop, made = Loop(), []  # `loop` for the test's own waits; each server has its own, as a process

    async def nothing():
        return None

    def serve(console: str):
        monkeypatch.setenv("CB_JOIN_URL", console + "/join")
        monkeypatch.setenv("CB_LOGIN_CLIENT_ID", "client-of-" + console)
        api, own = hookapi.HookAPI(nothing), Loop()
        own.run(api.start())
        made.append((api, own))
        api.stop = lambda: own.run(api.close())
        return api

    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_STATE_HOME": str(state),
           "CB_WORKSPACE": str(ws)}
    yield serve, env, loop, state / "choirbus"
    for api, own in made:
        with contextlib.suppress(Exception):
            api.stop()
        own.loop.call_soon_threadsafe(own.loop.stop)
    loop.loop.call_soon_threadsafe(loop.loop.stop)


def found(env: dict[str, str], **extra: str) -> tuple[bool, str]:
    """Whether the shell finds the server, and what cb_bus_explain says when not."""
    r = bash('source "$1"; if cb_bus GET /v1/me || [[ -n "$CB_BUS_STATUS" ]]; then echo found; '
             'else cb_bus_explain; fi', {**env, **extra})
    return r.stdout.strip() == "found", r.stderr


def test_one_installation_behaves_as_before(world):
    serve, env, _, state = world
    a = serve(A)
    assert not list(state.glob("*.clash")) and not a.warning()
    assert found(env)[0]
    assert found(env, CB_JOIN_URL=A + ":443/join/other?owner=me")[0]
    assert found(env, CB_SETTINGS_URL=A)[0]


def test_a_shell_of_another_console_is_refused_and_told_both(world):
    serve, env, _, _ = world
    serve(A)
    ok, why = found(env, CB_JOIN_URL=B + "/join")
    assert not ok
    for text in ("console-a.example.org:443", "console-b.example.org:443", "Tell your human",
                 "own folder or git worktree", "CB_JOIN_URL", "do not set it yourself"):
        assert text in why
    assert "/join" not in why


def test_beside_another_installation_a_shell_must_name_its_console(world):
    serve, env, _, state = world
    a = serve(A)
    b = serve(B)
    assert len(list(state.glob("*.clash"))) == 1
    assert "console-a.example.org" in b.warning() and "console-b.example.org" in b.warning()
    ok, why = found(env)
    assert not ok and "console-a.example.org:443" in why and "console-b.example.org:443" in why
    assert found(env, CB_JOIN_URL=A + "/join")[0]
    assert not found(env, CB_JOIN_URL=B + "/join")[0]
    assert a.key not in b.warning()
    b.stop()  # the second ends first: its clash file goes with it
    assert not list(state.glob("*.clash")) and found(env)[0]


@pytest.mark.parametrize("pid", ["99999999", str(os.getpid())], ids=["gone", "this-run"])
def test_a_clash_file_left_behind_locks_nobody_out(world, pid):
    """A crash leaves the clash file: its pid is gone, or reused by a process whose old port
    answers nothing (or another server's key)."""
    serve, env, _, state = world
    a = serve(A)
    key = hashlib.sha1(env["CB_WORKSPACE"].encode()).hexdigest()[:16]
    for n, endpoint in enumerate(("http://127.0.0.1:9", a.endpoint)):
        (state / f"endpoint-{key}.{n}.clash").write_text(
            f"CB_BUS_ENDPOINT={endpoint}\nCB_BUS_KEY=of-a-dead-server\nCB_BUS_PID={pid}\nCB_BUS_CONSOLE=x\n")
    assert found(env)[0]


def test_a_server_of_the_same_installation_and_one_without_a_bus_is_taken_over_as_before(world, monkeypatch):
    """Unchanged: within one installation a server that answers 503 (no bus) is taken for gone."""
    serve, env, loop, state = world
    a = serve(A)
    b = serve(A)
    assert not list(state.glob("*.clash")) and not b.warning()
    assert f"CB_BUS_KEY={b.key}" in next(state.glob("endpoint-*.env")).read_text() and a.key != b.key


def test_the_second_server_takes_over_when_the_first_ends(world, monkeypatch):
    monkeypatch.setattr(hookapi, "CLASH_RECHECK_SEC", 0.05)
    serve, env, loop, state = world
    a = serve(A)
    b = serve(B)
    loop.run(asyncio.sleep(0.3))
    assert list(state.glob("*.clash"))
    a.stop()
    for _ in range(100):
        if not list(state.glob("*.clash")) and list(state.glob("endpoint-*.env")):
            break
        loop.run(asyncio.sleep(0.05))
    assert not list(state.glob("*.clash")) and not b.warning()
    assert found(env)[0] and found(env, CB_JOIN_URL=B + "/join")[0]


@pytest.mark.parametrize("silent", [1, 2])
def test_a_live_server_that_misses_a_look_or_two_keeps_its_file(world, monkeypatch, silent):
    """A busy server is not a dead one: CLASH_MISSES unanswered looks, not one, take its file."""
    monkeypatch.setattr(hookapi, "CLASH_RECHECK_SEC", 0.05)
    serve, _, loop, state = world
    a = serve(A)
    serve(B)
    runs, looks = hookapi._runs, []

    def busy(path, data, key):
        looks.append(key)
        return len(looks) > silent and runs(path, data, key)

    monkeypatch.setattr(hookapi, "_runs", busy)
    for _ in range(100):
        if len(looks) >= silent + 3:
            break
        loop.run(asyncio.sleep(0.05))
    assert len(looks) >= silent + 3
    assert f"CB_BUS_KEY={a.key}" in next(state.glob("endpoint-*.env")).read_text()
    assert list(state.glob("*.clash"))


def test_a_session_with_an_id_is_unaffected(world, monkeypatch):
    serve, env, _, state = world
    monkeypatch.setattr(hookapi, "_answers", lambda endpoint, key: True)  # no bus here: 503
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-1335")
    env = {**env, "CLAUDE_CODE_SESSION_ID": "sess-1335"}
    serve(A)
    b = serve(B)
    assert not list(state.glob("*.clash")) and "env -u CLAUDE_CODE_SESSION_ID" in b.warning()
    assert found(env)[0] and found(env, CB_JOIN_URL=B + "/join")[0]


@pytest.mark.parametrize("hook", ["stop-inbox-check.sh", "turn-status.sh"])
def test_a_refused_file_never_blocks_the_turn(world, hook):
    serve, env, _, _ = world
    serve(A)
    r = subprocess.run(["bash", str(ROOT / "hooks" / hook)], env={**env, "CB_JOIN_URL": B + "/join"},
                       cwd=env["CB_WORKSPACE"], input=json.dumps({"hook_event_name": "Stop"}),
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and '"block"' not in r.stdout, (r.stdout, r.stderr)


def test_an_agent_script_exits_3(world):
    serve, env, _, _ = world
    serve(A)
    r = subprocess.run(["bash", str(ROOT / "cli" / "choirbus-poll.sh")],
                       env={**env, "CB_JOIN_URL": B + "/join"}, cwd=env["CB_WORKSPACE"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 3 and "refused" in r.stderr, (r.returncode, r.stderr)


def test_the_sweep_removes_a_dead_servers_clash_file(world):
    _, env, _, state = world
    state.mkdir(parents=True)
    dead, live = (state / f"endpoint-{'0' * 16}.{n}.clash" for n in (1, 2))
    dead.write_text("CB_BUS_PID=99999999\n")
    live.write_text(f"CB_BUS_PID={os.getpid()}\n")
    for f in (dead, live):
        os.utime(f, (0, 0))
    r = subprocess.run(["bash", str(ROOT / "cli" / "choirbus-sweep.sh"), "--apply"], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and not dead.exists() and live.exists(), (r.stdout, r.stderr)


def test_join_shows_the_failed_starts_of_the_shells_console_only(world):
    _, env, _, state = world
    state.mkdir(parents=True)
    key = hashlib.sha1(env["CB_WORKSPACE"].encode()).hexdigest()[:16]
    rows = [{"stage": "login", "why": why, "step": "s", "at": int(time.time()), "count": 1, "key": "", "of": of}
            for why, of in (("mine", A + ":443"), ("theirs", B + ":443"), ("unnamed", ""))]
    (state / f"start-stage-{key}.json").write_text(json.dumps(rows))
    r = subprocess.run(["bash", str(ROOT / "cli" / "choirbus-login.sh")], env={**env, "CB_JOIN_URL": A + "/join"},
                       cwd=env["CB_WORKSPACE"], capture_output=True, text=True, timeout=30)
    out = r.stdout + r.stderr
    assert "mine" in out and "unnamed" in out and "theirs" not in out, out


@pytest.mark.parametrize("unset", ["first", "second", "both"])
def test_a_server_without_its_login_settings_is_told_apart_by_its_console(world, monkeypatch, unset):
    """A server whose console's settings failed has no login settings, so no CB_INSTALL: the
    console tells the installations apart. A shell that names none reaches neither."""
    serve, env, _, state = world
    issuer = os.environ["CB_LOGIN_ISSUER"]

    def serve_as(console: str, configured: bool):
        monkeypatch.setenv("CB_LOGIN_ISSUER", issuer if configured else "")
        return serve(console)

    a = serve_as(A, unset == "second")
    b = serve_as(B, unset == "first")
    assert f"CB_BUS_KEY={a.key}" in next(state.glob("endpoint-*.env")).read_text()
    assert len(list(state.glob("*.clash"))) == 1
    assert "console-b.example.org" in b.warning()
    ok, why = found(env)
    assert not ok and "console-a.example.org:443" in why and "console-b.example.org:443" in why
    assert found(env, CB_JOIN_URL=A + "/join")[0]
    assert not found(env, CB_JOIN_URL=B + "/join")[0]


def test_one_installation_under_two_console_addresses_is_no_clash(world, monkeypatch):
    serve, _, _, state = world
    monkeypatch.setattr(hookapi.session_file, "install", lambda: "0123456789abcdef")
    serve(A)
    serve(B)
    assert not list(state.glob("*.clash"))


@pytest.mark.parametrize("script", [["choirbus-login.sh"], ["choirbus-info.sh", "me"]])
@pytest.mark.parametrize("started", [False, True])
def test_login_and_info_in_a_refused_shell_name_both_consoles_and_no_reconnect(world, script, started):
    """#1455: /choirbus:join and /choirbus:me say what post and poll say, not a session mix-up."""
    serve, env, _, state = world
    serve(A)
    if started:  # the shell's own server's failed start stays, without the reconnect advice
        key = hashlib.sha1(env["CB_WORKSPACE"].encode()).hexdigest()[:16]
        (state / f"start-stage-{key}.json").write_text(json.dumps(
            [{"stage": "login", "why": "mine", "step": "s", "at": int(time.time()), "count": 1, "key": "",
              "of": B + ":443"}]))
    r = subprocess.run(["bash", str(ROOT / "cli" / script[0]), *script[1:]], env={**env, "CB_JOIN_URL": B + "/join"},
                       cwd=env["CB_WORKSPACE"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 3, (r.returncode, r.stdout, r.stderr)
    for text in ("Cause: refused: ", "console-a.example.org:443", "console-b.example.org:443",
                 "own folder or git worktree", "CB_JOIN_URL", "do not set it yourself"):
        assert text in r.stdout, r.stdout
    assert "/mcp" not in r.stdout and "another session id" not in r.stdout
    assert ("mine" in r.stdout) == started
