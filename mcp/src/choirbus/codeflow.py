"""The sign-in through the harness's dialog: the authorization code with PKCE, redirected to this
host's loopback (ADR-040 points 2 and 5, RFC 8252, RFC 7636; RT-6.34 step 3).

`Flow.open` takes a port from the system on 127.0.0.1 (never a fixed one: the loopback is shared
under corral and between sessions), makes a `state` and a PKCE verifier, and builds the
authorization URL from the issuer's own authorization endpoint. The listener answers exactly one
request to `/callback` that carries this flow's `state`: a request with another path, another
`state` or neither gets an empty 400 (nothing of the sign-in in it) and the listener goes on, so a process on the machine cannot end the
flow with a forged one. The code it takes is worth nothing without the verifier, which never
leaves this process; `Login.take_code` exchanges it. Nothing here is ever shown to the model.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import logging
import secrets
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urlsplit

log = logging.getLogger(__name__)

HOST = "127.0.0.1"
PATH = "/callback"
# The longest the dialog waits for the redirect (ADR-040 point 2.5).
WAIT_SEC = 300.0
# One request line and its headers; a browser's redirect fits easily.
REQUEST_MAX = 16 * 1024
READ_SEC = 5.0
SCOPE = "openid offline_access"

DONE_PAGE = ("<!doctype html><meta charset=utf-8><title>choirbus</title>"
             "<p>Signed in. You can close this tab and go back to your terminal.</p>")
REFUSED_PAGE = ("<!doctype html><meta charset=utf-8><title>choirbus</title>"
                "<p>The sign-in was not completed. Go back to your terminal.</p>")


class Declined(Exception):
    """Keycloak sent the person back without a code (they cancelled, or it refused)."""


def pkce() -> tuple[str, str]:
    """A verifier (43 characters, 256 bits) and its S256 challenge."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


# The redirect's `error` values passed on to the model by name (RFC 6749 section 4.1.2.1, OIDC's
# prompt errors); any other text, whoever sent it, becomes "refused".
KNOWN_ERRORS = frozenset({"access_denied", "login_required", "consent_required", "interaction_required",
                          "invalid_request", "invalid_scope", "unauthorized_client", "server_error",
                          "temporarily_unavailable"})


def _error_word(error: str) -> str:
    """The redirect's error as the model may read it: a known value, else "refused"."""
    return error if error in KNOWN_ERRORS else "refused"


@dataclass
class Flow:
    """One sign-in: its listener, its secrets and the code once the redirect came."""

    authorize: str
    client_id: str
    state: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    verifier: str = ""
    challenge: str = ""
    port: int = 0
    _server: asyncio.base_events.Server | None = None
    _result: asyncio.Future[str] | None = None

    def __repr__(self) -> str:  # never the state or the verifier, not even in a log
        return f"Flow(port={self.port})"

    @property
    def redirect(self) -> str:
        return f"http://{HOST}:{self.port}{PATH}"

    @property
    def url(self) -> str:
        query = urlencode({"client_id": self.client_id, "response_type": "code", "scope": SCOPE,
                           "redirect_uri": self.redirect, "state": self.state,
                           "code_challenge": self.challenge, "code_challenge_method": "S256",
                           # the person signs in knowingly on this host's own request, even where
                           # the realm still lacks the override; against another process, which
                           # leaves it out, only the override "agent-bus browser" helps (ADR-040
                           # points 5 and 6)
                           "prompt": "login"})
        return f"{self.authorize}?{query}"

    @classmethod
    async def open(cls, authorize: str, client_id: str) -> Flow:
        """Listen on a port the system gives; OSError when no loopback port can be bound."""
        flow = cls(authorize=authorize, client_id=client_id)
        flow.verifier, flow.challenge = pkce()
        flow._result = asyncio.get_running_loop().create_future()
        flow._server = await asyncio.start_server(flow._serve, HOST, 0)
        flow.port = flow._server.sockets[0].getsockname()[1]
        return flow

    @property
    def done(self) -> bool:
        return self._result is not None and self._result.done()

    async def code(self, timeout: float) -> str:
        """The code of the redirect; Declined when Keycloak sent an error back, TimeoutError when
        none came in time. The listener is closed either way."""
        assert self._result is not None
        try:
            return await asyncio.wait_for(asyncio.shield(self._result), timeout)
        finally:
            if self._result.done():
                self.close()

    def close(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        if self._result is not None and not self._result.done():
            self._result.cancel()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        status, page = 400, ""
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), READ_SEC)
            if len(head) <= REQUEST_MAX:
                status, page = self._take(head.split(b"\r\n", 1)[0].decode("latin-1"))
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, UnicodeError):
            pass
        except Exception as exc:  # noqa: BLE001 - a bad request never ends the flow
            log.info("join: a request to the sign-in listener failed (%s)", type(exc).__name__)
        body = page.encode()
        try:
            with contextlib.suppress(OSError):
                writer.write(f"HTTP/1.1 {status} {'OK' if status == 200 else 'Bad Request'}\r\n"
                             f"Content-Type: text/html; charset=utf-8\r\nContent-Length: {len(body)}\r\n"
                             "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n"
                             "Connection: close\r\n\r\n".encode() + body)
                await writer.drain()
        finally:
            writer.close()

    def _redirect(self, line: str) -> dict[str, list[str]] | None:
        """The query of this flow's own redirect (`GET /callback` with its state), else None."""
        parts = line.split(" ")
        if len(parts) != 3 or parts[0] != "GET":
            return None
        target = urlsplit(parts[1])
        query = parse_qs(target.query)
        states = query.get("state") or [""]
        mine = len(states) == 1 and secrets.compare_digest(states[0].encode(), self.state.encode())
        return query if target.path == PATH and mine else None

    def _take(self, line: str) -> tuple[int, str]:
        """One request line: the flow's redirect ends it, anything else gets 400."""
        query = None if self.done else self._redirect(line)
        if query is None:
            log.info("join: a request that is not this sign-in's redirect was refused")
            return 400, ""
        assert self._result is not None
        codes = query.get("code") or []
        if len(codes) == 1 and codes[0]:
            self._result.set_result(codes[0])
            return 200, DONE_PAGE
        self._result.set_exception(Declined(_error_word((query.get("error") or [""])[0])))
        return 200, REFUSED_PAGE
