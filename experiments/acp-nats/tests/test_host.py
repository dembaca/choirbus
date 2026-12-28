"""The host over a real nats-server on 127.0.0.1 with the fake agent (#1473)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import acpx
import pytest
from acpx.fake_agent import big_text
from acpx.frames import CLIENT_TO_HOST_MAX, PART_MAX, Frame
from acpx.host import TEMPLATES, Host, Options, end_process, parser
from acpx.nonces import NonceStore
from choirbus.signedobj import SignedObjectError, unb64u
from conftest import (SESSION, Client, Signer, ctl, group_gone, start_req, texts,
                      wait_group_gone)

HERE = Path(__file__).resolve().parent


def _answer(rid: Any) -> Any:
    return lambda m: m.get("id") == rid and "method" not in m


def _nonce(msg: dict[str, Any]) -> str:
    env = json.loads(msg["params"]["_meta"]["choirbus/signed"])
    return str(json.loads(unb64u(env["object"]))["nonce"])


@dataclass
class Run:
    host: Host
    client: Client
    reply: dict[str, Any]
    acp: str
    start: str
    signer: Signer

    def prompt(self, text: str, client: Client | None = None) -> dict[str, Any]:
        return (client or self.client).prompt_msg(self.signer, text, self.start, self.acp)

    @property
    def session(self) -> Any:
        return self.host.sessions[SESSION]


async def _started(make_host: Any, client_for: Any, signer: Signer, work: Path,
                   opts: Options | None = None, auto_ack: bool = True) -> Run:
    host = await make_host(opts)
    client = await client_for(auto_ack=auto_ack)
    envelope, start = signer.start(work)
    reply = await ctl(client.nc, start_req(envelope))
    assert reply["ok"], reply
    acp = await client.open_acp(work)
    return Run(host, client, reply, acp, start, signer)


async def test_a_prompt_streams_and_ends_its_turn(make_host: Any, client_for: Any, signer: Signer,
                                                  work: Path) -> None:
    run = await _started(make_host, client_for, signer, work)
    msg = run.prompt("hello")
    await run.client.send(msg)
    got = await run.client.until(_answer(msg["id"]))
    assert texts(got) == ["echo: ", "hello", " (done)"]
    assert got[-1]["result"] == {"stopReason": "end_turn"}
    assert run.host.nonces.unfinished() == [] and run.session.ctx.prompt_nonces == {}


async def test_three_megabytes_from_the_agent_arrive_byte_equal(make_host: Any, client_for: Any,
                                                                signer: Signer, work: Path) -> None:
    run = await _started(make_host, client_for, signer, work)
    msg = run.prompt("BIG")
    await run.client.send(msg)
    got = await run.client.until(_answer(msg["id"]), timeout=30)
    assert texts(got) == [big_text()]
    assert run.session.out.next_seq > 12   # the chunk went as parts


async def test_before_a_signed_start_requests_are_refused(make_host: Any, client_for: Any) -> None:
    await make_host()
    client = await client_for()
    assert (await ctl(client.nc, {"op": "start", "session": SESSION, "envelope": "{}"}))["ok"] is False
    assert (await ctl(client.nc, {"op": "ping"}))["sessions"] == {}


async def test_a_refused_request_gets_an_error_with_its_rule(make_host: Any, client_for: Any,
                                                             signer: Signer, work: Path) -> None:
    run = await _started(make_host, client_for, signer, work)
    got = await run.client.call("session/close", {"sessionId": run.acp})
    assert got[-1]["error"]["code"] == -32601
    assert got[-1]["error"]["data"] == {"rule": "not-allowed"}


async def test_an_unsigned_prompt_gets_32010(make_host: Any, client_for: Any, signer: Signer,
                                             work: Path) -> None:
    run = await _started(make_host, client_for, signer, work)
    got = await run.client.call("session/prompt", {"sessionId": run.acp, "prompt": []})
    assert got[-1]["error"]["code"] == -32010 and got[-1]["error"]["data"]["rule"] == "unsigned"


async def test_more_than_one_mebibyte_to_the_host_is_refused(make_host: Any, client_for: Any,
                                                             signer: Signer, work: Path) -> None:
    run = await _started(make_host, client_for, signer, work)
    big = run.prompt("x" * CLIENT_TO_HOST_MAX)
    for frame in run.client.frames(big, limit=2 * CLIENT_TO_HOST_MAX):
        await run.client.publish(frame)
    got = await run.client.call("session/cancel-probe", {})   # the session still answers
    assert got[-1]["error"]["data"]["rule"] == "not-allowed" and run.session.refused >= 1
    assert not [m for m in got if m.get("id") == big["id"]]


async def test_half_messages_to_the_host_do_not_pile_up(make_host: Any, client_for: Any,
                                                        signer: Signer, work: Path) -> None:
    run = await _started(make_host, client_for, signer, work)
    for i in range(20):
        await run.client.publish(run.client.frames({"pad": "y" * (PART_MAX + i)})[0])
    await run.client.call("session/close", {})
    inbound = run.session.inbound
    assert len(inbound.partial) <= 1 and inbound.buffered <= PART_MAX


async def test_a_prompt_frame_sent_twice_reaches_the_agent_once(make_host: Any, client_for: Any,
                                                                signer: Signer, work: Path) -> None:
    run = await _started(make_host, client_for, signer, work)
    msg = run.prompt("once")
    frames = run.client.frames(msg)
    for frame in frames + frames:
        await run.client.publish(frame)
    got = await run.client.until(_answer(msg["id"]))
    await asyncio.sleep(0.5)
    while not run.client.inbox.empty():
        got.append(run.client.inbox.get_nowait())
    answers = [m for m in got if m.get("id") == msg["id"]]
    assert len(answers) == 1 and "error" not in answers[0]
    assert texts(got).count("once") == 1


async def test_without_acks_the_agent_is_not_read_then_the_session_stalls(
        make_host: Any, client_for: Any, signer: Signer, work: Path) -> None:
    opts = Options(buffer_limit=64 * 1024, stall_after=2.5, watch_every=0.1)
    run = await _started(make_host, client_for, signer, work, opts, auto_ack=False)
    s = run.session
    await run.client.send(run.prompt("FLOOD"))
    await asyncio.sleep(1.0)
    read = s.lines_read
    await asyncio.sleep(0.5)
    assert s.lines_read == read < 2000           # backpressure: the agent waits on its pipe
    assert s.buf.size <= 64 * 1024 and s.state == "running" and not s.cancel_sent
    for _ in range(50):
        if s.state == "stalled":
            break
        await asyncio.sleep(0.1)
    assert s.state == "stalled" and s.cancel_sent
    # a later attach gets a gap for what fell out, then the turn's end: cancelled
    again = await client_for(attach=False)
    await again.attach(1)
    got = await again.until(lambda m: "stopReason" in (m.get("result") or {}), timeout=30)
    assert "gap" in got[0] and got[-1]["result"]["stopReason"] == "cancelled"


async def test_a_nats_restart_mid_stream_loses_nothing(make_host: Any, client_for: Any, nats_server: Any,
                                                       signer: Signer, work: Path) -> None:
    run = await _started(make_host, client_for, signer, work)
    msg = run.prompt("MANY")
    await run.client.send(msg)
    got = await run.client.until(lambda m: texts([m])[:1] != [] and texts([m])[0].startswith("chunk 20 "))
    nats_server.stop()
    await asyncio.sleep(0.5)
    nats_server.start()
    got += await run.client.until(_answer(msg["id"]), timeout=40)
    assert [t.split()[1] for t in texts(got)] == [str(i) for i in range(200)]
    assert not [m for m in got if "gap" in m] and got[-1]["result"]["stopReason"] == "end_turn"


async def test_a_client_dies_and_another_attaches(make_host: Any, client_for: Any, signer: Signer,
                                                  work: Path) -> None:
    run = await _started(make_host, client_for, signer, work)
    first = run.client
    msg = run.prompt("MANY")
    await first.send(msg)
    got = await first.until(lambda m: texts([m])[:1] != [] and texts([m])[0].startswith("chunk 30 "))
    cursor = first.order.next
    await first.nc.close()                     # the client dies; what it had is in `got`
    second = await client_for(attach=False)
    await second.attach(cursor)                # resumes where the first one stopped
    got += await second.until(_answer(msg["id"]), timeout=30)
    assert [t.split()[1] for t in texts(got)] == [str(i) for i in range(200)]
    third = await client_for(attach=False)
    await third.attach(1)                      # from the start: acknowledged frames are gone
    gap = await third.until(lambda m: "gap" in m, timeout=10)
    assert gap[-1]["gap"][0] == 1


async def test_cancel_ends_the_turn_and_the_next_prompt_runs(make_host: Any, client_for: Any,
                                                             signer: Signer, work: Path) -> None:
    run = await _started(make_host, client_for, signer, work)
    msg = run.prompt("SLOW")
    await run.client.send(msg)
    await run.client.until(lambda m: texts([m]) == ["slow 2"])
    await run.client.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": run.acp}})
    got = await run.client.until(_answer(msg["id"]))
    assert got[-1]["result"] == {"stopReason": "cancelled"} and len(texts(got)) < 190
    nxt = run.prompt("again")
    await run.client.send(nxt)
    assert (await run.client.until(_answer(nxt["id"])))[-1]["result"] == {"stopReason": "end_turn"}


async def test_stop_and_close_end_the_agents_process_group(make_host: Any, client_for: Any,
                                                           signer: Signer, work: Path) -> None:
    run = await _started(make_host, client_for, signer, work)
    proc = run.session.proc
    assert run.reply["pid"] == proc.pid and not group_gone(proc.pid)
    assert await ctl(run.client.nc, {"op": "stop", "session": SESSION}) == {"ok": True}
    assert proc.returncode is not None and await wait_group_gone(proc.pid)
    # the host's own end ends every agent too
    envelope, _ = signer.start(work, "sess-0002")
    assert (await ctl(run.client.nc, start_req(envelope, "sess-0002")))["ok"]
    proc2 = run.host.sessions["sess-0002"].proc
    assert proc2.returncode is None
    await run.host.close()
    assert proc2.returncode is not None and await wait_group_gone(proc2.pid)


async def test_a_refused_start_starts_no_process(make_host: Any, client_for: Any, signer: Signer,
                                                 work: Path, tmp_path: Path) -> None:
    host = await make_host()
    client = await client_for(attach=False)
    outside, _ = signer.start(tmp_path)                       # not under the template's root
    assert (await ctl(client.nc, start_req(outside)))["rule"] == "cwd"
    assert (await ctl(client.nc, start_req("{}", "bad.id")))["rule"] == "bad-session"
    envelope, _ = signer.start(work)
    assert (await ctl(client.nc, start_req(envelope)))["ok"]
    assert (await ctl(client.nc, start_req(envelope)))["rule"] == "session-running"
    assert list(host.sessions) == [SESSION]
    assert (await ctl(client.nc, {"op": "ping"}))["sessions"] == {SESSION: "running"}


async def test_the_outer_session_must_be_the_signed_one(make_host: Any, client_for: Any, signer: Signer,
                                                      work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[tuple[Any, ...]] = []
    spawn = asyncio.create_subprocess_exec

    async def counted(*argv: Any, **kw: Any) -> Any:
        started.append(argv)
        return await spawn(*argv, **kw)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", counted)
    host = await make_host()
    client = await client_for(attach=False)
    envelope, _ = signer.start(work, "sess-000b")             # signed for B
    reply = await ctl(client.nc, start_req(envelope, "sess-000a"))   # asked for A
    assert reply == {"ok": False, "error": "refused", "rule": "session-mismatch"}
    assert started == [] and host.sessions == {}
    # nothing was spent: the same word under its own session starts B, by its signed name
    reply = await ctl(client.nc, start_req(envelope, "sess-000b"))
    assert reply["ok"] and reply["session"] == "sess-000b" and len(started) == 1
    assert list(host.sessions) == ["sess-000b"] and host.sessions["sess-000b"].ctx.session == "sess-000b"


async def test_without_a_nonce_file_a_fresh_start_is_refused(host_process: Any, client_for: Any,
                                                             signer: Signer, work: Path,
                                                             tmp_path: Path) -> None:
    host = host_process(state=tmp_path / "bare")               # no acp_nonces in it
    await host.start()
    client = await client_for(attach=False)
    envelope, _ = signer.start(work)
    reply = await ctl(client.nc, start_req(envelope))
    assert reply == {"ok": False, "error": "refused", "rule": "boot-fence"}
    assert (await ctl(client.nc, {"op": "ping"}))["sessions"] == {}


def test_the_boot_fence_lasts_660_s_and_only_the_clock_ends_it(tmp_path: Path) -> None:
    boot = int(time.time())
    fenced = NonceStore(tmp_path / "bare", boot=boot)
    with pytest.raises(SignedObjectError) as e:
        fenced.spend("bm9uY2Utbm9uY2UtMDE", iat=boot, exp=boot + 300, now=boot)
    assert e.value.rule == "boot-fence"
    fenced.spend("bm9uY2Utbm9uY2UtMDI", iat=boot, exp=boot + 900, now=boot + 660)   # the fence is over
    # no switch of the host lifts it: its options are these, and nothing reads the environment
    # but `agent_env`, which hands an agent only AGENT_ENV_PASS, and `claude_env`, which copies the names
    # `--claude-env` gives into the template `claude` only, never into the host (test_agent_env.py)
    options = {o for action in parser()._actions for o in action.option_strings}
    assert options == {"-h", "--help", "--nats", "--machine", "--state-dir", "--signer-file", "--fake-root",
                       "--claude-cmd", "--claude-arg", "--claude-root", "--claude-exe", "--claude-config-dir",
                       "--claude-env", "--nats-user", "--nats-password-file"}
    home = Path(acpx.__file__).parent
    for path in home.glob("*.py"):
        found = re.findall(r".*(?:os\.environ|getenv).*", path.read_text())
        allowed = ["def agent_env(argv0: str, source: Mapping[str, str] = os.environ) -> dict[str, str]:",
                   "def claude_env(names: list[str], source: Mapping[str, str] = os.environ) -> dict[str, str]:"]
        assert found == (allowed if path.name == "host.py" else []), path.name
    # and the host opens its store without a `boot` of its own
    assert re.findall(r"NonceStore\(([^)]*)\)", (home / "host.py").read_text()) == ["args.state_dir"]
    # nor writes the tests' unfenced store
    assert "create_empty" not in (home / "host.py").read_text()


async def test_host_sigkill_new_epoch_unfinished_nonce_and_session_load(
        host_process: Any, client_for: Any, signer: Signer, work: Path) -> None:
    host = host_process()
    epoch1 = await host.start()
    client = await client_for()
    envelope1, start1 = signer.start(work)
    first = await ctl(client.nc, start_req(envelope1))
    acp = await client.open_acp(work)
    done = client.prompt_msg(signer, "remember me", start1, acp)
    await client.send(done)
    await client.until(_answer(done["id"]))
    held = client.prompt_msg(signer, "HOLD", start1, acp)
    await client.send(held)
    await asyncio.sleep(0.5)                   # its nonce is open: the agent has not answered

    host.kill()
    assert await wait_group_gone(first["pid"]), "the agent outlived its host"

    again = host_process()
    epoch2 = await again.start()
    assert epoch2 != epoch1
    assert (await ctl(client.nc, start_req(envelope1)))["rule"] == "nonce-spent"
    envelope2, start2 = signer.start(work)
    second = await ctl(client.nc, start_req(envelope2))
    assert second["ok"] and second["epoch"] == epoch2
    assert second["unfinished"] == [_nonce(held)[:8]]

    fresh = await client_for()
    await fresh.call("initialize", {"protocolVersion": 1})
    history = await fresh.call("session/load", {"sessionId": acp, "cwd": str(work), "mcpServers": []})
    assert "remember me" in texts(history) and "result" in history[-1]
    # the old words as they were: bound to the old start
    for word in (held, done):
        resent = {**word, "id": fresh.next_id}
        fresh.next_id += 1
        await fresh.send(resent)
        error = (await fresh.until(_answer(resent["id"])))[-1]["error"]
        assert (error["code"], error["data"]["rule"]) == (-32010, "wrong-start")
    # their nonces signed again under the new start
    for word, code, rule in ((held, -32011, "nonce-unfinished"), (done, -32010, "nonce-spent")):
        text = word["params"]["prompt"][0]["text"]
        resent = fresh.prompt_msg(signer, text, start2, acp, nonce=_nonce(word))
        await fresh.send(resent)
        error = (await fresh.until(_answer(resent["id"])))[-1]["error"]
        assert (error["code"], error["data"]["rule"]) == (code, rule)
    # signed again with a new nonce under the new start, the unfinished prompt runs
    nxt = fresh.prompt_msg(signer, "HOLD", start2, acp)
    await fresh.send(nxt)
    assert (await fresh.until(_answer(nxt["id"])))[-1]["result"]["stopReason"] == "end_turn"
    again.kill()
    assert await wait_group_gone(second["pid"])


# -- review 42aq: one writer per direction, no session holds up another, process group, strict JSON --

async def _open(client_for: Any, signer: Signer, work: Path, session: str,
                auto_ack: bool = True) -> tuple[Client, str, str]:
    """A second session on the running host: (client, its start's nonce, the agent's session)."""
    client = await client_for(session=session, auto_ack=auto_ack)
    envelope, start = signer.start(work, session)
    assert (await ctl(client.nc, start_req(envelope, session)))["ok"]
    return client, start, await client.open_acp(work)


async def _eventually(cond: Any, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, "condition not reached"
        await asyncio.sleep(0.02)


async def _send_raw(client: Client, payload: bytes) -> None:
    for frame in client.out.split(payload, CLIENT_TO_HOST_MAX):
        await client.publish(frame)


async def test_a_reply_waits_behind_a_message_whose_parts_wait(make_host: Any, client_for: Any,
                                                               signer: Signer, work: Path) -> None:
    """Finding 1: a refusal got the seq after a 13-part message whose part 2 waited at the full
    buffer, but a small frame still fitted: the buffer held [.., k, k+13], `since(k+1)` gave k+13
    and no gap. One writer numbers whole messages: the reply waits behind the message."""
    opts = Options(buffer_limit=PART_MAX + 32 * 1024, stall_after=60)
    run = await _started(make_host, client_for, signer, work, opts, auto_ack=False)
    s = run.session
    await run.client.send(run.prompt("BIG"))
    await _eventually(lambda: s.buf.size >= PART_MAX)      # part 1 is in, part 2 waits for room
    await asyncio.sleep(0.3)
    refused = run.client.request_msg("session/close", {})
    await run.client.send(refused)
    await asyncio.sleep(0.5)
    seqs = list(s.buf.frames)
    assert seqs == list(range(seqs[0], seqs[0] + len(seqs))) and s.buf.last_seq == seqs[-1]
    assert [f.seq for f in s.buf.since(seqs[-1])[1]] == [seqs[-1]]
    # acknowledged, everything comes in order: the whole chunk, then the refusal
    run.client.auto_ack = True
    await run.client.nc.publish(f"{run.client.subject}.ack",
                                json.dumps({"ack": run.client.order.next - 1}).encode())
    got = await run.client.until(_answer(refused["id"]), timeout=30)
    assert texts(got) == [big_text()] and got[-1]["error"]["data"] == {"rule": "not-allowed"}
    assert run.client.order.gaps == []


async def test_a_session_whose_agent_does_not_read_holds_up_no_other(
        make_host: Any, client_for: Any, signer: Signer, work: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding 2: the one `.in` callback waited in `drain()` for an agent that did not read, and
    every session's frames waited behind it."""
    monkeypatch.setitem(TEMPLATES, "fake", [sys.executable, "-I", str(HERE / "deaf_agent.py")])
    run = await _started(make_host, client_for, signer, work)
    other, start, acp = await _open(client_for, signer, work, "sess-000b")
    deaf = run.prompt("DEAF")
    await run.client.send(deaf)
    await run.client.until(_answer(deaf["id"]))
    await asyncio.sleep(0.2)                     # A's agent reads its stdin no more
    for _ in range(3):                           # far more than the pipe and the writer's buffer hold
        await run.client.send(run.client.request_msg(
            "initialize", {"protocolVersion": 1, "clientInfo": {"name": "x" * 300_000}}))
    await asyncio.sleep(0.5)
    msg = other.prompt_msg(signer, "hello", start, acp)
    began = time.monotonic()
    await other.send(msg)
    got = await other.until(_answer(msg["id"]), timeout=2, poke=False)
    assert got[-1]["result"] == {"stopReason": "end_turn"} and time.monotonic() - began < 2


