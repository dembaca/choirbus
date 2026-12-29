"""The person's /choirbus-join under Vibe (RT-6.34 step 10, #532): the session's bus line and
NATS login state as lines for the person alone — never the model, never the log.

vibe/hooks/probe-pre-agent.sh hands this the payload of the exact prompt `/choirbus-join`
(or `/choirbus-join again`) and turns what this prints into the deny's `system_message`: the
transcript shows it to the person, and the model never sees it, not later either, also after a
resume (tests/vibe/test_vibe_join.py). The state comes from the hook API (RT-6.17): GET
/v1/login/state, POST /v1/login/again for `again`, the same answers the OpenCode plugin's and
the pi extension's loginLines() turn into lines (tests/vectors/login-lines.json); the bus line
comes first. Only named fields are shown, never the raw answer; the link and the code go out
only as a checked pair. A waiting link and code shown are marked (POST /v1/login/shown), so
the server sends no second line this login (#198). Stdlib only; run by probe-pre-agent.sh.
"""

from __future__ import annotations

import math
import os
import re
import signal
import sys
import unicodedata
from typing import Any

sys.dont_write_bytecode = True  # Vibe keeps its copy of the plugin read-only
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import probe_json  # noqa: E402
import turn_end  # noqa: E402

#: This process ends after so long, whatever it waits for: below the hook's 10 s in hooks.toml.
LIMIT_SEC = 8
#: The prompt, exactly; `again` asks for a new approval (at most 4 an hour, the server decides).
COMMAND = "/choirbus-join"
STATES = {"token", "waiting", "cooling", "error", "starting", "none"}
#: As the TS plugins check them (opencode/plugin/choirbus.ts, pi/choirbus.ts): the server checked
#: the link and the code before, this only refuses to print what is not a pair.
LINK = re.compile(r"https://\S+")
CODE = re.compile(r"[A-Za-z0-9]{4,10}(-[A-Za-z0-9]{4,10})?")
DIGITS = re.compile(r"[0-9]+")
NO_SERVER = ("The bus session has not started yet: the agent starts it with its first bus tool "
             "call — send any message, then /choirbus-join again.")
NO_STATE = "The MCP server gave no login state."


def field(answer: dict[str, Any], name: str) -> str:
    """One field as one printable line: a number in whole units, a string as it is, control
    characters dropped, at most 300 characters; "" for anything else (as the TS plugins' jq)."""
    got = answer.get(name)
    if isinstance(got, bool) or not isinstance(got, (int, float, str)):
        return ""
    text = str(math.floor(got)) if isinstance(got, float) else str(got)
    return "".join(c for c in text if unicodedata.category(c) != "Cc")[:300]


def join_lines(answer: dict[str, Any]) -> list[str]:
    """The join's lines (hostjoin.info): the source of the join URL, the console, the home and
    the owner; none when `join` is no object."""
    out: list[str] = []
    join = answer.get("join")
    if not isinstance(join, dict):
        return out

    def one(name: str) -> str:
        return field(join, name) if isinstance(join.get(name), str) else ""

    source = one("source")
    if source == "env":
        out.append("Join: from CB_JOIN_URL")
    elif source == "none":
        out.append("Join: none. Set CB_JOIN_URL, the URL from the console's \"Add agent\", "
                    "in this project's environment.")
    for name, label in (("console", "Console"), ("home", "Home"), ("owner", "Owner"),
                        ("reason", "Join refused")):
        if one(name):
            out.append(f"{label}: {one(name)}")
    return out


def link_and_code(answer: dict[str, Any]) -> list[str]:
    """The link and the code together, or neither: an https link and a device-flow code, as the
    server checked them; the person opens the link and types the code there."""
    link, code = field(answer, "link"), field(answer, "code")
    if not LINK.fullmatch(link) or not CODE.fullmatch(code):
        return []
    return [f"Link: {link}", f"Code: {code}", "To approve: open the link, log in and type the code."]


