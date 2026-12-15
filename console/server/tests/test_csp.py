"""RT-6.52: the pages' script policy allows the pages' own scripts and nothing wider; the WebAssembly
module of 0.120.0 to 0.122.0 (Argon2id for an invitation's code key) and its allowance are gone."""
from console_server import app


def test_the_page_policy_allows_no_wasm_eval_or_inline_script() -> None:
    csp = dict(app.STATIC_HEADERS)["Content-Security-Policy"]
    directives = {d.split()[0]: d.split()[1:] for d in csp.split(";") if d.strip()}
    assert directives["script-src"] == ["'self'"]
    assert "unsafe-eval" not in csp and "'unsafe-inline'" not in csp
    assert directives["default-src"] == ["'self'"] and directives["frame-ancestors"] == ["'none'"]
