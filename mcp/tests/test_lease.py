"""RT-6.6 coordinator crown and presence lease, kept by the MCP server
(docs/arc42/06-runtime-view.md): status, crown, roster and heartbeat."""

import asyncio
import json
import time

import pytest
from fakes import FakeChat

from choirbus import channel, crownlog, identity, lease, life, session_file, stats, usage
from choirbus.model import ChannelUser, RosterEntry

UID = "u" * 26
OLDER = "o" * 26
YOUNGER = "y" * 26
CHANNEL = "c" * 26
CUSTOM = "/api/v4/users/me/status/custom"


class FakeMattermost:
    """The work channel's accounts with their status, and what was written."""

    def __init__(self):
        self.users: list[dict] = []
        self.presence: dict[str, str] = {}
        self.writes: list[tuple[str, str, dict | None]] = []
        self.fail = False
        self.on_users = None  # an async hook a test sets: it runs when the roster is read
        self.header: str | None = None   # the work channel's header; None: no permission
        self.patches: list[str] = []
        self.emoji: int | None = None  # GET /api/v4/emoji/name/choirbus answers this status
        self.emoji_asked = 0

    def agent(self, uid, username, create_at, emoji="", expires_in=600, presence="online"):
        """A bot in the work channel; expires_in=None: a status without expiry."""
        status: dict = {}
        if emoji:
            status = {"emoji": emoji, "text": emoji}
            if expires_in is not None:
                status |= {"duration": "date_and_time", "expires_at": time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + expires_in))}
        self.users = [u for u in self.users if u["id"] != uid] + [{
            "id": uid, "username": username, "create_at": create_at, "delete_at": 0,
            "props": {"customStatus": json.dumps(status)} if status else {}}]
        self.presence[uid] = presence

    def custom_status(self) -> dict | None:
        """The status the bridge is told to show (plan B piece 9): the only status there is."""
        shown = lease.presence_shown() or lease._shown
        if shown is None:
            return None
        crowned = bool(shown.get("crown"))  # the bridge sets the crown mark by the claims (RT-6.38)
        return {"emoji": "crown" if crowned else shown["emoji"],
                "text": f"coordinator · {shown['text']}" if crowned else shown["text"],
                "duration": "date_and_time", "expires_at": lease._rfc3339(int(shown["until"]))}


@pytest.fixture(autouse=True)
def _the_session_has_its_name(monkeypatch):
    """The counters' and the crown log's key is the session's NATS name (identity.settle sets it)."""
    monkeypatch.setattr(stats, "_uid", UID)


