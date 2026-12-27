"""The private nats-server's users and rights (#1473, `acpx.natsconf`): only the user `client`
publishes on `.in`, `.ack` and the control subject, so an agent with the host's password cannot
answer a permission question; the password switches of host and client; and a whole run with both
users against `fake`."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import nats
import pytest
from nats.errors import NoRespondersError
from nats.errors import TimeoutError as NatsTimeout
from acpx.natsconf import (PasswordFileError, credentials, main, permissions, read_password,
                           server_conf)
from bus_testrig import natsproc
from conftest import ACPX_HOME, MACHINE, HostProcess, password_file
from test_client import ClientProc, _keygen

ENV = {**os.environ, "PYTHONPATH": str(ACPX_HOME)}
S = "sess-0001"
IN, OUT, ACK, CTL = f"acpx.{MACHINE}.{S}.in", f"acpx.{MACHINE}.{S}.out", f"acpx.{MACHINE}.{S}.ack", f"acpx.ctl.{MACHINE}"
QUIET = 0.5      # how long a refused message is given to arrive anyway


# -- the rights, as written -------------------------------------------------------------------

def test_the_rights_are_exactly_these() -> None:
    assert permissions("m1") == {
        "client": {"publish": {"allow": ["acpx.ctl.m1", "acpx.m1.*.in", "acpx.m1.*.ack"]},
                   "subscribe": {"allow": ["acpx.m1.*.out", "_INBOX.>"]}},
        "host": {"publish": {"allow": ["acpx.m1.*.out"]},
                 "subscribe": {"allow": ["acpx.ctl.m1", "acpx.m1.*.in", "acpx.m1.*.ack"]},
                 "allow_responses": True},
    }
    with pytest.raises(ValueError):
        permissions("m1.>")


def test_the_conf_listens_on_loopback_with_two_users_and_nobody_else() -> None:
    conf = server_conf(14222, "m1", "a" * 48, "b" * 48)
    assert natsproc.not_loopback(conf) == []
    assert "host: 127.0.0.1\nport: 14222\n" in conf
    assert re.findall(r'"user": "(\w+)"', conf) == ["client", "host"]
    assert "no_auth_user" not in conf and "accounts" not in conf and "http" not in conf
    for bad in ("short", "a" * 47 + '"', "a b" * 10):
        with pytest.raises(PasswordFileError):
            server_conf(14222, "m1", bad, "b" * 48)
    with pytest.raises(PasswordFileError, match="different"):
        server_conf(14222, "m1", "a" * 48, "a" * 48)


def test_natsconf_writes_a_private_file_and_never_overwrites_it(tmp_path: Path,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    client, _ = password_file(tmp_path / "c.pass")
    host, _ = password_file(tmp_path / "h.pass")
    out = tmp_path / "nats.conf"
    argv = ["--port", "14222", "--machine", "m1", "--client-password-file", str(client),
            "--host-password-file", str(host), "--out", str(out)]
    assert main(argv) == 0
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    before = out.read_text()
    with pytest.raises(SystemExit) as e:
        main(argv)
    assert e.value.code == 2 and "never overwritten" in capsys.readouterr().err
    assert out.read_text() == before


def test_a_password_file_must_be_private_and_not_empty(tmp_path: Path) -> None:
    path = tmp_path / "p"
    path.write_text("secret\n\n")
    path.chmod(0o600)
    assert read_password(str(path)) == "secret\n"          # one trailing newline goes
    path.chmod(0o400)
    assert read_password(str(path)) == "secret\n"
    for mode in (0o640, 0o604, 0o700, 0o644):
        path.chmod(mode)
        with pytest.raises(PasswordFileError, match="0600 or 0400"):
            read_password(str(path))
    path.chmod(0o600)
    path.write_text("\n")
    with pytest.raises(PasswordFileError, match="empty"):
        read_password(str(path))
    (tmp_path / "link").symlink_to(path)
    with pytest.raises(PasswordFileError, match="cannot open"):
        read_password(str(tmp_path / "link"))
    with pytest.raises(PasswordFileError, match="cannot open"):
        read_password(str(tmp_path / "nope"))


def test_user_and_password_file_go_together(tmp_path: Path) -> None:
    path, password = password_file(tmp_path / "p")
    assert credentials(None, None) == {}
    assert credentials("host", str(path)) == {"user": "host", "password": password}
    for user, file in (("host", None), (None, str(path))):
        with pytest.raises(PasswordFileError, match="together"):
            credentials(user, file)


@pytest.mark.parametrize("prog", ["host", "client"])
def test_a_bad_password_switch_is_refused_before_anything_connects(tmp_path: Path, prog: str) -> None:
    path, password = password_file(tmp_path / "p")
    if prog == "host":
        work = tmp_path / "w"
        work.mkdir()
        argv = [sys.executable, "-m", "acpx.host", "--nats", "nats://127.0.0.1:1", "--machine", MACHINE,
                "--state-dir", str(tmp_path / "s"), "--signer-file", str(tmp_path / "f"), "--fake-root", str(work)]
    else:
        argv = [sys.executable, "-m", "acpx.client", "run", "--nats", "nats://127.0.0.1:1", "--machine", MACHINE,
                "--key", str(tmp_path / "k"), "--template", "fake", "--cwd", str(tmp_path)]
    for extra, says in ((["--nats-user", "host"], b"go together"),
                        (["--nats-password-file", str(path)], b"go together")):
        done = subprocess.run(argv + extra, capture_output=True, timeout=30, env=ENV)
        assert done.returncode == 2 and says in done.stderr, done.stderr
    path.chmod(0o644)
    done = subprocess.run(argv + ["--nats-user", "host", "--nats-password-file", str(path)],
                          capture_output=True, timeout=30, env=ENV)
    assert done.returncode == 2 and b"mode must be 0600 or 0400" in done.stderr, done.stderr
    assert password.encode() not in done.stderr
    assert not (tmp_path / "s").exists()


# -- the rights, enforced by a real nats-server ------------------------------------------------

class Conn:
    """A connection as one user that records the server's errors (a permissions violation)."""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.nc: Any = None
        self.got: dict[str, list[bytes]] = {}

    async def open(self, url: str, user: str, password: str) -> Conn:
        async def on_error(exc: Exception) -> None:
            self.errors.append(str(exc))
        self.nc = await nats.connect(url, user=user, password=password, error_cb=on_error,
                                     allow_reconnect=False, connect_timeout=5)
        return self

    async def sub(self, subject: str) -> None:
        async def got(msg: Any) -> None:
            self.got.setdefault(subject, []).append(msg.data)
        await self.nc.subscribe(subject, cb=got)
        await self.nc.flush()

    async def pub(self, subject: str, data: bytes) -> None:
        await self.nc.publish(subject, data)
        await self.nc.flush()

    def violations(self, what: str) -> list[str]:
        return [e for e in self.errors if "permissions violation" in e.lower() and what in e.lower()]


