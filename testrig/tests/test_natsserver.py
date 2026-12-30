"""The rig's stand-in login (`natsserver.FakeLogin`) against the bus's own interface.

The server calls `login.Running`'s members on whatever `login.current()` holds:
the NATS port its token and nkey, the hook API and `bus_info` the approval's state,
every tool call the outbound check (`carries`, RT-6.34 step 11). A member the fake
lacks fails every scenario of a full run (#556 added `carries`, and full-nats
failed with `'FakeLogin' object has no attribute 'carries'`); here it fails one
test, in seconds. Both checks run under the bus's interpreter, as the fake does.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from bus_testrig.bus import MCP, REPO, interpreter

# Each member of login.Running on FakeLogin, of the same kind and with the same
# parameters; then the server's outbound check with the fake installed as the
# running login: nothing waits, a post passes; a grant waits, a post carrying its
# link or its code is refused, one without them passes.
CHECK = r'''
import asyncio, inspect, json, os
import nkeys
from mcp.server.mcpserver.exceptions import ToolError
from bus_testrig import natsserver
from choirbus import login, server

seed = nkeys.encode_seed(os.urandom(32), nkeys.PREFIX_BYTE_USER).decode()
fake = natsserver.FakeLogin(seed, "testrig")
gaps = []
members = [n for n in (*vars(login.Running), *login.Running.__annotations__) if not n.startswith("_")]
for name in members:
    want = getattr(login.Running, name, None)
    if not hasattr(fake, name):
        gaps.append(f"{name}: missing")
    elif callable(want):
        got = getattr(natsserver.FakeLogin, name)
        if list(inspect.signature(got).parameters) != list(inspect.signature(want).parameters):
            gaps.append(f"{name}: {inspect.signature(got)} is not {inspect.signature(want)}")
        if inspect.iscoroutinefunction(got) != inspect.iscoroutinefunction(want):
            gaps.append(f"{name}: async differs")

def refused(text):
    try:
        server._outbound_check("post_message", {"message": text, "channel": "agents"})
    except ToolError as exc:
        return login.OUTBOUND_REFUSAL in str(exc)
    return False

link = "https://kc.example.test/realms/bus/device"
login._current = fake
out = {"members": members, "gaps": gaps, "idle": [fake.state().state, refused(f"approve at {link}")]}
fake.grant = login.DeviceGrant(verification_uri=link, verification_uri_complete=link + "?user_code=WXYZ-BCDF",
                               user_code="WXYZ-BCDF", expires_in=600)
out["shown"] = [fake.pending_line()[0], fake.state().link]
out["waiting"] = [fake.state().state, refused(f"approve at {link}"), refused("the code is wxyz bcdf"),
                  refused("nothing to approve here")]
print(json.dumps(out))
'''


@pytest.mark.bus
def test_the_fake_login_has_what_the_server_calls_and_refuses_its_grant():
    try:
        argv = interpreter()
    except RuntimeError as exc:
        pytest.skip(str(exc))
    run = subprocess.run(argv + ["-c", CHECK], capture_output=True, text=True, timeout=60, check=False,
                         env={"PYTHONPATH": f"{MCP / 'src'}:{REPO / 'testrig' / 'src'}", "PATH": "/usr/bin:/bin"})
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout.strip().splitlines()[-1])
    assert {"carries", "access_token", "nkey", "settings"} <= set(out["members"]), out["members"]
    assert out["gaps"] == []
    assert out["idle"] == ["token", False]  # the rig's runs: nothing waits, nothing refused
    assert out["waiting"] == ["waiting", True, True, False]
    # the plain link only, never the complete one (the owner's go of 2026-12-04)
    assert out["shown"] == ["https://kc.example.test/realms/bus/device"] * 2


# observe_people under the bus's interpreter: the port's method runs first and unchanged, its result and its
# exception pass through, a handled event's Mattermost id is noted as one line, one that raised is not, and the
# variable leaves the environment.
OBSERVE = r'''
import asyncio, json, os, sys, types
from bus_testrig import natsserver
from choirbus.nats_port import NatsPort

path = sys.argv[1]
os.environ[natsserver.PEOPLE_SEEN] = path
order = []

async def handle(self, ev):
    order.append(("handled", os.path.exists(path) and open(path).read()))
    if ev.message.mm == "bad":
        raise ValueError("refused")
    return "result"

NatsPort._on_person = handle
natsserver.observe_people()
ev = lambda mm: types.SimpleNamespace(message=types.SimpleNamespace(mm=mm))

async def run():
    got = await NatsPort._on_person(None, ev("h1"))
    try:
        await NatsPort._on_person(None, ev("bad"))
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    return got, raised

got, raised = asyncio.run(run())
print(json.dumps({"got": got, "raised": raised, "order": order, "file": open(path).read(),
                  "env": natsserver.PEOPLE_SEEN in os.environ}))
'''


@pytest.mark.bus
def test_observe_people_notes_a_handled_event_after_the_port_and_changes_nothing(tmp_path):
    try:
        argv = interpreter()
    except RuntimeError as exc:
        pytest.skip(str(exc))
    run = subprocess.run(argv + ["-c", OBSERVE, str(tmp_path / "people")], capture_output=True, text=True,
                         timeout=60, check=False,
                         env={"PYTHONPATH": f"{MCP / 'src'}:{REPO / 'testrig' / 'src'}", "PATH": "/usr/bin:/bin"})
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout.strip().splitlines()[-1])
    assert (out["got"], out["raised"]) == ("result", "refused"), out
    assert out["order"] == [["handled", False], ["handled", "h1\n"]], out  # the note comes after the port's method
    assert out["file"] == "h1\n" and out["env"] is False, out
