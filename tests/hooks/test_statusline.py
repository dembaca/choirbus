"""choirbus-statusline.sh: the session's name and its bus from the server's status file, for the status line (RT-6.10 step 3)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from hook_rig import ME

SCRIPT = "cli/choirbus-statusline.sh"


def test_host_managed_session_shows_its_name(run):
    r = run(SCRIPT, CB_MM_BOT_USERNAME="agent-x-1")
    assert r.stdout == "agent-x-1 ?"


def test_agent_managed_session_is_found_by_session_id(run):
    d = run.state_dir
    d.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(b"sess-1").hexdigest()[:16]
    (d / f"mcp-sid-{key}.env").write_text(
        f"MM_BOT_USERNAME=agent-y-2\nMM_BOT_USER_ID={ME}\nMM_BOT_TOKEN=secret\n")
    (d / f"coord-{ME}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")
    r = run(SCRIPT, stdin=json.dumps({"session_id": "sess-1"}),
            CB_MM_BOT_USERNAME=None, CB_MM_BOT_USER_ID=None)
    # The name of an old session file, but no crown: it was found by the bot id of that file,
    # which no session holds since 0.118.0 (ADR-032, #1026).
    assert r.stdout == "agent-y-2 ?" and "secret" not in r.stdout


NATS_NAME = "4qeallt2fxkt3ke2psfo5k2zs"


def _botless(run, sid: str, pid: int) -> None:
    """The endpoint file a running MCP server of a session without a Mattermost bot
    writes: its NATS name as CB_STATE_KEY, no session file with a bot."""
    run.state_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(sid.encode()).hexdigest()[:16]
    (run.state_dir / f"endpoint-sid-{key}.env").write_text(
        f"CB_BUS_ENDPOINT=http://127.0.0.1:9\nCB_BUS_KEY=k\nCB_BUS_PID={pid}\n"
        f"CB_STATE_KEY={NATS_NAME}\n")


def test_session_without_a_bot_shows_its_nats_name(run):
    """RT-6.10 step 3, RT-6.18 step 13: every channel over NATS, no bot: the name the
    bus shows is the NATS name its running server wrote, the crown from its state file."""
    _botless(run, "sess-nats", os.getpid())
    (run.state_dir / f"coord-{NATS_NAME}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")
    r = run(SCRIPT, stdin=json.dumps({"session_id": "sess-nats"}),
            CB_MM_BOT_USERNAME=None, CB_MM_BOT_USER_ID=None)
    assert r.stdout == f"👑 {NATS_NAME} ?"


def test_session_without_a_bot_and_without_the_crown(run):
    _botless(run, "sess-plain", os.getpid())
    r = run(SCRIPT, stdin=json.dumps({"session_id": "sess-plain"}),
            CB_MM_BOT_USERNAME=None, CB_MM_BOT_USER_ID=None)
    assert r.stdout == f"{NATS_NAME} ?"


def test_session_without_a_bot_shows_its_crown_with_the_corral_endpoint(run):
    """RT-6.18 step 15: CB_BUS_MCP_ENDPOINT, which only old corral host hooks set, hides no
    crown: the state file is read as without corral."""
    _botless(run, "sess-corral", os.getpid())
    (run.state_dir / f"coord-{NATS_NAME}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")
    r = run(SCRIPT, stdin=json.dumps({"session_id": "sess-corral"}), CB_MM_BOT_USERNAME=None,
            CB_MM_BOT_USER_ID=None, CB_BUS_MCP_ENDPOINT="http://127.0.0.1:9")
    assert r.stdout == f"👑 {NATS_NAME} ?"


def test_a_bot_name_wins_over_the_nats_name(run):
    """The bot's session file names the session; the NATS name is only the fallback."""
    _botless(run, "sess-1", os.getpid())
    key = hashlib.sha1(b"sess-1").hexdigest()[:16]
    (run.state_dir / f"mcp-sid-{key}.env").write_text(f"MM_BOT_USERNAME=agent-y-2\nMM_BOT_USER_ID={ME}\n")
    r = run(SCRIPT, stdin=json.dumps({"session_id": "sess-1"}),
            CB_MM_BOT_USERNAME=None, CB_MM_BOT_USER_ID=None)
    assert r.stdout == "agent-y-2 ?"