@pytest.fixture
async def as_user(secured_nats: Any) -> Any:
    made: list[Conn] = []

    async def make(user: str) -> Conn:
        made.append(await Conn().open(secured_nats.url, user, secured_nats.passwords[user]))
        return made[-1]

    try:
        yield make
    finally:
        for c in made:
            if not c.nc.is_closed:
                await c.nc.close()


async def test_no_password_or_a_wrong_one_is_refused(secured_nats: Any) -> None:
    attempts: list[dict[str, Any]] = [{}, {"user": "host", "password": "wrong-" + "x" * 30},
                                      {"user": "client", "password": secured_nats.passwords["host"]},
                                      {"user": "agent", "password": secured_nats.passwords["host"]}]
    for kw in attempts:
        async def quiet(exc: Exception) -> None:
            pass
        with pytest.raises(Exception) as e:   # noqa: PT011 - nats-py's error type varies by version
            nc = await nats.connect(secured_nats.url, allow_reconnect=False, connect_timeout=5,
                                    error_cb=quiet, **kw)
            await nc.close()
        assert "authorization" in repr(e.value).lower() or "nats: no servers" in repr(e.value).lower(), repr(e.value)


async def test_the_host_user_cannot_publish_on_in_ack_or_the_control_subject(as_user: Any) -> None:
    listener, agent, client = await as_user("host"), await as_user("host"), await as_user("client")
    for subject in (IN, ACK, CTL):
        await listener.sub(subject)
    for subject in (IN, ACK, CTL):
        await agent.pub(subject, b'{"jsonrpc":"2.0","id":"fake-1","result":{"outcome":{"outcome":"selected"}}}')
    await asyncio.sleep(QUIET)
    assert listener.got == {}
    for subject in (IN, ACK, CTL):
        assert agent.violations(subject.lower()), agent.errors
    for subject in (IN, ACK, CTL):       # the same subjects carry the client's messages
        await client.pub(subject, b"from the client")
    await asyncio.sleep(QUIET)
    assert listener.got == {s: [b"from the client"] for s in (IN, ACK, CTL)}


