"""The sign-in through the harness's dialog: the authorization code with PKCE, redirected to this
host's loopback (ADR-040 points 2 and 5, RFC 8252, RFC 7636; RT-6.34 step 3).

`Flow.open` takes a port from the system on 127.0.0.1 (never a fixed one: the loopback is shared
under corral and between sessions), makes a `state` and a PKCE verifier, and builds the
authorization URL from the issuer's own authorization endpoint. The dialog shows the short link
`http://127.0.0.1:<port>/l/<token>` instead (#1618: Keycloak's URL breaks over several lines in a
terminal, a click opens only part of it): while the sign-in waits, every GET of exactly that path
gets a 302 to the authorization URL, HEAD or another method a 405, and once the redirect came a 410.
The token is a secret of its own, independent of `state`; the redirect it leads to carries `state`
and the PKCE challenge, never the verifier. The listener answers exactly one request to
`/callback` that carries this flow's `state`: a request with another path, another `state` or
neither gets an empty 400 (nothing of the sign-in in it) and the listener goes on, so a process on
the machine cannot end the flow with a forged one. Both routes want the `Host` header exactly
`127.0.0.1:<port>` (a page elsewhere that points a browser at the port by another name, DNS
rebinding, gets a 400). A connection on which no whole request head arrives is closed without an
answer, so a browser's spare connection never carries a stale 400. The code it takes is worth nothing without the verifier, which never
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
LINK = "/l/"  # the short link's path before its token (#1618)
_REASONS = {200: "OK", 302: "Found", 400: "Bad Request", 405: "Method Not Allowed", 410: "Gone"}
# The longest the dialog waits for the redirect (ADR-040 point 2.5).
WAIT_SEC = 300.0
# One request line and its headers; a browser's redirect fits easily.
REQUEST_MAX = 16 * 1024
READ_SEC = 5.0
SCOPE = "openid offline_access"

# The two pages the listener answers with (the console's colours, light and dark). They stand on
# their own: inline style and drawing, nothing loaded, no script, nothing from the request.
_STYLE = ("<style>"
          ":root{color-scheme:light dark;--bg:#f8fafc;--sf:#fff;--line:#e2e8f0;--ink:#1d293d;--mu:#45556c;"
          "--ok:#008236;--okbg:#f0fdf4;--no:#bb4d00;--nobg:#fffbeb}"
          "@media (prefers-color-scheme:dark){:root{--bg:#1d293d;--sf:#283449;--line:#3d4b61;--ink:#fff;"
          "--mu:#a3b2c8;--ok:#00c950;--okbg:#00c95014;--no:#fe9a00;--nobg:#fe9a0014}}"
          "body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--ink);"
          "font:14px/1.45 'IBM Plex Sans',system-ui,sans-serif;text-align:center}"
          "main{box-sizing:border-box;width:380px;max-width:calc(100% - 32px);padding:28px;background:var(--sf);"
          "border-radius:8px;box-shadow:0 0 0 1px var(--line);display:flex;flex-direction:column;"
          "align-items:center;gap:12px}"
          "header{display:flex;align-items:center;gap:8px;font-size:18px;font-weight:700}"
          ".mark{width:44px;height:44px;border-radius:50%;display:grid;place-items:center}"
          ".ok{color:var(--ok);background:var(--okbg)}.no{color:var(--no);background:var(--nobg)}"
          "h1{margin:0;font:700 24px/1.2 'Titillium Web',system-ui,sans-serif}p{margin:0;color:var(--mu)}"
          "</style>")
# The console's logo (console/web/src/assets/choirbus-logo.svg), without its title.
_LOGO = ('<svg width="28" height="28" viewBox="40 40 1176 1176" aria-hidden="true">'
         '<rect x="63" y="62.5" width="1129" height="1129" rx="225" fill="#2a3a9e"/><circle cx="620" cy="626" '
         'r="456" fill="#fdf6ea"/><path d="M205 808 C225 700 250 595 310 520 C380 440 470 410 548 415 C625 420'
         ' 685 455 722 487 L745 750 C640 790 535 900 520 1076 L520 1100 L200 1100 L190 808 Z" fill="#140b47"/>'
         '<path d="M722 487 L852 442 C880 433 890 450 872 466 L700 640 L855 720 C876 732 868 750 850 750 L745 '
         '752 C680 742 630 702 628 642 C628 572 670 515 722 487 Z" fill="#ec4a3a"/><path d="M450.1 577.1 L454.'
         '6 583.0 L459.6 588.8 L464.8 594.0 L470.4 598.6 L476.2 602.6 L482.3 606.0 L488.6 608.7 L495.2 610.7 L'
         '501.9 611.9 L508.8 612.3 L515.7 612.0 L522.6 610.9 L529.4 609.2 L536.2 606.7 L542.9 603.7 L549.6 600'
         '.0 L556.3 595.8 L563.0 591.0 L569.6 585.6 L576.3 579.7 L583.1 573.3 L589.8 566.2 L596.7 558.7 L603.4'
         ' 550.7 L580.6 531.3 L574.1 538.9 L567.9 545.8 L561.9 552.0 L556.0 557.7 L550.3 562.7 L544.8 567.1 L5'
         '39.5 571.0 L534.4 574.2 L529.5 576.8 L524.9 578.9 L520.5 580.5 L516.4 581.6 L512.6 582.2 L509.0 582.'
         '3 L505.5 582.1 L502.2 581.5 L498.8 580.5 L495.5 579.1 L492.1 577.2 L488.6 574.8 L485.1 571.8 L481.5 '
         '568.3 L477.9 564.1 L473.9 558.9 Z M447.0 568.0 a15.0 15.0 0 1 0 30.0 0 a15.0 15.0 0 1 0 -30.0 0 Z M5'
         '77.0 541.0 a15.0 15.0 0 1 0 30.0 0 a15.0 15.0 0 1 0 -30.0 0 Z" fill="#fdf6ea" fill-rule="nonzero"/><'
         'path d="M889.7 582.3 L945.7 555.8 L1001.7 529.3 L986.3 496.7 L930.3 523.2 L874.3 549.7 Z M864.0 566.'
         '0 a18.0 18.0 0 1 0 36.0 0 a18.0 18.0 0 1 0 -36.0 0 Z M976.0 513.0 a18.0 18.0 0 1 0 36.0 0 a18.0 18.0'
         ' 0 1 0 -36.0 0 Z M885.1 653.3 L935.1 667.3 L985.1 681.3 L994.9 646.7 L944.9 632.7 L894.9 618.7 Z M87'
         '2.0 636.0 a18.0 18.0 0 1 0 36.0 0 a18.0 18.0 0 1 0 -36.0 0 Z M972.0 664.0 a18.0 18.0 0 1 0 36.0 0 a1'
         '8.0 18.0 0 1 0 -36.0 0 Z" fill="#ec4a3a" fill-rule="nonzero"/>'
         '</svg>')


def _page(kind: str, path: str, head: str, text: str) -> str:
    return ('<!doctype html><html lang="en"><meta charset=utf-8>'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><title>choirbus</title>'
            f'{_STYLE}<main><header>{_LOGO}Choirbus</header><span class="mark {kind}">'
            '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="{path}"/></svg></span>'
            f'<h1>{head}</h1><p>{text}</p></main></html>')


DONE_PAGE = _page("ok", "M5 12.5l4.5 4.5L19 7.5", "Signed in",
                  "You can close this tab and go back to your terminal.")
REFUSED_PAGE = _page("no", "M12 6v8M12 18v.5", "Sign-in not completed", "Go back to your terminal.")
GONE_PAGE = _page("no", "M12 6v8M12 18v.5", "This sign-in link has ended",
                  "Go back to your terminal; /choirbus:join shows the way in.")


@dataclass(frozen=True)
class Answer:
    """The listener's answer to one request: its status, page and, for the short link, where to."""

    status: int
    page: str = ""
    location: str = field(default="", repr=False)


