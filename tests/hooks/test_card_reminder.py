"""RT-6.14 step 1: the turn end reminds once to announce while the agent's card states no task
(docs/arc42/06-runtime-view.md)."""

from __future__ import annotations

STOP = "hooks/stop-inbox-check.sh"


def test_a_card_without_a_task_is_reminded_once(mm, run, monkeypatch):
    """RT-6.14 step 1: the turn end reminds once to announce while the card states no task; the
    hook marks it given (POST /v1/card/reminded), so the next stop passes."""
    from choirbus import hellocard

    monkeypatch.setattr(hellocard, "_card_reminded", False)
    monkeypatch.setattr(hellocard, "CARD", {"task": "pending"})
    r = run(STOP)
    assert r.blocked and r.reason == hellocard.CARD_REMINDER
    assert run(STOP).passed


def test_the_card_reminder_rides_on_the_sign_off(mm, run, monkeypatch):
    """RT-6.14 step 1, RT-6.2 step 2: with a sign-off due the reminder follows its words in the
    same block, and is given."""
    from choirbus import hellocard

    monkeypatch.setattr(hellocard, "_card_reminded", False)
    monkeypatch.setattr(hellocard, "CARD", {})
    mm.own_post("HELLO working on x")
    r = run(STOP)
    assert r.blocked and "`IDLE · <gist>`" in r.reason and r.reason.endswith("Also: " + hellocard.CARD_REMINDER)
    assert hellocard._card_reminded is True
