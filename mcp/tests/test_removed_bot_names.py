"""ADR-032 point 2 (#831, B2b-4): a session holds no Mattermost bot. A bot's token, id or name
set with a value refuses the start in one line that names the setting, never its value; set
empty (an older hook blanks them) it passes."""

from __future__ import annotations

import pytest

from choirbus import config, entry

NAMES = ("CB_MM_BOT_TOKEN", "CB_MM_BOT_USER_ID", "CB_MM_BOT_USERNAME")


@pytest.mark.parametrize("name", NAMES)
def test_a_bot_setting_with_a_value_refuses_the_start(monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str],
                                                       name: str) -> None:
    monkeypatch.setenv(name, "s3cret-value-xyz")
    monkeypatch.setattr(entry, "serve", lambda: pytest.fail("served"))
    with pytest.raises(SystemExit) as stop:
        entry.main([])
    err = capsys.readouterr().err
    assert stop.value.code == 1 and err.count("\n") == 1
    assert f"{name} is removed since 0.118.0" in err and "ADR-032" in err
    assert "s3cret-value-xyz" not in err


@pytest.mark.parametrize("name", NAMES)
def test_a_bot_setting_set_empty_passes(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "")
    config.check()  # no refusal
