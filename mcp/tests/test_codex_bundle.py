"""The staged marketplace installs only the Codex plugin's runtime files."""

import json
import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CATALOG = Path(".agents/plugins/marketplace.json")
PLUGIN = Path("plugins/choirbus")
RUNTIME_FILES = {
    ".codex-plugin/plugin.json",
    "LICENSE",
    "cli/choirbus-codex-tmux.sh",
    "cli/choirbus-info.sh",
    "cli/choirbus-lib.sh",
    "cli/choirbus-listen.sh",
    "cli/choirbus-login.sh",
    "cli/choirbus-poll.sh",
    "cli/choirbus-post.sh",
    "cli/choirbus-render-status.sh",
    "cli/choirbus-status.sh",
    "cli/choirbus-statusline.sh",
    "cli/choirbus-sweep.sh",
    "cli/choirbus-symbols.sh",
    "codex/hooks.json",
    "codex/mcp.json",
    "codex/skills/choirbus-join/SKILL.md",
    "mcp/README.md",
    "mcp/pyproject.toml",
    "mcp/uv.lock",
    "skills/choirbus/SKILL.md",
    "skills/choirbus/channels.md",
    "skills/choirbus/coordinator.md",
    "skills/choirbus/runtime-claude-code.md",
    "skills/choirbus/runtime-no-hooks.md",
}
MCP_SOURCE = Path("mcp/src/choirbus")
MAX_FILES = 200
MAX_BYTES = 5 * 1024**2


def test_staged_marketplace_keeps_the_installed_payload_small(tmp_path: Path) -> None:
    subprocess.run(["bash", str(REPO / "scripts/pack-codex.sh"), "HEAD", str(tmp_path)], check=True)
    catalog = json.loads((tmp_path / CATALOG).read_text())
    [entry] = catalog["plugins"]
    assert entry["source"] == {"source": "local", "path": f"./{PLUGIN}"}

    paths = list(tmp_path.rglob("*"))
    assert not any(path.is_symlink() for path in paths)
    files = {path.relative_to(tmp_path) for path in paths if path.is_file()}
    files.remove(CATALOG)
    payload = {path.relative_to(PLUGIN) for path in files}
    sources = {path for path in payload if path.parent == MCP_SOURCE and path.suffix == ".py"}
    assert {MCP_SOURCE / name for name in ("__init__.py", "entry.py", "server.py")} <= sources
    assert {path.as_posix() for path in payload - sources} == RUNTIME_FILES
    assert len(payload) <= MAX_FILES
    assert sum((tmp_path / path).stat().st_size for path in files) <= MAX_BYTES
    assert os.access(tmp_path / PLUGIN / "cli/choirbus-post.sh", os.X_OK)