async def test_a_session_whose_buffer_is_full_holds_up_no_other(make_host: Any, client_for: Any,
                                                                signer: Signer, work: Path) -> None:
    """Finding 2: a refusal waited for room in a full `.out` buffer inside the one `.in` callback."""
    opts = Options(buffer_limit=64 * 1024, stall_after=60)
    run = await _started(make_host, client_for, signer, work, opts, auto_ack=False)
    other, start, acp = await _open(client_for, signer, work, "sess-000b")
    await run.client.send(run.prompt("FLOOD"))
    await asyncio.sleep(1.0)                     # A's buffer is full, its agent waits on its pipe
    for _ in range(20):                          # refusals: the first may still fit, then none does
        await run.client.send(run.client.request_msg("session/close", {}))
    await asyncio.sleep(0.5)
    msg = other.prompt_msg(signer, "hello", start, acp)
    began = time.monotonic()
    await other.send(msg)
    got = await other.until(_answer(msg["id"]), timeout=2, poke=False)
    assert got[-1]["result"] == {"stopReason": "end_turn"} and time.monotonic() - began < 2
    assert run.session.state == "running"


@pytest.mark.xfail(strict=True, reason="known: client epoch/seq not bound to anything signed; "
                                       "open question to ADR-034")
async def test_a_forged_high_epoch_frame_does_not_shut_the_tunnel(make_host: Any, client_for: Any,
                                                                  signer: Signer, work: Path) -> None:
    """Finding 3, shown, not fixed: dedupe runs before anything is verified, so any sender on `.in`
    sets the epoch. 10**19, since a client's epoch is its time_ns() (about 1.8e18): 10**18 would be
    below it and dropped."""
    run = await _started(make_host, client_for, signer, work)
    await run.client.publish(Frame(10**19, 1, 1, 1, 1, b"{}"))
    msg = run.prompt("hello")
    await run.client.send(msg)
    got = await run.client.until(_answer(msg["id"]), timeout=3)
    assert got[-1]["result"] == {"stopReason": "end_turn"}


