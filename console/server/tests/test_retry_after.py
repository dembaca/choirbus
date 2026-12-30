"""#1883: the login service's wait reaches the page, and only it. A 429 from the login service names its wait in
`Retry-After` (`services/auth/internal/admin/admin.go`); the console passes that one header on, so that the page
can wait as named instead of guessing, and no other header of the login service's answer goes with it.
"""

# ruff: noqa: F811 — the fixtures are imported by name

from __future__ import annotations

import asyncio
import json
from typing import Any

from console_server.app import Console
from test_everyone import homes_login, secure  # noqa: F401 — the console the page talks to
from test_http import _read_answer, get

SITE = "https://console.example"  # the `secure` console's own origin: an act is same-origin only


async def _post(c: Console, path: str, body: Any, cookie: str) -> tuple[int, dict[str, object], bytes]:
    """The page's own POST (its origin and Sec-Fetch-Site), with the answer's headers."""
    raw = json.dumps(body).encode()
    reader, writer = await asyncio.open_connection("127.0.0.1", c._http.bound_port)  # type: ignore[union-attr]
    head = (f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(raw)}\r\nOrigin: {SITE}\r\nSec-Fetch-Site: same-origin\r\n"
            f"Cookie: {cookie}\r\n")
    writer.write(head.encode() + b"\r\n" + raw)
    got = await asyncio.wait_for(_read_answer(reader), 10)
    writer.close()
    return got


def _lower(headers: dict[str, object]) -> dict[str, object]:
    return {str(k).lower(): v for k, v in headers.items()}


async def test_a_refused_read_passes_the_wait_and_no_other_header(secure: Console) -> None:
    cookie, authd = await homes_login(secure)
    authd.answers[("GET", "/v1/homes")] = (429, {"error": "too many requests"},
                                          {"Retry-After": "3", "X-Login-Only": "x"})
    status, headers, _body = await get(secure, "/v1/homes", cookie=cookie)
    got = _lower(headers)
    assert status == 429 and got.get("retry-after") == "3"
    assert "x-login-only" not in got


async def test_a_refused_act_passes_the_wait(secure: Console) -> None:
    cookie, authd = await homes_login(secure)
    authd.answers[("POST", "/v1/homes/dev/retire")] = (429, {"error": "too many requests"},
                                                      {"Retry-After": "2"})
    status, headers, body = await _post(secure, "/v1/homes/act", {"act": "retire", "home": "dev"}, cookie)
    assert status == 429 and _lower(headers).get("retry-after") == "2"
    assert json.loads(body or b"{}") == {"error": "too many requests"}
