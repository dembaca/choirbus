"""CB_CONSOLE_NATS_TLS_NAME: the console dials the cluster's internal address of a NATS
server whose certificate names only its public name, and checks the certificate against
that name (and sends it as SNI) in place of the URL's host: in its readers, its metrics
reading and its readiness check. Empty, the URL's host counts, as before."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import ssl
import time
import unittest.mock as mock
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from console_server import auth, config, metrics_service, nats_read
from console_server.metrics_service import MetricsService
from console_server.nats_read import PersonReader, View, reachable, tls_options
from test_config import _base

TLS = config.Settings(public_url="http://127.0.0.1:8747", login_off=True,
                      nats_url="tls://choirbus-nats.bus.svc:4222")


def _certificate(tmp_path: Path, name: str) -> tuple[Path, Path]:
    """A self-signed certificate that names only `name`; its file and its key's."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                           serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cert_file, key_file


def test_the_setting_is_read_and_needs_tls(monkeypatch) -> None:
    _base(monkeypatch)
    monkeypatch.delenv("CB_CONSOLE_NATS_TLS_NAME", raising=False)
    assert config.find().nats_tls_name == ""
    monkeypatch.setenv("CB_CONSOLE_NATS_TLS_NAME", "nats.example.org")
    with pytest.raises(config.ConfigError, match="CB_CONSOLE_NATS_TLS_NAME needs a tls://"):
        config.find()                        # the base's loopback nats:// checks no certificate
    monkeypatch.setenv("CB_CONSOLE_NATS_URL", "tls://choirbus-nats.bus.svc:4222")
    assert config.find().nats_tls_name == "nats.example.org"


def test_the_tls_options_carry_the_name() -> None:
    assert "tls_hostname" not in tls_options(TLS)
    named = tls_options(dataclasses.replace(TLS, nats_tls_name="nats.example.org"))
    assert named["tls_hostname"] == "nats.example.org"
    assert named["tls_handshake_first"] is True and isinstance(named["tls"], ssl.SSLContext)
    assert tls_options(dataclasses.replace(TLS, nats_url="nats://127.0.0.1:4222")) == {}


async def test_a_reader_and_the_metrics_reading_dial_with_the_name(tmp_path) -> None:
    seen: list[dict[str, Any]] = []

    class Client:
        _public_nkey = ""

        async def connect(self, servers: Any, **kw: Any) -> None:
            seen.append(kw)
    named = dataclasses.replace(TLS, nats_tls_name="nats.example.org")
    r = PersonReader(named, auth.Tokens("a", "r"), lambda _r: None, View("presence"),  # type: ignore[arg-type]
                     until=time.time() + 60, on_end=lambda: None)
    with mock.patch.object(nats_read, "NatsClient", Client):
        await r.dial("a", lambda: None)  # type: ignore[arg-type]
    with mock.patch.object(metrics_service, "NatsClient", Client):
        await MetricsService(named, View("presence"))._dial("SUAseed")
    assert [kw["tls_hostname"] for kw in seen] == ["nats.example.org"] * 2
    assert all(kw["tls_handshake_first"] is True for kw in seen)


async def test_the_readiness_check_verifies_against_the_name(tmp_path) -> None:
    """A TLS-first server on 127.0.0.1 whose certificate names only nats.example: ready
    with the name, not ready without it or with a name the certificate does not hold."""
    cert, key = _certificate(tmp_path, "nats.example")
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cert, key)

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.close()
    server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=ctx)
    port = server.sockets[0].getsockname()[1]
    s = dataclasses.replace(TLS, nats_url=f"tls://127.0.0.1:{port}", nats_ca_file=str(cert))
    try:
        assert await reachable(dataclasses.replace(s, nats_tls_name="nats.example"), timeout=5)
        assert not await reachable(s, timeout=5)
        assert not await reachable(dataclasses.replace(s, nats_tls_name="other.example"), timeout=5)
    finally:
        server.close()
        await server.wait_closed()
