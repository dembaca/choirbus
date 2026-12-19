"""A throwaway host for smoke rows 13 and 14 (#634): the join path (RT-6.51), walked in the
`walker` container of the quick start profile (compose.quickstart.yml).

Since 0.130.0 the join is `CB_JOIN_URL` in the server's environment and nothing runs at the host
(ADR-038): the smoke script passes it with `docker compose run -e`. The walk still runs here, as
the container's own user in a home that is a volume the row makes anew, so the login store and the
settings cache of the machine that runs the row are never touched.

    walk.py serve
        the MCP server over stdio (`python3 -m choirbus`), as a host's harness starts it.
        In the loopback namespace localhost:4222 is not NATS: a forwarder on it passes the
        bytes on to nats:4222, so the served NATS address names NATS here as on the machine
        (the TLS stays end to end). With WALK_TXT set, a DNS stub on 127.0.0.1:5353 answers
        `_choirbus.localhost` with that TXT value and the server's resolver asks it, as the
        operator's zone would answer (RT-6.48 step 18); without it the lookup is the real one.

Runs on the walker image's Python (walker.Dockerfile: the choirbus package from mcp/uv.lock). Nothing
here is read by a host or a service.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading

NATS = ("nats", 4222)
# the served NATS address's port on the machine (DEV_PORT_NATS, compose.quickstart.yml)
LOCAL_NATS_PORT = int(os.environ.get("WALK_NATS_PORT", "4222"))
TXT_NAME = "_choirbus.localhost."
DNS_PORT = 5353


# --- serve --------------------------------------------------------------------

def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while data := src.recv(65536):
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s, how in ((dst, socket.SHUT_WR), (src, socket.SHUT_RD)):
            try:
                s.shutdown(how)
            except OSError:
                pass


def _forward(server: socket.socket) -> None:
    while True:
        client, _ = server.accept()
        try:
            upstream = socket.create_connection(NATS, timeout=10)
            upstream.settimeout(None)
        except OSError as exc:
            print(f"walk: nats:4222 not reached ({exc})", file=sys.stderr)
            client.close()
            continue
        for a, b in ((client, upstream), (upstream, client)):
            threading.Thread(target=_pipe, args=(a, b), daemon=True).start()


def _dns(server: socket.socket, txt: str) -> None:
    import dns.message
    import dns.name
    import dns.rcode
    import dns.rdataclass
    import dns.rdatatype
    import dns.rrset
    name = dns.name.from_text(TXT_NAME)
    while True:
        data, peer = server.recvfrom(4096)
        try:
            query = dns.message.from_wire(data)
        except Exception:  # noqa: BLE001 - not a query: no answer
            continue
        answer = dns.message.make_response(query)
        q = query.question[0] if query.question else None
        if q is not None and q.name == name and q.rdtype == dns.rdatatype.TXT:
            answer.answer.append(dns.rrset.from_text(name, 60, dns.rdataclass.IN, dns.rdatatype.TXT,
                                                     json.dumps(txt)))
        else:
            answer.set_rcode(dns.rcode.NXDOMAIN)
        server.sendto(answer.to_wire(), peer)


def _ask_stub() -> None:
    """Every resolver the server makes asks the stub instead of /etc/resolv.conf's: the
    container's resolv.conf is the loopback proxy's too, so it is not changed."""
    import dns.resolver
    original = dns.resolver.Resolver.__init__

    def init(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        original(self, *args, **kwargs)
        self.nameservers = ["127.0.0.1"]
        self.port = DNS_PORT

    dns.resolver.Resolver.__init__ = init  # type: ignore[method-assign]


def serve() -> None:
    nats = socket.create_server(("127.0.0.1", LOCAL_NATS_PORT))
    threading.Thread(target=_forward, args=(nats,), daemon=True).start()
    txt = os.environ.pop("WALK_TXT", "")
    if txt:
        stub = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        stub.bind(("127.0.0.1", DNS_PORT))
        threading.Thread(target=_dns, args=(stub, txt), daemon=True).start()
        _ask_stub()
    from choirbus.entry import main
    sys.argv = ["choirbus-mcp"]
    main()


def main() -> int:
    ap = argparse.ArgumentParser(prog="walk.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    ap.parse_args()
    serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