async def test_end_process_ends_a_child_the_leader_left_behind() -> None:
    """Finding 4: with the leader gone, `end_process` signalled no one and the child lived on."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(HERE / "forking_agent.py"), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, start_new_session=True)
    pgid = proc.pid
    try:
        assert proc.stdout is not None
        int(await asyncio.wait_for(proc.stdout.readline(), 10))
        await asyncio.wait_for(proc.wait(), 10)          # the leader has exited
        assert not group_gone(pgid)                      # its child is still in the group
        await end_process(proc, grace=0.5)               # the child ignores SIGTERM: SIGKILL
        assert await wait_group_gone(pgid, timeout=5)
    finally:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass


@pytest.mark.parametrize("depth", [5000, 300_000])
async def test_a_message_nested_too_deep_gets_an_error_and_the_host_serves_on(
        make_host: Any, client_for: Any, signer: Signer, work: Path, depth: int) -> None:
    """Finding 5: deep nesting was parsed as it came. On Python 3.14 5000 levels still parse (the
    old host then judged the prompt: -32010 `unsigned`); 300 000 (600 KB) raise RecursionError out
    of the callback, and the request got no answer at all. Both are refused before parsing now."""
    run = await _started(make_host, client_for, signer, work)
    deep = b'{"jsonrpc":"2.0","id":77,"method":"session/prompt","params":{"sessionId":"%s","prompt":%s%s}}' % (
        run.acp.encode(), b"[" * depth, b"]" * depth)
    await _send_raw(run.client, deep)
    error = (await run.client.until(_answer(77), timeout=5))[-1].get("error")
    assert error == {"code": -32600, "message": "Invalid Request", "data": {"rule": "too-deep"}}
    msg = run.prompt("still here")
    await run.client.send(msg)
    assert (await run.client.until(_answer(msg["id"])))[-1]["result"] == {"stopReason": "end_turn"}


def _spy_stdin(run: Run) -> list[bytes]:
    """What the host writes to the agent's stdin from now on."""
    stdin, seen = run.session.proc.stdin, []
    write = stdin.write

    def spy(data: bytes) -> None:
        seen.append(bytes(data))
        write(data)

    stdin.write = spy
    return seen