def test_session_without_a_bot_whose_server_is_gone_prints_nothing(run):
    """RT-6.10 step 3: an endpoint file left by a server that is gone names nobody."""
    child = subprocess.Popen(["true"])  # noqa: S607 - its pid, once reaped, is gone
    child.wait()
    _botless(run, "sess-gone", child.pid)
    r = run(SCRIPT, stdin=json.dumps({"session_id": "sess-gone"}),
            CB_MM_BOT_USERNAME=None, CB_MM_BOT_USER_ID=None)
    assert r.code == 0 and r.stdout == ""


def test_off_the_bus_prints_nothing(run):
    r = run(SCRIPT, stdin=json.dumps({"session_id": "none"}),
            CB_MM_BOT_USERNAME=None, CB_MM_BOT_USER_ID=None)
    assert r.code == 0 and r.stdout == ""


# --- the tap: the numbers of the status JSON go to the MCP server (RT-6.10 step 3, ADR-008) ---

class _Usage:
    """A fake hook API that records the POST /v1/usage bodies it gets."""

    def __init__(self, *, hang: bool = False):
        self.bodies: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                if hang:
                    time.sleep(5)
                outer.bodies.append({"path": self.path, "auth": self.headers.get("Authorization"), **body})
                self.send_response(200)
                self.send_header("Content-Length", "11")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.env = {"MM_BUS_ENDPOINT": f"http://127.0.0.1:{self.srv.server_address[1]}",
                    "MM_BUS_KEY": "k" * 8}
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def wait(self, n: int, timeout: float = 4.0) -> list[dict]:
        end = time.time() + timeout
        while len(self.bodies) < n and time.time() < end:
            time.sleep(0.05)
        return self.bodies

    def quiet(self, n: int) -> None:
        time.sleep(0.6)  # long enough for a detached curl to have arrived
        assert len(self.bodies) == n


@pytest.fixture
def api():
    fake = _Usage()
    yield fake
    fake.srv.shutdown()


def _status(ctx=40.0, five=None, seven=None, size=200000):
    out = {"session_id": "s", "context_window": {"used_percentage": ctx, "context_window_size": size},
           "model": {"id": "m"}, "cost": {"total_cost_usd": 1.5}}
    if five is not None:
        out["rate_limits"] = {"five_hour": {"used_percentage": five, "resets_at": 1900000000}}
        if seven is not None:
            out["rate_limits"]["seven_day"] = {"used_percentage": seven, "resets_at": 1900500000}
    return json.dumps(out)


def test_tap_reports_numbers_only_and_output_is_unchanged(run, api):
    """RT-6.10 step 3: name and 👑 as before; ctx, windows, the cost and (#688) the model sent."""
    r = run(SCRIPT, stdin=_status(62.5, 40, 12), CB_MM_BOT_USERNAME="agent-x-1", **api.env)
    assert r.code == 0 and r.stdout == "agent-x-1 ?" and r.stderr == ""
    (got,) = api.wait(1)
    assert got["path"] == "/v1/usage" and got["auth"] == "Bearer " + "k" * 8
    assert {k: v for k, v in got.items() if k not in ("path", "auth")} == {
        "ctx": 62.5, "ctx_size": 200000, "cost_usd": 1.5, "model": "m",
        "five_hour": {"used": 40, "resets_at": 1900000000},
        "seven_day": {"used": 12, "resets_at": 1900500000}}


def test_tap_without_rate_limits_sends_ctx_only(run, api):
    """RT-6.10 step 3: null and missing fields are left out."""
    stdin = json.dumps({"context_window": {"used_percentage": 10, "context_window_size": None},
                        "rate_limits": {"five_hour": {"used_percentage": None}}})
    run(SCRIPT, stdin=stdin, CB_MM_BOT_USERNAME="agent-x-1", **api.env)
    (got,) = api.wait(1)
    assert {k: v for k, v in got.items() if k not in ("path", "auth")} == {"ctx": 10}


