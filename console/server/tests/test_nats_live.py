"""The console's NATS side against a real nats-server (2.15.3, as the mcp
transport tests: ``CB_TEST_NATS=1`` (``MM_TEST_NATS``, its old name, was read until 0.112.0) and a binary in ``CB_NATS_SERVER``
(``MM_NATS_SERVER``, its old name, was read until 0.112.0);
CI downloads it).

The lab in miniature, without the login service: an admin makes the
PRESENCE and STATS streams and, as the login service does at a person's
first issue (RT-6.43 step 3), the login's two push consumers; the server
holds the login's public key as an nkey user with the rights the login
service writes into a person's credential (publish only the own
``notice.confirm.<anchor>.<login>``, RT-6.34, and ``bus.ans.<home>.<anchor>`` for a
home whose agent trusts the person, RT-6.43 step 14; subscribe only
``deliver.<name>.<login>.>``). The console's reader connects with that
login's key and an access token (the token rides along as with the auth
callout; a static nkey user ignores it), reads the fleet, renews with the
same key and keeps the consumers' position. The auth callout itself is the
login service's own live test (``services/auth``).
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import shutil
import socket
import subprocess
import time
from datetime import datetime, timezone

import pytest
from bus_testrig import natsproc
from nats.aio.client import Client as NatsClient

from console_server import auth, config, notices, relogin
from console_server.nats_read import PersonReader, View
from choirbus import natsbus
from choirbus.natsbus import decode_presence, encode_presence

pytestmark = pytest.mark.skipif(
    os.environ.get("CB_TEST_NATS") != "1" or not (
        os.environ.get("CB_NATS_SERVER") or shutil.which("nats-server")),
    reason="needs CB_TEST_NATS=1 and a nats-server binary")

PRESENCE_STREAM = {
    "name": "PRESENCE",
    "subjects": ["presence.>"],
    "retention": "limits",
    "max_age": 24 * 3600 * 1_000_000_000,
    "max_msgs_per_subject": 1,
    "max_msg_size": 4096,
    "no_ack": True,
    "discard": "new",
    "duplicate_window": 100 * 1_000_000,
}
STATS_STREAM = {"name": "STATS", "subjects": ["stats.>"], "retention": "limits",
                "max_msgs_per_subject": 500, "max_msg_size": 8192, "no_ack": True}
# the notices bucket's stream, as the login service makes it (notices.Config, RT-6.34)
NOTICES_STREAM = {"name": "KV_BUS_NOTICES", "subjects": ["$KV.BUS_NOTICES.>"], "retention": "limits",
                  "max_msgs_per_subject": 1, "max_msg_size": 512, "max_bytes": 8 << 20,
                  "max_age": 30 * 24 * 3600 * 1_000_000_000, "storage": "file",
                  "allow_rollup_hdrs": True, "deny_delete": True, "allow_direct": True,
                  "discard": "new"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def renew(refresh: str) -> auth.Tokens:
    return auth.Tokens("fresh-access", refresh)


def reader_for(url: str, renew_sec: float = 600.0) -> PersonReader:
    settings = config.Settings(public_url="http://127.0.0.1:8747", login_off=True,
                               nats_url=url)
    view = View("presence")
    view.reader = PersonReader(settings, auth.Tokens("an-access", "a-refresh"),
                               renew, view, until=time.time() + 3600,
                               on_end=lambda: None, renew_sec=renew_sec)
    return view.reader


def person_user(public_key: str, grant: str, anchor: str = "dion") -> str:
    """The rights the login service writes into a person's user JWT
    (``callout.personPermissions``), as a static nkey user: publish only the
    login's own confirmation subject (RT-6.34), subscribe only ``grant``."""
    # and an answer to an ask (#285), on <bus>.ans.<home>.<own anchor>, here for the one
    # home dev, as the login service grants it for the homes of agents that trust the person
    return ('{ nkey: "%s", permissions: { publish: { allow: ["notice.confirm.%s.%s",'
            ' "bus.ans.dev.%s"] }, subscribe: { allow: ["%s"] } } }'
            % (public_key, anchor, public_key.lower(), anchor, grant))


