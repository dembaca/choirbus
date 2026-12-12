"""The channel header's bus line (RT-6.6 step 7) with the home's ask mode
(RT-6.25) and its mandate (RT-6.26): only the crown holder's server sends it,
to the bridge, which writes the header (plan B piece 9); only when it changes,
and nothing is ever decided from it."""

import time

import pytest

from choirbus import askroute, lease, mandate, stall
from choirbus.client import post_of
from choirbus.model import Refused

from fakes import BOT, WORK, FakeChat

HUMAN = "h" * 26
SWITCH = "s" * 26
CROWN = "\U0001F451"
TODAY = "\U0001F68C agent bus · plain post → \U0001F451 routes it · @agent → that agent · " \
        "\U0001F64B = a question for you"
BUS_MARK = "\U0001F68C"  # the custom emoji's stand-in while it is missing
HUB_UNTIL = f"{CROWN} of ~hub until 2026-12-01 00:00Z"
DAY_MS = mandate.DAY_MS
END = 1_796_083_200_000  # 2026-12-01T00:00Z


def _line(mode: str = "direct", delegation: str = "none", mark: str = BUS_MARK, link: str = "") -> str:
    """The bus line since #541 (RT-6.6 step 7)."""
    words = f"[Choirbus enabled Channel]({link})" if link else "Choirbus enabled Channel"
    return f"{mark} {words}. Ask mode: {mode}, Delegation: {delegation}"


DIRECT = _line()
COORD = _line("coordinator")
SENT = _line(mark=":choirbus:")  # what the bridge is sent: it sets mark and link itself
SENT_COORD = _line("coordinator", mark=":choirbus:")


def _old_bus(name: str = "agent-old", at: str = "22:40") -> str:
    """The bus part before 0.65.4: it named the holder and the time."""
    return (f"\U0001F68C agent bus · {CROWN} @{name} since {at}\n"
            "plain post → \U0001F451 routes it · @agent → that agent · \U0001F64B = a question for you")


class _Chat(FakeChat):
    """FakeChat with the trusted human and this agent."""

    def __init__(self) -> None:
        super().__init__(trusted={HUMAN: "dembaca"}, names={HUMAN: "dembaca", BOT: "agent-me"},
                         agents={BOT})


class _Bridge:
    """The NATS port's request to the bridge for the header line (header_line)."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.fails: list[Exception] = []

    async def header_line(self, home: str, line: str) -> None:
        if self.fails:
            raise self.fails.pop()
        self.sent.append(line)

    def presence_soon(self) -> None:
        pass


@pytest.fixture
def holder(monkeypatch):
    """This agent holds its home's crown (lease.crown_held); its header line goes to `bridge`."""
    bridge = _Bridge()
    held = {"now": True, "bridge": bridge}
    monkeypatch.setattr(lease, "crown_held", lambda uid: held["now"])
    monkeypatch.setattr(lease, "status_mirrored", lambda name: True)
    monkeypatch.setattr(lease, "_nats_source", bridge)
    return held


def _mandate(home: str = "hub", end_ms: int = END) -> None:
    """A mandate read for the home (RT-6.26 step 1), as mandate.refresh keeps it: the registrar's
    signed record, the only source with every plan B piece on (ADR-032)."""
    m = mandate.Mandate(post=f"registrar-{end_ms - 7 * DAY_MS}", home=home, home_id="g" * 26, by="dembaca",
                        by_id=HUMAN, at_ms=end_ms - 7 * DAY_MS, until_ms=end_ms, source=mandate.SIGNED)
    read = min(time.time(), end_ms / 1000 - 60)  # read just now, or a minute before an end that passed
    mandate._reads[WORK] = mandate._Read(m, "", at=read)
    mandate._fetched[WORK] = read


def _no_mandate() -> None:
    mandate._reads[WORK] = mandate._Read(None, "none pinned")
    mandate._fetched[WORK] = time.time()


def test_the_line_per_mode_and_mandate():
    """RT-6.6 step 7, RT-6.25, RT-6.26: both facts always shown, the mandate with
    its end (RT-6.26 step 3) or without one; the custom emoji or its stand-in;
    the words a link only when one is given."""
    assert lease.bus_line(custom=False) == DIRECT
    assert lease.bus_line() == _line(mark=":choirbus:")
    assert lease.bus_line(True, custom=False) == COORD
    assert lease.bus_line(mandate=("hub", END), custom=False) == _line(delegation=HUB_UNTIL)
    assert lease.bus_line(mandate=("hub", 0), custom=False) == _line(delegation=f"{CROWN} of ~hub")
    assert lease.bus_line(True, ("hub", END)) == _line("coordinator", HUB_UNTIL, ":choirbus:")
    link = "https://console.example.com/?group=home&open=work"
    assert lease.bus_line(link=link) == _line(mark=":choirbus:", link=link)


def test_the_old_form_of_a_line_has_the_same_facts():
    """RT-6.6 step 7, one release: the line a bridge before #541 accepts, for the
    same facts; none for a line with a link or of another form."""
    assert lease.old_line_of(DIRECT) == TODAY
    assert lease.old_line_of(_line(mark=":choirbus:")) == TODAY
    assert lease.old_line_of(COORD) == f"{TODAY} · asks → {CROWN} first"
    assert lease.old_line_of(_line("coordinator", HUB_UNTIL)) == (
        f"{TODAY} · asks → {CROWN} first · tasks here from {CROWN} of ~hub ends 2026-12-01 00:00Z")
    assert lease.old_line_of(_line(delegation=f"{CROWN} of ~hub")) == f"{TODAY} · tasks here from {CROWN} of ~hub"
    assert lease.old_line_of(_line(link="https://console.example.com/")) is None
    assert lease.old_line_of(TODAY) is None
    for facts in [(False, None), (True, None), (False, ("hub", END)), (True, ("team-a_2", 0))]:
        assert lease.old_line_of(lease.bus_line(*facts)) == lease.old_bus_line(*facts)


