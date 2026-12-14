"""RT-6.52: the pages' script policy allows the one WebAssembly module (Argon2id), nothing wider."""
from console_server import app


def test_the_page_policy_allows_wasm_and_no_eval_or_inline_script() -> None:
    csp = dict(app.STATIC_HEADERS)["Content-Security-Policy"]
    directives = {d.split()[0]: d.split()[1:] for d in csp.split(";") if d.strip()}
    assert directives["script-src"] == ["'self'", "'wasm-unsafe-eval'"]
    assert "'unsafe-eval'" not in csp and "'unsafe-inline'" not in csp
    assert directives["default-src"] == ["'self'"] and directives["frame-ancestors"] == ["'none'"]
