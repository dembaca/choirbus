"""The agent's environment (AGENT_ENV_PASS and a built PATH), the `claude` template's switches, its
fixed command and environment, its stderr log, and the once-per-method log of dropped notifications
(#1473). A stub stands in for the adapter: tests/env_agent.py, never a real Claude Code."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from acpx.host import (AGENT_ENV_PASS, AGENT_LOG_MAX, AGENT_PATH, TEMPLATES, OnceLog, TemplateError,
                       agent_env, claude_env, parser, templates_from)
from conftest import ACPX_HOME, MACHINE, SESSION, Client, Signer, ctl, start_req, texts

HERE = Path(__file__).resolve().parent
ENV_AGENT = [sys.executable, "-I", str(HERE / "env_agent.py")]
#: what the host's own environment holds in these tests and no agent may see
PLANTED = {"ANTHROPIC_API_KEY": "not-a-key", "CLAUDE_CODE_OAUTH_TOKEN": "not-a-token",
           "AWS_SECRET_ACCESS_KEY": "not-a-secret", "NODE_OPTIONS": "--require /tmp/evil.js",
           "PYTHONPATH": "/tmp/evil", "TEST_LEAK": "leaked"}
#: names the agent's own start adds, not the host: macOS sets __CF_USER_TEXT_ENCODING in every
#: process, and /bin/sh (the stub) SHLVL, PWD, OLDPWD and _
ADDED_BY_THE_SYSTEM = {"__CF_USER_TEXT_ENCODING"}
ADDED_BY_SH = {"SHLVL", "PWD", "OLDPWD", "_"}


def _stub(tmp: Path, name: str = "adapter") -> Path:
    """An executable shell script standing in for the adapter: execs env_agent.py with its arguments."""
    path = tmp / name
    path.write_text(f"#!/bin/sh\nexec '{sys.executable}' -I '{HERE / 'env_agent.py'}' \"$@\"\n")
    path.chmod(0o700)
    return path


def _dir(tmp: Path, name: str) -> Path:
    path = tmp / name
    path.mkdir()
    return path


def _args(*argv: str, fake_root: Path | None) -> Any:
    root = ["--fake-root", str(fake_root)] if fake_root else []
    return parser().parse_args(["--nats", "nats://127.0.0.1:1", "--machine", MACHINE, "--state-dir", "s",
                                "--signer-file", "f", *root, *argv])


# -- the environment ----------------------------------------------------------------------------

def test_the_allowlist_is_exactly_these_names() -> None:
    assert AGENT_ENV_PASS == ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TERM", "TMPDIR", "SHELL")
    assert not [n for n in AGENT_ENV_PASS if n.startswith(("ANTHROPIC", "CLAUDE", "PATH"))]


def test_agent_env_keeps_only_the_allowlist_and_builds_path() -> None:
    source = {**PLANTED, "HOME": "/h", "USER": "u", "LANG": "C.UTF-8", "PATH": "/evil/bin:/usr/bin"}
    env = agent_env("/opt/agent/bin/adapter", source)
    assert env == {"HOME": "/h", "USER": "u", "LANG": "C.UTF-8",
                   "PATH": ":".join(["/opt/agent/bin", *AGENT_PATH])}
    # the agent's own directory first, and no directory twice
    assert agent_env("/usr/bin/python3", {})["PATH"] == ":".join(dict.fromkeys(["/usr/bin", *AGENT_PATH]))


async def test_fake_gets_only_the_allowlisted_environment(make_host: Any, client_for: Any, signer: Signer,
                                                          work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {**PLANTED, "LANG": "C.UTF-8", "PATH": "/evil/bin:" + os.environ["PATH"]}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setitem(TEMPLATES, "fake", ENV_AGENT)
    host = await make_host()
    argv, env = host.command("fake")
    assert argv == ENV_AGENT and set(env) == {n for n in AGENT_ENV_PASS if n in os.environ} | {"PATH"}
    client = await client_for()
    envelope, start = signer.start(work)
    assert (await ctl(client.nc, start_req(envelope)))["ok"]
    acp = await client.open_acp(work)
    report = await _env_report(client, signer, start, acp)
    assert set(report["names"]) <= {*AGENT_ENV_PASS, "PATH", *ADDED_BY_THE_SYSTEM}, report["names"]
    assert "LANG" in report["names"] and "HOME" in report["names"]
    assert report["values"] == {"PATH": ":".join(dict.fromkeys([os.path.dirname(sys.executable), *AGENT_PATH]))}


async def _env_report(client: Client, signer: Signer, start: str, acp: str) -> dict[str, Any]:
    msg = client.prompt_msg(signer, "ENV", start, acp)
    await client.send(msg)
    got = await client.until(lambda m: m.get("id") == msg["id"] and "method" not in m)
    return dict(json.loads(texts(got)[0]))


# -- the claude template's switches ---------------------------------------------------------------

def test_without_claude_cmd_there_is_no_claude_template(tmp_path: Path) -> None:
    commands, roots = templates_from(_args(fake_root=_dir(tmp_path, "w")))
    assert commands == {} and roots == {"fake": str(tmp_path / "w")}


def test_fake_root_is_optional_but_a_host_needs_one_template(tmp_path: Path) -> None:
    with pytest.raises(TemplateError, match="no template to run"):
        templates_from(_args(fake_root=None))
    root = _dir(tmp_path, "r")
    commands, roots = templates_from(_args("--claude-cmd", str(_stub(tmp_path)), "--claude-root", str(root),
                                           fake_root=None))
    assert set(commands) == {"claude"} and roots == {"claude": str(root)}    # a start of fake: `template`


def test_a_host_with_no_template_is_refused_at_start(tmp_path: Path) -> None:
    argv = [sys.executable, "-m", "acpx.host", "--nats", "nats://127.0.0.1:1", "--machine", MACHINE,
            "--state-dir", str(tmp_path / "s"), "--signer-file", str(tmp_path / "f")]
    done = subprocess.run(argv, capture_output=True, timeout=30, env={**os.environ, "PYTHONPATH": str(ACPX_HOME)})
    assert done.returncode == 2 and b"no template to run: give --fake-root or --claude-cmd" in done.stderr
    assert not (tmp_path / "s").exists()


@pytest.mark.parametrize("case", ["relative", "missing", "not-executable", "a-directory"])
def test_claude_cmd_must_be_an_absolute_executable_file(tmp_path: Path, case: str) -> None:
    stub = _stub(tmp_path)
    cmd = {"relative": "adapter", "missing": str(tmp_path / "nope"), "a-directory": str(tmp_path),
           "not-executable": str(stub)}[case]
    if case == "not-executable":
        stub.chmod(0o600)
    with pytest.raises(TemplateError, match="--claude-cmd"):
        templates_from(_args("--claude-cmd", cmd, "--claude-root", str(_dir(tmp_path, "r")),
                             fake_root=_dir(tmp_path, "w")))


@pytest.mark.parametrize("case", ["missing", "a-file", "a-link", "relative", "not-normalized", "slash",
                                  "home", "above-home"])
def test_claude_root_must_be_a_directory_away_from_home(tmp_path: Path, case: str,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    home = _dir(tmp_path, "home")
    monkeypatch.setenv("HOME", str(home))
    (tmp_path / "file").write_text("")
    (tmp_path / "link").symlink_to(_dir(tmp_path, "real"))
    root = {"missing": str(tmp_path / "nope"), "a-file": str(tmp_path / "file"), "a-link": str(tmp_path / "link"),
            "relative": "real", "not-normalized": str(tmp_path / "real") + "/../real", "slash": "/",
            "home": str(home), "above-home": str(tmp_path)}[case]
    with pytest.raises(TemplateError, match="--claude-root"):
        templates_from(_args("--claude-cmd", str(_stub(tmp_path)), "--claude-root", root,
                             fake_root=_dir(tmp_path, "w")))


def test_a_root_that_is_not_empty_is_taken(tmp_path: Path) -> None:
    """Chosen: not empty is fine; a restarted host finds what its agent wrote (session/load)."""
    root = _dir(tmp_path, "r")
    (root / ".fake-acp").mkdir()
    _, roots = templates_from(_args("--claude-cmd", str(_stub(tmp_path)), "--claude-root", str(root),
                                    fake_root=_dir(tmp_path, "w")))
    assert roots["claude"] == str(root)


@pytest.mark.parametrize("argv", [["--claude-root", "/x"], ["--claude-arg", "a"], ["--claude-exe", "/x"],
                                  ["--claude-config-dir", "/x"], ["--claude-env", "X"], ["--claude-cmd", "/bin/sh"]])
def test_claude_switches_need_each_other(tmp_path: Path, argv: list[str]) -> None:
    with pytest.raises(TemplateError, match="need"):
        templates_from(_args(*argv, fake_root=_dir(tmp_path, "w")))


def test_claude_exe_and_config_dir_are_checked(tmp_path: Path) -> None:
    base = ["--claude-cmd", str(_stub(tmp_path)), "--claude-root", str(_dir(tmp_path, "r"))]
    work = _dir(tmp_path, "w")
    for bad, switch in ((["--claude-exe", "claude"], "--claude-exe"),
                        (["--claude-exe", str(tmp_path / "nope")], "--claude-exe"),
                        (["--claude-config-dir", "cfg"], "--claude-config-dir"),
                        (["--claude-config-dir", str(tmp_path / "nope")], "--claude-config-dir")):
        with pytest.raises(TemplateError, match=switch):
            templates_from(_args(*base, *bad, fake_root=work))


def test_the_claude_template_is_its_switches_and_nothing_else(tmp_path: Path) -> None:
    stub, exe, cfg = _stub(tmp_path), _stub(tmp_path, "claude"), _dir(tmp_path, "cfg")
    base = ["--claude-cmd", str(stub), "--claude-arg=--loud", "--claude-arg", "x",
            "--claude-root", str(_dir(tmp_path, "r"))]
    work = _dir(tmp_path, "w")
    bare = templates_from(_args(*base, fake_root=work))[0]["claude"]
    assert bare.argv == (str(stub), "--loud", "x") and bare.env == {"CLAUDE_AGENT_ACP_PROTOCOL": "v1"}
    full = templates_from(_args(*base, "--claude-exe", str(exe), "--claude-config-dir", str(cfg),
                                fake_root=work))[0]["claude"]
    assert full.env == {"CLAUDE_AGENT_ACP_PROTOCOL": "v1", "CLAUDE_CODE_EXECUTABLE": str(exe),
                        "CLAUDE_CONFIG_DIR": str(cfg)}


def test_claude_env_copies_the_named_variables_and_no_credential(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in PLANTED.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", "/tmp/corral-501-x")
    monkeypatch.setenv("CORRAL_SIDECAR_SOCKET", "/tmp/corral-501-x/sidecar.sock")
    monkeypatch.delenv("CORRAL_SANDBOX", raising=False)
    base = ["--claude-cmd", str(_stub(tmp_path)), "--claude-root", str(_dir(tmp_path, "r"))]
    work = _dir(tmp_path, "w")
    named = ["--claude-env", "CLAUDE_CODE_TMPDIR", "--claude-env", "CORRAL_SIDECAR_SOCKET",
             "--claude-env", "CORRAL_SANDBOX"]                     # the last one is not set: left out
    env = templates_from(_args(*base, *named, fake_root=work))[0]["claude"].env
    assert env == {"CLAUDE_AGENT_ACP_PROTOCOL": "v1", "CLAUDE_CODE_TMPDIR": "/tmp/corral-501-x",
                   "CORRAL_SIDECAR_SOCKET": "/tmp/corral-501-x/sidecar.sock"}
    for name in [*PLANTED, "PATH", "DYLD_INSERT_LIBRARIES", "GH_TOKEN", "lower", "A-B", ""]:
        if name in ("TEST_LEAK",):
            continue                                               # a plain name: copied when asked
        with pytest.raises(TemplateError, match="--claude-env"):
            templates_from(_args(*base, "--claude-env", name, fake_root=work))
    assert claude_env([], {"X": "1"}) == {}
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/elsewhere")
    with pytest.raises(TemplateError, match="the template's own"):                  # never overrides a switch
        templates_from(_args(*base, "--claude-env", "CLAUDE_CONFIG_DIR", fake_root=work))


def test_the_host_refuses_a_bad_switch_before_it_connects(tmp_path: Path) -> None:
    argv = [sys.executable, "-m", "acpx.host", "--nats", "nats://127.0.0.1:1", "--machine", MACHINE,
            "--state-dir", str(tmp_path / "s"), "--signer-file", str(tmp_path / "f"),
            "--fake-root", str(_dir(tmp_path, "w")), "--claude-cmd", "adapter", "--claude-root", str(tmp_path)]
    done = subprocess.run(argv, capture_output=True, timeout=30, env={**os.environ, "PYTHONPATH": str(ACPX_HOME)})
    assert done.returncode == 2 and b"--claude-cmd: an absolute path is needed" in done.stderr
    assert not (tmp_path / "s").exists()


# -- the claude template running ------------------------------------------------------------------

async def test_a_start_of_claude_without_the_switch_is_refused(make_host: Any, client_for: Any,
                                                             signer: Signer, work: Path) -> None:
    host = await make_host(roots={"fake": str(work), "claude": str(work)})   # a root alone is no template
    client = await client_for(attach=False)
    envelope, _ = signer.start(work, template="claude")
    assert (await ctl(client.nc, start_req(envelope)))["rule"] == "template"
    assert host.sessions == {}


async def test_claude_runs_its_fixed_command_with_its_fixed_env_and_logs_stderr(
        make_host: Any, client_for: Any, signer: Signer, work: Path, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in PLANTED.items():
        monkeypatch.setenv(name, value)
    root, logs = _dir(tmp_path, "claude-root"), _dir(tmp_path, "logs")
    stub, exe, cfg = _stub(tmp_path), _stub(tmp_path, "claude"), _dir(tmp_path, "cfg")
    commands, roots = templates_from(_args(
        "--claude-cmd", str(stub), "--claude-arg=--loud", "--claude-arg", "x", "--claude-root", str(root),
        "--claude-exe", str(exe), "--claude-config-dir", str(cfg), fake_root=work))
    host = await make_host(roots=roots, commands=commands, log_dir=logs)
    client = await client_for()
    outside, _ = signer.start(work, template="claude")             # fake's root is not claude's
    assert (await ctl(client.nc, start_req(outside)))["rule"] == "cwd"
    envelope, start = signer.start(root, template="claude")
    assert (await ctl(client.nc, start_req(envelope)))["ok"]
    report = await _env_report(client, signer, start, await client.open_acp(root))
    assert report["argv"] == ["--loud", "x"]
    fixed = {"CLAUDE_AGENT_ACP_PROTOCOL", "CLAUDE_CODE_EXECUTABLE", "CLAUDE_CONFIG_DIR"}
    assert set(host.command("claude")[1]) == {n for n in AGENT_ENV_PASS if n in os.environ} | {"PATH", *fixed}
    assert set(report["names"]) <= {*AGENT_ENV_PASS, "PATH", *fixed, *ADDED_BY_THE_SYSTEM, *ADDED_BY_SH}, \
        report["names"]
    assert report["values"] == {"PATH": ":".join([str(tmp_path), *AGENT_PATH]), "CLAUDE_AGENT_ACP_PROTOCOL": "v1",
                                "CLAUDE_CODE_EXECUTABLE": str(exe), "CLAUDE_CONFIG_DIR": str(cfg)}
    await ctl(client.nc, {"op": "stop", "session": SESSION})
    log = logs / f"{SESSION}.stderr.log"
    data = log.read_bytes()
    assert data.startswith(b"x" * 1000) and data.endswith(f"[acpx: cut at {AGENT_LOG_MAX} bytes]\n".encode())
    assert len(data) < AGENT_LOG_MAX + 100 and oct(log.stat().st_mode & 0o777) == "0o600"
    assert host.sessions == {}


async def _claude_host(make_host: Any, tmp_path: Path, work: Path, *extra: str) -> tuple[Any, Path]:
    root = _dir(tmp_path, "claude-root")
    commands, roots = templates_from(_args("--claude-cmd", str(_stub(tmp_path)), *extra, "--claude-root", str(root),
                                           fake_root=work))
    return await make_host(roots=roots, commands=commands), root


async def test_a_claude_session_outside_mode_default_is_refused_and_its_agent_ended(
        make_host: Any, client_for: Any, signer: Signer, work: Path, tmp_path: Path) -> None:
    host, root = await _claude_host(make_host, tmp_path, work, "--claude-arg=--mode", "--claude-arg", "auto")
    client = await client_for()
    envelope, _ = signer.start(root, template="claude")
    assert (await ctl(client.nc, start_req(envelope)))["ok"]
    await client.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
    got = await client.call("session/new", {"cwd": str(root), "mcpServers": []})
    assert got[-1]["error"]["data"]["rule"] == "agent-mode" and "result" not in got[-1]
    for _ in range(100):
        if SESSION not in host.sessions or host.sessions[SESSION].state == "ended":
            break
        await asyncio.sleep(0.05)
    assert SESSION not in host.sessions or host.sessions[SESSION].state == "ended"


async def test_a_claude_session_that_leaves_mode_default_is_ended(
        make_host: Any, client_for: Any, signer: Signer, work: Path, tmp_path: Path) -> None:
    host, root = await _claude_host(make_host, tmp_path, work)
    client = await client_for()
    envelope, start = signer.start(root, template="claude")
    assert (await ctl(client.nc, start_req(envelope)))["ok"]
    acp = await client.open_acp(root)                             # answered in mode default: runs
    await client.send(client.prompt_msg(signer, "MODE", start, acp))
    for _ in range(100):
        if SESSION not in host.sessions or host.sessions[SESSION].state == "ended":
            break
        await asyncio.sleep(0.05)
    assert SESSION not in host.sessions or host.sessions[SESSION].state == "ended"


@pytest.mark.parametrize("before", ["an-open-file", "a-directory", "a-link"])
async def test_a_stderr_log_already_there_is_made_private_or_the_stderr_dropped(
        make_host: Any, client_for: Any, signer: Signer, tmp_path: Path, before: str) -> None:
    """An old log keeps no mode of its own (0600 again); one that cannot be opened (a directory, a
    link) costs the log, never the agent: its 2 MiB of stderr are read and dropped, it still answers."""
    root, logs = _dir(tmp_path, "claude-root"), _dir(tmp_path, "logs")
    log = logs / f"{SESSION}.stderr.log"
    if before == "an-open-file":
        log.write_text("old")
        log.chmod(0o644)
    elif before == "a-directory":
        log.mkdir()
    else:
        log.symlink_to(tmp_path / "elsewhere")
    commands, roots = templates_from(_args("--claude-cmd", str(_stub(tmp_path)), "--claude-arg=--loud",
                                           "--claude-root", str(root), fake_root=None))
    await make_host(roots=roots, commands=commands, log_dir=logs)
    client = await client_for()
    envelope, start = signer.start(root, template="claude")
    assert (await ctl(client.nc, start_req(envelope)))["ok"]
    report = await _env_report(client, signer, start, await client.open_acp(root))
    assert report["argv"] == ["--loud"]
    await ctl(client.nc, {"op": "stop", "session": SESSION})
    if before == "an-open-file":
        assert oct(log.stat().st_mode & 0o777) == "0o600" and log.read_bytes().startswith(b"x" * 1000)
    elif before == "a-link":
        assert log.is_symlink() and not (tmp_path / "elsewhere").exists()


async def test_the_host_process_has_the_claude_template_from_its_switches(
        host_process: Any, client_for: Any, signer: Signer, tmp_path: Path) -> None:
    root = _dir(tmp_path, "claude-root")
    host = host_process(extra=["--claude-cmd", str(_stub(tmp_path)), "--claude-root", str(root)])
    await host.start()
    client = await client_for()
    envelope, start = signer.start(root, template="claude")
    assert (await ctl(client.nc, start_req(envelope)))["ok"]
    report = await _env_report(client, signer, start, await client.open_acp(root))
    assert {k: v for k, v in report["values"].items() if k.startswith("CLAUDE_")} == \
        {"CLAUDE_AGENT_ACP_PROTOCOL": "v1"}                       # no exe, no config dir: not set
    assert (tmp_path / "state" / "agent-logs" / f"{SESSION}.stderr.log").exists()


# -- dropped notifications, logged once ------------------------------------------------------------

def test_once_log_writes_a_refused_agent_notification_once_per_method() -> None:
    lines: list[dict[str, Any]] = []
    once = OnceLog(lines.append)
    for _ in range(3):
        for method in ("_auth/status_update", "quota/status_update"):
            once({"dir": "agent", "method": method, "id": False, "rule": "not-allowed"})
        once({"dir": "agent", "method": "fs/read_text_file", "id": True, "rule": "not-allowed"})
        once({"dir": "client", "method": "session/close", "id": False, "rule": "not-allowed"})
    assert [r["method"] for r in lines].count("_auth/status_update") == 1
    assert [r["method"] for r in lines].count("quota/status_update") == 1
    assert [r["method"] for r in lines].count("fs/read_text_file") == 3       # a request: every time
    assert [r["method"] for r in lines].count("session/close") == 3           # the client's: every time


async def test_the_adapters_status_notifications_are_logged_once_per_session(
        make_host: Any, client_for: Any, signer: Signer, work: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setitem(TEMPLATES, "fake", ENV_AGENT)
    await make_host()
    client = await client_for()
    envelope, start = signer.start(work)
    assert (await ctl(client.nc, start_req(envelope)))["ok"]
    acp = await client.open_acp(work)
    for _ in range(2):
        msg = client.prompt_msg(signer, "NOISE", start, acp)
        await client.send(msg)
        got = await client.until(lambda m, rid=msg["id"]: m.get("id") == rid and "method" not in m)
        assert not [m for m in got if "status_update" in str(m.get("method"))]   # none reach the client
    err = capsys.readouterr().err
    for method in ("_auth/status_update", "auth/status_update", "quota/status_update"):
        assert err.count(f'"method": "{method}"') == 1, err