def test_tap_sends_the_cost_where_there_are_no_limits(run, api):
    """RT-6.10 step 3 (ADR-008 amendment): behind a gateway the JSON has the cost and no
    rate_limits; the cumulative cost goes along, a negative or missing one does not."""
    stdin = json.dumps({"context_window": {"used_percentage": 10}, "cost": {"total_cost_usd": 4.2}})
    run(SCRIPT, stdin=stdin, CB_MM_BOT_USERNAME="agent-x-1", **api.env)
    (got,) = api.wait(1)
    assert {k: v for k, v in got.items() if k not in ("path", "auth")} == {"ctx": 10, "cost_usd": 4.2}


def test_tap_drops_a_negative_cost(run, api):
    stdin = json.dumps({"context_window": {"used_percentage": 10}, "cost": {"total_cost_usd": -1}})
    run(SCRIPT, stdin=stdin, CB_MM_BOT_USERNAME="agent-x-1", **api.env)
    (got,) = api.wait(1)
    assert "cost_usd" not in got


def test_tap_throttle_ten_cents(run, api):
    """RT-6.10 step 3: a cost that moved by less than $0.10 sends nothing within 60 s, $0.10 does."""
    env = {"CB_MM_BOT_USERNAME": "agent-x-1", **api.env}
    def at(cost):
        return json.dumps({"context_window": {"used_percentage": 10}, "cost": {"total_cost_usd": cost}})
    run(SCRIPT, stdin=at(1.00), **env)
    api.wait(1)
    run(SCRIPT, stdin=at(1.05), **env)
    api.quiet(1)
    run(SCRIPT, stdin=at(1.12), **env)
    assert api.wait(2)[1]["cost_usd"] == 1.12


def test_tap_sends_nothing_without_numbers(run, api):
    run(SCRIPT, stdin=json.dumps({"session_id": "s"}), CB_MM_BOT_USERNAME="agent-x-1", **api.env)
    api.quiet(0)


def test_usage_only_prints_nothing_and_still_reports(run, api):
    """RT-6.10 step 3: --usage-only, the line a status line script of its own calls."""
    r = run(SCRIPT, "--usage-only", stdin=_status(33), CB_MM_BOT_USERNAME="agent-x-1", **api.env)
    assert r.code == 0 and r.stdout == "" and r.stderr == ""
    assert api.wait(1)[0]["ctx"] == 33


def test_tap_throttle_one_point_or_a_minute(run, api):
    """RT-6.10 step 3: a change under one point sends nothing within 60 s, one of a
    point or more sends, and so does a minute without."""
    env = {"CB_MM_BOT_USERNAME": "agent-x-1", **api.env}
    run(SCRIPT, stdin=_status(40, 10), **env)
    api.wait(1)
    run(SCRIPT, stdin=_status(40.6, 10.4), **env)
    api.quiet(1)
    run(SCRIPT, stdin=_status(41.2, 10.4), **env)  # 1.2 from the last SENT value
    assert len(api.wait(2)) == 2 and api.bodies[1]["ctx"] == 41.2
    run(SCRIPT, stdin=_status(41.2, 11.4), **env)  # a window moved a point
    assert len(api.wait(3)) == 3
    f = run.state_dir / "usage-sent-agent-x-1.json"
    state = json.loads(f.read_text())
    assert state["ctx"] == 41.2 and "token" not in f.read_text()
    state["at"] -= 61
    f.write_text(json.dumps(state))
    run(SCRIPT, stdin=_status(41.2, 11.4), **env)
    assert len(api.wait(4)) == 4


def test_tap_sends_a_model_switch_at_once_and_the_same_model_not_again(run, api):
    """#688: the model is sent with the numbers; a switch is sent at once, the same model
    within the minute not again (the server posts one line per real switch)."""
    env = {"CB_MM_BOT_USERNAME": "agent-x-1", **api.env}

    def status(model):
        body = json.loads(_status(40))
        body["model"] = {"id": "claude-opus-5-5", "display_name": model}
        return json.dumps(body)

    run(SCRIPT, stdin=status("Opus 5.5"), **env)
    assert api.wait(1)[0]["model"] == "Opus 5.5"
    run(SCRIPT, stdin=status("Opus 5.5"), **env)
    api.quiet(1)
    run(SCRIPT, stdin=status("Sonnet 5.5"), **env)
    assert len(api.wait(2)) == 2 and api.bodies[1]["model"] == "Sonnet 5.5"