@pytest.fixture
def mm(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("CORRAL_WORKDIR", "/work/proj")
    for var in ("CB_MM_PROJECT_CHANNEL_ID", "MM_AGENT_PREFIX", "CB_MM_BOT_USERNAME", "MM_REG_BOT_NAME",
                "CB_LEASE_SEC"):
        monkeypatch.delenv(var, raising=False)
    # The status goes to the bridge in every home now (ADR-032, #831): no Mattermost write.
    monkeypatch.setattr(lease, "status_mirrored", lambda name: True)
    monkeypatch.setattr(stats, "_uid", UID)  # the counters' and the crown log's key: the session's name
    monkeypatch.setattr(lease, "_shown", None)
    monkeypatch.setattr(lease, "_nats_source", None)
    return FakeMattermost()


class _Chat(FakeChat):
    """The chat of the roster tests: the accounts, presences and failures of `mm`."""

    work_channel_name = "agents"

    def __init__(self, mm: FakeMattermost) -> None:
        super().__init__(uid=UID, username="agent-me", channel="agents")
        self.mm = mm

    async def work_channel_id(self) -> str:
        return CHANNEL

    async def channel_users(self, channel_id: str) -> list[ChannelUser]:
        if self.mm.on_users is not None:
            await self.mm.on_users()
        if self.mm.fail:
            raise RuntimeError("down")
        assert channel_id == CHANNEL
        return [ChannelUser(id=u["id"], username=u["username"], create_at=u["create_at"],
                            deleted=bool(u["delete_at"]),
                            custom_status=json.loads(u["props"]["customStatus"]) if u["props"] else {})
                for u in self.mm.users]

    async def presences(self, user_ids: list[str]) -> dict[str, str]:
        if self.mm.fail:
            raise RuntimeError("down")
        return {u: self.mm.presence.get(u, "offline") for u in user_ids}


@pytest.fixture
def client(mm):
    return _Chat(mm)


def _dir(tmp_path):
    return tmp_path / "choirbus"


def coord(tmp_path) -> dict[str, int]:
    f = _dir(tmp_path) / f"coord-{UID}.env"
    return ({k: int(v) for k, v in (ln.split("=") for ln in f.read_text().split()) if k != "CROWN_HOME"}
            if f.exists() else {})


def holds() -> bool:
    return lease.crown_held(UID)


def me(mm, emoji="hammer_and_wrench", **kw):
    mm.agent(UID, "agent-me", 2000, emoji, **kw)


def _coord_file(tmp_path, monkeypatch, **values):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    d = _dir(tmp_path)
    d.mkdir(exist_ok=True)
    (d / f"coord-{UID}.env").write_text("".join(f"{k}={v}\n" for k, v in values.items()))


# --- the status ---------------------------------------------------------------------

async def test_every_status_is_a_lease(mm, client, tmp_path):
    """RT-6.6 step 1: a status always carries an expiry, so a dead session's
    runs out; presence online, the project as label and the home after it
    (ADR-002), the state kept locally."""
    await lease.set_status(client, "working")
    s = mm.custom_status()
    assert s["emoji"] == "hammer_and_wrench" and s["text"] == "working · proj · ~agents"
    assert s["duration"] == "date_and_time" and s["expires_at"].endswith("Z")
    assert (_dir(tmp_path) / f"presence-{UID}.env").read_text() == "STATE=working\nLABEL=proj\n"
    with pytest.raises(ValueError):
        await lease.set_status(client, "napping")


async def test_listening_ends_with_its_window(mm, client, tmp_path):
    """RT-6.6, RT-6.2 step 3: 👂 until the window's end at the latest; a renewal
    after a window that ran out without a Stop hook shows 💤."""
    until = int(time.time()) + 120
    await lease.set_status(client, "listening", str(until))
    s = mm.custom_status()
    assert s["emoji"] == "ear" and s["text"].startswith("listening · until ")
    assert s["expires_at"] == time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(until))
    await lease.set_status(client, "renew")
    assert mm.custom_status()["emoji"] == "ear"
    (_dir(tmp_path) / f"presence-{UID}.env").write_text("STATE=listening\nLABEL=1\n")
    await lease.set_status(client, "renew")
    assert mm.custom_status()["emoji"] == "zzz"
    with pytest.raises(ValueError):
        await lease.set_status(client, "listening", "soon")


async def test_renew_without_a_report_is_on_the_bus(mm, client):
    """RT-6.6 step 1: no turn hooks (Cursor, OpenCode) report a state: 📡."""
    await lease.set_status(client, "renew")
    assert mm.custom_status()["text"] == "on the bus · proj · ~agents"


async def test_offline_ends_status_and_lease(mm, client, tmp_path, monkeypatch):
    _coord_file(tmp_path, monkeypatch, CROWN_UNTIL=int(time.time()) + 600)
    await lease.set_status(client, "working")
    await lease.set_status(client, "offline")
    assert mm.custom_status() is None
    assert not list(_dir(tmp_path).glob("*.env"))


async def test_status_fails_open(mm, client):
    """RT-6.6: a failing roster read never surfaces."""
    mm.fail = True
    await lease.set_status(client, "working")


# --- the crown -----------------------------------------------------------------------


async def test_younger_agent_does_not_claim(mm, client):
    me(mm)
    mm.agent(OLDER, "agent-old", 1000, "hammer_and_wrench")
    await lease.command(client, "tick")
    assert not holds()


