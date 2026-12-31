"""The service tiles of the Stats page (ADR-044, part 2): the status records as an operator's
presence consumer delivers them, the console's own two tiles, `GET /v1/services`."""
from __future__ import annotations

import dataclasses
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from console_server import config, service_health
from console_server.app import Console
from console_server.service_health import NatsCheck, ServiceBook, console_tile, decode, nats_tile

from test_http import SETTINGS, get
from test_person import Dialer, reader_with, record, until

NOW = 1_790_000_000.0
# what the two Go writers emit, byte for byte (their own tests compare the files)
VECTORS = Path(__file__).resolve().parents[3] / "tests" / "vectors" / "status-records"


def status(service: str = "bridge", **over: Any) -> bytes:
    numbers = ({"logins_1h": 12, "refused_1h": 0} if service == "auth"
               else {"oldest_undelivered_sec": 0, "homes_stuck": 0})
    doc = {"v": 1, "service": service, "iat": int(NOW), "every": 60, "started": int(NOW) - 900,
           "state": "ok", "since": int(NOW) - 600, "reason": "none", **numbers, **over}
    return json.dumps(doc).encode()


def ack(seq: int, ts: float) -> str:
    return f"$JS.ACK.PRESENCE.console.1.{seq}.{seq}.{int(ts * 1e9)}.0"


def deliver(book: ServiceBook, data: bytes, seq: int = 1, ts: float = NOW,
            subject: str = "presence.service.bridge.v1") -> None:
    book.on_delivery(subject, data, ack(seq, ts), "PRESENCE", "console")


@pytest.mark.parametrize(("service", "state", "reason", "numbers"), [
    ("auth", "ok", None, {"logins_1h": 42, "refused_1h": 3}),
    ("bridge", "fault", "homes_stuck", {"oldest_undelivered_sec": 125, "homes_stuck": 1}),
])
def test_the_writers_records_are_the_tiles(service: str, state: str, reason: str | None,
                                           numbers: dict[str, int]) -> None:
    """RT-6.66: the fixtures of the login service and the bridge, as they are, through the reader."""
    data = (VECTORS / f"{service}.json").read_bytes()
    doc = json.loads(data)
    # no field the reader does not know, none it waits for in vain
    assert set(doc) == {"v", "service", "iat", "every", "started", "state", "since", "reason",
                        *service_health.NUMBERS[service]}
    book = ServiceBook()
    deliver(book, data, ts=doc["iat"], subject=f"presence.service.{service}.v1")
    last_fresh = doc["iat"] + service_health.STALE_AFTER * doc["every"]
    assert book.tile(service, last_fresh) == {
        "id": service, "state": state, "since": doc["since"], "last": None, "reason": reason,
        "numbers": numbers}
    assert book.tile(service, last_fresh + 1)["state"] == "none"


def test_a_fresh_record_is_the_tile() -> None:
    book = ServiceBook()
    deliver(book, status(state="fault", reason="mattermost", oldest_undelivered_sec=1740, homes_stuck=3))
    assert book.tile("bridge", NOW + 180) == {
        "id": "bridge", "state": "fault", "since": int(NOW) - 600, "last": None, "reason": "mattermost",
        "numbers": {"oldest_undelivered_sec": 1740, "homes_stuck": 3}}


def test_no_record_and_a_record_older_than_three_intervals_are_no_report() -> None:
    book = ServiceBook()
    assert book.tile("auth", NOW) == {"id": "auth", "state": "none", "since": None, "last": None,
                                      "reason": None, "numbers": {"logins_1h": None, "refused_1h": None}}
    # the writing service's clock plays no part: its iat is far off, the stream's time counts
    deliver(book, status(iat=1, every=10))
    assert book.tile("bridge", NOW + 30)["state"] == "ok"
    stale = book.tile("bridge", NOW + 31)
    assert (stale["state"], stale["last"], stale["since"]) == ("none", int(NOW), None)
    assert stale["numbers"] == {"oldest_undelivered_sec": None, "homes_stuck": None}


