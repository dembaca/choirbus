"""The bridge records of plan B gate 6 (CB_RECORDS_URL) and the mandate record of its mandate tests."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fakes import WORK
from test_ask_mode_signed import _key, _x
from test_mandate import HOLDER_NAME, HUB, MINE, OTHER_NAME, _Homes
from test_mandate_signed import record

from choirbus import records, attest, gate, lease, server


class _Bridge:
    """A fake bridge: `GET /register/v1/{modes,mandates,debug}/<id>` answers
    `{"record": ...}` from `records[(kind, id)]`, else the bridge's own 404
    (`no mode set`, `no mandate set`, `no debug set`). Every request is kept."""

    NONE = {"modes": "no mode set", "mandates": "no mandate set", "debug": "no debug set"}

    def __init__(self):
        self.records: dict[tuple[str, str], str] = {}
        # A raw answer for a path, in place of the record: (status, headers, body).
        self.raw: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self.seen: list[tuple[str, dict[str, str]]] = []
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 — the stdlib's name
                bridge.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                parts = self.path.split("/")  # '', register, v1, kind, id
                kind, cid = (parts[3], parts[4]) if len(parts) == 5 else ("", "")
                got = bridge.records.get((kind, cid))
                if self.path in bridge.raw:
                    status, headers, data = bridge.raw[self.path]
                    self.send_response(status)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if got is not None:
                    code, body = 200, {"record": got}
                else:
                    code, body = 404, {"error": self.NONE_OF.get(kind, "not found")}
                data = json.dumps(body).encode() + b"\n"
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            NONE_OF = _Bridge.NONE

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def bridge(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    b = _Bridge()
    yield b
    b.close()


class _Reader(records.Reader):
    """The bridge's record readers, with the URL builders beside them as the tests ask for them."""

    modes_url = staticmethod(records.modes_url)
    mandates_url = staticmethod(records.mandates_url)
    debug_url = staticmethod(records.debug_url)


def _adapter(token=None, register=None):
    """A session's record readers (a bot's token or a registrar address plays no part any more:
    the arguments are kept so the tests read as before)."""
    return _Reader()


def _chat(monkeypatch, *, keys: bool = True, own: bool = True) -> _Homes:
    if keys:
        monkeypatch.setenv(attest.KEYS_ENV, _x(_key()))
    else:
        monkeypatch.delenv(attest.KEYS_ENV, raising=False)
    c = _Homes()
    c._agents |= {HOLDER_NAME, OTHER_NAME}
    c.descriptions |= {HOLDER_NAME: MINE, OTHER_NAME: MINE}
    c.mandate_records[WORK] = record(home=WORK if own else HUB)
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(gate, "_coord", None)
    monkeypatch.setattr(lease, "crown_held", lambda uid: False)
    view = lease.CrownView(me="agent-me-ccccccccccccccccccccccccc", holder=HOLDER_NAME)
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", view))
    return c