def _strict(line: bytes) -> Any:
    def refuse(name: str) -> Any:
        raise ValueError(name)
    return json.loads(line, parse_constant=refuse)


async def test_nan_in_a_notification_never_reaches_the_agent(make_host: Any, client_for: Any,
                                                             signer: Signer, work: Path) -> None:
    """Finding 5: `session/cancel` with NaN went to the agent as `NaN`, which is no JSON."""
    run = await _started(make_host, client_for, signer, work)
    seen = _spy_stdin(run)
    await _send_raw(run.client, b'{"jsonrpc":"2.0","method":"session/cancel","params":{"sessionId":NaN}}')
    msg = run.prompt("after")                    # sent later, so written to the agent later
    await run.client.send(msg)
    await run.client.until(_answer(msg["id"]))
    lines = b"".join(seen).splitlines()
    assert lines and [_strict(line).get("method") for line in lines] == ["session/prompt"]


async def test_nan_or_infinity_in_a_request_gets_a_parse_error(make_host: Any, client_for: Any,
                                                               signer: Signer, work: Path) -> None:
    """Finding 5: NaN, Infinity, -Infinity, and 1e400 (a float that overflows to inf) passed the
    gate and reached the agent; now the request gets -32700 and the agent sees nothing of it."""
    run = await _started(make_host, client_for, signer, work)
    seen = _spy_stdin(run)
    for rid, value in enumerate((b"NaN", b"Infinity", b"-Infinity", b"1e400"), start=900):
        await _send_raw(run.client, b'{"jsonrpc":"2.0","id":%d,"method":"initialize","params":'
                                    b'{"protocolVersion":1,"clientInfo":{"name":%s}}}' % (rid, value))
        error = (await run.client.until(_answer(rid), timeout=5))[-1].get("error")
        assert error == {"code": -32700, "message": "Parse error", "data": {"rule": "parse-error"}}, value
    assert seen == []