# --- the crown beat and the slot (ADR-007 phase 1) -----------------------------------


def test_the_crown_times_keep_their_bounds(monkeypatch):
    """ADR-007 step 1: the beat at least 15 s, the crown lease never below two beats."""
    for var in ("CB_CROWN_BEAT_SEC", "CB_CROWN_LEASE_SEC"):
        monkeypatch.delenv(var, raising=False)
    assert (lease.crown_beat_sec(), lease.crown_lease_sec()) == (60, 150)
    monkeypatch.setenv("CB_CROWN_BEAT_SEC", "5")
    monkeypatch.setenv("CB_CROWN_LEASE_SEC", "20")
    assert (lease.crown_beat_sec(), lease.crown_lease_sec()) == (15, 30)
    monkeypatch.setenv("CB_CROWN_BEAT_SEC", "100")
    monkeypatch.setenv("CB_CROWN_LEASE_SEC", "50")
    assert lease.crown_lease_sec() == 200


async def _run_heartbeat(monkeypatch, calls, until, *, holding, watch=None):
    """Run lease.heartbeat with fakes until `until(calls)` holds (2 s at most)."""
    class _Client:
        token = "t"
        work_channel_name = "agents"
        session = None

    async def fake_command(client, action):
        calls.append(action)
        return ""

    async def fake_status(client, state, label=""):
        calls.append(state)

    async def get_client():
        return _Client()

    monkeypatch.setattr(lease, "status_mirrored", lambda name: True)  # the heartbeat beats while mirrored
    monkeypatch.setattr(identity, "nats_name", lambda client: UID)  # the key is the session's name
    monkeypatch.setattr(lease, "command", fake_command)
    monkeypatch.setattr(lease, "set_status", fake_status)
    monkeypatch.setattr(lease, "crown_held", lambda uid: holding[0])
    monkeypatch.setattr(lease, "crown_beat_sec", lambda: 0.01)
    monkeypatch.setattr(lease, "heartbeat_sec", lambda: 60.0)
    task = asyncio.create_task(lease.heartbeat(get_client, watch))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if until(calls):
            break
    task.cancel()


async def test_the_holder_beats_between_ticks(monkeypatch):
    """ADR-007 step 1: between ticks the holder renews its status every beat,
    without the roster read or the watch of a tick."""
    calls: list[str] = []

    async def watch(client):
        calls.append("watch")
        return None

    await _run_heartbeat(monkeypatch, calls, lambda c: c.count("renew") >= 3, holding=[True], watch=watch)
    assert calls[:2] == ["tick", "watch"] and calls.count("tick") == 1
    assert calls.count("renew") >= 3 and calls.count("watch") == 1


async def test_a_crown_taken_between_ticks_is_beaten_in_time(monkeypatch):
    """ADR-007 step 1: the loop wakes at least every beat, so a crown taken
    with coordinator("take") after a tick is renewed before its short lease
    ends, not at the next tick."""
    calls: list[str] = []
    holding = [False]

    def until(c):
        if c.count("tick") == 1:
            holding[0] = True  # the tool's take, while the loop sleeps
        return c.count("renew") >= 2

    await _run_heartbeat(monkeypatch, calls, until, holding=holding)
    assert calls.count("tick") == 1 and calls.count("renew") >= 2


# --- the roster ------------------------------------------------------------------------

async def test_roster_lists_coordinator_first_and_skips_the_unreachable(mm, client):
    """RT-6.6, RT-6.14 step 4: the crown holder heads the roster and is marked;
    idle, offline and stale bots are left out."""
    mm.agent(OLDER, "agent-old", 1000, "hammer_and_wrench")
    mm.agent(YOUNGER, "agent-young", 3000, "crown")
    mm.agent("i" * 26, "agent-idle", 1500, "zzz")
    mm.agent("s" * 26, "agent-stale", 500, "hammer_and_wrench", expires_in=None)
    mm.agent("x" * 26, "agent-gone", 600, "hammer_and_wrench", expires_in=-60)
    assert await lease.roster(client) == [
        RosterEntry("agent-young", "crown", coordinator=True, crown=True),
        RosterEntry("agent-old", "hammer_and_wrench")]


