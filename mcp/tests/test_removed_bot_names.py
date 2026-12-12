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


def test_an_old_corral_hooks_token_in_a_sandbox_is_dropped_not_refused(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """RT-6.18 step 15 (#888's review): inside a corral sandbox a bot token from the old host
    hooks is dropped first (sandbox.guard_old_host), so it never refuses the start."""
    from choirbus import sandbox

    monkeypatch.setenv(sandbox.SANDBOX_MARKERS[0], "1")
    monkeypatch.setenv("CB_MM_BOT_TOKEN", "s3cret-value-xyz")
    monkeypatch.setattr(entry, "serve", lambda: None)
    monkeypatch.setattr("choirbus.hostjoin.start", lambda: pytest.fail("past the refusal: enough"))
    with pytest.raises(pytest.fail.Exception, match="past the refusal"):
        entry.main([])
    err = capsys.readouterr().err
    assert "is removed since 0.118.0" not in err and "s3cret-value-xyz" not in err
