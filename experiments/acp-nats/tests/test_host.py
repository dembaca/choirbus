"""The host over a real nats-server on 127.0.0.1 with the fake agent (#1473)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import acpx
import pytest
from acpx.fake_agent import big_text
from acpx.frames import CLIENT_TO_HOST_MAX, PART_MAX
from acpx.host import Host, Options, parser
from acpx.nonces import NonceStore
from choirbus.signedobj import SignedObjectError, unb64u
from conftest import (SESSION, Client, Signer, ctl, group_gone, start_req, texts,
                      wait_group_gone)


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
    options = {o for action in parser()._actions for o in action.option_strings}
    assert options == {"-h", "--help", "--nats", "--machine", "--state-dir", "--signer-file", "--fake-root"}
    home = Path(acpx.__file__).parent
    for path in home.glob("*.py"):
        assert not re.search(r"os\.environ|getenv", path.read_text()), path.name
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