async def test_a_mode_change_on_the_heartbeat_sends_once(holder, monkeypatch):
    """RT-6.25 step 8 and RT-6.6 step 7: a changed mode (here CB_ASK_ROUTE, as
    a record read on the heartbeat would) makes the holder send the line once;
    an unchanged one sends nothing more."""
    c = _Chat()
    _no_mandate()
    await lease.header_tick(c, BOT)
    monkeypatch.setenv("CB_ASK_ROUTE", "coordinator")
    for _ in range(3):
        await lease.header_tick(c, BOT)
    assert holder["bridge"].sent == [SENT, SENT_COORD]


async def test_a_non_holder_never_sends(holder, monkeypatch):
    """RT-6.6 step 7: only the home's crown holder sends the line."""
    holder["now"] = False
    c = _Chat()
    monkeypatch.setenv("CB_ASK_ROUTE", "coordinator")
    _mandate()
    await lease.header_tick(c, BOT)
    assert holder["bridge"].sent == []


async def test_a_kept_switch_shows_at_once(holder):
    """RT-6.25 step 2 and RT-6.6 step 7: the holder's server that keeps a
    trusted human's switch sends the line right away."""
    c = _Chat()
    _no_mandate()
    assert (await askroute.mode(c, BOT))[0] == askroute.DIRECT
    await lease.header_tick(c, BOT)
    assert holder["bridge"].sent == [SENT]
    switch = post_of({"id": SWITCH, "message": "ask-mode coordinator", "user_id": HUMAN,
                      "channel_id": WORK, "create_at": 1000})
    assert await askroute.observe(c, switch, BOT) is True
    assert holder["bridge"].sent == [SENT, SENT_COORD]


async def test_a_kept_switch_on_a_non_holder_sends_nothing(holder):
    """RT-6.6 step 7: a server without the crown keeps the switch, the header stays."""
    holder["now"] = False
    c = _Chat()
    switch = post_of({"id": SWITCH, "message": "ask-mode coordinator", "user_id": HUMAN,
                      "channel_id": WORK, "create_at": 1000})
    assert await askroute.observe(c, switch, BOT) is True
    assert holder["bridge"].sent == []


async def test_a_mandate_shows_and_its_expiry_resends(holder):
    """RT-6.26 steps 1 and 3, RT-6.6 step 7: a mandate read for the home is
    shown with its end; once it expires the holder sends the line without it,
    once."""
    c = _Chat()
    _mandate(end_ms=END)
    await lease.header_tick(c, BOT, now=END / 1000 - 60)
    assert holder["bridge"].sent == [_line(delegation=HUB_UNTIL, mark=":choirbus:")]
    await lease.header_tick(c, BOT, now=END / 1000 - 30)
    assert len(holder["bridge"].sent) == 1
    await lease.header_tick(c, BOT, now=END / 1000 + 1)   # expired
    await lease.header_tick(c, BOT, now=END / 1000 + 60)
    assert holder["bridge"].sent[1:] == [SENT]


async def test_the_heartbeat_runs_the_check(holder, monkeypatch):
    """RT-6.6 step 7: stall.watch, the heartbeat's watch, re-checks the header."""
    c = _Chat()
    _mandate(end_ms=int(time.time() * 1000) + DAY_MS)
    monkeypatch.setattr(lease, "_user_id", lambda client: _uid())
    await stall.watch(c)
    sent = holder["bridge"].sent
    assert len(sent) == 1 and f"Delegation: {CROWN} of ~hub until " in sent[0]


async def _uid() -> str:
    return BOT


@pytest.mark.parametrize("failure", [Refused("the bridge refused the header line (502)", status=502),
                                     ConnectionError("reset")])
async def test_a_failure_is_tried_again_at_the_next_heartbeat(holder, monkeypatch, failure):
    """RT-6.6 step 7: a refusal or a network error is not remembered as done: the
    next heartbeat sends the line."""
    c = _Chat()
    holder["bridge"].fails.append(failure)
    monkeypatch.setenv("CB_ASK_ROUTE", "coordinator")
    _no_mandate()
    await lease.header_tick(c, BOT)
    assert holder["bridge"].sent == []
    await lease.header_tick(c, BOT)
    assert holder["bridge"].sent == [SENT_COORD]
    await lease.header_tick(c, BOT)
    assert len(holder["bridge"].sent) == 1  # done: not sent again


async def test_a_change_without_the_crown_is_sent_when_it_is_regained(holder, monkeypatch):
    """RT-6.6 step 7: the line changes while this server holds no crown; when
    the crown passes to it again, it sends the new line (_header)."""
    c = _Chat()
    _no_mandate()
    await lease.header_tick(c, BOT)
    holder["now"] = False
    monkeypatch.setenv("CB_ASK_ROUTE", "coordinator")
    await lease.header_tick(c, BOT)
    assert holder["bridge"].sent == [SENT]
    holder["now"] = True
    await lease._header(c, WORK, BOT)  # the crown passes to it (take_now)
    assert holder["bridge"].sent == [SENT, SENT_COORD]