async def test_without_a_crown_the_roster_marks_no_coordinator(mm, client):
    """#902: oldest first, but no coordinator without a live crown (no election names one)."""
    mm.agent(YOUNGER, "agent-young", 3000, "ear")
    mm.agent(OLDER, "agent-old", 1000, "hammer_and_wrench")
    rows = await lease.roster(client)
    assert [(r.username, r.coordinator, r.crown) for r in rows] == [
        ("agent-old", False, False), ("agent-young", False, False)]


async def test_an_unreadable_roster_is_empty(mm, client):
    me(mm)
    mm.fail = True
    assert await lease.roster(client) == []
    assert await lease.command(client, "tick") == ""


def test_roster_rows_become_status_words():
    """RT-6.14 step 4: the status text's word after "coordinator", else the
    lease emoji's; the custom status stays in lease.py."""
    rows = [{"username": "agent-b", "emoji": "crown", "coordinator": True, "crown": True,
             "text": "coordinator · working · bus"},
            {"username": "agent-a", "emoji": "ear", "text": ""},
            {"username": "agent-c", "emoji": "zzz", "presence": "away", "reachable": True}]
    assert [lease.entry(r) for r in rows] == [
        RosterEntry("agent-b", "working", coordinator=True, crown=True),
        RosterEntry("agent-a", "listening"),
        RosterEntry("agent-c", "idle"),
    ]


# --- crown prefix and heartbeat ------------------------------------------------------------

def test_coordinator_posts_start_with_the_crown(tmp_path, monkeypatch):
    """RT-6.6: bot posts never show a status, so the crown goes into the post."""
    _coord_file(tmp_path, monkeypatch, CROWN_UNTIL=int(time.time()) + 600)
    # The caller says where the post goes (crown_here); the default is plain (ADR-002, #258).
    assert lease.with_crown("ACK", UID) == "ACK"
    assert lease.with_crown("ACK", UID, here=True) == "\U0001F451 ACK"
    assert lease.with_crown("\U0001F451 ACK", UID, here=True) == "\U0001F451 ACK"


def test_no_prefix_without_a_live_crown(tmp_path, monkeypatch):
    _coord_file(tmp_path, monkeypatch, CROWN_UNTIL=1)
    assert lease.with_crown("ACK", UID) == "ACK"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "none"))
    assert lease.with_crown("ACK", UID) == "ACK"


async def test_heartbeat_ticks_and_survives_errors(monkeypatch):
    """RT-6.6 step 1: the heartbeat renews the lease; a failure never stops it."""
    calls: list[str] = []

    class _Client:
        token = "t"
        work_channel_name = "agents"
        session = None

    async def fake_command(client, action):
        calls.append(action)
        if len(calls) == 1:
            raise RuntimeError("bus down")
        return ""

    async def get_client():
        return _Client()

    monkeypatch.setattr(lease, "status_mirrored", lambda name: True)
    monkeypatch.setattr(identity, "nats_name", lambda client: UID)  # the key is the session's name
    monkeypatch.setattr(lease, "command", fake_command)
    monkeypatch.setattr(lease, "heartbeat_sec", lambda: 0.01)
    task = asyncio.create_task(lease.heartbeat(get_client))
    await asyncio.sleep(0.05)
    task.cancel()
    assert calls.count("tick") >= 2


# --- the agent's sign of life (ADR-007 amendment step 1, phase D) --------------------------

def _no_sign_since(monkeypatch, ago: float) -> float:
    at = time.time() - ago
    monkeypatch.setattr(life, "_sign", at)
    return at