_BAD = Answer(400)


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
    token: str = field(default_factory=lambda: secrets.token_urlsafe(16))  # the short link's (#1618)
    verifier: str = ""
    challenge: str = ""
    port: int = 0
    _server: asyncio.base_events.Server | None = None
    _result: asyncio.Future[str] | None = None

    def __repr__(self) -> str:  # never the state, the verifier or the link's token, not even in a log
        return f"Flow(port={self.port})"

    @property
    def redirect(self) -> str:
        return f"http://{HOST}:{self.port}{PATH}"

    @property
    def link(self) -> str:
        """The short link the dialog shows (#1618): one line, a 302 to `url` while the sign-in waits."""
        return f"http://{HOST}:{self.port}{LINK}{self.token}"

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
        try:
            answer = await self._answer(reader)
            if answer is not None:
                with contextlib.suppress(OSError):
                    writer.write(_response(answer))
                    await writer.drain()
        finally:
            writer.close()

    async def _answer(self, reader: asyncio.StreamReader) -> Answer | None:
        """The answer to the connection's request; None when no whole request head came (the read
        timed out or the peer stopped): a browser's spare (preconnect) connection is closed without
        an answer, never with a 400 it would read as the answer to its next request (#1618)."""
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), READ_SEC)
            return self._take(head.decode("latin-1")) if len(head) <= REQUEST_MAX else _BAD
        except (asyncio.IncompleteReadError, TimeoutError):
            return None
        except (asyncio.LimitOverrunError, UnicodeError):  # a request came, over the limit or garbled
            return _BAD
        except Exception as exc:  # noqa: BLE001 - a bad request never ends the flow
            log.info("join: a request to the sign-in listener failed (%s)", type(exc).__name__)
            return _BAD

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

    def _take(self, head: str) -> Answer:
        """One request's head: the short link, the flow's redirect, or an empty 400."""
        line, _, headers = head.partition("\r\n")
        if not self._own_host(headers):
            log.info("join: a request to the sign-in listener for another host was refused")
            return _BAD
        if (link := self._link(line)) is not None:
            return link
        query = None if self.done else self._redirect(line)
        if query is None:
            log.info("join: a request that is not this sign-in's redirect was refused")
            return _BAD
        assert self._result is not None
        codes = query.get("code") or []
        if len(codes) == 1 and codes[0]:
            self._result.set_result(codes[0])
            return Answer(200, DONE_PAGE)
        self._result.set_exception(Declined(_error_word((query.get("error") or [""])[0])))
        return Answer(200, REFUSED_PAGE)

    def _own_host(self, headers: str) -> bool:
        """Whether the request names exactly this listener as its one `Host` (#1618)."""
        hosts = [value.strip() for name, _, value in (h.partition(":") for h in headers.split("\r\n"))
                 if name.strip().lower() == "host"]
        return len(hosts) == 1 and hosts[0] == f"{HOST}:{self.port}"

    def _link(self, line: str) -> Answer | None:
        """The short link's answer (#1618), None when the request is not for it. Exactly the path,
        no query, the token compared in constant time; an unknown token gets the empty 400."""
        parts = line.split(" ")
        if len(parts) != 3 or not parts[1].startswith(LINK):
            return None
        mine = secrets.compare_digest(parts[1].encode(), f"{LINK}{self.token}".encode())
        if not mine:
            return _BAD
        if parts[0] != "GET":
            return Answer(405)
        if self.done or self._server is None:
            return Answer(410, GONE_PAGE)
        log.info("join: the sign-in's short link was opened")
        return Answer(302, location=self.url)


def _response(answer: Answer) -> bytes:
    """The bytes of an answer: the status's own reason, the page, `Location` only from the flow."""
    body = answer.page.encode()
    extra = (f"Location: {answer.location}\r\n" if answer.location else "") + (
        "Allow: GET\r\n" if answer.status == 405 else "")
    return (f"HTTP/1.1 {answer.status} {_REASONS[answer.status]}\r\n"
            f"Content-Type: text/html; charset=utf-8\r\nContent-Length: {len(body)}\r\n{extra}"
            "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n"
            "Connection: close\r\n\r\n").encode() + body