def test_tap_sends_nothing_when_the_throttle_file_cannot_be_written(run, api):
    """Review of #161: no state file, no throttle: not one call a second."""
    run.state_dir.mkdir(parents=True, exist_ok=True)
    run.state_dir.chmod(0o500)  # nothing can be written there
    try:
        r = run(SCRIPT, stdin=_status(40, 10), CB_MM_BOT_USERNAME="agent-x-1", **api.env)
        assert r.code == 0 and r.stdout == "agent-x-1 ?"
        api.quiet(0)
    finally:
        run.state_dir.chmod(0o700)


def test_tap_never_waits_for_a_dead_endpoint(run):
    """RT-6.10 step 3: a server that does not answer, or is not there, costs
    the status line nothing: prompt, exit 0, the usual output."""
    hang = _Usage(hang=True)
    try:
        for env in (hang.env, {"MM_BUS_ENDPOINT": "http://127.0.0.1:9", "MM_BUS_KEY": "k"}):
            t = time.time()
            r = run(SCRIPT, stdin=_status(50), CB_MM_BOT_USERNAME="agent-x-1", **env)
            assert r.code == 0 and r.stdout == "agent-x-1 ?" and r.stderr == ""
            assert time.time() - t < 1.0
    finally:
        hang.srv.shutdown()


def test_tap_reports_for_a_session_without_a_bot(run, api):
    """RT-6.10 step 3: without a bot the NATS name names the throttle file, and the numbers
    go to the server the endpoint file names, as for a session with one."""
    run.state_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(b"s").hexdigest()[:16]
    (run.state_dir / f"endpoint-sid-{key}.env").write_text(
        f"CB_BUS_ENDPOINT={api.env['MM_BUS_ENDPOINT']}\nCB_BUS_KEY={api.env['MM_BUS_KEY']}\n"
        f"CB_BUS_PID={os.getpid()}\nCB_STATE_KEY={NATS_NAME}\n")
    r = run(SCRIPT, stdin=_status(33), CB_MM_BOT_USERNAME=None, CB_MM_BOT_USER_ID=None)
    assert r.stdout == f"{NATS_NAME} ?"
    assert api.wait(1)[0]["ctx"] == 33
    assert (run.state_dir / f"usage-sent-{NATS_NAME}.json").exists()


def test_tap_finds_the_server_by_its_endpoint_file(run, api):
    """RT-6.17: no MM_BUS_ENDPOINT in the status line's environment, the endpoint
    file of the session (keyed on the JSON's session_id) tells."""
    run.state_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(b"s").hexdigest()[:16]
    (run.state_dir / f"endpoint-sid-{key}.env").write_text(
        f"MM_BUS_ENDPOINT={api.env['MM_BUS_ENDPOINT']}\nMM_BUS_KEY={api.env['MM_BUS_KEY']}\n")
    run(SCRIPT, stdin=_status(20), CB_MM_BOT_USERNAME="agent-x-1")
    assert api.wait(1)[0]["ctx"] == 20


def test_the_readable_name_shows_beside_the_nats_name(run):
    """#413 (ADR-018): the endpoint file's MM_AGENT_ALIAS, when the own record states
    one, shows as "<alias> (<NATS name>)" — the hash stays addressable; without the
    field the NATS name is the whole name, as before."""
    _botless(run, "sess-alias", os.getpid())
    key = hashlib.sha1(b"sess-alias").hexdigest()[:16]
    f = run.state_dir / f"endpoint-sid-{key}.env"
    f.write_text(f.read_text() + "MM_AGENT_ALIAS=alice-ai-agent-bus-q7xk\n")
    r = run(SCRIPT, stdin=json.dumps({"session_id": "sess-alias"}),
            CB_MM_BOT_USERNAME=None, CB_MM_BOT_USER_ID=None)
    assert r.stdout == "alice-ai-agent-bus-q7xk (" + NATS_NAME + ") ?"
    # a malformed one shows nothing: the form check holds the line
    f.write_text(f.read_text().replace("alice-ai-agent-bus-q7xk", "Not A Name"))
    r = run(SCRIPT, stdin=json.dumps({"session_id": "sess-alias"}),
            CB_MM_BOT_USERNAME=None, CB_MM_BOT_USER_ID=None)
    assert r.stdout == f"{NATS_NAME} ?"


