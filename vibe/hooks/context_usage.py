"""The context numbers of this Vibe session, read from Vibe's own session file (#1906).

Vibe does not hand the context to a plugin hook — its shell adapter drops the native
`context` object — but it writes both numbers into the session's own directory, which
every hook payload names as `transcript_path`: `CURRENT`, one JSON object, names the
current generation, and `generations/<generation>/projection-state.json` holds
`snapshot.session.contextUsage.totalTokens` beside
`session_api.agent_config.completion.context_window` (verified against Vibe 3.2.10;
3.2.1 keeps a different session store with neither file, and this reader stays silent
there).

That file is Vibe's internal format and can change with any update, and it holds the
conversation beside the numbers. The reader therefore takes the two numbers and nothing
else, fails closed — None — on anything it does not know exactly, and never puts file
content into a message, a log line or an error word. Stdlib only; imported by
turn_end.py, not a hook itself.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any

#: An upper size for one read (#1906): the largest projection-state.json measured on this
#: machine was 113 KiB in the longest session; a MiB leaves long sessions room and bounds
#: what one turn end may read.
MAX_BYTES = 1 << 20
#: CURRENT is one small JSON object.
MAX_CURRENT_BYTES = 1 << 12
#: A generation directory name: digits only, never a path.
_GENERATION = re.compile(r"[0-9]{1,20}")
#: The window bound the server's usage.parse takes (mcp/src/choirbus/usage.py).
MAX_WINDOW = 2 ** 40


def _own_file(path: Path, cap: int) -> bytes | None:
    """The file's bytes, or None: a regular file of this user, no symlink, within the cap."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_size > cap:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _inside(root: Path, path: Path) -> bool:
    """Whether path's real location stays inside root's: no symlink leads out of the session."""
    try:
        return os.path.realpath(path).startswith(os.path.realpath(root) + os.sep)
    except OSError:
        return False


def _dig(data: Any, *keys: str) -> Any:
    """data[k1][k2]… through dicts only; None when a step is not a dict or misses the key."""
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def pair(session_dir: str) -> tuple[int, int] | None:
    """(totalTokens, context_window) of the current generation, or None when unsure.

    Fail closed (#1906): a missing file, another layout, a number that is not a whole
    int (a bool is not one here), a window outside the server's bound, or more tokens
    than the window holds — the console then shows no context, as without this report.
    """
    try:
        root = Path(session_dir)
        current = _own_file(root / "CURRENT", MAX_CURRENT_BYTES)
        if current is None or not _inside(root, root / "CURRENT"):
            return None
        head = json.loads(current)
        if not isinstance(head, dict):
            return None
        generation = head.get("generation")
        if not isinstance(generation, str) or not _GENERATION.fullmatch(generation):
            return None
        path = root / "generations" / generation / "projection-state.json"
        raw = _own_file(path, MAX_BYTES)
        if raw is None or not _inside(root, path):
            return None
        data = json.loads(raw)
        window = _dig(data, "session_api", "agent_config", "completion", "context_window")
        total = _dig(data, "snapshot", "session", "contextUsage", "totalTokens")
        if type(window) is not int or type(total) is not int:
            return None
        if not 0 < window < MAX_WINDOW or not 0 <= total <= window:
            return None
        return total, window
    except (OSError, ValueError, TypeError):
        return None


def percent(total: int, window: int) -> int:
    """The context as a whole percent, as pi reports it (pi/choirbus.ts): 0 to 100."""
    return int(100.0 * total / window + 0.5)
