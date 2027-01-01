"""The stack's provider without a stack: a session's processes share one home (#1810).

`dev/compose/stack_lab.py` is a row's provider on the compose stack, and this file loads it with `smoke_common`
stubbed: enough of it that a session starts and ends, none of the stack. It shows the one thing a row there
rests on and no log can show - a session's second process comes up on the home the first one left, so that the
resume is the same session. (The stack's own `smoke_common.Agent` clears the home it is given at every start.)
"""

from __future__ import annotations

import importlib.util
import re
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from bus_testrig.bus import REPO

#: the provider under test: the stack's file, which is no package of ours
STACK_LAB = REPO / "dev" / "compose" / "stack_lab.py"


class _Agent:
    """`smoke_common.Agent` as far as `stack_lab.py` runs it: it notes the home it was given at every start and
    answers the calls a start makes, and it starts and ends as often as a session does."""

    #: every process of every session of a test: its label, its home, and whether it began from a clean one
    started: list[dict[str, Any]] = []

    def __init__(self, name: str) -> None:
        self.name = name
        self.home = Path()
        self.fresh = False

    async def __aenter__(self) -> _Agent:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def connect(self) -> None:
        """A start's own step (`_StackAgent.__aenter__` calls it once the home is prepared)."""
        self.started.append({"name": self.name, "home": self.home, "fresh": self.fresh})

    async def approve(self) -> bool:
        return True

    def log(self) -> str:
        """The server's stderr, as `smoke_common.Agent.log` reads it: empty, so no login link is asked for."""
        return ""

    async def call(self, tool: str, **_args: Any) -> Any:
        if tool == "get_me":
            return {"id": f"nats-{self.name}"}
        return {"on_bus": True} if tool == "bus_info" else {}


@pytest.fixture
def lab(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """`stack_lab` with `smoke_common` stubbed and `_Agent` noting each process's home."""
    _Agent.started.clear()
    stub = types.ModuleType("smoke_common")
    stub.HOME_CH = "web-app"
    stub.RUN = tmp_path / "run"
    stub.Agent = _Agent
    stub.LINK = re.compile(r"open (http\S+), log in as yourself and type the code (\S+)")
    monkeypatch.setitem(sys.modules, "smoke_common", stub)
    spec = importlib.util.spec_from_file_location("stack_lab_under_test", STACK_LAB)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_the_ask_card_is_read_under_the_name_the_row_has(lab: Any) -> None:
    """`chosen` takes the session as a row names it, its bus name (`LocalLab.chosen` does), so it finds the
    session among the lab's own, which are kept by label. Run 53028383996 failed here instead."""
    row_lab = lab.StackLab("a")
    session = row_lab.agent("a")
    await session.start()
    try:
        assert session.name and session.name not in row_lab.agents, (session.name, list(row_lab.agents))
        card = await row_lab.chosen(session.name, 5, "+1", wait_sec=0.1)
        assert card == {"answered": False, "chosen": None, "card": {}}, card
        assert await row_lab.chosen("a", 5, "+1", wait_sec=0.1) == card, "a label serves as well"
    finally:
        await session.end()


async def test_a_stack_sessions_second_process_keeps_the_first_s_home(lab: Any) -> None:
    """A session started, ended and started again comes up on the same home both times, and only the first
    process begins from a clean one: the state a resume reads is what the first process left (`fresh`)."""
    session = lab.StackSession("a")
    await session.start()
    await session.end()
    await session.start()
    homes = [process["home"] for process in _Agent.started]
    assert len(homes) == 2 and homes[0] == homes[1], homes
    assert homes[0] == session.home, (homes[0], session.home)
    assert "/secrets/" not in str(homes[0]), homes[0]
    assert [process["fresh"] for process in _Agent.started] == [True, False], _Agent.started
