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
    monkeypatch.setattr(channel, "_listener_script", lambda: str(script.resolve()))
    proc = subprocess.Popen([str(script), "--until", "1"])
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


def test_stop_listener_wants_the_plugin_s_script_and_its_arguments(monkeypatch, tmp_path):
    """An editor on the file, or the name inside another command's arguments, is no listener."""
    monkeypatch.setattr(session_file, "state_dir", lambda: tmp_path)
    script = tmp_path / "choirbus-listen.sh"
    script.write_text("sleep 30\n")
    monkeypatch.setattr(channel, "_listener_script", lambda: str(script.resolve()))
    # `; :` keeps sh from exec'ing the sleep, so the argv stays what the case says
    for argv in (["sh", str(script)],  # the script as argv[1], but no --until
                 ["sh", "-c", "sleep 30; :", "choirbus-listen.sh", "--until", "1"],  # the name only
                 ["sh", "-c", "sleep 30; :", "x", str(script), "--until", "1"]):  # path in a later argument
        other = subprocess.Popen(argv)
        _file(tmp_path, other.pid)
        try:
            channel.stop_listener(UID)
            assert other.poll() is None, argv
        finally:
            other.kill()
