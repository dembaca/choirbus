"""The ninth login of one person at once (#1810): the login service refuses it, and the page says that it reads nothing.

The login service holds eight logins of a person at once (`CB_AUTH_PERSON_MAX_LOGINS`, `services/auth/internal/callout/
person.go`), and the ninth is refused at its callout — after Keycloak has signed the person in. So the sign-in itself
succeeds and only the console's reading of the bus is refused, which is the one thing a person sees: no blank page and
no broken one, one notice, and the earlier logins keep reading.

The test holds the eight itself, so it does not depend on what the other tests of a run did; and because those eight
count for a quarter of an hour after they end, it needs the stack to itself — `browser-alone` in `run.sh`.

What this does not prove: what a person sees when the console closes their own oldest login (that cap is below the
service's), a login refused for another reason than the count, and the way back once the eight have ended.

dana: a person of the member group, and one that no other test of that part signs in as.
"""

from __future__ import annotations

import time
from typing import Any

from playwright.sync_api import Page, expect
from smoke_common import CONSOLE, console_browser, console_fetch, homes_list
from steps import StepFailed, bus_notice, sign_in

PERSON = "dana"
HELD = 8            # what the login service holds of one person at once
STEP_SEC = 3        # it takes two requests of a person a second, and one login is a few of them
HOLD_SEC = 90       # for the eight to stand
READ_SEC = 60       # for a login to read the bus: a fresh one may say "wait" at first
NOTICE_SEC = 60     # the page says so after ten seconds of reading nothing, and it reads the bus every 30 s


def _held(person: str) -> list[Any]:
    """`HELD` logins of `person` at once, each through the console's own form, beside the browser's one."""
    held: list[Any] = []
    end = time.monotonic() + HOLD_SEC
    while len(held) < HELD:
        if time.monotonic() > end:
            raise StepFailed(f"only {len(held)} of {HELD} logins of {person} came within {HOLD_SEC} s")
        try:
            held.append(console_browser(person))
        except Exception:   # noqa: BLE001 - a refused or slow one: the service takes few requests of a person
            time.sleep(STEP_SEC * 2)
            continue
        time.sleep(STEP_SEC)
    return held


def _reads(session: Any, want: str = "yes", timeout: float = READ_SEC) -> str:
    """What the console says that login reads — `reads` in `GET /v1/prompts`, "yes", "wait" or "no" — waited for until
    it is `want`, since a login made a moment ago may still say "wait"."""
    said = ""
    end = time.monotonic() + timeout
    while said != want and time.monotonic() < end:
        body = console_fetch(session, "GET", "/v1/prompts")[1]
        said = str(body.get("reads", "")) if isinstance(body, dict) else ""
        if said != want:
            time.sleep(1)
    return said


def test_a_ninth_login_reads_nothing_and_the_page_says_so(page: Page) -> None:
    sessions = _held(PERSON)

    # the control the ninth needs: the newest of the eight reads the bus now, so what comes next is the count's doing
    # and not a stack that reads nothing for another reason. The console itself keeps four sessions of a person open
    # (`app.py`), so the earlier ones are closed there; the logins stand all the same, which is what the service counts.
    assert _reads(sessions[-1]) == "yes", "the login the test holds last reads the console"

    # the ninth: Keycloak signs her in, and the console cannot read the bus with that login
    sign_in(page, PERSON)
    page.goto(f"{CONSOLE}/?view=asks")
    expect(bus_notice(page)).to_be_visible(timeout=NOTICE_SEC * 1000)

    # and the eight the service holds are untouched: the one that read before still does
    assert homes_list(sessions[-1])[0] == 200, "the logins the login service holds still read the console"