async def make_consumers(admin: NatsClient, r: "PersonReader | relogin.Login",
                         mem: bool = False) -> None:
    """What the login service makes at a person's first issue
    (``consumers.EnsurePerson``)."""
    for stream, name, deliver, policy, subject in (
            ("PRESENCE", f"person-alex_{r.login}_presence", r.deliver_presence,
             "last_per_subject", "presence.>"),
            ("STATS", f"person-alex_{r.login}_stats", r.deliver_stats, "all", "stats.>"),
            # the theft notices of the own anchor (RT-6.34)
            (notices.STREAM, f"person-alex_{r.login}_notices", r.deliver_notices,
             "last_per_subject", f"$KV.{notices.BUCKET}.{notices.anchor_key('dion')}.*")):
        spec = {"stream_name": stream, "config": {
            "name": name, "ack_policy": "none", "deliver_policy": policy,
            "deliver_subject": deliver, "filter_subject": subject,
            "inactive_threshold": 900 * 1_000_000_000, "mem_storage": mem}}
        reply = await admin.request(f"$JS.API.CONSUMER.CREATE.{stream}.{name}",
                                    json.dumps(spec).encode(), timeout=5.0)
        assert not json.loads(reply.data).get("error"), reply.data


async def publish_record(admin: NatsClient, r: "PersonReader | relogin.Login",
                         later: int = 0) -> None:
    """The login's own record, as the login service writes it into PRESENCE
    at each issue; the reader is "reading" only once it came."""
    iat = int(time.time()) + later
    await admin.publish(r.record_subject, json.dumps(
        {"v": 1, "name": "person-dion", "anchor": "dion",
         "iat": iat, "exp": iat + 900}).encode())
    await admin.flush()


