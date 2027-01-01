"""Shared test setup."""

import os
from collections.abc import Iterator

import pytest

from choirbus import config

# Every variable from_env() reads. Tests must not inherit these from the shell:
# under a host-managed session the real ones are present, which silently changed
# what from_env() returned and made assertions pass or fail by accident.
_BUS_ENV = (
    "MM_CHAT_URL",
    "MATTERMOST_URL",
    "MM_REGISTER_URL",
    "MM_REG_SECRET",
    "MM_BOT_TOKEN",
    "MATTERMOST_TOKEN",
    "MM_REG_BOT_NAME",
    "MM_BOT_USERNAME",
    "MM_AGENT_PREFIX",
    "MM_BOT_USER_ID",
    "MM_BOT_ATTESTATION",
    "MM_REGISTRAR_KEYS",
    # The trusted humans: gate.active reads them (RT-6.16, ADR-016).
    "MM_TRUSTED_HUMANS",
    "MM_TRUSTED_HUMAN_USER_IDS",
    "MM_OWNER",
    "MM_OWNER_USER_ID",
    "MM_PROPS_PREFIX",
    "MM_TEAM",
    "MM_TEAM_ID",
    "MM_CHANNEL",
    "MM_CHANNEL_ID",
    "MM_PROJECT_CHANNEL",
    "MM_PROJECT_CHANNEL_ID",
    "MM_BUS_ENDPOINT",
    "MM_BUS_MCP_ENDPOINT",
    "MM_BUS_KEY",
    "MM_BUS_UNAVAILABLE",
    "MM_WORKSPACE",
    "MM_LOGIN_ISSUER",
    "MM_LOGIN_CLIENT_ID",
    "MM_LOGIN_NKEY",
    "MM_NATS_HOMES",
    "MM_NATS_URL",
    "MM_NATS_CA_FILE",
    "MM_NATS_MEMORY",
    "CORRAL_SANDBOX",
    "CORRAL_AGENT",
)
# And every name of every renamed setting, new and old (docs/env-names.md): a
# host-managed shell carries the real ones under either name.
_BUS_ENV += tuple(n for new in config.RENAMED for n in config.spellings(new) if n not in _BUS_ENV)
# Run inside a corral sandbox, the tests would inherit its markers before any
# fixture runs, when the server module reads them at import: it would refuse
# self-registration (RT-6.18). CI has none; locally they go, too.
for _name in ("CORRAL_SANDBOX", "MM_BUS_MCP_ENDPOINT", "MM_BUS_ENDPOINT", "MM_BUS_KEY",
              "CB_BUS_MCP_ENDPOINT", "CB_BUS_ENDPOINT", "CB_BUS_KEY"):
    os.environ.pop(_name, None)


# The harness session ids the server's session tie reads (session_file.session_tie,
# #477): a test run inside a Claude Code, OpenCode or pi session inherits the real
# one, and the server it starts then serves that session and refuses the test's
# header-less calls (#491). None of them may reach a test; a test that needs one
# sets it itself.
_HARNESS_SESSION_ENV = ("CLAUDE_CODE_SESSION_ID", "OPENCODE_SESSION_ID", "PI_SESSION_ID")


@pytest.fixture(autouse=True)
def _reconnect_soon(request, monkeypatch):
    """The live rig's drops reconnect within 0.5 to 1 s, as before #1819, so their timeouts hold; the
    host's own fast phase waits 1 to 5 s (RT-6.36 step 2), which test_reconnect.py reads unpatched."""
    if request.module.__name__.endswith("test_reconnect"):
        return
    from choirbus import reconnect

    monkeypatch.setattr(reconnect, "FAST_WAIT_SEC", (0.5, 1.0))


@pytest.fixture(autouse=True)
def _no_harness_session(monkeypatch):
    """No test inherits the session id of the harness it runs in (#491)."""
    for name in _HARNESS_SESSION_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _card_reminder_given(monkeypatch):
    """The turn end's card reminder (RT-6.14 step 1) is process-wide and once: given by default,
    so no other test's last-post or sign-off carries it; test_card_current turns it on."""
    from choirbus import hellocard

    monkeypatch.setattr(hellocard, "_card_reminded", True)