async def test_the_host_user_answers_a_request_but_writes_no_other_inbox(as_user: Any) -> None:
    host, client = await as_user("host"), await as_user("client")

    async def answer(msg: Any) -> None:
        await msg.respond(b"pong")
    await host.nc.subscribe(CTL, cb=answer)
    await host.nc.flush()
    assert (await client.nc.request(CTL, b"ping", timeout=5)).data == b"pong"
    await client.sub("_INBOX.>")
    await host.pub("_INBOX.forged.1", b"forged")
    await asyncio.sleep(QUIET)
    assert client.got == {} and host.violations("_inbox.forged.1"), host.errors


async def test_the_client_user_cannot_publish_on_out_nor_read_in(as_user: Any) -> None:
    reader, other, host = await as_user("client"), await as_user("client"), await as_user("host")
    await reader.sub(OUT)
    await other.pub(OUT, b"forged")
    await asyncio.sleep(QUIET)
    assert reader.got == {} and other.violations(OUT.lower()), other.errors
    await host.pub(OUT, b"from the host")
    await asyncio.sleep(QUIET)
    assert reader.got == {OUT: [b"from the host"]}
    await reader.sub(IN)
    await other.pub(IN, b"a prompt")
    await asyncio.sleep(QUIET)
    assert IN not in reader.got and reader.violations("subscription"), reader.errors


async def test_another_machine_is_out_of_reach(as_user: Any) -> None:
    host, client = await as_user("host"), await as_user("client")
    await client.sub("acpx.m2.sess-0001.out")
    await client.pub("acpx.ctl.m2", b"x")
    await client.pub("acpx.m2.sess-0001.in", b"x")
    await asyncio.sleep(QUIET)
    assert client.violations("subscription") and client.violations("acpx.ctl.m2") \
        and client.violations("acpx.m2.sess-0001.in"), client.errors
    await host.pub("acpx.m2.sess-0001.out", b"x")
    await asyncio.sleep(QUIET)
    assert host.violations("acpx.m2.sess-0001.out"), host.errors


# -- a whole run with both users ----------------------------------------------------------------

async def test_a_run_with_both_users_against_fake(secured_nats: Any, tmp_path: Path, signer: Any,
                                                  work: Path) -> None:
    """Start, prompt, permission yes and no, stop: host as `host`, client as `client`."""
    key = _keygen(tmp_path)
    files = secured_nats.files
    host = HostProcess(secured_nats.url, tmp_path, work,
                       extra=["--nats-user", "host", "--nats-password-file", str(files["host"])])
    client = None
    try:
        await host.start()
        client = ClientProc(secured_nats.url, key, work,
                            extra=["--nats-user", "client", "--nats-password-file", str(files["client"])])
        await client.expect("[session fs-")
        client.type("hello")
        assert "echo: hello (done)" in await client.expect("[end_turn]")
        client.type("ASK")
        await client.expect("allow? [y/N] ")
        client.type("y")
        assert "permission: allow-once" in await client.expect("[end_turn]")
        client.type("ASK")
        await client.expect("allow? [y/N] ")
        client.type("n")
        assert "permission: reject-once" in await client.expect("[end_turn]")
        client.interrupt()
        await client.expect("[stopped]")
        assert await client.exit_code() == 0
    finally:
        if client:
            client.kill()
        host.kill()
    log = (tmp_path / "host.log").read_text()
    assert secured_nats.passwords["host"] not in log and "violation" not in log.lower()


async def test_a_host_with_the_client_users_rights_missing_does_not_serve(secured_nats: Any, tmp_path: Path,
                                                                        signer: Any, work: Path) -> None:
    """The host logged in as `client` cannot subscribe `.in` or answer: a start gets no answer."""
    files = secured_nats.files
    host = HostProcess(secured_nats.url, tmp_path, work,
                       extra=["--nats-user", "client", "--nats-password-file", str(files["client"])])
    try:
        await host.start()
        nc = await nats.connect(secured_nats.url, user="client", password=secured_nats.passwords["client"],
                                allow_reconnect=False)
        try:
            with pytest.raises((NoRespondersError, NatsTimeout)):
                await nc.request(CTL, b'{"op":"ping"}', timeout=2)
        finally:
            await nc.close()
    finally:
        host.kill()
