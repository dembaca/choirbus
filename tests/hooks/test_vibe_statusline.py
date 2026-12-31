"""The Vibe plugin's status line (vibe/hooks/statusline.sh), read from this session's files alone.

Vibe's footer is fixed, so the bus's status line arrives as the turn-end note of a post_agent
hook: the status file the session's MCP server writes, keyed on the folder the plugin serves and
on the Vibe process the hook runs under (#532). The folder comes from the installed mcp.json —
which json.dumps wrote, so a path that is not ASCII stands there escaped (`/w/B\\u00fcro`) — and a
reader that takes the text as it stands cuts the key from the escape: the file is never found and
the line silently disappears. No Vibe and no bus is needed here.

    uv run --directory mcp pytest ../tests/hooks/test_vibe_statusline.py -q
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: A project folder that is not ASCII, as the tests/vibe world may hold one: two bytes in UTF-8,
#: which json.dumps writes as an escape.
PROJECT = "Büro"


def _installed(tmp_path: Path, folder: Path) -> Path:
    """A plugin as scripts/vibe-plugin-install.sh leaves it: the hooks and its mcp.json."""
    plugin = tmp_path / "plugin"
    shutil.copytree(ROOT / "vibe", plugin, ignore=shutil.ignore_patterns("skills", "__pycache__"))
    (plugin / "mcp.json").write_text(json.dumps(
        {"mcpServers": {"choirbus-vibe": {"env": {"CB_WORKSPACE": str(folder)}}}}, indent=2) + "\n")
    return plugin


def test_a_folder_that_is_not_ascii_names_the_status_file(tmp_path: Path) -> None:
    """#532 review: the key is cut from the folder, never from the escape json.dumps wrote."""
    project = (tmp_path / "w" / PROJECT).resolve()
    project.mkdir(parents=True)
    plugin = _installed(tmp_path, project)
    manifest = (plugin / "mcp.json").read_text()
    assert PROJECT not in manifest and "\\u00fc" in manifest, manifest  # the escape is the point
    state = tmp_path / "home/.local/state/choirbus"
    state.mkdir(parents=True)
    key = hashlib.sha1(str(project).encode()).hexdigest()[:16]
    #: The hooks' $PPID is this process: the hook runs as Vibe's child, the test as its parent.
    pid = str(os.getpid())
    (state / f"status-vibe-{key}-{pid}.json").write_text(json.dumps(
        {"written_at": int(time.time()), "conn": "off", "why": "login", "name": "nova"}))
    got = subprocess.run(["sh", str(plugin / "hooks/statusline.sh")],
                         input=json.dumps({"hook_event_name": "post_agent", "cwd": str(project),
                                           "session_id": "v-1"}),
                         env={"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"),
                              "PLUGIN_ROOT": str(plugin), "PLUGIN_DATA": str(tmp_path / "data")},
                         capture_output=True, text=True, timeout=30)
    assert got.returncode == 0, got.stderr
    said = json.loads(got.stdout) if got.stdout.strip() else {}
    assert said.get("system_message") == "nova \u25cb login \u2192 /choirbus-join", got.stdout