@pytest.fixture(autouse=True)
def _no_stats_key(monkeypatch):
    """The counters' key (stats.set_user) is process-wide: empty per test, so none passes on a
    name another test left. A test that reads counters or the crown log sets it itself."""
    from choirbus import stats

    monkeypatch.setattr(stats, "_uid", "")


@pytest.fixture(autouse=True)
def _own_owner_forgotten(monkeypatch):
    """The agent's own owner as read for one test (owners._mine, kept for minutes) must not judge the agents of the
    next: the listener tests in tests/hooks took a peer for a foreign agent after a test over NATS in one process."""
    from choirbus import owners

    monkeypatch.setattr(owners, "_mine", None)


@pytest.fixture(autouse=True)
def _no_thread_kept(monkeypatch):
    """The threads read (threadread._reads, kept for a minute) and the places for reads are process-wide: a test
    starts with none kept and every place free."""
    import asyncio

    from choirbus import threadread

    monkeypatch.setattr(threadread, "_reads", {})
    monkeypatch.setattr(threadread, "_places", asyncio.Semaphore(threadread.MAX_READS))


@pytest.fixture(autouse=True)
def _forget_the_no_bot_decision():
    """A test that decides its session runs without a bot (`identity.settle`) must not make the
    next one bot-less: the decision is process-wide state."""
    yield
    from choirbus import identity

    identity.reset()


@pytest.fixture(autouse=True)
def _session_not_left():
    """A test that ends its session (`session_end`) must not take the next one off the bus: the
    left mark is process-wide state (RT-6.59), as is which own post this process made (RT-6.2 step 3)."""
    from choirbus import lease, ownpost

    lease.set_left(False)
    ownpost.returned()
    yield
    lease.set_left(False)