def test_a_session_still_reading_is_loading_until_the_bound() -> None:
    """RT-6.66: a missing record says nothing before the first replay is complete, and no
    longer than the writers' interval."""
    book = ServiceBook()
    assert book.tile("auth", NOW, reading=True) == {
        "id": "auth", "state": "loading", "since": None, "last": None, "reason": None,
        "numbers": {"logins_1h": None, "refused_1h": None}}
    assert book.tile("auth", NOW)["state"] == "none"          # read to the end: none is there
    book.opened -= service_health.LOADING_SEC + 1
    assert book.tile("auth", NOW, reading=True)["state"] == "none"
    # a record that came is shown at once, and an old one stays no report
    deliver(book, status(every=10))
    assert book.tile("bridge", NOW, reading=True)["state"] == "ok"
    assert book.tile("bridge", NOW + 31, reading=True)["state"] == "none"


def test_an_older_delivery_never_replaces_a_newer_record() -> None:
    book = ServiceBook()
    deliver(book, status(state="fault", reason="failed"), seq=2, ts=NOW)
    deliver(book, status(), seq=1, ts=NOW - 60)
    assert book.tile("bridge", NOW)["state"] == "fault"


@pytest.mark.parametrize("data", [
    b"", b"[1]", b"{", b"[" * 5000, b"\xff",
    status(v=2), status(service="auth"), status(state="green"), status(state=None),
    status(every=0), status(every=10 ** 6), status(every=True), status(every="60"),
    status(padding="x" * 5000),
])
def test_a_record_outside_the_rules_is_dropped_whole(data: bytes) -> None:
    assert decode(data, "bridge") is None


def test_a_field_outside_its_bounds_is_unknown_not_believed() -> None:
    got = decode(status(state="fault", reason="<b>no</b>", since=-1,
                        oldest_undelivered_sec=-5, homes_stuck=True), "bridge")
    assert got is not None
    assert (got.reason, got.since) == (None, None)
    assert got.numbers == {"oldest_undelivered_sec": None, "homes_stuck": None}
    for reason in ("x" * 33, 7, "", "two words"):
        said = decode(status(state="fault", reason=reason), "bridge")
        assert said is not None and said.reason is None


def test_only_the_two_status_subjects_with_the_consumers_metadata_are_read() -> None:
    book = ServiceBook()
    for subject in ("presence.service.console.v1", "presence.service.bridge.v2", "other.service.bridge.v1",
                    "presence.dion.bridge", "presence.service.bridge"):
        deliver(book, status(), subject=subject)
    book.on_delivery("presence.service.bridge.v1", status(), None, "PRESENCE", "console")
    book.on_delivery("presence.service.bridge.v1", status(), ack(1, NOW), "PRESENCE", "another")
    assert book.tile("bridge", NOW)["state"] == "none"


def test_nats_is_as_the_console_last_saw_it() -> None:
    check = NatsCheck()
    assert nats_tile(check, None)["state"] == "none"
    check.saw(True, 0.0031)
    since = check.since
    check.saw(True, 0.004)
    assert nats_tile(check, 12) == {"id": "nats", "state": "ok", "since": since, "last": None,
                                    "reason": None, "numbers": {"response_ms": 4, "agents": 12}}
    check.saw(False, 3.0)
    down = nats_tile(check, None)
    assert (down["state"], down["reason"]) == ("fault", "unreachable")
    assert down["numbers"] == {"response_ms": None, "agents": None}


def test_the_console_is_at_fault_when_its_pin_does_not_verify() -> None:
    for fine in ("verified", "no pin"):
        assert console_tile(fine if fine == "verified" else service_health.NO_PIN, 5, 2.7) == {
            "id": "console", "state": "ok", "since": 5, "last": None, "reason": None,
            "numbers": {"data_age_sec": 2}}
    bad = console_tile("bad signature", 5, None)
    assert (bad["state"], bad["reason"], bad["numbers"]) == ("fault", "pin", {"data_age_sec": None})


async def test_the_route_answers_four_tiles_and_the_grafana_link() -> None:
    settings = dataclasses.replace(SETTINGS, grafana_url="https://grafana.example.org/d/choirbus")
    console = Console(settings)
    await console.start()
    try:
        console.standin.services.on_delivery(
            "presence.service.auth.v1", status("auth"), ack(1, time.time()), "PRESENCE", "console")
        code, headers, body = await get(console, "/v1/services")
        assert code == 200 and headers.get("cache-control") == "no-store"
        doc = json.loads(body)
        assert doc["grafana"] == "https://grafana.example.org/d/choirbus"
        assert [(t["id"], t["state"]) for t in doc["services"]] == [
            ("auth", "ok"), ("nats", "none"), ("bridge", "loading"), ("console", "ok")]
    finally:
        await console.stop()