# -- review 42aq, round 3: a linear depth scan on UTF-8 only, the group ended at the agent's own exit --

_UNTERMINATED = b'{"jsonrpc":"2.0","id":5,"method":"initialize","params":"'
_PARSE_TIMED = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
from acpx.host import MIB, _request_id, parse
head = %r
shapes = {"escaped quotes": head + b'\\"' * ((MIB - len(head)) // 2),
          "brackets": b"[" * MIB,
          "one long string": head + b"x" * (MIB - len(head) - 3) + b'"}',
          "flat array": b"[" + b"[1]," * (MIB // 4 - 1) + b"[1]]"}
for name, payload in shapes.items():
    began = time.perf_counter()
    if parse(payload)[1]:
        _request_id(payload)          # what the `.in` callback does with a refused message
    print(name, time.perf_counter() - began)
""" % _UNTERMINATED


def test_parse_takes_linear_time_on_a_mebibyte() -> None:
    """Round 3, finding 1: `_TOKEN` went back over the rest of the payload from every `"` of an
    unterminated string of `\\"`: 160 KB took about 3 minutes. In a child process, so that a
    regression fails at the time limit instead of freezing the suite."""
    import subprocess
    try:
        out = subprocess.run([sys.executable, "-I", "-c", _PARSE_TIMED, str(Path(acpx.__file__).parent.parent)],
                             capture_output=True, text=True, timeout=30, check=True).stdout
    except subprocess.TimeoutExpired:
        pytest.fail("parse took more than 30 s on 1 MiB")
    times = {line.rsplit(" ", 1)[0]: float(line.rsplit(" ", 1)[1]) for line in out.splitlines()}
    assert len(times) == 4 and max(times.values()) < 0.5, times


@pytest.mark.parametrize("size", [30_000, 160_000])
async def test_an_unterminated_string_of_escaped_quotes_holds_up_no_other_session(
        make_host: Any, client_for: Any, signer: Signer, work: Path, size: int) -> None:
    """Round 3, finding 1: 30 KB of `\\"` on session A held up session B's signed prompt for 6.5 s,
    160 KB for about 3 minutes, all in the one `.in` callback, before gate and signature."""
    run = await _started(make_host, client_for, signer, work)
    other, start, acp = await _open(client_for, signer, work, "sess-000b")
    msg = other.prompt_msg(signer, "hello", start, acp)
    began = time.monotonic()                     # before A's frames: the host shares this loop
    await _send_raw(run.client, _UNTERMINATED + b'\\"' * (size // 2))
    await run.client.nc.flush()
    await other.send(msg)
    got = await other.until(_answer(msg["id"]), timeout=30, poke=False)
    assert got[-1]["result"] == {"stopReason": "end_turn"}
    assert time.monotonic() - began < 2.0
    assert run.session.refused == 1


@pytest.mark.parametrize(("encoding", "rule"), [("utf-16", "not-utf8"), ("utf-32", "not-utf8"),
                                                ("utf-16-be", "parse-error")])
async def test_a_deep_initialize_in_utf16_or_utf32_never_reaches_the_agent(
        make_host: Any, client_for: Any, signer: Signer, work: Path, encoding: str, rule: str) -> None:
    """Round 3, finding 2: `json.loads` on bytes detects UTF-16 and UTF-32 by itself, the depth
    count read the raw bytes, where `\\"` lost its escape and hid the brackets behind it in a
    "string": an `initialize` 5000 levels deep reached the agent. Only UTF-8 is read now: with a
    BOM it is no UTF-8 (`not-utf8`); without one, ASCII in UTF-16 is UTF-8 with NULs, which JSON
    refuses (`parse-error`). Either way -32700, and the agent sees nothing of it."""
    run = await _started(make_host, client_for, signer, work)
    seen = _spy_stdin(run)
    deep = ('{"jsonrpc":"2.0","id":88,"method":"initialize","params":{"protocolVersion":1,'
            '"clientInfo":{"name":"\\"","deep":%s%s,"tail":"x"}}}' % ("[" * 5000, "]" * 5000))
    await _send_raw(run.client, deep.encode(encoding))
    error = (await run.client.until(_answer(88), timeout=5))[-1].get("error")
    assert error == {"code": -32700, "message": "Parse error", "data": {"rule": rule}}
    msg = run.prompt("after")                    # sent later, so written to the agent later
    await run.client.send(msg)
    await run.client.until(_answer(msg["id"]))
    assert [_strict(line).get("method") for line in b"".join(seen).splitlines()] == ["session/prompt"]


async def test_an_agent_that_exits_by_itself_has_its_group_ended_and_never_signalled_again(
        make_host: Any, client_for: Any, signer: Signer, work: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Round 3, finding 3: the session outlived its agent and a later stop sent SIGTERM and SIGKILL
    to the remembered group, by then perhaps someone else's. The leader of forking_agent exits at
    once and leaves a child that ignores SIGTERM and would live 60 s."""
    monkeypatch.setitem(TEMPLATES, "fake", [sys.executable, "-I", str(HERE / "forking_agent.py")])
    host = await make_host()
    client = await client_for(attach=False)
    envelope, _ = signer.start(work)
    reply = await ctl(client.nc, start_req(envelope))
    assert reply["ok"], reply
    s, pgid = host.sessions[SESSION], reply["pid"]
    assert await wait_group_gone(pgid, timeout=10), "the agent's child outlived it"
    await _eventually(lambda: s.pgid is None and all(t.done() for t in s.tasks))
    assert s.state == "ended"
    signalled: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda g, sig: signalled.append((g, sig)))
    assert (await ctl(client.nc, {"op": "ping"}))["sessions"] == {SESSION: "ended"}
    assert await ctl(client.nc, {"op": "stop", "session": SESSION}) == {"ok": True}
    assert signalled == [] and SESSION not in host.sessions
