"""#1341 (RT-6.43 step 14, ADR-035 point 4 as amended): a member's session answers an ask its own
credential may answer; without the right it is told why, and offered a new login only where one
helps. The route's helpers and fixtures are test_answers.py's."""

from __future__ import annotations

import json
import time

import pytest

from console_server import answers, auth
from console_server.app import Console
from console_server.nats_read import View
from test_answers import SETTINGS, B_ASK, Reader, body_of, fleet_of, post, view_of


@pytest.fixture
async def console() -> Console:
    c = Console(SETTINGS)
    await c.start()
    try:
        yield c
    finally:
        await c.stop()
MEMBER = auth.Operator(operator=False, username="dion", display="Dion", groups=(), sub="s-2",
                       auth_time=time.time())


def member_console(console: Console, monkeypatch: pytest.MonkeyPatch, view: View, reader: Reader) -> None:
    """The session is a member's who is no operator, with a reader of her own."""
    reader.member = True  # type: ignore[attr-defined]
    monkeypatch.setattr(console, "_view", lambda token: view)
    monkeypatch.setattr(console, "_operator", lambda headers: MEMBER)
    monkeypatch.setattr(console, "_member_view", lambda headers: True)
    monkeypatch.setattr(answers, "CONFIRM_WAIT_SEC", 0.05)
    monkeypatch.setattr(answers, "PER_ASK_SEC", 0.0)


async def test_a_member_answers_an_ask_her_credential_may_answer(console, monkeypatch) -> None:
    """A member's session answers like an operator's once her own record names an answer right
    (answer_until after now): which ask and which choice stay answer_check's, the publish her
    own reader's, so NATS checks the home and the anchor."""
    f, _feed = fleet_of()
    view, reader = view_of(f)
    member_console(console, monkeypatch, view, reader)
    reader.answer_until = int(time.time()) + 60
    assert (await post(console, body_of()))[0] == 202 and len(reader.sent) == 1
    assert (await post(console, body_of(ask=B_ASK)))[0] == 404   # another owner's ask: answer_check's
    assert len(reader.sent) == 1


async def test_a_member_without_the_right_is_told_so(console, monkeypatch) -> None:
    """A member's credential without an answer right (answer_until 0: no home of her sphere where
    an agent that is hers or trusts her asks, or a login service before 0.131.0): 403 `no_right`
    with no way to a new login. One whose right ended with it: 503 `unavailable`, its renewal
    reads the right again. One NATS refuses in that home while it holds its right: 403
    `no_right` with the fresh login's path, as an operator's (#1088): a trust newer than the
    credential comes with a new login. Nothing published."""
    f, _feed = fleet_of()
    view, reader = view_of(f)
    member_console(console, monkeypatch, view, reader)
    reader.answer_until = 0
    assert await post(console, body_of()) == (403, {"state": "no_right"})
    reader.answer_until = int(time.time()) - 1
    assert view.answer_renewing()
    assert await post(console, body_of()) == (503, {"state": "unavailable"})
    reader.answer_until, reader.refused = int(time.time()) + 60, True
    assert await post(console, body_of()) == (403, {"state": "no_right", "login": "/login?fresh=1"})
    assert reader.sent == []
    assert 'reason="login_stale"' not in console.telemetry.render()


def test_an_operators_credential_without_a_cut_is_no_renewal() -> None:
    """#1341 leaves the operator's rule as it was: only a cut credential awaits its renewal."""
    f, _feed = fleet_of()
    view, reader = view_of(f)
    reader.answer_until = int(time.time()) - 1
    assert not view.answer_renewing()
    reader.capped = True
    assert view.answer_renewing()


async def test_a_session_neither_operator_nor_member_reader_may_not_answer(console, monkeypatch) -> None:
    f, _feed = fleet_of()
    view, reader = view_of(f)
    member_console(console, monkeypatch, view, reader)
    monkeypatch.setattr(console, "_member_view", lambda headers: False)
    assert await post(console, body_of()) == (403, {"state": "not_operator"})
    assert reader.sent == []


def test_me_says_whether_this_login_may_answer() -> None:
    view = View("presence")
    assert answers.member_answers(view) == "none"
    reader = Reader(view)
    view.reader = reader  # type: ignore[assignment]
    for until, want in ((None, "none"), (0, "none"), (int(time.time()) - 1, "none"), (int(time.time()) + 60, "yes")):
        reader.answer_until = until
        assert answers.member_answers(view) == want, until


def test_a_members_record_with_an_answer_right_passes_the_decoder_of_0_130_0() -> None:
    """#1341: the login service writes no new field, so a console of 0.130.0 (whose decoder this is,
    unchanged) takes a member's record with an answer right as it takes an operator's."""
    from console_server import nats_read
    iat = int(time.time())
    raw = json.dumps({"v": 1, "name": "person-ann~k", "anchor": "ann~k", "iat": iat, "exp": iat + 900,
                      "answer_until": iat + 900}).encode()
    rec = nats_read.decode_record(raw)
    assert rec is not None and rec.answer_until == iat + 900