def waiting_lines(answer: dict[str, Any]) -> list[str]:
    """A waiting approval (#1260): where to approve, the link and the code, how long."""
    out: list[str] = []
    by = field(answer, "by")
    if by == "link":
        out.append("Approve at: this machine (the device login)")
    if by == "approval":
        out.append("Approve at: the responsible human's direct message")
    if by == "other":
        out.append("Approve at: another agent's session on this machine (its window shows "
                    "the link and the code)")
    out += link_and_code(answer)
    expires = field(answer, "expires_in")
    if DIGITS.fullmatch(expires):
        out.append(f"Good for: {expires} s")
    return out


def login_lines(answer: dict[str, Any]) -> list[str] | None:
    """The lines for an answer of /v1/login/state or /v1/login/again (tests/vectors/
    login-lines.json); None without a known state. A waiting approval comes first (#1260)."""
    state = field(answer, "state")
    if state not in STATES:
        return None
    out = list(waiting_lines(answer)) if state == "waiting" else []
    out += join_lines(answer)
    out.append(f"Login state: {state}")
    for name, label in (("logged_in_as", "Logged in as"), ("reason", "Reason")):
        got = field(answer, name) if isinstance(answer.get(name), str) else ""
        if got:
            out.append(f"{label}: {got}")
    again = field(answer, "again_in")
    if DIGITS.fullmatch(again):
        out.append(f"New approval possible in: {again} s")
    return out


def bus_lines(answer: dict[str, Any]) -> list[str]:
    """Whether this session is on the bus, or else why not, first of the command's lines: the
    `bus` object of /v1/login/state (hookapi._bus_line): `on_bus` with home and NATS name, else
    a reason and `joining` when this join brought a left session back (RT-6.59 step 4)."""
    bus = answer.get("bus")
    if not isinstance(bus, dict):
        return []
    if bus.get("on_bus") is True:
        name = field(bus, "name") if isinstance(bus.get("name"), str) else ""
        return [f"On the bus: yes{' as ' + name if name else ''}"]
    why = field(bus, "reason") if isinstance(bus.get("reason"), str) else ""
    if bus.get("joining") is True and not why:
        why = "joining"
    return [f"Not on the bus: {why}" if why else "Not on the bus"]


def say(lines: list[str]) -> None:
    """The lines probe-pre-agent.sh turns into the deny's system_message: the transcript shows
    them to the person, and the model never sees them (Vibe keeps a pre_agent deny's
    system_message out of every later request, also after a resume)."""
    print("\n".join(lines))


def main() -> None:
    signal.alarm(LIMIT_SEC)
    payload = probe_json.read()
    arg = str(payload.get("prompt", "")).removeprefix(COMMAND).strip()
    to = turn_end.server(payload)
    if to is None:
        say([NO_SERVER])
        note("no server")
        return
    method, path = (("POST", "/v1/login/again") if arg == "again" else ("GET", "/v1/login/state"))
    status, answer = turn_end.call(to, method, path, turn_end.DEADLINE_SEC, {})
    lines = login_lines(answer)
    out = bus_lines(answer) + (lines if lines is not None else [NO_STATE])
    if lines is not None and field(answer, "state") == "waiting" and link_and_code(answer):
        turn_end.call(to, "POST", "/v1/login/shown", turn_end.DEADLINE_SEC, {})  # no second line
    say(out)
    on = isinstance(answer.get("bus"), dict) and answer["bus"].get("on_bus") is True
    note(f"{'on' if on else 'off'} bus, {field(answer, 'state') or f'status {status}'}")


def note(bus: str) -> None:
    """One word of state for the probe log: never a link, a code or a reason."""
    try:
        probe_json.write_log("join", {"bus": bus})
    except Exception:  # noqa: BLE001 — a log that cannot be written never fails the command
        pass


if __name__ == "__main__":
    main()
