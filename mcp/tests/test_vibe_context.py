"""#1906 the reader of Vibe's own context file (vibe/hooks/context_usage.py): the 3.2.10
layout, layouts it does not know, and the fail-closed cases. The hook's report of the numbers
to the server's hook API is tested in test_vibe_turn_end.py, which has the fixtures.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[2] / "vibe" / "hooks"
sys.path.insert(0, str(HOOKS))
import context_usage  # noqa: E402

SECRET = "SECRET-CONVERSATION-MARKER"


def make_session(root: Path, generation="0000000000000001", total=238021, window=1048576,
                 extra=True) -> Path:
    """A session directory in Vibe 3.2.10's layout, with a conversation marker beside the
    numbers: nothing but the two numbers may leave it."""
    session = root / "session"
    (session / "generations" / generation).mkdir(parents=True)
    (session / "CURRENT").write_text(json.dumps({
        "generation": generation, "manifest_sha256": "ab" * 32, "session_id": "s1",
        "snapshot_sequence": 1, "store_format": "mistral.vibe.unified-session-store/v1",
        "store_format_minor": 10}))
    state = {
        "session_api": {"agent_config": {"completion": {"context_window": window, "model": "m"}}},
        "snapshot": {"session": {"contextUsage": {"inputTokens": total - 100, "outputTokens": 100,
                                                  "totalTokens": total, "cachedInputTokens": 0}}},
    }
    if extra:
        state["snapshot"]["history"] = [{"text": SECRET}]  # the conversation beside the numbers
    (session / "generations" / generation / "projection-state.json").write_text(json.dumps(state))
    return session


def state_file(session: Path, generation="0000000000000001") -> Path:
    return session / "generations" / generation / "projection-state.json"


def test_the_3210_layout_gives_the_two_numbers(tmp_path):
    session = make_session(tmp_path)
    assert context_usage.pair(str(session)) == (238021, 1048576)
    assert context_usage.percent(238021, 1048576) == 23


def test_percent_bounds():
    assert context_usage.percent(0, 100) == 0
    assert context_usage.percent(100, 100) == 100
    assert context_usage.percent(1, 3) == 33


def _rewrite(session: Path, state: dict) -> None:
    state_file(session).write_text(json.dumps(state))


@pytest.mark.parametrize("mutate", [
    lambda s: (s / "CURRENT").unlink(),                                    # no CURRENT: 3.2.1's store
    lambda s: (s / "CURRENT").write_text("not json"),                      # unreadable CURRENT
    lambda s: (s / "CURRENT").write_text(json.dumps({"generation": "../x"})),  # a path, not a name
    lambda s: state_file(s).unlink(),                                      # no projection-state.json
    lambda s: _rewrite(s, {"snapshot": {"session": {}}}),                  # another layout
    lambda s: _rewrite(s, {"session_api": {"agent_config": {"completion": {"context_window": 0}}},
                           "snapshot": {"session": {"contextUsage": {"totalTokens": 1}}}}),
    lambda s: _rewrite(s, {"session_api": {"agent_config": {"completion": {"context_window": 100}}},
                           "snapshot": {"session": {"contextUsage": {"totalTokens": 101}}}}),
    lambda s: _rewrite(s, {"session_api": {"agent_config": {"completion": {"context_window": 100.0}}},
                           "snapshot": {"session": {"contextUsage": {"totalTokens": 1}}}}),
    lambda s: _rewrite(s, {"session_api": {"agent_config": {"completion": {"context_window": True}}},
                           "snapshot": {"session": {"contextUsage": {"totalTokens": 1}}}}),
    lambda s: _rewrite(s, {"session_api": {"agent_config": {"completion": {"context_window": 2 ** 40}}},
                           "snapshot": {"session": {"contextUsage": {"totalTokens": 1}}}}),
], ids=["no-current", "current-not-json", "generation-is-a-path", "no-state-file", "other-layout",
        "window-zero", "more-tokens-than-window", "window-not-an-int", "window-a-bool", "window-too-big"])
def test_unsure_sends_nothing(tmp_path, mutate):
    session = make_session(tmp_path)
    mutate(session)
    assert context_usage.pair(str(session)) is None


def test_an_oversize_file_is_not_read(tmp_path, monkeypatch):
    session = make_session(tmp_path)
    monkeypatch.setattr(context_usage, "MAX_BYTES", 100)
    assert context_usage.pair(str(session)) is None


def test_a_symlink_out_of_the_session_is_not_followed(tmp_path):
    session = make_session(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text(state_file(session).read_text())
    target = state_file(session)
    target.unlink()
    target.symlink_to(outside)
    assert context_usage.pair(str(session)) is None


def test_a_symlinked_generations_dir_is_not_followed(tmp_path):
    session = make_session(tmp_path)
    real = tmp_path / "real-generations"
    (session / "generations").rename(real)
    (session / "generations").symlink_to(real, target_is_directory=True)
    assert context_usage.pair(str(session)) is None