@pytest.fixture(autouse=True)
def _isolate_bus_env(monkeypatch, tmp_path, request):
    """Start every test from a clean bus environment and a private state dir."""
    for name in _BUS_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # And a HOME of its own: a test that hands a store an environment without XDG_STATE_HOME
    # (or reads ~ itself) must never reach the real home, which every session of this host
    # shares (#356: twice a keystore test or check wrote the real login store).
    # Beside the test's own directory, not in it: a workspace above the home is too broad
    # (session_file.too_broad), and tests use tmp_path as their workspace.
    home = tmp_path.parent / f"{tmp_path.name}.home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    # Each test sees the "can go" warning of an old name afresh.
    monkeypatch.setattr(config, "_warned", set())
    # Only the host process of a keyless session sets it (RT-6.18).
    from choirbus import session_file

    # The kept state's key and its lock (RT-6.2 step 9) are per process: none per test.
    monkeypatch.setattr(session_file, "_nats_name", None)
    monkeypatch.setattr(session_file, "_key_fds", {})
    monkeypatch.setattr(session_file, "_refused", "")
    monkeypatch.setattr(session_file, "_tie_fd", None)
    monkeypatch.setattr(session_file, "_tie_refused", "")
    monkeypatch.setattr(session_file, "_claims", set())
    monkeypatch.setattr(session_file, "_stranded", [])
    monkeypatch.setattr(session_file, "_mirrors", {})
    monkeypatch.setattr(session_file, "_key_listener", None)
    # RT-6.6 step 5: the thread records, failed reads and roster of another test.
    from choirbus import gate as _gate

    monkeypatch.setattr(_gate, "_roots", {})
    monkeypatch.setattr(_gate, "_failed", {})
    monkeypatch.setattr(_gate, "_reach", None)
    # The login's store (keystore.default(), #154): a file in the test's own
    # directory, never the real keychain; test_keystore resets it to test the choice.
    from choirbus import keystore as _keystore

    monkeypatch.setattr(_keystore, "_chosen", _keystore.HostFile(tmp_path / "login-store"))
    monkeypatch.setattr(_keystore, "_chosen_info", None)
    monkeypatch.setattr(_keystore, "_file_warned", False)
    # The old login's removal (#356) at a store's choice: never in a test, which could reach the
    # real keychain's items of the old service; test_state_names calls the real one with fakes.
    monkeypatch.setattr(_keystore, "remove_old_login", lambda *a, **k: True)
    # The served settings of this start (RT-6.48): none, the gate open, in every test.
    from choirbus import hostsettings as _hostsettings

    # The fingerprint's TXT lookup and the host's join directory (ADR-028): no test reaches
    # the real DNS or the real ~/.config/choirbus; a test that needs them hands in its own.
    from choirbus import dnsfp as _dnsfp
    from choirbus import joinfile as _joinfile

    def _no_dns(name: str, timeout: float) -> list[bytes]:
        raise _dnsfp.LookupFailed("no DNS in tests")

    monkeypatch.setattr(_dnsfp, "_resolve", _no_dns)
    monkeypatch.setattr(_joinfile, "_home", lambda: str(home))
    # This start's join (RT-6.51): none, in every test.
    from choirbus import hostjoin as _hostjoin

    monkeypatch.setattr(_hostjoin, "_state", _hostjoin.State())

    monkeypatch.setattr(_hostsettings, "_state", _hostsettings.State())
    monkeypatch.setattr(_hostsettings, "LOOKUP_PAUSES", (0.0, 0.0))  # no waiting between tries
    monkeypatch.setattr(_hostsettings, "FETCH_PAUSES", (0.0, 0.0))
    # What failed at this start (#825): none, and its file lies in the test's own state dir.
    from choirbus import startstage as _startstage

    monkeypatch.setattr(_startstage, "_entries", {})
    monkeypatch.setattr(_startstage, "_notes", [])  # a stop noted by an earlier test is not this one's
    # The NATS link tag a started port registers for the status (RT-6.37).
    from choirbus import lease as _lease

    # The home over NATS and its NATS side that compose registers (RT-6.38).
    monkeypatch.setattr(_lease, "_nats_home", "")
    monkeypatch.setattr(_lease, "_nats_source", None)
    monkeypatch.setattr(_lease, "_nats_why", "")
    monkeypatch.setattr(_lease, "_nats_warned", set())
    monkeypatch.setattr(_lease, "_nats_yielded", False)
    monkeypatch.setattr(_lease, "_nats_mine_at", 0.0)  # the bound of an unknown view (#539)
    monkeypatch.setattr(_lease, "_nats_mine_mono", 0.0)
    monkeypatch.setattr(_lease, "_nats_other_seen", False)
    from choirbus import crownlog as _crownlog

    monkeypatch.setattr(_crownlog, "_explained", True)  # no crown held in the log at a test's start
    # ADR-007 amendment 2 points 2 and 3 (#539): the moves this server saw and has to tell.
    from choirbus import crownmove as _crownmove

    for _name in ("_seen", "_came_from", "_went_to", "_held_at"):
        monkeypatch.setattr(_crownmove, _name, None)
    monkeypatch.setattr(_crownmove, "_left", False)
    monkeypatch.setattr(_crownmove, "sink", lambda text, fields: None)
    monkeypatch.setattr(_lease, "_to_tell", [])
    # The crown's handover over NATS (RT-6.38 step 12): the named agent, the step-asides done.
    monkeypatch.setattr(_lease, "_handover_to", None)
    monkeypatch.setattr(_lease, "_stepped_aside", set())
    # No crown in `ad-hoc` (RT-6.62 step 6): the withdrawal and the holder's HANDOVER to nobody, once each.
    monkeypatch.setattr(_lease, "_adhoc_withdrawn", False)
    monkeypatch.setattr(_lease, "_adhoc_handed", False)
    monkeypatch.setattr(_lease, "_adhoc_lost", False)
    monkeypatch.setattr(_lease, "_pattern_seen", None)  # RT-6.62: the pattern the last tick acted on
    monkeypatch.setattr(_lease, "_pattern_told", None)
    monkeypatch.setattr(_lease, "_pattern_waited", False)
    from choirbus import opencall as _opencall

    _opencall.reset()
    # Plan B piece 9: the status the presence states, and the warning about piece 2.
    monkeypatch.setattr(_lease, "_shown", None)
    # The status is shown by the bridge in every home (ADR-032, #831): the chat fake of the test
    # shows what the presence states, as the bridge would.
    import fakes
    monkeypatch.setattr(fakes, "ACTIVE", None)
    real_mirrored = _lease.status_mirrored
    fakes.REAL_MIRRORED = real_mirrored

    def mirrored(name):
        # With a NATS side the real rule; a test with only the chat fake has the fake show it.
        return real_mirrored(name) if _lease._nats_source is not None else fakes.ACTIVE is not None

    monkeypatch.setattr(_lease, "status_mirrored", mirrored)
    # The roster is NATS's alone (#1548): a test with only the chat fake and no NATS home has its
    # home's roster from the fake's members, as the bridge shows their presence.
    monkeypatch.setattr(_lease, "_rows", fakes.rows_without_nats_home(_lease._rows, needs_active=True))
    real_show = _lease._show_by_bridge

    def show(shown):
        real_show(shown)
        if fakes.ACTIVE is not None:
            fakes.ACTIVE._shown_by_the_bridge(shown)

    monkeypatch.setattr(_lease, "_show_by_bridge", show)

    # The header line goes to the bridge in every home, which writes it (RT-6.6 step 7): a test
    # with no NATS side of its own has the chat fake take it.
    real_over, real_to = _lease._over_bridge, _lease._to_bridge

    def over_bridge(client):
        return real_over(client) if _lease._nats_source is not None else fakes.ACTIVE is not None

    async def to_bridge(home: str, line: str) -> bool:
        if _lease._nats_source is not None or fakes.ACTIVE is None:
            return await real_to(home, line)
        fakes.ACTIVE.header = line
        return True

    monkeypatch.setattr(_lease, "_over_bridge", over_bridge)
    monkeypatch.setattr(_lease, "_to_bridge", to_bridge)
    from choirbus import debug, lease, life, mandate, owners, receipt, usage

    debug.reset()  # the debug record read and the events seen (RT-6.31)
    usage.reset()  # the last usage report of the session (ADR-008)
    life.reset()  # the agent's last sign (ADR-007 amendment step 1)
    # ADR-007 phase E: the receipts owed.
    receipt.reset()
    monkeypatch.setattr(receipt, "pushes", lambda: False)
    owners._noted.clear()
    owners.reset()  # the last owners read, held for OWNER_GRACE_SEC (RT-6.16)
    # The bus line each home's header was last checked for (RT-6.6 step 7), and
    # what the ask-mode reader keeps per process (RT-6.25).
    monkeypatch.setattr(lease, "_header_line", {})
    # the old bridge's refusal, logged once (#541)
    monkeypatch.setattr(lease, "_old_bridge_logged", False)
    monkeypatch.setattr(lease, "_bridge_took", {})
    monkeypatch.delenv("CB_SETTINGS_URL", raising=False)
    # The home crown_held compares CROWN_HOME with (ADR-002, #258).
    monkeypatch.setattr(lease, "_home", [""])
    # What the mandate reader keeps per process (RT-6.26).
    for kept in (mandate._reads, mandate._fetched, mandate._judged, mandate._noted, mandate._crowns,
                mandate._bridge, mandate._person_kept, mandate._person_evicted):
        kept.clear()
    # The version segment of the status text (RT-6.30) only where a test asks
    # for it (test_release.py): the others compare whole status texts.
    from choirbus import release

    if "release_segment" not in request.keywords:
        monkeypatch.setattr(release, "segment", lambda: "")
    # What wire_nats hands this process (RT-6.43): the NATS publishers, the STATS lines kept.
    from choirbus import asks as _asks, stats as _stats

    monkeypatch.setattr(_stats, "nats_publish", None)
    monkeypatch.setattr(_stats, "_unpublished", [])
    monkeypatch.setattr(_stats, "_final", None)
    monkeypatch.setattr(_asks, "on_change", None)
    # The theft warnings a teller queued (RT-6.34): per process, so per test.
    from choirbus import login_notice as _login_notice

    _login_notice.theft_reset()
    # The running login and the phase of the NATS bus's start (RT-6.34 steps 9-11, #527 row 9):
    # a test's waiting grant must not refuse the next test's posts.
    from choirbus import login as _login, server as _server

    monkeypatch.setattr(_login, "_current", None)
    monkeypatch.setattr(_login, "_task", None)
    monkeypatch.setattr(_server, "_nats_phase", "")
    monkeypatch.setattr(_server, "_stale_trusted", {})  # by post id, and tests share their ids
    monkeypatch.setattr(_server, "_bus_since", None)  # the card's `since` (#367): per process
    yield
    # monkeypatch restores the real environment itself; session_start also writes
    # into os.environ, so make sure nothing leaks into the next test.
    for name in _BUS_ENV:
        os.environ.pop(name, None)