async def test_an_agent_without_a_sign_is_silent_and_not_reachable(mm, client, monkeypatch):
    """RT-6.6 step 1: the server's heartbeat is no sign of the agent; after the
    window without one the status shows 💤 `silent`, which every plugin reads
    as not reachable, and the next sign shows the state again."""
    at = _no_sign_since(monkeypatch, 901)
    await lease.set_status(client, "bus")
    s = mm.custom_status()
    assert s["emoji"] == "zzz"
    assert s["text"] == f"silent · no sign since {time.strftime('%H:%MZ', time.gmtime(at))} · ~agents"
    assert life.is_shown()
    me(mm, "zzz")
    mm.users[-1]["props"]["customStatus"] = json.dumps({**json.loads(mm.users[-1]["props"]["customStatus"]),
                                                        "text": s["text"]})
    rows = await lease._rows(client, CHANNEL, "agents")
    assert lease.not_reachable(rows[0]) == "silent"
    life.take_up()
    await lease.set_status(client, "renew")
    assert mm.custom_status()["text"] == "on the bus · proj · ~agents" and not life.is_shown()


async def test_an_idle_agent_stays_idle_not_silent(mm, client, monkeypatch):
    """RT-6.6 step 1: 💤 idle is not reachable anyway, so its text stays."""
    _no_sign_since(monkeypatch, 3600)
    await lease.set_status(client, "idle")
    assert mm.custom_status()["text"].startswith("idle · until my human resumes")
    assert not life.is_shown() and not lease._silent(UID)


async def test_a_channel_session_is_silent_only_with_a_push_untaken(mm, client, tmp_path, monkeypatch):
    """RT-6.6 step 1, RT-6.12: idle in a session started as a channel has
    nothing to prove past the window; a push untaken for MM_ACK_WAIT_SEC
    makes it silent (case 1 of the amendment)."""
    _no_sign_since(monkeypatch, 3600)
    _dir(tmp_path).mkdir(exist_ok=True)
    (_dir(tmp_path) / f"channel-{UID}.env").write_text("CONFIRMED=1\n")
    await lease.set_status(client, "idle")
    assert mm.custom_status()["emoji"] == "ear"
    monkeypatch.setattr(life, "_untaken", time.time() - 46)
    await lease.set_status(client, "renew")
    assert mm.custom_status()["emoji"] == "zzz" and mm.custom_status()["text"].startswith("silent · ")


async def test_a_silent_agent_never_claims_at_its_tick(mm, client, monkeypatch):
    """RT-6.6 step 2: silent, the agent is no candidate, even where a roster
    read before its 💤 arrived still shows it reachable."""
    me(mm)
    _no_sign_since(monkeypatch, 901)
    await lease.command(client, "tick")
    assert not holds()


async def test_a_listen_window_that_ran_out_is_idle_not_silent(mm, client, tmp_path, monkeypatch):
    """RT-6.6 step 1, RT-6.2 step 3: a window that ended without the Stop hook
    counts as 💤 idle, which is not reachable anyway; within it the window
    rule holds (the listener's reads are the signs)."""
    _no_sign_since(monkeypatch, 901)
    _dir(tmp_path).mkdir(exist_ok=True)
    (_dir(tmp_path) / f"presence-{UID}.env").write_text(f"STATE=listening\nLABEL={int(time.time()) + 600}\n")
    assert lease._silent(UID)
    (_dir(tmp_path) / f"presence-{UID}.env").write_text("STATE=listening\nLABEL=1\n")
    assert not lease._silent(UID) and lease._judged(UID) == (False, False)


async def test_a_server_restarted_during_a_turn_keeps_it(monkeypatch, tmp_path):
    """RT-6.6 step 1: a new server whose presence file says working (a
    reconnect during a turn) counts the turn as running, so a push it sends
    then is the turn's; the Stop hook ends it."""
    calls: list[str] = []
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    _dir(tmp_path).mkdir(exist_ok=True)
    (_dir(tmp_path) / f"presence-{UID}.env").write_text("STATE=working\nLABEL=proj\n")
    await _run_heartbeat(monkeypatch, calls, lambda c: "tick" in c, holding=[False])
    assert life._turn


