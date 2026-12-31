"""The person's /choirbus-join under Vibe (RT-6.34 step 10, #532): the lines of
cli/choirbus-login.sh for the person alone — never the model, never the log.

vibe/hooks/pre-agent.sh hands this the payload of the exact prompt `/choirbus-join`
(or `/choirbus-join again`) and turns what this prints into the deny's `system_message`:
the transcript shows it to the person, and the model never sees it, not later either, also
after a resume (tests/vibe/test_vibe_join.py). The lines are the script's one copy — the same
lines Claude Code's /choirbus:join shows, whose wording the OpenCode plugin and the pi
extension share (tests/vectors/login-lines.json): a waiting login's link and code first
(#1260), then whether this session is on the bus (also the warning of a login that ended,
#1617), the NATS login state with its start errors, and without a server the script's own
causes with the last start's failure and its next step (#825). The script finds this
session's server as under Claude Code (RT-6.17); its path stands in plugin-env.sh, written by
the installer (scripts/vibe-plugin-install.sh), and this adds the workspace of the plugin's
mcp.json as CB_WORKSPACE, and CB_JOIN_URL and CB_SETTINGS_URL from it, whose values the
script never prints; and it hands the Vibe process's pid on as CB_VIBE_PID, the number the
script and the hooks key this session's files on (#532). A VIBE_SESSION the shell that started
`vibe` inherited goes too: with it the script would take its own parent — this hook — for that
process and find no server, where CB_VIBE_PID is the number it wants. Nothing is marked
shown (no POST /v1/login/shown): a call that hangs before the lines are printed would lose
them to this process's alarm, and Claude Code's command makes none either. Whatever `vibe`
was started with, the script sees this session's server only: the variables of another
harness's shell (a Claude Code session id, another project, an endpoint, another state
folder) are SCRUBbed out, and without a server our own first line answers, not the script's
Claude-Code advice.
Stdlib only; run by pre-agent.sh.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True  # Vibe keeps its copy of the plugin read-only
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hook_json  # noqa: E402
import turn_end  # noqa: E402

#: This process ends after so long, whatever it waits for: below the hook's 10 s in hooks.toml.
LIMIT_SEC = 8
#: The prompt, exactly; `again` asks for a new approval (at most 4 an hour, the server decides).
COMMAND = "/choirbus-join"
#: The script's bus line, by its first bytes (RT-6.2 step 6: no mark as a literal).
ON_BUS = ("\u2713 On the bus", "! Still connected")     # the session is on the bus
OFF_BUS = ("\u2717 Not on the bus", "\u21bb Joining again")  # it is not
NO_SERVER = "No MCP server of this session answers"
#: What the person reads instead of the script's no-server lines: true whether the bus session
#: never started or its server died, and the script's fixes name Claude Code's /mcp, not Vibe.
NOT_STARTED = ("No bus session answers here: the agent starts it with its first bus tool "
               "call. Send any message, then type /choirbus-join again.")
#: What never reaches the script (cli/choirbus-lib.sh reads each before CB_WORKSPACE): a
#: shell that started `vibe` may hold another harness's or another session's leftovers,
#: which would have the script show a login that is not this session's
#: (tests/vibe/test_vibe_join.py). CB_BUS_ENDPOINT/CB_BUS_KEY are the script's env fallback;
#: VIBE_SESSION is a Vibe the shell started from, whose process is not this session's
#: (cb_vibe_pid takes its parent then, and this hook's CB_VIBE_PID is the one to read).
SCRUB = ("CLAUDE_CODE_SESSION_ID", "CB_HOOK_SESSION_ID", "CLAUDE_PROJECT_DIR",
         "CURSOR_PROJECT_DIR", "CB_BUS_ENDPOINT", "CB_BUS_KEY", "OPENCODE_SESSION_ID",
         "PI_SESSION_ID", "XDG_STATE_HOME", "VIBE_SESSION")


def mcp_env() -> dict[str, str]:
    """CB_JOIN_URL and CB_SETTINGS_URL as the installer wrote them into the plugin's mcp.json:
    the script's lines without a server then tell the truth about the join, and its console
    check can match the endpoint file (cli/choirbus-lib.sh). Their values never print."""
    try:
        servers = json.loads((Path(os.environ["PLUGIN_ROOT"]) / "mcp.json").read_text())["mcpServers"]
        env = servers["choirbus-vibe"]["env"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return {name: env[name] for name in ("CB_JOIN_URL", "CB_SETTINGS_URL")
            if isinstance(env.get(name), str) and env[name]}


def state_of(lines: list[str]) -> str:
    """One word of state for the hook log, read from the script's own line prefixes: never
    a link, a code or a reason."""
    if any(line.startswith(NO_SERVER) for line in lines):
        return "no server"
    on = any(line.startswith(ON_BUS) for line in lines)
    off = any(line.startswith(OFF_BUS) for line in lines)
    state = next((line.removeprefix("Login state: ") for line in lines
                  if line.startswith("Login state: ")), "")
    bus = "on bus" if on else "off bus" if off else "? bus"
    return f"{bus}, {state}" if state else bus


def note(state: str) -> None:
    try:
        hook_json.write_log("join", {"bus": state})
    except Exception:  # noqa: BLE001 — a log that cannot be written never fails the command
        pass


def script_path() -> str:
    """The login script the installer wrote the path of; "" when this plugin has none."""
    script = os.environ.get("CB_LOGIN_SCRIPT", "")
    if not script:
        return ""
    return script if os.path.isfile(script) else ""


def script_env(payload: dict[str, Any]) -> dict[str, str]:
    """The script's environment: this process's, with the plugin's mcp.json values, and
    without another session's or another harness's leftovers, which never name ours."""
    env = {name: value for name, value in os.environ.items() if name not in SCRUB}
    env["CB_WORKSPACE"] = turn_end.workspace(payload)
    # #532: the script keys this session's files on the Vibe process, as the hooks do. SCRUB
    # never names it, so it is inherited; set here anyway, so a rebuilt env keeps it. An empty
    # one names no process, and goes.
    pid = os.environ.get("CB_VIBE_PID", "").strip()
    if pid:
        env["CB_VIBE_PID"] = pid
    else:
        env.pop("CB_VIBE_PID", None)
    return env | mcp_env()


def run_script(script: str, payload: dict[str, Any]) -> list[str]:
    """The script's lines, both streams; none when it cannot run or says nothing."""
    arg = ["again"] if str(payload.get("prompt", "")) == f"{COMMAND} again" else []
    try:
        # as Claude Code's join-command.sh: the script's words for the person, both streams
        got = subprocess.run(["bash", script, *arg], env=script_env(payload),
                             capture_output=True, text=True, timeout=LIMIT_SEC)
    except (OSError, subprocess.SubprocessError):
        return []  # no lines: the plain line answers, never the model
    return [line for line in (got.stdout + got.stderr).splitlines() if line]


def main() -> None:
    signal.alarm(LIMIT_SEC)
    payload = hook_json.read()
    script = script_path()
    if not script:
        note("no script")  # pre-agent.sh answers with its one plain line
        return
    lines = run_script(script, payload)
    if not lines:
        return
    state = state_of(lines)
    if state == "no server":
        # Under Vibe this means the bus session has not started yet, and the script's fixes
        # name Claude Code's /mcp; our sentence instead of the script's first line, the /mcp
        # advice left out, the rest (the join, the last start, a refused console) stays.
        lines = [NOT_STARTED] + [line for line in lines[1:] if "/mcp" not in line]
    print("\n".join(lines))
    note(state)


if __name__ == "__main__":
    main()
