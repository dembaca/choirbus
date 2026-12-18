"""#1195: the console's NATS warnings say what happened, not only a type name."""

from __future__ import annotations

import ssl

import nats.errors

from console_server.nats_read import connect_reason


def test_a_closed_connection_says_so_and_that_it_connects_again():
    assert connect_reason(nats.errors.UnexpectedEOF()) == \
        "UnexpectedEOF: nats: unexpected EOF; connecting again"


def test_a_server_refusal_keeps_its_words():
    exc = nats.errors.Error('nats: permissions violation for publish to "$JS.API.INFO"')
    assert connect_reason(exc) == 'Error: nats: permissions violation for publish to "$JS.API.INFO"'
    assert connect_reason(nats.errors.AuthorizationError()) == "AuthorizationError: nats: authorization failed"


def test_other_texts_stay_a_type_name():
    # an exception's own text may carry what the log must not (natsbus.connect_reason)
    assert connect_reason(ValueError("token=secret")) == "ValueError"
    assert connect_reason(nats.errors.Error("nats: line\nbreak")) == "Error"
    assert connect_reason(nats.errors.Error("nats: " + "x" * 300)) == "Error"


def test_a_tls_reason_is_unchanged():
    exc = ssl.SSLCertVerificationError()
    exc.verify_code, exc.verify_message = 20, "unable to get local issuer certificate"
    assert connect_reason(exc).startswith("TLS: the server's certificate is not trusted")
