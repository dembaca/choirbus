"""The sub-agent guard of the Vibe plugin (vibe/hooks/pre-tool.sh) and the words it denies with.

SKILL.md's rule — a sub-agent stays off the bus, its parent session speaks — is enforced by
configuration here: the payload's `parent_session_id` is set inside a sub-agent, so a bus tool
called there is denied before the call runs. The guard is denied in the person's transcript too,
so its reason names the plugin, not the probe skeleton the plugin grew out of (#532).

The hook is run as hook-lib.sh runs it, with PLUGIN_ROOT in the environment and the payload on
stdin; no Vibe and no bus is needed.

    uv run --directory mcp pytest ../tests/hooks/test_vibe_guard.py -q
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "vibe"
#: The tool name a sub-agent's call carries: one of the plugin's, as the guard's match sees it.
BUS_TOOL = "mcp_choirbus_vibe_bus_info"


def _guard(payload: str) -> dict[str, Any]:
    """The guard's answer, {} for none. Its environment is the one Vibe gives a plugin hook."""
    got = subprocess.run(["sh", str(PLUGIN / "hooks/pre-tool.sh")], input=payload, text=True,
                         env={"PATH": os.environ["PATH"], "PLUGIN_ROOT": str(PLUGIN),
                              "PLUGIN_DATA": ""},
                         capture_output=True, timeout=30)
    assert got.returncode == 0, got.stderr  # a hook that fails would let the call through
    return json.loads(got.stdout) if got.stdout.strip() else {}


def _payload(**fields: Any) -> str:
    return json.dumps({"hook_event_name": "pre_tool", "tool_name": BUS_TOOL, **fields})


def test_a_sub_agents_bus_call_is_denied() -> None:
    """The guard's own rule: `parent_session_id` set means a sub-agent, and the tool is denied."""
    said = _guard(_payload(parent_session_id="p-1"))
    assert said["decision"] == "deny"
    assert "sub-agents stay off the bus" in said["reason"]
    assert BUS_TOOL in said["reason"]
    assert said["reason"].startswith("choirbus-vibe: "), said["reason"]
    assert "probe" not in said["reason"]


def test_a_call_the_guard_cannot_read_is_denied() -> None:
    """No JSON on stdin (no Python either, in the worst case): refused, never let through."""
    said = _guard("this is not the payload json")
    assert said["decision"] == "deny"
    assert "could not read this call" in said["reason"]
    assert said["reason"].startswith("choirbus-vibe: "), said["reason"]
    assert "probe" not in said["reason"]


def test_a_main_agents_call_goes_through_unasked() -> None:
    """The main agent carries no `parent_session_id`: the guard says nothing at all."""
    assert _guard(_payload()) == {}
    assert _guard(_payload(parent_session_id="")) == {}
