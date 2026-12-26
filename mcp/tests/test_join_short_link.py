"""The sign-in dialog's short link (#1618, RT-6.34 step 3, ADR-040 point 10): the listener's own
`/l/<token>`, a 302 to Keycloak's URL while the sign-in waits, and what it refuses."""

import asyncio
from urllib.parse import urlsplit

import pytest
from test_join_dialog import AUTH, _raw, _whole

from choirbus import codeflow


@pytest.fixture
async def flow():
    opened = await codeflow.Flow.open(AUTH, "agent-bus")
    yield opened
    opened.close()


def _get(flow) -> str:
    return f"GET {urlsplit(flow.link).path} HTTP/1.1"


def test_the_link_is_short_and_names_only_the_listener():
    link = codeflow.Flow(authorize=AUTH, client_id="agent-bus", port=5).link
    assert link.startswith("http://127.0.0.1:5/l/") and len(link) < 80


async def test_every_get_while_the_sign_in_waits_is_a_302_to_keycloak(flow):
    for _ in range(2):  # not only once
        status, head, body = await _whole(flow.port, _get(flow))
        assert status == 302
        assert f"Location: {flow.url}\r\n" in head
        assert "Cache-Control: no-store" in head
        assert "Referrer-Policy: no-referrer" in head
        assert body == b""


async def test_after_the_redirect_the_link_is_gone(flow):
    await _raw(flow.port, f"GET /callback?code=c&state={flow.state} HTTP/1.1")
    status, head, body = await _whole(flow.port, _get(flow))
    assert status == 410 and "Gone" in head
    assert b"has ended" in body and b"http" not in body


async def test_the_token_is_never_logged_nor_in_repr(flow, caplog):
    caplog.set_level("DEBUG")
    await _whole(flow.port, _get(flow))
    await _raw(flow.port, "GET /l/wrong HTTP/1.1")
    assert flow.token not in repr(flow)
    assert flow.token not in caplog.text and flow.state not in caplog.text


@pytest.mark.parametrize("path", ["/l/wrong", "{link}?x=1", "{link}x", "{short}", "/l/"])
async def test_only_the_exact_path_is_the_link(flow, path):
    link = urlsplit(flow.link).path
    line = f"GET {path.format(link=link, short=link[:-1])} HTTP/1.1"
    assert await _raw(flow.port, line) == (400, b"")


@pytest.mark.parametrize("method", ["HEAD", "POST"])
async def test_another_method_than_get_is_a_405(flow, method):
    status, head, _ = await _whole(flow.port, f"{method} {urlsplit(flow.link).path} HTTP/1.1")
    assert status == 405 and "Allow: GET" in head and "Location" not in head


@pytest.mark.parametrize("host", ["evil.example", "localhost:{port}", "127.0.0.1", "127.0.0.1:1"])
async def test_another_host_is_refused_on_both_routes(flow, host):
    """DNS rebinding: a page elsewhere that points a browser at the port by another name."""
    named = host.format(port=flow.port)
    assert await _raw(flow.port, _get(flow), host=named) == (400, b"")
    callback = f"GET /callback?code=c&state={flow.state} HTTP/1.1"
    assert await _raw(flow.port, callback, host=named) == (400, b"")
    assert not flow.done
    assert (await _whole(flow.port, _get(flow)))[0] == 302


async def _redirect_still_works(flow) -> None:
    status, _ = await _raw(flow.port, f"GET /callback?code=x&state={flow.state} HTTP/1.1")
    assert status == 200
    assert await flow.code(1) == "x"


async def test_a_connection_without_a_request_gets_no_answer(flow, monkeypatch):
    """A browser's spare (preconnect) connection (#1618, RT-6.34 step 3): nothing is written on it,
    or the browser reads a stale 400 there as the answer to the redirect it sends on it later."""
    monkeypatch.setattr(codeflow, "READ_SEC", 0.2)
    reader, writer = await asyncio.open_connection("127.0.0.1", flow.port)
    try:
        assert await asyncio.wait_for(reader.read(), 2) == b""  # closed after READ_SEC, nothing sent
    finally:
        writer.close()
    await _redirect_still_works(flow)


@pytest.mark.parametrize("sent", [b"", b"GET /callback?code=x"])
async def test_a_peer_that_stops_before_a_whole_head_gets_no_answer(flow, sent):
    """The peer ends its side before a whole request head (#1618): no answer, the flow goes on."""
    reader, writer = await asyncio.open_connection("127.0.0.1", flow.port)
    try:
        writer.write(sent)
        writer.write_eof()
        assert await asyncio.wait_for(reader.read(), 2) == b""
    finally:
        writer.close()
    await _redirect_still_works(flow)


async def test_a_peer_that_connects_and_closes_leaves_the_flow_going(flow, caplog):
    """Connected and closed at once (#1618): no write error, nothing logged, the flow goes on."""
    caplog.set_level("DEBUG")
    _, writer = await asyncio.open_connection("127.0.0.1", flow.port)
    writer.close()
    await writer.wait_closed()
    await asyncio.sleep(0.05)
    assert "failed" not in caplog.text
    await _redirect_still_works(flow)