# --- the bus from the server's status file (RT-6.10 step 3, statusfile.py) ---


def _status_file(run, sid: str, **fields) -> None:
    """The file a running MCP server writes: status-sid-<sha1(sid)>.json, schema v1."""
    run.state_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(sid.encode()).hexdigest()[:16]
    body = {"v": 1, "written_at": int(time.time()), "name": "xkop", "conn": "online", "why": None,
            "home": None, "crown": False, "agents": 0, "unread": 0, "asks": 0,
            "last_home_at": None, "release": None, **fields}
    (run.state_dir / f"status-sid-{key}.json").write_text(json.dumps(body))


def _line(run, sid: str = "sess-st", *args: str) -> str:
    r = run(SCRIPT, *args, stdin=json.dumps({"session_id": sid}), CB_MM_BOT_USERNAME=None,
            CB_MM_BOT_USER_ID=None)
    assert r.code == 0 and r.stderr == ""
    return r.stdout


def test_the_status_file_shows_the_whole_bus(run):
    _status_file(run, "sess-st", crown=True, home="~ai-agent-bus-dev", agents=4, unread=2, asks=1,
                 last_home_at=int(time.time()) - 185)
    assert _line(run) == "👑 xkop ● ~ai-agent-bus-dev 👥4 ✉2 🙋1 ↓3m"


def test_a_quiet_session_leaves_the_zeros_out(run):
    _status_file(run, "sess-st", home="~choirbus", agents=2)
    assert _line(run) == "xkop ● ~choirbus 👥2"


def test_a_broken_session_says_why_and_what_fixes_it(run):
    _status_file(run, "sess-st", conn="off", why="login", home="~choirbus", agents=3)
    assert _line(run) == "xkop ○ login → /choirbus:join"
    _status_file(run, "sess-st", conn="off", why="stale")
    assert _line(run) == "xkop ○ stale"


def test_a_waiting_login_shows_a_key(run):
    """#1260, RT-6.34 step 10: while an approval waits (this session's or another's on the store)
    the line says so plainly; a failed login stays `○ login → /choirbus:join`."""
    _status_file(run, "sess-st", conn="connecting", why="login")
    assert _line(run) == "xkop ◐ 🔑 login waiting"
    _status_file(run, "sess-st", conn="connecting", why="handshake")
    assert _line(run) == "xkop ◐ handshake"


def test_connecting_and_a_newer_release(run):
    _status_file(run, "sess-st", conn="connecting", home="~choirbus", release="0.131.0")
    assert _line(run) == "xkop ◐ ~choirbus ⬆0.131.0"


@pytest.mark.parametrize(("ago", "shown"), [(45, ("45s", "46s", "47s")), (7200, ("2h",)), (90000, ("1d",))])
def test_the_age_of_the_last_post(run, ago, shown):
    _status_file(run, "sess-st", last_home_at=int(time.time()) - ago)
    assert _line(run) in {f"xkop ● ↓{s}" for s in shown}  # a slow run may pass a second or two


def test_a_stale_file_shows_a_question_mark_never_green(run):
    """A server that stopped renewing its file (90 s) is not taken at its word: no dot, no crown."""
    _status_file(run, "sess-st", crown=True, written_at=int(time.time()) - 91)
    assert _line(run) == "xkop ?"


def test_an_unreadable_file_and_a_missing_one(run):
    _status_file(run, "sess-st")
    key = hashlib.sha1(b"sess-st").hexdigest()[:16]
    (run.state_dir / f"status-sid-{key}.json").write_text("{not json")
    assert _line(run) == ""  # no name known anywhere: nothing, as off the bus
    _botless(run, "sess-st", os.getpid())
    assert _line(run) == f"{NATS_NAME} ?"
    (run.state_dir / f"status-sid-{key}.json").unlink()
    assert _line(run) == f"{NATS_NAME} ?"


