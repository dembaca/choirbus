"""RT-6.12 step 1: a channel session's pending check, and channel_ok ending a running listener."""
import os
import subprocess
import time

from choirbus import channel, session_file


def test_pending_only_within_the_grace_and_while_unconfirmed(monkeypatch, tmp_path):
    monkeypatch.setattr(session_file, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(channel, "active", True)
    monkeypatch.setattr(channel, "_started", time.time())
    assert channel.pending("u" * 26)
    (tmp_path / f"channel-{session_file.state_key('u' * 26)}.env").write_text("CONFIRMED=1\n")
    assert not channel.pending("u" * 26)
    (tmp_path / f"channel-{session_file.state_key('u' * 26)}.env").unlink()
    monkeypatch.setattr(channel, "_started", time.time() - channel.PENDING_GRACE_SEC - 1)
    assert not channel.pending("u" * 26)  # a session that never opted in does not stay deaf
    monkeypatch.setattr(channel, "_started", time.time())
    monkeypatch.setattr(channel, "active", False)
    assert not channel.pending("u" * 26)  # not a channel session


def test_stop_listener_ends_it_and_closes_the_window(monkeypatch, tmp_path):
    monkeypatch.setattr(session_file, "state_dir", lambda: tmp_path)
    uid = "u" * 26
    sleeper = subprocess.Popen(["sleep", "30"])
    f = tmp_path / f"listen-{session_file.state_key(uid)}.env"
    f.write_text(f"UNTIL={int(time.time()) + 600}\nPID={sleeper.pid}\nENDED=\n")
    try:
        channel.stop_listener(uid)
        assert sleeper.wait(timeout=10) != 0 and not f.exists()
        channel.stop_listener(uid)  # nothing left: no error
    finally:
        if sleeper.poll() is None:
            os.kill(sleeper.pid, 9)