async def test_a_silent_member_is_written_once_by_the_heartbeat(monkeypatch):
    """RT-6.6 step 1: between ticks the heartbeat writes the status when the
    agent turns silent (one write per flip), not at every wake."""
    calls: list[str] = []
    _no_sign_since(monkeypatch, 901)

    def until(c):
        if c.count("renew") == 1:
            life.shown(True)  # what the real set_status records
        return c.count("look") >= 2

    await _run_heartbeat(monkeypatch, calls, until, holding=[False])
    assert calls[:2] == ["tick", "renew"] and calls.count("renew") == 1


# --- the work channel's header (RT-6.6 step 7) ---------------------------------------

# the bus line since #541, the mock Mattermost has no custom emoji: the bus symbol stands in
BUS = "\U0001F68C Choirbus enabled Channel. Ask mode: direct, Delegation: none"


def _old_bus(name: str, at: str) -> str:
    """The bus part before 0.65.4: it named the holder and the time."""
    return (f"🚌 agent bus · 👑 @{name} since {at}\n"
            "plain post → \U0001F451 routes it · @agent → that agent · \U0001F64B = a question for you")


@pytest.fixture(autouse=True)
def fresh_process(monkeypatch):
    monkeypatch.setattr(lease, "_header_line", {})


# --- the link segment of the status text (RT-6.37) ---------------------------------------------

TAG = "abcdefghijklmnop"


def test_the_link_segment_sits_before_the_home_and_is_read_back() -> None:
    from choirbus import release, usage

    text = lease.status_text("working", "bus", ["ctx 62%", "5h 40%"], "home", version="v0.95.0", link=TAG)
    assert text == f"working · bus · ctx 62% · 5h 40% · v0.95.0 · ⇄{TAG} · ~home"
    assert lease.link_of(text) == TAG and lease.home_of(text) == "home"
    assert usage.from_status(text)["ctx"] == 62 and release.from_status(text) == {"version": "0.95.0", "source": "unsigned"}
    assert lease.status_text("working", "bus", ["ctx 62%"], "home") == "working · bus · ctx 62% · ~home"
    assert lease.link_of("working · bus · ctx 62% · ~home") == ""
    assert lease.homed("working", "home", TAG) == f"working · ⇄{TAG} · ~home"
    assert lease.status_text("idle", "", [], "", link=TAG) == f"idle · ⇄{TAG}"  # no home: the link last


def test_the_link_and_a_long_home_are_never_cut() -> None:
    home = "h" * 64
    for args in (("working", "x" * 80, ["ctx 62%", "5h 40%", "7d 10%"], home, "v0.95.0"),
                 ("working", "bus", ["ctx 62%"], home, ""), ("w" * 90, "", [], home, ""),
                 ("working", "x" * 80, [], home, "v0.95.0")):
        text = lease.status_text(*args, link=TAG)
        assert len(text) <= lease.STATUS_MAX
        assert text.endswith(f" · ⇄{TAG} · ~{home}"), text
        assert lease.link_of(text) == TAG and lease.home_of(text) == home


def test_a_holders_receipt_marker_is_never_cut_by_the_link() -> None:
    """RT-6.6 step 10, RT-6.37: the link segment makes the status longer; the cut takes
    the label and the segments, never a holder's receipt marker, the link or the home."""
    head = f"coordinator · working · {lease.RECEIPT_MARK}"
    for n in range(0, 65):
        home = "h" * n if n else ""
        for label in ("", "bus", "x" * 70):
            for link in ("", TAG):
                text = lease.status_text(head, label, ["ctx 62%", "5h 40%"], home, "v0.97.0", link=link)
                assert len(text) <= lease.STATUS_MAX, text
                assert lease.RECEIPT_MARK in text.split(" · "), text
                assert lease.link_of(text) == link, text
                if home:
                    assert lease.home_of(text) == home, text