def test_a_field_of_the_wrong_form_shows_nothing_of_it(run):
    """Every field is checked for its form: no control character reaches the terminal."""
    _status_file(run, "sess-st", name="x\x1b[31m", home="~a b", agents="4", release="1.2")
    assert _line(run) == "●"


def test_the_usage_tap_is_unchanged_with_a_status_file(run, api):
    """--usage-only still prints nothing and reports, whatever the status file says."""
    _status_file(run, "s", conn="off", why="login")
    stdin = json.loads(_status(33)) | {"session_id": "s"}
    r = run(SCRIPT, "--usage-only", stdin=json.dumps(stdin), CB_MM_BOT_USERNAME="agent-x-1", **api.env)
    assert r.code == 0 and r.stdout == "" and r.stderr == ""
    assert api.wait(1)[0]["ctx"] == 33


def test_the_file_is_found_like_the_endpoint_after_clear(run):
    """After /clear or a resume the input names a new id; the server keeps the one of its start,
    which the environment has (ADR-038 point 8): the file is found beside its endpoint file."""
    _status_file(run, "sess-a", home="~choirbus")
    key = hashlib.sha1(b"sess-a").hexdigest()[:16]
    (run.state_dir / f"endpoint-sid-{key}.env").write_text(
        f"CB_BUS_ENDPOINT=http://127.0.0.1:9\nCB_BUS_KEY=k\nCB_BUS_PID={os.getpid()}\n")
    r = run(SCRIPT, stdin=json.dumps({"session_id": "sess-b"}), CB_MM_BOT_USERNAME=None,
            CB_MM_BOT_USER_ID=None, CLAUDE_CODE_SESSION_ID="sess-a")
    assert r.code == 0 and r.stdout == "xkop ● ~choirbus"


def test_without_an_endpoint_file_the_inputs_id_names_the_file(run):
    """The server ended and removed its endpoint file: its last word is found by the input's id."""
    _status_file(run, "sess-st", conn="off", why="stopped")
    r = run(SCRIPT, stdin=json.dumps({"session_id": "sess-st"}), CB_MM_BOT_USERNAME=None,
            CB_MM_BOT_USER_ID=None, CLAUDE_CODE_SESSION_ID="sess-other")
    assert r.stdout == "xkop ○ stopped"  # no join hint: a restart fixes it


def test_a_file_from_the_future_is_stale_too(run):
    _status_file(run, "sess-st", written_at=int(time.time()) + 120)
    assert _line(run) == "xkop ?"
    _status_file(run, "sess-st", written_at=int(time.time()) + 30)
    assert _line(run) == "xkop ●"


def test_codex_tmux_selects_only_a_unique_pane_thread(run, tmp_path):
    sid = "019abcd0-0000-7000-8000-0123456789ab"
    state = run.state_dir
    state.mkdir(parents=True, exist_ok=True)
    file = state / f"status-codex-{sid}.json"
    fields = {"v": 1, "name": "alpha", "conn": "online", "home": "~work", "unread": 2,
              "written_at": int(time.time())}
    file.write_text(json.dumps(fields))
    tmux = tmp_path / "tmux"
    tmux.write_text('#!/bin/sh\n[ "$*" = "display-message -p -t %2 #{pane_title}" ] && echo "$TEST_TITLE"\n')
    tmux.chmod(0o755)

    def render(title):
        result = run("cli/choirbus-codex-tmux.sh", "%2", TEST_TITLE=title, PATH=f"{tmp_path}:{os.environ['PATH']}")
        assert result.code == 0, result.stderr
        return result.stdout

    short = sid[:29] + "..."
    assert render(short) == render(sid) == "alpha ● ~work ✉2"
    assert render("shell") == ""
    assert render("019abcd0-0000-7000-8000-11111...") == ""
    file.write_text(json.dumps(dict(fields, written_at=1)))
    assert render(short) == "alpha ?"
    file.with_name(f"status-codex-{sid[:-1]}c.json").write_text(json.dumps(fields))
    assert render(short) == ""
    assert render(sid) == "alpha ?"