# The real nats-server rig of test_natsbus.py, for the tests of the NATS adapter too
# (test_nats_port.py); skipped without CB_TEST_NATS=1.
from test_natsbus import rig  # noqa: E402, F401


@pytest.fixture(autouse=True)
def _fake_clients_have_a_nats_name(monkeypatch):
    """TEMPORARY (stage 4, ADR-032): a session's key is its NATS name, so a FakeChat that stands
    in for a session needs one. Stage 3's NATS fakes (nats_fakes.py) replace this shim."""
    from choirbus import identity
    from fakes import FakeChat

    real = identity.nats_name

    def nats_name(client):
        got = real(client)
        if got:
            return got
        if isinstance(client, FakeChat):
            if hasattr(client, "nats_name_for_tests"):  # a test sets "" for a session with no name yet
                return client.nats_name_for_tests
            return client.me.id
        return ""

    monkeypatch.setattr(identity, "nats_name", nats_name)

    real_self_name, real_self_me = identity.self_name, identity.self_me

    async def self_name(client):
        if isinstance(client, FakeChat):  # the fake's username stands for the bridge's bot of the name
            return client.me.username
        return await real_self_name(client)

    async def self_me(client):
        if isinstance(client, FakeChat):
            return type(client.me)(id=client.me.id, username=client.me.username, raw=client.me.raw)
        return await real_self_me(client)

    monkeypatch.setattr(identity, "self_name", self_name)
    monkeypatch.setattr(identity, "self_me", self_me)


