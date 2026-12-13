"""RT-6.12 step 1: channel_ok ends a listener that runs, and only one."""
import subprocess
import time

from choirbus import channel, session_file

UID = "u" * 26


def _file(tmp_path, pid):
    f = tmp_path / f"listen-{session_file.state_key(UID)}.env"
    f.write_text(f"UNTIL={int(time.time()) + 600}\nPID={pid}\nENDED=\n")
    return f


def test_stop_listener_ends_a_listener_and_closes_the_window(monkeypatch, tmp_path):
    monkeypatch.setattr(session_file, "state_dir", lambda: tmp_path)
    script = tmp_path / "choirbus-listen.sh"
    script.write_text("#!/bin/sh\ntrap 'exit 1' TERM\nsleep 30 & wait\n")
    script.chmod(0o755)
    proc = subprocess.Popen([str(script)])
    f = _file(tmp_path, proc.pid)
    try:
        channel.stop_listener(UID)
        assert proc.wait(timeout=10) != 0 and not f.exists()
        channel.stop_listener(UID)  # nothing left: no error
    finally:
        if proc.poll() is None:
            proc.kill()


def test_stop_listener_signals_no_other_process(monkeypatch, tmp_path):
    """The listen file is the agent's to write: a pid that is not a listener is left alone."""
    monkeypatch.setattr(session_file, "state_dir", lambda: tmp_path)
    other = subprocess.Popen(["sleep", "30"])
    f = _file(tmp_path, other.pid)
    try:
        channel.stop_listener(UID)
        assert other.poll() is None and not f.exists()
    finally:
        other.kill()


def test_stop_listener_drops_a_file_whose_process_is_gone(monkeypatch, tmp_path):
    monkeypatch.setattr(session_file, "state_dir", lambda: tmp_path)
    gone = subprocess.Popen(["true"])
    gone.wait()
    f = _file(tmp_path, gone.pid)
    channel.stop_listener(UID)
    assert not f.exists()
