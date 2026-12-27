"""#1618 (RT-6.34 step 10): in Claude Code the join hook sets the device login's link and code apart."""

import pytest
from test_login_command_hooks import WAITING, _hook


@pytest.mark.parametrize("dialog", [True, False])
def test_the_device_logins_link_and_code_stand_first_as_a_block(tmp_path, dialog):
    """#1618 (RT-6.34 step 10): the person picked the code out of the rest; now link and code come
    first, a blank line before and after, without the line that only says "this machine"."""
    out = _hook(tmp_path, {**WAITING, "dialog": dialog})
    shown = out["systemMessage"] if dialog else out["reason"]
    lines = shown.splitlines()
    assert lines[1:5] == ["", "Link: https://kc.example/realms/bus/device", "Code: BCDF-GHJK", ""], lines
    assert shown.count("BCDF-GHJK") == 1 and not any(x.startswith("Approve at: this machine") for x in lines)
