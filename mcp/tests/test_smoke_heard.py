"""What the compose smoke waits for before a row begins (`_heard` in dev/compose/smoke_common.py) is what bus_info
says while the bridge is not heard (RT-6.42, RT-6.13): a changed wording would end that wait at once, unseen."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from choirbus import lease
from choirbus.lease import NatsState

SMOKE = Path(__file__).parents[2] / "dev" / "compose" / "smoke_common.py"


def _phrase() -> str:
    """BRIDGE_SILENT as the smoke's source has it: the module itself needs the running stack."""
    for node in ast.parse(SMOKE.read_text()).body:
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "BRIDGE_SILENT":
            return str(ast.literal_eval(node.value))
    raise AssertionError("smoke_common.py has no BRIDGE_SILENT")


class _Source:
    def __init__(self, unheard: list[str], unrelayed: bool) -> None:
        self.unheard, self.unrelayed = unheard, unrelayed

    def ambiguous(self) -> list[str]:
        return []

    def people_unheard(self) -> list[str]:
        return self.unheard

    def permission_unrelayed(self) -> bool:
        return self.unrelayed


@pytest.mark.parametrize(("unheard", "unrelayed"), [(["home"], False), ([], True)])
def test_each_note_of_an_unheard_bridge_has_the_words_the_smoke_waits_for(
        monkeypatch: pytest.MonkeyPatch, unheard: list[str], unrelayed: bool) -> None:
    monkeypatch.setattr(lease, "nats_state", lambda: NatsState("unknown"))
    monkeypatch.setattr(lease, "_nats_source", _Source([], False))
    before = lease.nats_notes()
    assert not any(_phrase() in note for note in before)
    monkeypatch.setattr(lease, "_nats_source", _Source(unheard, unrelayed))
    [note] = [n for n in lease.nats_notes() if n not in before]
    assert _phrase() in note
