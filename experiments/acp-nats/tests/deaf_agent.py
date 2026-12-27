"""The fake agent, except that a prompt whose text holds DEAF makes it stop reading stdin for
DEAF_SEC (the prompt itself is answered). For test_host's test of a session whose agent does not
read. Started with `python -I`, so it puts src/ on sys.path itself."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from acpx import fake_agent  # noqa: E402

DEAF_SEC = 30
_handle = fake_agent.handle


def handle(msg: dict[str, Any]) -> None:
    _handle(msg)
    params = msg.get("params") or {}
    if msg.get("method") == "session/prompt" and "DEAF" in json.dumps(params.get("prompt")):
        time.sleep(DEAF_SEC)   # the main loop, the only reader of stdin, sleeps


fake_agent.handle = handle

if __name__ == "__main__":
    fake_agent.main()
