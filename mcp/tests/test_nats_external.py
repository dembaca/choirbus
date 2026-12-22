"""The console's internal and external NATS address on the host's side (#1280, RT-6.48 step 13):
the connect order (the internal servers first within a short window, then the external ones),
and what compose hands the bus from the host settings' selection."""
from __future__ import annotations

import asyncio

import pytest

from choirbus import compose, hostsettings, natsbus

INTERNAL = ("tls://nats.example.org:4222",)
EXTERNAL = ("wss://bus.example.org",)


def settings(**more: object) -> natsbus.NatsSettings:
    return natsbus.NatsSettings(servers=INTERNAL, home="h", **more)  # type: ignore[arg-type]


class Dials:
    """A fake dial: records (servers, window); the servers in `bad` fail."""

    def __init__(self, bad: tuple[tuple[str, ...], ...] = ()) -> None:
        self.calls: list[tuple[tuple[str, ...], float | None]] = []
        self.bad = bad

    async def __call__(self, servers: tuple[str, ...], window: float | None) -> object:
        self.calls.append((servers, window))
        if servers in self.bad:
            raise ConnectionRefusedError("no")
        return servers


def run(s: natsbus.NatsSettings, dials: Dials) -> object:
    return asyncio.run(natsbus.connect_in_order(s, dials))  # type: ignore[arg-type]


def test_without_an_external_address_one_plain_try() -> None:
    d = Dials()
    assert run(settings(), d) == INTERNAL and d.calls == [(INTERNAL, None)]


def test_the_internal_address_ok_the_external_one_is_not_tried() -> None:
    d = Dials()
    assert run(settings(external=EXTERNAL), d) == INTERNAL
    assert d.calls == [(INTERNAL, natsbus.INTERNAL_WINDOW)] and natsbus.INTERNAL_WINDOW == 3.0


def test_the_internal_address_failing_the_external_one_is_tried() -> None:
    d = Dials(bad=(INTERNAL,))
    assert run(settings(external=EXTERNAL), d) == EXTERNAL
    assert d.calls == [(INTERNAL, 3.0), (EXTERNAL, None)]


def test_both_failing_the_text_names_both_tries() -> None:
    d = Dials(bad=(INTERNAL, EXTERNAL))
    with pytest.raises(natsbus.ConnectBoth) as exc:
        run(settings(external=EXTERNAL), d)
    text = natsbus.connect_reason(exc.value)
    assert "internal NATS address failed" in text and "external one" in text
    assert "bus.example.org" not in text


def test_both_refusing_the_login_is_a_login_failure_one_alone_is_not() -> None:
    """The login's cadence (#222), not a retry at once, when both addresses refused the credential."""
    refused = natsbus.AuthorizationError("authorization violation")
    both = natsbus.ConnectBoth("x", refused, refused)
    assert natsbus.login_failure(both)
    assert not natsbus.login_failure(natsbus.ConnectBoth("x", refused, ConnectionRefusedError("no")))


def test_a_failed_internal_try_is_logged_even_when_the_external_one_connects(caplog) -> None:
    with caplog.at_level("WARNING"):
        run(settings(external=EXTERNAL), Dials(bad=(INTERNAL,)))
    assert "the internal address failed, trying the external one" in caplog.text


def test_the_internal_window_is_a_real_timeout() -> None:
    async def slow(servers: tuple[str, ...], window: float | None) -> object:
        if servers == INTERNAL:
            await asyncio.wait_for(asyncio.sleep(5), window)
        return servers

    s = settings(external=EXTERNAL, internal_window=0.05)
    assert asyncio.run(natsbus.connect_in_order(s, slow)) == EXTERNAL  # type: ignore[arg-type]


def test_the_two_addresses_may_differ_in_scheme_but_each_is_one_scheme() -> None:
    assert settings(external=EXTERNAL).external == EXTERNAL
    with pytest.raises(ValueError):
        settings(external=("wss://a.example.org", "tls://b.example.org:4222"))
    with pytest.raises(ValueError):
        settings(external=("nats://far.example.org:4222",))  # plain, not to a loopback host


def test_the_external_address_has_its_own_tls_context() -> None:
    s = settings(external=EXTERNAL)
    assert s.tls_context() is not None and s.tls_context(s.external) is not None


def test_compose_hands_the_selected_external_address_to_the_bus(monkeypatch) -> None:
    env = {"CB_NATS_URL": INTERNAL[0], "CB_NATS_HOMES": "h"}
    monkeypatch.setattr(hostsettings._state, "external", EXTERNAL[0])
    got = compose.nats_settings_from_env("h", environ=env)
    assert got is not None and got.servers == INTERNAL and got.external == EXTERNAL
    monkeypatch.setattr(hostsettings._state, "external", "")
    got = compose.nats_settings_from_env("h", environ={**env, "CB_NATS_EXTERNAL_URL": EXTERNAL[0]})
    assert got is not None and got.external == ()  # a plain environment's value is ignored
