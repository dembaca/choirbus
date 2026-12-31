"""choirbus-sweep.sh: what no session owns and nothing else removes (#1194): the status
line's usage throttle, the hooks' lock files, the start stage's locks, env-names.log's size,
the old state folder, and the read-only --report."""

from __future__ import annotations

import os
import subprocess
import time

from hook_rig import ROOT

SWEEP = "cli/choirbus-sweep.sh"
DEAD_PID = "999999"
HEX = "a1b2c3d4e5f60718"


def aged(path, days: float, text: str = "x\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    t = time.time() - days * 86400
    os.utime(path, (t, t))
    return path


def test_usage_throttle_files_go_after_a_week(run):
    d = run.state_dir
    old = aged(d / "usage-sent-abc.json", 8)
    cut = aged(d / "usage-sent-abc.json.4242", 8)
    new = aged(d / "usage-sent-def.json", 2)
    dry = run(SWEEP)
    assert "would remove 2 usage throttle file(s)" in dry.stdout and old.exists()
    r = run(SWEEP, "--apply")
    assert "removed 2 usage throttle file(s)" in r.stderr
    assert not old.exists() and not cut.exists() and new.exists()


def test_status_line_files_of_the_server_go_after_a_week(run):
    """RT-6.10 step 3: a live server rewrites its status file every 30 s; a week-old one is left."""
    d = run.state_dir
    old = aged(d / f"status-sid-{HEX}.json", 8)
    new = aged(d / "status-sid-0f1e2d3c4b5a6978.json", 0)
    r = run(SWEEP, "--apply")
    assert "removed 1 status line file(s)" in r.stderr
    assert not old.exists() and new.exists()


def test_start_stage_locks_go_after_a_day_but_tie_and_nonce_files_stay(run):
    """tie-/nonce- lock files are opened, then locked, by a server: a removed one would be
    locked as a deleted file, and their age says nothing (the lock does not touch the mtime)."""
    d = run.state_dir
    tie = aged(d / f"tie-{HEX}.lock", 400)
    nonce_env = aged(d / f"nonce-{HEX}.env", 400)
    nonce_lock = aged(d / f"nonce-{HEX}.lock", 400)
    stage_old = aged(d / "start-stage-k1.json.lock", 2)
    stage_new = aged(d / "start-stage-k2.json.lock", 0.1)
    stage_json = aged(d / "start-stage-k1.json", 40, "{}")
    r = run(SWEEP, "--apply")
    assert "removed 1 start-stage lock(s)" in r.stderr
    assert not stage_old.exists() and stage_new.exists() and stage_json.exists()
    assert tie.exists() and nonce_env.exists() and nonce_lock.exists()


def test_a_held_lock_stays(run):
    """The sweep's probe is a flock: a process that holds the lock keeps its file."""
    d = run.state_dir
    lock = aged(d / "start-stage-k9.json.lock", 60)
    holder = subprocess.Popen(
        ["perl", "-e", 'use Fcntl qw(:flock); open(my $f, "<", $ARGV[0]) or die; '
         'flock($f, LOCK_EX) or die; print "held\\n"; $|=1; sleep 30', str(lock)],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        run(SWEEP, "--apply")
        assert lock.exists()
    finally:
        holder.kill()
        holder.wait()
    run(SWEEP, "--apply")
    assert not lock.exists()


def test_env_names_log_is_cut_to_its_newer_half(run):
    log = run.state_dir / "env-names.log"
    lines = "".join(f"2026-12-18T00:00:00Z hook: line {i:06d} " + "x" * 80 + "\n" for i in range(14000))
    aged(log, 0, lines)
    assert log.stat().st_size > 1048576
    dry = run(SWEEP)
    assert "would cut env-names.log" in dry.stdout and log.stat().st_size > 1048576
    run(SWEEP, "--apply")
    size = log.stat().st_size
    assert 400000 < size <= 524288
    text = log.read_text()
    assert text.splitlines()[-1].endswith("x" * 80) and "line 013999" in text
    assert text.startswith("2026-12-18T00:00:00Z hook: line ")  # whole lines only


def test_a_hook_warning_caps_the_log_as_it_writes(run):
    log = run.state_dir / "env-names.log"
    lines = "".join(f"old line {i:06d} " + "y" * 90 + "\n" for i in range(12000))
    aged(log, 0, lines)
    script = (
        f'source "{ROOT}/cli/choirbus-lib.sh"; CB_ENV_QUIET=1 cb_env_warn "a new warning"')
    env = {"PATH": os.environ["PATH"], "HOME": str(run.state_dir.parent.parent.parent),
           "XDG_STATE_HOME": str(run.state_dir.parent)}
    subprocess.run(["bash", "-c", script], env=env, check=True)
    assert log.stat().st_size <= 524288 + 200
    assert log.read_text().splitlines()[-1].endswith("a new warning")


def test_the_old_state_folder_goes_unless_a_process_in_it_runs(run, tmp_path):
    old = run.state_dir.parent / "mm-agent-bus"
    aged(old / "mcp-sid-x.env", 90, f"MM_SESSION_PID={DEAD_PID}\n")
    dry = run(SWEEP)
    assert "would remove the state folder of releases before 0.113.0" in dry.stdout and old.exists()
    run(SWEEP, "--apply")
    assert not old.exists()
    aged(old / "mcp-sid-y.env", 90, f"MM_SESSION_PID={os.getpid()}\n")
    r = run(SWEEP, "--apply")
    assert "a process named in it still runs" in r.stderr and old.exists()


def test_report_reads_only_and_lists_classes(run):
    d = run.state_dir
    aged(d / "usage-sent-abc.json", 40)
    aged(d / f"tie-{HEX}.lock", 40)
    r = run(SWEEP, "--report")
    assert "usage-sent" in r.stdout and "tie-lock" in r.stdout
    assert "what --apply would remove" in r.stdout and "would remove 1 usage throttle" in r.stdout
    assert (d / "usage-sent-abc.json").exists() and (d / f"tie-{HEX}.lock").exists()
    both = run(SWEEP, "--report", "--apply")
    assert both.code == 2 and (d / "usage-sent-abc.json").exists()


def test_a_hook_nonce_file_is_no_session_to_skip_noisily(run):
    """The sweep used to print `skip nonce-sid-<id>.env (no bot name)` for each."""
    aged(run.state_dir / f"nonce-sid-{HEX}.env", 1)
    r = run(SWEEP, "--apply")
    assert "skip" not in r.stderr and (run.state_dir / f"nonce-sid-{HEX}.env").exists()


def test_a_vibe_sessions_leftovers_go_once_its_server_is_gone(run):
    """#532 review: a Vibe session names its files after its process and the folder it serves —
    endpoint-vibe-<key>-<pid>.env, nonce-vibe-<key>-<pid>.env with the lock beside it, and
    start-stage-vibe-<key>-<pid>.json — so a crash leaves a set no later process reuses and every
    new process adds one. The sweep knows the shape: the endpoint file an hour after its server
    went, the part once its lock is free, and the report once its own lock is free and it is
    older than the three days /choirbus:join reads."""
    d = run.state_dir
    gone = aged(d / f"endpoint-vibe-{HEX}-{DEAD_PID}.env", 0.2, f"CB_BUS_PID={DEAD_PID}\n")
    part = aged(d / f"nonce-vibe-{HEX}-{DEAD_PID}.env", 2, "CB_SESSION_NONCE=" + "a" * 26 + "\n")
    part_lock = aged(d / f"nonce-vibe-{HEX}-{DEAD_PID}.lock", 2)
    report = aged(d / f"start-stage-vibe-{HEX}-{DEAD_PID}.json", 4, "[]")
    r = run(SWEEP, "--apply")
    assert "removed 1 endpoint file(s) of MCP servers that are gone" in r.stderr
    assert "removed 1 nonce file(s) of Vibe sessions no server holds" in r.stderr
    assert "removed 1 nonce lock(s) of Vibe sessions no server holds" in r.stderr
    assert "removed 1 start stage report(s) of Vibe sessions" in r.stderr
    assert not gone.exists() and not part.exists() and not part_lock.exists() and not report.exists()


def test_a_vibe_sessions_process_record_goes_after_a_week(run):
    """#1908: the record names the session a Vibe process runs, and a later `--resume` reads it, so
    it is kept for a week — longer than its part's day. It has no lock of its own (the hook locks
    only the part), and it is no session file: the sweep skips it quietly."""
    d = run.state_dir
    old = aged(d / f"session-vibe-{HEX}-{DEAD_PID}.env", 8, "CB_VIBE_SESSION=" + "a" * 16 + "\nCB_AT=1\n")
    kept = aged(d / f"session-vibe-{HEX}-4242.env", 6, "CB_VIBE_SESSION=" + "b" * 16 + "\nCB_AT=1\n")
    dry = run(SWEEP)
    assert "would remove 1 process record(s) of Vibe sessions older than a week" in dry.stdout
    r = run(SWEEP, "--apply")
    assert "removed 1 process record(s) of Vibe sessions older than a week" in r.stderr
    assert "skip" not in r.stderr
    assert not old.exists() and kept.exists()


def test_a_live_vibe_sessions_files_stay(run):
    """#532 review: while its server runs, none of a Vibe session's files goes — its endpoint file
    names a live CB_BUS_PID, and the lock beside the part is held for the server's whole run."""
    d = run.state_dir
    endpoint = aged(d / f"endpoint-vibe-{HEX}-{os.getpid()}.env", 400, f"CB_BUS_PID={os.getpid()}\n")
    part = aged(d / f"nonce-vibe-{HEX}-{os.getpid()}.env", 400, "CB_SESSION_NONCE=" + "a" * 26 + "\n")
    lock = aged(d / f"nonce-vibe-{HEX}-{os.getpid()}.lock", 400)
    holder = subprocess.Popen(
        ["perl", "-e", 'use Fcntl qw(:flock); open(my $f, "<", $ARGV[0]) or die; '
         'flock($f, LOCK_EX) or die; print "held\\n"; $|=1; sleep 30', str(lock)],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        r = run(SWEEP, "--apply")
        assert "endpoint file(s) of MCP servers that are gone" not in r.stderr
        assert "nonce file(s) of Vibe sessions no server holds" not in r.stderr
        assert "nonce lock(s) of Vibe sessions no server holds" not in r.stderr
        assert endpoint.exists() and part.exists() and lock.exists()
    finally:
        holder.kill()
        holder.wait()