def test_the_cut_leaves_no_separator_before_the_link() -> None:
    """A cut right after a "·" must not leave `… · · ⇄<tag>`, which hid the link."""
    for n in range(1, 100):
        text = lease.homed("a · " * 30, "h" * (n % 65), link=TAG)
        assert " · · " not in text and lease.link_of(text) == TAG, text


def test_link_of_takes_the_last_tag_before_the_home() -> None:
    other = "z" * 16
    assert lease.link_of(f"a · ⇄{other} · b · ⇄{TAG} · ~home") == TAG
    assert lease.link_of(f"label ⇄{other} · ⇄{TAG} · ~home") == TAG
    assert lease.link_of(f"working · ⇄{other} · bus · ~home") == ""  # a tag in a label is no link


def test_link_of_reads_only_a_well_formed_segment() -> None:
    assert lease.link_of(f"working · ⇄{TAG}") == TAG
    for bad in ("", "working", "working · ⇄short", f"working · ⇄{TAG.upper()}", f"working · ⇄{TAG}x",
                f"working · x⇄{TAG}", f"working ⇄{TAG}"):
        assert lease.link_of(bad) == ""
    assert lease.home_of(f"working · ⇄{TAG} · ~home") == "home"
    assert lease.home_of(f"working · ⇄{TAG}") is None  # a link is no home


# --- a waiting take shows; the crown log (#64) -----------------------------------------

def _status_text(mm, uid: str, text: str) -> None:
    """Another agent's status text, as its server would write it."""
    for u in mm.users:
        if u["id"] == uid:
            status = json.loads(u["props"]["customStatus"])
            u["props"]["customStatus"] = json.dumps(status | {"text": text})


def _crown_log(_tmp_path=None) -> list[dict]:
    """The crown log of this run's state directory (RT-6.6 step 11)."""
    f = crownlog.log_path()
    return [json.loads(ln) for ln in f.read_text().splitlines()] if f and f.exists() else []


async def test_no_label_can_write_the_mark(mm, client):
    """RT-6.6 step 4 (#64): only the server writes a waiting take; a presence label with
    the words (the hook API, a directory's name) loses them."""
    me(mm)
    for label in ("take pending until 23:59:59Z", "Take  Pending", "take-pending",
                  "taketake pending pending until 23:59:59Z"):     # review of #76: no cleaning
        await lease.set_status(client, "working", label)
        text = mm.custom_status()["text"]
        assert "pending" not in text.lower(), label
        assert text.startswith("working · ")


def test_a_crown_that_ends_without_a_rule_is_logged_as_lapsed(tmp_path, monkeypatch):
    """RT-6.6 step 11: the heartbeat's lapse gets a line only when no rule wrote one."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    crownlog.reset()
    crownlog.lapsed()                                         # held nothing: no line
    crownlog.note("gained", "nats")
    crownlog.lapsed()
    crownlog.lapsed()                                         # once per hold
    crownlog.note("gained", "nats")
    crownlog.note("lost", "release")
    crownlog.lapsed()                                         # the rule wrote its line
    assert [(ln["event"], ln["way"], ln.get("by")) for ln in _crown_log(tmp_path)] == [
        ("gained", "nats", None), ("lost", "lapsed", None),
        ("gained", "nats", None), ("lost", "release", None)]


def test_the_crown_log_keeps_its_bound(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(crownlog, "LOG_LINES", 10)
    monkeypatch.setattr(crownlog, "LOG_KEEP", 4)
    for _ in range(11):
        crownlog.note("gained", "nats")
    assert len(_crown_log(tmp_path)) == 4
    crownlog.note("lost", "no-such-way")                      # refused, never raised
    assert len(_crown_log(tmp_path)) == 4


async def test_the_heartbeat_logs_a_crown_that_lapsed(monkeypatch, tmp_path):
    """RT-6.6 step 11: the heartbeat sees the crown end with no rule's line: `lapsed`."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    crownlog.reset()
    crownlog.note("gained", "nats")
    calls: list[str] = []
    holding = [True]

    def until(c):
        if c.count("renew") >= 2:
            holding[0] = False
        return c.count("renew") >= 4

    await _run_heartbeat(monkeypatch, calls, until, holding=holding)
    assert [(ln["event"], ln["way"]) for ln in _crown_log(tmp_path)] == [
        ("gained", "nats"), ("lost", "lapsed")]