@pytest.fixture
async def rig(tmp_path):
    binary = os.environ.get("CB_NATS_SERVER") or shutil.which("nats-server")
    port = free_port()
    url = "nats://127.0.0.1:%d" % port
    # the readers first: each login's key exists before the server knows it
    good = reader_for(url, renew_sec=0.5)
    # a login whose credential grants another login's subjects
    wrong = reader_for(url)
    # the key a new login of `good` signs in with (#1491), known to the server in advance
    spare = good._new_login()
    good._new_login = lambda: spare  # type: ignore[method-assign]
    admin_pw = os.urandom(8).hex()
    conf = tmp_path / "nats.conf"
    conf.write_text(
        "port: %d\nhost: 127.0.0.1\n" % port
        + 'log_file: "%s"\n' % (tmp_path / "nats.log")
        + 'jetstream { store_dir: "%s" }\n' % (tmp_path / "js")
        + "accounts { BUS { jetstream: enabled\n users: ["
        + '{ user: admin, password: "%s"},' % admin_pw
        + person_user(good.public_key, f"deliver.person.{good.login}.>") + ","
        + person_user(wrong.public_key, f"deliver.person.{good.login}.>") + ","
        + person_user(spare.public_key, f"deliver.person.{spare.login}.>")
        + "] } }\n")
    proc = natsproc.popen([binary, "-c", str(conf)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    natsproc.await_up(proc, port, tmp_path / "nats.log")
    admin = NatsClient()
    try:
        await admin.connect(url, user="admin", password=admin_pw, allow_reconnect=False)
        for name, spec in (("PRESENCE", PRESENCE_STREAM), ("STATS", STATS_STREAM),
                           ("KV_BUS_NOTICES", NOTICES_STREAM)):
            reply = await admin.request(f"$JS.API.STREAM.CREATE.{name}",
                                        json.dumps(spec).encode(), timeout=5.0)
            assert not json.loads(reply.data).get("error"), reply.data
        yield {"url": url, "admin": admin, "good": good, "wrong": wrong, "conf": conf,
               "proc": proc, "binary": binary, "spare": spare, "admin_pw": admin_pw}
    finally:
        for r in (good, wrong):
            await r.aclose()
        await admin.close()
        proc.terminate()
        proc.wait(10)


async def until(pred, timeout: float = 8.0, what: str = "") -> None:
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("timed out" + (f": {what}" if what else ""))
        await asyncio.sleep(0.05)


def card(r: PersonReader, name: str) -> dict:
    return next((c for c in r.view.fleet.cards() if c["name"] == name), {})


async def test_the_login_reads_the_fleet_its_consumers_deliver(rig) -> None:
    """RT-6.43 steps 1 and 3: the reader connects with the login's key,
    subscribes its two deliver subjects and reads presence, membership
    and crown from the replay and live; a STATS line arrives too."""
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    await admin.publish("presence.dion.agent-one", encode_presence("online", "bot1"))
    await admin.publish("presence.member.dev.agent-one", b'{"v": 1}')
    await admin.publish("presence.crown.dev.agent-one", b'{"v": 1}')
    await admin.publish("presence.dion.agent-two", encode_presence("away"))
    await admin.publish("stats.agent-one", b'{"v": "0.101.0"}')
    await admin.flush()
    await make_consumers(admin, r)
    await publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await until(lambda: card(r, "agent-one").get("crown") is True, what="the replay")
    await until(lambda: r.state == "reading", what="the own record")
    one = card(r, "agent-one")
    assert one["state"] == "online" and one["home"] == "dev" and one["for"] == "dion"
    assert card(r, "agent-two")["state"] == "away"
    await until(lambda: r.view.stats_lines >= 1, what="the STATS line")
    await admin.publish("presence.dion.agent-two", encode_presence("online"))
    await until(lambda: card(r, "agent-two").get("state") == "online", what="a change")


async def test_seen_goes_out_on_the_own_subject_and_comes_back_confirmed(rig) -> None:
    """RT-6.34: the theft notice of the own anchor arrives on the login's notices consumer;
    "Seen" goes out on notice.confirm.<anchor>.<login> (the one subject the credential
    allows) with the key alone; once the record comes back confirmed, the notice is gone.
    Another login's confirmation subject is refused by the server."""
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    key = "k3x9q2m4n5p6r7s8"
    kv_subject = f"$KV.{notices.BUCKET}.{notices.anchor_key('dion')}.{key}"
    now = int(time.time())
    rec = {"v": 1, "key": key, "kind": "session", "verdict": "copied", "agent": "agent-one",
           "iat": now, "exp": now + 30 * 86400, "state": "open"}
    await admin.publish(kv_subject, json.dumps(rec).encode())
    # another owner's record: the filter delivers none of it
    await admin.publish(f"$KV.{notices.BUCKET}.{notices.anchor_key('bob')}.b000000000000002",
                        json.dumps({**rec, "key": "b000000000000002"}).encode())
    await admin.flush()
    await make_consumers(admin, r)
    await publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await until(lambda: [n["id"] for n in r.view.notices()] == [key], what="the own notice")
    seen: list[tuple[str, bytes]] = []

    async def service(msg) -> None:  # the login service's part: write it confirmed
        seen.append((msg.subject, msg.data))
        await admin.publish(kv_subject, json.dumps(
            {**rec, "state": "confirmed", "confirmed_at": now + 1, "confirmed_by": r.login}).encode())

    await admin.subscribe("notice.confirm.>", cb=service)
    await admin.flush()
    assert await r.view.confirm_notice(key) == "confirmed"
    assert seen == [(f"notice.confirm.dion.{r.login}", json.dumps({"v": 1, "key": key}).encode())]
    assert r.view.notices() == []
    # a publish on another login's subject is no right of this credential
    nc = r._nc
    assert nc is not None
    await nc.publish(f"notice.confirm.dion.{rig['wrong'].login}", b"{}")
    await nc.publish(f"notice.confirm.bob.{r.login}", b"{}")
    await nc.flush()
    await asyncio.sleep(0.3)
    assert len(seen) == 1


async def test_an_answer_goes_out_on_the_own_ans_subject_and_is_confirmed(rig) -> None:
    """RT-6.43 step 14, #285: the console's answer to an own agent's open ask over NATS goes
    out on bus.ans.<home>.<anchor> (the anchor of the login's own record, never the
    browser's) with the body the asking MCP server decodes, and is `confirmed` once the
    agent's ask record comes back answered with that choice. The same credential's publish
    under another anchor or into another home is refused by the server."""
    from choirbus.natsbus import (OpenAsk, PresenceCard, agent_name, ask_card_sha256,
                                  decode_console_answer, encode_ask_record)
    from console_server import answers

    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    agent = agent_name("dion", "UDXU4RCSJNZOIQHZNWXHXORDPRTGNJAHAHFRGZNEEJCPQTT2M7NFCNF4")
    now = int(time.time())
    ask = OpenAsk("n1:dev:2105", "approval", "dion", "Merge #118?", now - 60,
                  decision="Merge PR 118 into main", answers=("go", "no-go"))
    await admin.publish(f"presence.dion.{agent}", encode_presence(
        "online", "", "agent-a", PresenceCard(release="v0.111.0")))
    await admin.publish(f"presence.attest.{agent}.v1", json.dumps(
        # the home the login service granted (RT-6.41): only there a console answer reaches (#1085)
        {"v": 1, "agent": agent, "home": "dev", "owner": {"anchor": "dion", "name": "dion"}, "trusted": [],
         "cut": False, "iat": now, "exp": now + 900}).encode())
    await admin.publish(f"presence.ask.dev.{agent}", encode_ask_record([ask], now, home="dev"))
    await admin.flush()
    await make_consumers(admin, r)
    await publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await until(lambda: [a["id"] for a in r.view.asks()] == ["n1:dev:2105"], what="the ask")
    got: list[tuple[str, bytes]] = []

    async def agent_side(msg) -> None:  # the asking agent's part: its record shows the answer
        got.append((msg.subject, msg.data))
        await admin.publish(f"presence.ask.dev.{agent}", encode_ask_record(
            [OpenAsk(**{**ask.__dict__, "answered": True, "chosen": "go"})], now, home="dev"))

    await admin.subscribe("bus.ans.>", cb=agent_side)
    await admin.flush()
    req = answers.decode_request(json.dumps({"ask": "n1:dev:2105", "choice": "go",
                                             "card": ask_card_sha256(ask)}).encode())
    state, target = r.view.answer_check(req)
    assert state == "ok" and target is not None
    assert await r.view.answer_ask(req, target, "Dion Example") == "confirmed"
    assert [s for s, _b in got] == ["bus.ans.dev.dion"]
    assert decode_console_answer(got[0][1]).card == ask_card_sha256(ask)
    # another anchor, another home: no right of this credential
    nc = r._nc
    assert nc is not None
    await nc.publish("bus.ans.dev.bob", b"{}")
    await nc.publish("bus.ans.ops.dion", b"{}")
    await nc.flush()
    await asyncio.sleep(0.3)
    assert len(got) == 1


async def test_an_answer_the_server_refuses_is_refused_not_sent(rig) -> None:
    """#628 through the real server: a credential without the answer right in a home (a
    stale login's has none at all) publishes there, the server refuses it, and its -ERR
    reaches the reader before the flush returns: `refused`, never `sent`. The home it may
    answer in still goes out."""
    from console_server import answers

    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    await make_consumers(admin, r)
    await publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await until(lambda: r.anchor == "dion", what="the own record")
    got: list[str] = []

    async def seen(msg) -> None:
        got.append(msg.subject)

    await admin.subscribe("bus.ans.>", cb=seen)
    await admin.flush()

    def req(home: str) -> answers.Request:
        return answers.decode_request(json.dumps({"ask": f"n1:{home}:7", "choice": "go",
                                                  "card": "c" * 64}).encode())

    assert await r.answer(req("ops"), "Dion") == "refused"
    assert await r.answer(req("dev"), "Dion") == "sent"
    await until(lambda: got == ["bus.ans.dev.dion"], what="the allowed answer")
    assert await r.answer(req("ops"), "Dion") == "refused"
    await asyncio.sleep(0.2)
    assert got == ["bus.ans.dev.dion"]


async def test_a_line_with_hourly_buckets_passes_the_real_stream(rig) -> None:
    """#290, RT-6.43 steps 7 and 8: a part with `post_hours` for a whole day, every bus word
    in every hour, as the MCP server publishes it (stats.nats_body), passes the STATS
    stream's 8 KiB per message and reaches the console's book with its hours."""
    from choirbus import stats

    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    hour = int(time.time()) // 3600
    hours = {str(hour - i): dict.fromkeys(stats.POST_WORDS, 999) for i in range(24)}
    body = stats.nats_body({"v": "0.104.0", "sid": "3f9a1c2b7d4e", "part": 1, "min": 1440,
                            "post_words": {"ACK": [24, 2400]}, "post_hours": hours})
    assert body is not None and len(body) > 5000
    await admin.publish("stats.agent-one", body)
    await admin.flush()
    await make_consumers(admin, r)
    await publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await until(lambda: r.view.stats_lines >= 1, what="the STATS line")
    held = [line for _at, _seq, line in r.view.stats.within(86400)]
    assert [line["post_hours"] for line in held] == [hours]


async def test_a_renewal_keeps_the_consumers_position(rig) -> None:
    """Step 4: a renewal connects again with the same key; the consumers
    keep their position, so what was read stays and what is new arrives
    once (no consumer sequence seen twice, no claims forgotten)."""
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    await admin.publish("presence.dion.agent-one", encode_presence("online"))
    await admin.publish("presence.crown.dev.agent-one", b'{"v": 1}')
    await admin.flush()
    await make_consumers(admin, r)
    await publish_record(admin, r)
    r.start()
    await until(lambda: card(r, "agent-one").get("crown") is True, what="the replay")
    await until(lambda: r.connects >= 3, what="two renewals")
    await admin.publish("presence.dion.agent-three", encode_presence("online"))
    await until(lambda: card(r, "agent-three").get("state") == "online", what="after renewal")
    assert card(r, "agent-one").get("crown") is True   # not forgotten
    await until(lambda: r.state == "reading", what="reading after renewals")
    assert r.name == "person-dion"


async def test_the_login_learns_its_name_from_its_own_record(rig) -> None:
    """The console never derives the person's name: the login's own record
    on ``presence.person.<login>.v1``, delivered with the presence lines,
    names it and its anchor."""
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    await make_consumers(admin, r)
    r.renew_sec = 600.0
    r.start()
    await until(lambda: r.connects >= 1, what="the connect")
    # the login service writes it into PRESENCE at each issue
    await admin.publish(r.record_subject, json.dumps(
        {"v": 1, "name": "person-dion", "anchor": "dion",
         "iat": int(time.time()), "exp": int(time.time()) + 900}).encode())
    await until(lambda: r.name == "person-dion", what="the record")
    assert r.anchor == "dion" and r.state == "reading"


async def test_a_login_whose_subjects_are_not_granted_reads_nothing(rig) -> None:
    """A credential for another login's subjects: NATS refuses the
    subscriptions, and nothing reaches the fleet."""
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["wrong"]
    await admin.publish("presence.dion.agent-one", encode_presence("online"))
    r.start()
    await asyncio.sleep(1.0)
    assert r.view.fleet.cards() == []


# --- the pilot's ageing and crown handover (#108 points 10 and 11) -------------------


def _states(r: PersonReader) -> dict[str, str]:
    return {c["name"]: c["state"] for c in r.view.fleet.cards()}


def _crowns(r: PersonReader) -> list[str]:
    return [c["name"] for c in r.view.fleet.cards() if c["crown"]]


async def test_a_hard_death_ages_the_card_offline_and_no_other(rig, monkeypatch) -> None:
    """#108 point 10: an agent killed hard (kill -9) falls silent and
    sends no bye; its card turns offline once its last presence is older
    than the freshness window (natsbus.PRESENCE_FRESH_SEC, 90 s in
    production). The window is shortened to 2 s here; the peer beats every
    0.5 s (30 s / 90 s in production) and its card never changes state."""
    window = 2.0
    monkeypatch.setattr(natsbus, "PRESENCE_FRESH_SEC", window)
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    await make_consumers(admin, r)
    await publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    beating = True

    async def peer() -> None:
        while beating:
            await admin.publish("presence.dion.agent-live", encode_presence("online"))
            await asyncio.sleep(0.5)

    beat = asyncio.ensure_future(peer())
    try:
        await admin.publish("presence.member.dev.agent-dead", b'{"v": 1}')
        await admin.publish("presence.member.dev.agent-live", b'{"v": 1}')
        for n in range(3):  # a few heartbeats, then the kill: silence, no bye
            if n:
                await asyncio.sleep(0.3)
            await admin.publish("presence.dion.agent-dead", encode_presence("online"))
            await admin.flush()
        died = time.monotonic()  # right after the last presence reached the server
        await until(lambda: _states(r).get("agent-dead") == "online"
                    and _states(r).get("agent-live") == "online", what="both online")
        assert time.monotonic() - died < window, "online seen only after the window"

        seen: list[dict[str, str]] = []

        def dead() -> bool:
            seen.append(_states(r))
            return seen[-1].get("agent-dead") == "offline"

        await until(dead, what="the dead card offline")
        aged = time.monotonic() - died
        # not before the window (slack for a slow runner), within it plus a beat
        assert window - 1.0 <= aged <= window + 2.0, aged
        # no other card changed: the peer online throughout, no crown
        for state in seen:
            assert state["agent-live"] == "online"
        assert _crowns(r) == []
        assert card(r, "agent-dead")["home"] == "dev"
        assert set(_states(r)) == {"agent-dead", "agent-live"}
    finally:
        beating = False
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat


async def test_a_lone_hard_death_ages_without_a_delivery(rig, monkeypatch) -> None:
    """#108 point 10 with no deliveries at all (a killed lone agent): the
    wall-clock floor (#109) ages the card; window 2 s instead of 90 s."""
    window = 2.0
    monkeypatch.setattr(natsbus, "PRESENCE_FRESH_SEC", window)
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    await make_consumers(admin, r)
    await publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await admin.publish("presence.dion.agent-lone", encode_presence("online"))
    await admin.flush()
    sent = time.monotonic()
    await until(lambda: _states(r).get("agent-lone") == "online", what="online")
    await until(lambda: _states(r).get("agent-lone") == "offline", what="offline")
    aged = time.monotonic() - sent
    assert window - 1.0 <= aged <= window + 2.0, aged


def _stamp(text: str) -> float:
    """A JetStream RFC 3339 time (nanoseconds) as epoch seconds."""
    head, _, frac = text.rstrip("Z").partition(".")
    return (datetime.fromisoformat(head).replace(tzinfo=timezone.utc).timestamp()
            + float("0." + (frac or "0")))


async def _last(admin: NatsClient, subject: str) -> tuple[int, float, bytes]:
    reply = await admin.request("$JS.API.STREAM.MSG.GET.PRESENCE",
                                json.dumps({"last_by_subj": subject}).encode(), timeout=5.0)
    msg = json.loads(reply.data)["message"]
    return msg["seq"], _stamp(msg["time"]), base64.b64decode(msg.get("data", ""))


async def _stream_holder(admin: NatsClient, agents: list[str]) -> str | None:
    """The crown of dev computed straight from the stream's records with
    the rule the MCP side's coordinator("who") uses (natsbus.crown_holder,
    RT-6.38) — not from the console's fleet."""
    claims: dict[str, int] = {}
    at: dict[str, float] = {}
    presence: dict[str, tuple[float, str]] = {}
    now = 0.0
    for agent in agents:
        seq, t, _ = await _last(admin, f"presence.crown.dev.{agent}")
        claims[agent], at[agent] = seq, t
        _seq, pt, data = await _last(admin, f"presence.dion.{agent}")
        presence[agent] = (pt, decode_presence(data))
        now = max(now, t, pt)
    return natsbus.crown_holder(claims, presence, now, at=at)


async def test_an_explicit_release_moves_the_one_crown(rig) -> None:
    """#108 point 11, the crown of a home over NATS (RT-6.38): the holder's
    release is a new claim that moves behind every other
    (lease._command_nats "release"); the peer's older claim leads, so the
    console shows exactly one crown at every step, and it moves to the
    peer — the holder the stream's records give by natsbus.crown_holder.
    It checks that the console follows a re-claim of the same subject,
    written with the real claim encoder (natsbus.encode_claim)."""
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    agents = ["agent-one", "agent-two"]
    for agent in agents:
        await admin.publish(f"presence.dion.{agent}", encode_presence("online"))
        await admin.publish(f"presence.member.dev.{agent}", b'{"v": 1}')
    await admin.publish("presence.crown.dev.agent-one", natsbus.encode_claim())
    await asyncio.sleep(0.01)  # a later server stamp: the claim order
    await admin.publish("presence.crown.dev.agent-two", natsbus.encode_claim())
    await admin.flush()
    assert await _stream_holder(admin, agents) == "agent-one"

    await make_consumers(admin, r)
    await publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    seen: list[list[str]] = []

    def crowns_are(names: list[str]) -> bool:
        seen.append(_crowns(r))
        return seen[-1] == names and "agent-two" in _states(r)

    await until(lambda: crowns_are(["agent-one"]), what="agent-one's crown")

    # the release: agent-one claims anew and moves behind agent-two
    await admin.publish("presence.crown.dev.agent-one", natsbus.encode_claim())
    await admin.flush()
    await until(lambda: crowns_are(["agent-two"]), what="the crown moved")
    assert await _stream_holder(admin, agents) == "agent-two"
    assert r.view.fleet.holder_of("dev") == "agent-two"
    # never two crowns on the way
    assert all(len(c) <= 1 for c in seen)
    assert card(r, "agent-two")["home"] == "dev"
    assert card(r, "agent-one")["state"] == card(r, "agent-two")["state"] == "online"


async def a_new_home(admin: NatsClient, home: str) -> None:
    """An agent of dion's starts in `home`: the login service's attestation of it."""
    agent = natsbus.agent_name("dion", "UDXU4RCSJNZOIQHZNWXHXORDPRTGNJAHAHFRGZNEEJCPQTT2M7NFCNF4")
    now = int(time.time())
    await admin.publish(f"presence.attest.{agent}.v1", json.dumps(
        {"v": 1, "agent": agent, "home": home, "owner": {"anchor": "dion", "name": "dion"},
         "trusted": [], "cut": False, "iat": now, "exp": now + 900}).encode())
    await admin.flush()


async def a_login(rig, monkeypatch) -> tuple[PersonReader, list[int]]:
    """A reader whose every renewal is followed by a new issue: the login service's record anew,
    and the credential as the server's configuration has it then."""
    from console_server import early

    monkeypatch.setattr(early, "SETTLE_SEC", 0.1)
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    issues: list[int] = []

    async def issue(refresh: str) -> auth.Tokens:
        issues.append(len(issues) + 1)
        return auth.Tokens("fresh-access", refresh)

    r._renew, r.renew_sec = issue, 600.0
    await make_consumers(admin, r)
    await publish_record(admin, r)
    r.start()
    await until(lambda: r.anchor == "dion" and r.early.standing == 1, what="the own record")
    dial = r.dial

    async def recording(access, lost):
        """The login service writes the record while NATS authorizes the connect (#1450): after
        the reader began that connect, and it arrives over the connection still held. Written
        earlier, say with the tokens, the reader may take it for the previous connect's."""
        nc = await dial(access, lost)
        await publish_record(admin, r, later=issues[-1])
        await until(r._issued.is_set, what="the new record")
        return nc

    monkeypatch.setattr(r, "dial", recording)
    return r, issues


async def test_a_new_home_renews_the_login_at_once_and_only_once(rig, monkeypatch) -> None:
    """#1349 through the real server: the first agent in a home the credential misses makes the
    reader renew within seconds, by the ordinary renewal (what was read stays, the view's wakes
    too); the agent's next attestation, and a renewal that brought no right, ask for none."""
    r, issues = await a_login(rig, monkeypatch)
    wake = asyncio.Event()
    r.view.wakes.add(wake)
    await a_new_home(rig["admin"], "newhome")
    await until(lambda: r.connects == 2 and r.early.standing == 2, what="the early renewal")
    asked, told = r.early._task, []
    delivered = r.early.delivered

    def telling(home: str) -> None:
        delivered(home)
        told.append(home)

    monkeypatch.setattr(r.early, "delivered", telling)
    await a_new_home(rig["admin"], "newhome")
    await until(lambda: "newhome" in told, what="the next attestation")
    # a delivery that asks for a renewal starts a new task at once
    assert r.early._task is asked and asked.done() and not r.early.due.is_set()
    assert (r.connects, issues) == (2, [1])
    assert wake in r.view.wakes and r.state == "reading"


async def test_a_refused_answer_arrives_once_after_the_renewal(rig, monkeypatch) -> None:
    """#1349 through the real server: the credential has no right in `ops`, the server refuses
    the publish, the renewal brings the right and the answer arrives, once."""
    import signal
    from console_server import answers, early

    admin: NatsClient = rig["admin"]
    r, issues = await a_login(rig, monkeypatch)
    monkeypatch.setattr(early, "SETTLE_SEC", 600.0)   # no home-triggered renewal here
    # how long an answer waits for the renewal is not what this test is about
    monkeypatch.setattr(early, "ANSWER_WAIT_SEC", 60.0)
    await a_new_home(admin, "ops")
    await until(lambda: r.view.fleet.answer_homes("dion") == {"ops"}, what="the attestation")
    got: list[str] = []

    async def seen(msg) -> None:
        got.append(msg.subject)

    await admin.subscribe("bus.ans.>", cb=seen)
    await admin.flush()
    issue = r._renew

    async def granting(refresh: str) -> auth.Tokens:
        conf = rig["conf"]
        conf.write_text(conf.read_text().replace('"bus.ans.dev.dion"',
                                                 '"bus.ans.dev.dion","bus.ans.ops.dion"'))
        rig["proc"].send_signal(signal.SIGHUP)
        log = conf.with_name("nats.log")
        await until(lambda: "Reloaded server configuration" in log.read_text(),
                    what="the server's reload")
        return await issue(refresh)

    r._renew = granting
    req = answers.decode_request(json.dumps({"ask": "n1:ops:7", "choice": "go",
                                             "card": "c" * 64}).encode())
    assert await r.answer(req, "Dion") == "sent"
    # the answer was flushed before this: whatever was sent of it comes before this marker
    await admin.publish("bus.ans.end", b"")
    await until(lambda: "bus.ans.end" in got, what="the marker")
    assert got == ["bus.ans.ops.dion", "bus.ans.end"] and issues == [1]


async def test_a_renewals_record_on_the_old_connection_is_not_lost(rig) -> None:
    """RT-6.43 step 4, #1453, through the real server: the login service writes the renewal's record before the
    new connection subscribes, so only the old one gets it, and its callback is still busy when
    the old one is to be closed."""
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]
    await make_consumers(admin, r)
    await publish_record(admin, r)
    r.renew_sec = 600.0
    dial, arrived, conns = r.dial, asyncio.Event(), []

    async def recording(access, lost):
        nc = await dial(access, lost)
        subscribe = nc.subscribe
        old = not conns

        async def busy(subject, cb):
            async def later(msg) -> None:
                renewing = old and len(conns) > 1
                if renewing and msg.subject == r.record_subject:
                    arrived.set()
                    await asyncio.sleep(0.5)    # the close comes first
                await cb(msg)

            return await subscribe(subject, cb=later)

        nc.subscribe = busy
        conns.append(nc)
        if not old:    # the renewal's connect: the record goes to the one still subscribed
            await publish_record(admin, r, later=1)
            await asyncio.wait_for(arrived.wait(), 5)
        return nc

    r.dial = recording  # type: ignore[method-assign]
    r.start()
    await until(lambda: r.early.standing == 1, what="the own record")
    first = r.credential_iat
    r.early.due.set()
    await until(lambda: r.connects == 2, what="the renewal")
    assert conns[0].is_closed
    assert r.credential_iat > first, "the renewal's record was lost"
    await until(lambda: r.early.standing == 2, what="the renewal to stand")


async def test_the_persons_own_signed_settings_over_a_real_consumer(rig) -> None:
    """RT-6.52 step 10d (#1595): the trust consumer as the login service makes it (`consumers.EnsurePersonTrust`),
    with its idle heartbeat. The records are complete once a heartbeat names them, over renewals too; with no
    consumer nothing is; one made anew, with records or without, starts the list over."""
    admin: NatsClient = rig["admin"]
    r: PersonReader = rig["good"]

    async def api(what: str, spec: dict | None = None) -> None:
        reply = await admin.request(f"$JS.API.{what}", json.dumps(spec or {}).encode(), timeout=5.0)
        assert not json.loads(reply.data).get("error"), reply.data

    name = f"person-dion_{r.login}_trust"

    async def consumer() -> None:
        await api(f"CONSUMER.CREATE.TRUST.{name}", {"stream_name": "TRUST", "config": {
            "name": name, "durable_name": name, "ack_policy": "none", "deliver_policy": "all", "mem_storage": True,
            "deliver_subject": r.deliver_trust, "filter_subject": "trust.*.dion", "idle_heartbeat": 200_000_000,
            "inactive_threshold": 900 * 1_000_000_000}})

    def homes() -> list[str]:
        return [x["home"] for x in r.view.own_trust()["records"]]

    await api("STREAM.CREATE.TRUST", {"name": "TRUST", "subjects": ["trust.>"], "max_msgs_per_subject": 32})
    await make_consumers(admin, r)
    await publish_record(admin, r)
    for subject in ("trust.dev.dion", "trust.dev.other", "trust.ops.dion"):
        await admin.publish(subject, b"an envelope")
    await admin.flush()
    r.start()
    await until(lambda: r.state == "reading" and r.connects >= 2, what="a renewal without the consumer")
    assert r.view.own_trust() == {"state": "reading", "records": []} and not r.own_trust.gap
    await consumer()
    await until(lambda: r.view.own_trust()["state"] == "complete", what="the first reading")
    assert homes() == ["dev", "ops"]
    seen = r.connects
    await admin.publish("trust.dev.dion", b"a later one")
    await until(lambda: len(homes()) == 3 and r.connects >= seen + 3, what="a new record over renewals")
    assert homes() == ["dev", "ops", "dev"] and r.view.own_trust()["state"] == "complete"
    await api(f"CONSUMER.DELETE.TRUST.{name}")
    await consumer()                        # the same records again, from number 1
    await asyncio.sleep(1.0)
    await until(lambda: r.view.own_trust()["state"] == "complete", what="the consumer made anew")
    assert homes() == ["dev", "ops", "dev"]
    await api(f"CONSUMER.DELETE.TRUST.{name}")
    await api("STREAM.PURGE.TRUST")
    await consumer()                        # nothing matches now: only the heartbeat's number says so
    await until(lambda: homes() == [] and r.view.own_trust()["state"] == "complete", what="made anew, empty")
