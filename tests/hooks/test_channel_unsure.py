"""RT-6.12 step 1, RT-6.2 step 3: "unknown" is not "no channel". While the server's channel check
is still pending (/v1/me says channel_pending) or /v1/me does not answer, the Stop hook's listen
step asks for no listener (cb_channel_unsure); a confirmed or a plain session is as before."""
from test_bus_me_nats_name import _me_env
from test_state_key_shell import NATS25, _fake_api, _lib


def _unsure(tmp_path, answer):
    srv = _fake_api(answer)
    try:
        return _lib("cb_channel_unsure", _me_env(tmp_path, srv)).returncode
    finally:
        srv.shutdown()


def test_a_pending_channel_check_is_unsure(tmp_path):
    assert _unsure(tmp_path, {"user_id": NATS25, "username": "n", "channel": False, "channel_pending": True}) == 0


def test_a_session_without_a_pending_check_is_not(tmp_path):
    assert _unsure(tmp_path, {"user_id": NATS25, "username": "n", "channel": False, "channel_pending": False}) == 1
    # An older server says nothing about it.
    assert _unsure(tmp_path, {"user_id": NATS25, "username": "n", "channel": False}) == 1


def test_a_me_that_fails_is_unsure(tmp_path):
    assert _unsure(tmp_path, {"user_id": "junk", "username": "n"}) == 0