async def test_a_take_that_waits_is_checked_before_its_mark_runs_out(monkeypatch):
    """RT-6.6 step 4 (#64): a take that comes between ticks brings the next one forward,
    and while it waits the heartbeat checks it every PENDING_POLL_SEC, which renews its
    mark (TAKE_MARK_SEC, two checks) before it runs out."""
    assert lease.TAKE_MARK_SEC >= 2 * lease.PENDING_POLL_SEC
    calls: list[str] = []
    pending = [False]
    monkeypatch.setattr(lease, "take_pending", lambda uid: pending[0])
    monkeypatch.setattr(lease, "PENDING_POLL_SEC", 0.05)

    def until(c):
        if c.count("tick") == 1:
            pending[0] = True                                 # the take, after the first tick
        return c.count("tick") >= 3

    await _run_heartbeat(monkeypatch, calls, until, holding=[False])
    assert calls.count("tick") >= 3                           # not one tick per heartbeat_sec()


# --- what no row pinned before #1892 ---------------------------------------------------

async def test_an_idle_channel_session_says_the_bus_wakes_it(mm, client, tmp_path, monkeypatch):
    """RT-6.12: idle in a confirmed channel stays reachable and says so in its words."""
    f = channel.confirmed_file(UID)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("CODE=x\n")
    await lease.set_status(client, "idle")
    assert "the bus wakes me" in mm.custom_status()["text"]


async def test_offline_drops_the_bot_coord_mirror(mm, client, tmp_path, monkeypatch):
    """RT-6.2 step 9: offline removes the mirror a hook from before piece 14c-1 still reads."""
    bot = _dir(tmp_path) / f"coord-{'b' * 26}.env"
    bot.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(lease, "_bot_coord", lambda user_id: bot)
    session_file.write_mirror(bot, "CROWN_UNTIL=1\n")
    assert bot.is_file()
    await lease.set_status(client, "offline")
    assert not bot.exists()


async def test_a_render_writes_nothing_to_the_bridge_when_not_mirrored(mm, client, monkeypatch):
    """ADR-032, #831: _render calls _set_status past _beats; a home whose status is not
    mirrored gets no bridge write."""
    monkeypatch.setattr(lease, "status_mirrored", lambda name: False)
    await lease._render(client)
    assert lease._shown is None


async def test_a_home_that_cannot_be_resolved_still_shows_the_status(mm, client, monkeypatch):
    """ADR-002, #258: home_id raises as the client does; the lease alone then, nothing surfaces."""
    async def boom(client):
        raise RuntimeError("down")
    monkeypatch.setattr(lease, "home_id", boom)
    await lease.set_status(client, "working")
    assert mm.custom_status()["text"].startswith("working")


async def test_a_shown_status_writes_the_usage_bands(mm, client, monkeypatch):
    """The status text carries the current numbers: showing it writes the bands (usage.shown)."""
    calls: list[int] = []
    monkeypatch.setattr(usage, "shown", lambda: calls.append(1))
    await lease.set_status(client, "working")
    assert calls == [1]


async def test_a_waiting_take_marks_the_status_text(mm, client, tmp_path, monkeypatch):
    """RT-6.6 step 4 (#64): a pending take shows in the status text, not only in the file."""
    _coord_file(tmp_path, monkeypatch, PENDING=1)
    await lease.set_status(client, "working")
    assert "take pending until" in mm.custom_status()["text"]