async def test_the_route_checks_nats_and_names_no_link_without_one(monkeypatch: pytest.MonkeyPatch) -> None:
    async def answers(_settings: config.Settings) -> bool:
        return True

    monkeypatch.setattr("console_server.app.reachable", answers)
    console = Console(dataclasses.replace(SETTINGS, nats_url="nats://127.0.0.1:4222"))
    await console.start()
    try:
        code, _headers, body = await get(console, "/v1/services")
        doc = json.loads(body)
        nats = doc["services"][1]
        assert code == 200 and nats["state"] == "ok" and nats["since"] is not None
        assert nats["numbers"]["agents"] is None      # nothing read from the fleet yet: not 0
        assert doc["grafana"] is None
    finally:
        await console.stop()


async def test_the_nats_tile_leaves_out_the_offline_and_the_unresponsive() -> None:
    console = Console(SETTINGS)
    await console.start()
    try:
        fleet = console.standin.fleet
        fleet.synced = True
        fleet.cards = lambda anchor=None: [  # type: ignore[method-assign]
            {"state": state} for state in ("working", "waiting", "silent", "offline")]
        _code, _headers, body = await get(console, "/v1/services")
        assert json.loads(body)["services"][1]["numbers"]["agents"] == 2
    finally:
        await console.stop()


async def test_the_readers_presence_consumer_delivers_the_status_records() -> None:
    dialer = Dialer()
    r, view = reader_with(dialer, renew=None)
    r.start()
    try:
        await until(lambda: dialer.conns and r.deliver_presence in dialer.conns[0].subs)
        cb = dialer.conns[0].subs[r.deliver_presence]
        def bridge() -> str:
            tile = view.services.tile("bridge", view.fleet.server_now, reading=not view.fleet.synced)
            return str(tile["state"])

        assert bridge() == "loading"                  # a new session, nothing read
        own = record(r, 1)
        await cb(SimpleNamespace(subject=own.subject, data=own.data,
                                 reply=own.reply.rsplit(".", 1)[0] + ".1"))   # one more to come
        assert bridge() == "loading"
        await cb(SimpleNamespace(subject="presence.service.bridge.v1", data=status(),
                                 reply=own.reply.replace(".1.1.1.", ".1.2.2.")))
        assert bridge() == "ok"
        assert view.services.tile("auth", view.fleet.server_now,     # the replay is over: none came
                                  reading=not view.fleet.synced)["state"] == "none"
        assert view.fleet.agents() == []          # a status record is no agent
    finally:
        await r.aclose()


@pytest.mark.parametrize("url", ["javascript:alert(1)", "https://user:pw@grafana.example.org",
                                 "grafana.example.org", "https://:x"])
def test_a_grafana_address_that_is_no_plain_link_stops_the_start(url: str) -> None:
    with pytest.raises(config.ConfigError, match="CB_CONSOLE_GRAFANA_URL"):
        config._check_grafana(dataclasses.replace(SETTINGS, grafana_url=url))
    config._check_grafana(dataclasses.replace(SETTINGS, grafana_url="https://g.example.org/d/x?orgId=1"))


@pytest.mark.parametrize("url", ["javascript:alert(1)", "http://chat.example",
                                 "https://user:pw@chat.example", "chat.example",
                                 "https://:x", "https://chat.example/team"])
def test_a_chat_site_that_is_no_plain_https_address_stops_the_start(url: str) -> None:
    with pytest.raises(config.ConfigError, match="CB_CONSOLE_CHAT_SITE"):
        config._check_chat_site(dataclasses.replace(SETTINGS, chat_site=url))
    # unset, no chat link is shown; the chat's own address, with or without its slash
    config._check_chat_site(dataclasses.replace(SETTINGS, chat_site=""))
    config._check_chat_site(dataclasses.replace(SETTINGS, chat_site="https://chat.example/"))
