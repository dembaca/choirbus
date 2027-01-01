"""What waits for the agent when a Vibe turn ends (RT-6.69), asked of the session's bus server
over its hook API (RT-6.17): GET /v1/turn-end, the route the OpenCode and pi plugins ask.

The hook's payload is on stdin. When something waits, one JSON object goes to stdout: Vibe
takes its `deny` as a retry and gives the `reason` to the model as a user message. Every
other way out prints nothing, and the turn ends: no server, no bus session, no answer, a file
that cannot be written. Stdlib only; run by turn-end.sh.

Which server is this session's, the Vibe process's pid and the folder the plugin serves say
(CB_VIBE_PID, #532): that process starts the plugin's MCP server and runs the hooks as its own
children, and it outlives /clear and /resume, so its pid names one session and its files — never
the folder alone, which two sessions of one project share, and never the number alone, which
comes round again after a reboot (RT-6.10: never another session's file).

Vibe allows a turn three retries, for all hooks together, and drops a fourth `deny` unseen.
So the turn's state is kept in $PLUGIN_DATA/turn-end, one file per session while a turn is
held: after three retries the server is not asked again, and the posts a reason names are
marked (POST /v1/reminded) only when the turn ends the next time, which shows that the reason
reached the model. A `deny` Vibe dropped leaves them unmarked, and the next turn asks again.

After the ask, the same run reports the session's context numbers to POST /v1/usage, read
from Vibe's own session file (context_usage.py, #1906): after the answer is printed, fail-closed,
never holding or failing the turn — the call capped at a second (REPORT_SEC), as the Claude Code
status line caps its background count, inside the deadline the ask left.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import stat
import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True  # Vibe keeps its copy of the plugin read-only
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import context_usage  # noqa: E402
import hook_json  # noqa: E402

#: Vibe's budget of retries per turn (_MAX_POST_AGENT_RETRIES, Vibe 3.2.1).
MAX_RETRIES = 3
#: For all calls of one run, below the hook's 10 s in hooks.toml; the Stop hook has the same.
DEADLINE_SEC = 8.0
MARK_SEC = 3.0
#: The report's own cap, as cli/choirbus-statusline.sh caps its background count
#: (CB_BUS_MAX_TIME=1): a number that is not important never holds the turn for a server
#: that hangs, whatever the ask left of the deadline.
REPORT_SEC = 1.0
MAX_ANSWER = 1 << 20
_ENDPOINT = re.compile(r"http://127\.0\.0\.1:(\d{1,5})/?")


def workspace(payload: dict[str, Any]) -> str:
    """The folder this plugin's server serves: CB_WORKSPACE of its own mcp.json, where the
    installer wrote it, else the session's folder.

    It is what the hook and the server cut the folder key of this session's files from
    (state_file, #532): two Vibe sessions in one folder are told apart by their pids, and a
    process number that comes round again after a reboot by their folders."""
    return os.path.realpath(hook_json.plugin_env("CB_WORKSPACE") or payload["cwd"])


def vibe_pid() -> str:
    """The Vibe process this hook runs under (CB_VIBE_PID, hooks/hook-lib.sh), "" without one:
    a plain pid of ASCII digits above 1, as session_file.vibe_pid reads it in the server (the
    check comes before `int`, which would raise for "²")."""
    pid = os.environ.get("CB_VIBE_PID", "").strip()
    return pid if pid.isascii() and pid.isdigit() and int(pid) > 1 else ""


def state_folder() -> str:
    """The state folder of this session's files: CB_PLUGIN_STATE_DIR names another one; else the
    one under HOME, which is the session's own (Vibe hands the server no XDG_STATE_HOME)."""
    return os.environ.get("CB_PLUGIN_STATE_DIR") or os.path.join(os.environ["HOME"], ".local/state/choirbus")


def state_file(prefix: str, payload: dict[str, Any] | None = None) -> Path:
    """Where the server keyed `<prefix>` for this session (#532): the folder the plugin serves and
    the Vibe process, hashed as session_file.keyed_path and cb_bus_file key it
    (<prefix>-vibe-<folder key>-<pid>.env). `payload` names the folder without the mcp.json entry
    (workspace); without one the hook's own directory is taken, so a file of another session is
    never named by a guess."""
    folder = workspace(payload or {"cwd": os.getcwd()})
    key = hashlib.sha1(folder.encode()).hexdigest()[:16]
    return Path(state_folder()) / f"{prefix}-vibe-{key}-{vibe_pid()}.env"


def server(payload: dict[str, Any] | None = None) -> tuple[int, str] | None:
    """Port and key from the endpoint file of this session's server (RT-6.17 step 2), None
    without one. The file is keyed on the Vibe process the hook runs under and the folder the
    plugin serves (CB_VIBE_PID, #532), never on the workspace alone: two sessions in one folder
    share the workspace, and their pids keep each from reading the other's files (RT-6.10).
    Without the pid the hook finds no server and stays inert rather than fall back to a
    folder-keyed file that may belong to another session. The state folder is the one under
    HOME: Vibe hands the server no XDG_STATE_HOME. It must be this user's own directory; the key
    goes to 127.0.0.1 only."""
    pid = vibe_pid()
    if not pid:
        return None
    folder = state_folder()
    try:
        own = os.lstat(folder)
        if not stat.S_ISDIR(own.st_mode) or own.st_uid != os.geteuid():
            return None
        lines = state_file("endpoint", payload).read_text().splitlines()
    except OSError:
        return None
    values = dict(line.split("=", 1) for line in lines if "=" in line)
    at = _ENDPOINT.fullmatch(values.get("CB_BUS_ENDPOINT", ""))
    return (int(at[1]), values["CB_BUS_KEY"]) if at and values.get("CB_BUS_KEY") else None


def call(to: tuple[int, str], method: str, path: str, timeout: float,
         body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    """One call to the hook API, never through a proxy: its status and answer, 0 for none."""
    port, key = to
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=max(timeout, 0.1))
    try:
        link.request(method, path, body=None if body is None else json.dumps(body),
                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        reply = link.getresponse()
        got = json.loads(reply.read(MAX_ANSWER))
        return (reply.status, got) if isinstance(got, dict) else (0, {})
    except (OSError, ValueError, http.client.HTTPException):
        return 0, {}
    finally:
        link.close()


def last_end(payload: dict[str, Any] | None = None) -> Path:
    """When the main agent's last turn ended (epoch ms), one file per session: the wake loop asks
    what came since in this session (wake.py). The folder the plugin serves and the Vibe process
    name it, as the server names this session's files (state_file, #532): two sessions in one
    folder share $PLUGIN_DATA, and with one file for both, a pass that finds nothing yet would
    count for the other session too, and its plain post would never wake it."""
    folder = workspace(payload or {"cwd": os.getcwd()})
    key = hashlib.sha1(folder.encode()).hexdigest()[:16]
    return Path(os.environ["PLUGIN_DATA"]) / f"last-end-vibe-{key}-{vibe_pid()}"


#: `turn-end/` files of ended sessions are removed once untouched for this long (7 days).
SWEEP_AFTER_SEC = 7 * 86400
#: `last-end` files wait longer (30 days): the files are tiny, one per session, and losing a wake
#: without anyone noticing is worse than keeping a few more files for three weeks. Another
#: container's process is not visible at all, so its pid reads dead — the age rule is what
#: protects that session's file; a PermissionError (visible, but another user's) counts as alive.
LAST_END_AFTER_SEC = 30 * 86400
_LAST_END_NAME = re.compile(r"^last-end-vibe-[0-9a-f]{16}-(\d+)(\.tmp)?$")
_TURN_NAME = re.compile(r"^[0-9a-f]{16}\.(json|tmp)$")


def _pid_alive(pid: str) -> bool:
    """Whether the Vibe process still lives. Another container's process is not visible at all,
    so its pid reads dead (ProcessLookupError) — the age rule is what protects that file; a
    PermissionError (visible, but another user's) counts as alive as well. Any other OSError
    keeps the file too."""
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError, ValueError):
        return True
    return True


def _untouched(path: Path, now: float, after: float) -> bool:
    """Whether the file was not touched for `after` seconds; unreadable means keep."""
    try:
        return now - path.lstat().st_mtime > after
    except OSError:
        return False


def _remove_file(path: Path) -> None:
    """Only a regular file goes: links and folders are left alone, a file that vanished meanwhile
    is fine, and any OSError is swallowed — the cleanup never disturbs the turn end."""
    try:
        if stat.S_ISREG(path.lstat().st_mode):
            path.unlink()
    except OSError:
        pass


def sweep_ended(now: float | None = None) -> None:
    """Remove the files of sessions that are over, in the plugin's data folder: a
    `last-end-vibe-<folder key>-<pid>` whose Vibe process is dead AND that is untouched for
    LAST_END_AFTER_SEC, and `turn-end/<session>.json` plus a crash-left `.tmp` by age alone
    (SWEEP_AFTER_SEC for `turn-end/`, LAST_END_AFTER_SEC for a `last-end` `.tmp`; a normal turn
    end removes its own already, `Turn.over`). Any OSError is swallowed."""
    now = time.time() if now is None else now
    data = os.environ.get("PLUGIN_DATA")
    if not data:
        return
    try:
        for entry in Path(data).iterdir():
            m = _LAST_END_NAME.match(entry.name)
            if not m:
                continue
            if m.group(2) or not _pid_alive(m.group(1)):  # a crash .tmp: age alone; else dead pid
                if _untouched(entry, now, LAST_END_AFTER_SEC):
                    _remove_file(entry)
        for entry in (Path(data) / "turn-end").iterdir():
            if _TURN_NAME.match(entry.name) and _untouched(entry, now, SWEEP_AFTER_SEC):
                _remove_file(entry)
    except OSError:
        pass


def note_end(payload: dict[str, Any] | None = None) -> int:
    sweep_ended()  # the files of ended sessions; its swallowed OSErrors never disturb this end
    now = int(time.time() * 1000)
    new = last_end(payload).with_suffix(".tmp")
    new.write_text(str(now))
    os.replace(new, last_end(payload))
    return now


class Turn:
    """What this turn's earlier ends asked: retries, drain rounds, the sign-off, the posts named
    (`told`) and those of them not yet marked at the server (`unmarked`)."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.id = str(payload["turn_id"])
        session = hashlib.sha1(str(payload["session_id"]).encode()).hexdigest()[:16]
        self.file = Path(os.environ["PLUGIN_DATA"]) / "turn-end" / f"{session}.json"
        try:
            kept = json.loads(self.file.read_text())
        except (OSError, ValueError):
            kept = {}
        if not isinstance(kept, dict) or kept.get("turn") != self.id:
            kept = {}  # an earlier turn's: what it did not mark is asked again
        self.retries = int(kept.get("retries", 0))
        self.drains = int(kept.get("drains", 0))
        self.signoff = bool(kept.get("signoff"))
        self.told: list[str] = list(kept.get("told", []))
        self.unmarked: list[str] = list(kept.get("unmarked", []))

    def save(self) -> None:
        self.file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        new = self.file.with_suffix(".tmp")
        new.write_text(json.dumps({"turn": self.id, "retries": self.retries, "drains": self.drains,
                                   "signoff": self.signoff, "told": self.told, "unmarked": self.unmarked}))
        os.replace(new, self.file)

    def over(self) -> None:
        self.file.unlink(missing_ok=True)

    def query(self) -> str:
        """No push: the bus cannot wake an idle Vibe session. Only a prompt of the person, or of a
        loop they set up (wake.py), starts a turn."""
        return (f"/v1/turn-end?drains={self.drains}&signoff_asked={int(self.signoff)}"
                "&by_bus=0&push=0&unanswered=1")

    def hold(self, got: dict[str, Any]) -> bool:
        """Notes the retry this answer asks for; False when it asks for none."""
        action, posts = got.get("action"), [str(p) for p in got.get("posts") or []]
        if action not in ("drain", "answer", "signoff") or not got.get("reason"):
            return False
        if action == "answer" and set(posts) <= set(self.told):
            return False  # named in this turn already: the mark did not go through
        self.retries += 1
        self.drains += action == "drain"
        self.signoff = self.signoff or action == "signoff"
        self.unmarked = [p for p in posts if p not in self.told]
        self.told += self.unmarked
        return True


def ask(payload: dict[str, Any]) -> tuple[str, dict[str, str] | None]:
    """What came of it, for the log, and the hook's answer when the turn is held."""
    if payload.get("parent_session_id"):
        # A sub-agent or a forked session (#532): it runs in its parent's process, so the pid
        # tie would hand it the parent's bus. It stays off it, as the tools' guard has it.
        return "sub-agent", None
    until = time.monotonic() + DEADLINE_SEC
    turn = Turn(payload)
    to = server(payload)
    if to is None:
        turn.over()
        return "no server", None
    if turn.unmarked:  # this end follows our retry, so the model has read which posts they are
        call(to, "POST", "/v1/reminded", MARK_SEC, {"post_ids": turn.unmarked})
        turn.unmarked = []
    if turn.retries >= MAX_RETRIES:
        turn.over()
        return "no retry left", None
    turn.save()  # before the question: the server counts a sign-off as asked once it answers
    status, got = call(to, "GET", turn.query(), until - time.monotonic())
    if status != 200 or not turn.hold(got):
        turn.over()
        return (str(got.get("action")) if status == 200 else f"status {status}"), None
    turn.save()
    said = {"decision": "deny", "reason": str(got["reason"])}
    if got.get("banner"):
        said["system_message"] = str(got["banner"])
    return str(got["action"]), said


def report(payload: dict[str, Any], deadline: float) -> str:
    """The session's context numbers to the server's /v1/usage, after the turn's real work
    (#1906), as a fixed word for the log.

    Never delays, holds or fails the end of a turn: it runs in the time ask() left of this
    hook's deadline, the call capped at REPORT_SEC, and every failure sends nothing. A sub-agent's
    turn reports nothing
    (parent_session_id): it runs in its parent's process and would report the parent's
    session with a child's numbers. Only the two numbers leave Vibe's file
    (context_usage.pair); the word here is fixed, never file content.
    """
    if payload.get("parent_session_id"):
        return "sub-agent"
    left = deadline - time.monotonic()
    if left <= 0:
        return "no time"
    to = server(payload)
    if to is None:
        return "no server"
    transcript = payload.get("transcript_path")
    if not isinstance(transcript, str) or not transcript:
        return "no transcript"
    got = context_usage.pair(transcript)
    if got is None:
        return "no numbers"
    total, window = got
    status, _ = call(to, "POST", "/v1/usage", min(left, REPORT_SEC),
                     {"ctx": context_usage.percent(total, window), "ctx_size": window})
    return "reported" if status == 200 else f"status {status}"


def main() -> None:
    payload = hook_json.read()
    deadline = time.monotonic() + DEADLINE_SEC
    try:
        note_end(payload)  # held or not: the end that follows a retry notes a later one
        came, said = ask(payload)
    except Exception as exc:  # noqa: BLE001 — whatever fails, the turn ends as without the bus
        came, said = f"failed: {type(exc).__name__}", None
    if said:
        print(json.dumps(said), flush=True)
    try:
        ctx = report(payload, deadline)
    except Exception as exc:  # noqa: BLE001 — whatever fails, the turn ends without the report
        ctx = f"failed: {type(exc).__name__}"
    hook_json.write_log("turn_end", {**payload, "bus": came, "ctx": ctx})


if __name__ == "__main__":
    main()