# The issuer and client the tests' memory of the owner's keys belongs to (#1330).
TEST_INSTALLATION = ("https://kc.example.test/realms/bus", "agent-bus")


@pytest.fixture(autouse=True)
def _signed_approvals_forgotten() -> Iterator[None]:
    """The signed approvals records and the bound home of one test never reach the next (RT-6.52 step 12)."""
    from choirbus import approvallevel, foreignrecord, pattern, reviewhost, roleholder

    approvallevel.reset()
    foreignrecord.reset()
    pattern.reset()  # the pattern records, the bound attestation and the start's wait (ADR-026 point 3)
    roleholder.reset()  # the wishes, role records and the holder's tenure (RT-6.70)
    reviewhost.reset()  # the reviewer's role held in memory (RT-6.70 step 6)
    yield
    approvallevel.reset()
    foreignrecord.reset()
    pattern.reset()
    roleholder.reset()
    reviewhost.reset()


@pytest.fixture(autouse=True)
def _owner_keys_forgotten() -> Iterator[None]:
    """The key list records and the bound owner of one test never reach the next (RT-6.55)."""
    from choirbus import everpinned, ownerkeys

    ownerkeys.reset()  # everpinned's too
    everpinned.bind(everpinned._no_word)
    ownerkeys.bind(ownerkeys._no_owner, ownerkeys._no_owner)
    # one installation for every test (#1330): the memory is named after it; a test of two binds its own
    ownerkeys.bind_installation(lambda: TEST_INSTALLATION)
    yield
    ownerkeys.reset()
    ownerkeys.bind(ownerkeys._no_owner, ownerkeys._no_owner)
    ownerkeys.bind_installation(ownerkeys._from_login)
