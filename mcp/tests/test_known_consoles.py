"""The notice beside a login when this computer knows passkeys from another console (#1400, RT-6.34
step 13): `knownconsoles` and where its text shows. Display only: none of it says what counts."""
from __future__ import annotations

import io
import os
import time
from pathlib import Path

import httpx
import pytest
from test_login import Note, Script, mk
from test_ownerkeys import _entry, _rec, _see, _state_now, make_host
from test_pinning import NOW, ORIGIN, OWN, OWNER

from choirbus import codeflow, hookapi, keystore, jointool, knownconsoles, login, login_notice, ownerkeys, server

HERE = "https://console-b.example.test"
NOTE = (f"Note: this computer already knows passkeys from console {ORIGIN}. This login is for console {HERE}. "
        f"Approve only if you want to add {HERE}.")


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(knownconsoles, "console", lambda: HERE)
    return make_host(tmp_path, monkeypatch)


def _remembered(origin: str = ORIGIN, name: str = "owner_keys_other", iat: int = NOW) -> None:
    """Another installation's memory of an owner's key, for the console at `origin`."""
    entry = ownerkeys.first_use(ownerkeys.parse_record(_rec(_entry(OWN), iat=iat), NOW + 60), NOW)
    ownerkeys.save_memory({OWNER: {**entry, "origin": origin}}, name=name)


@pytest.mark.parametrize(("url", "shown"), [
    ("https://Console.Example.org", "https://console.example.org"),
    ("https://console.example.org:443/join?owner=a", "https://console.example.org"),
    ("https://console.example.org:8443/x", "https://console.example.org:8443"),
    ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
    ("http://[::1]:8080", "http://[::1]:8080"),
    ("http://console.example.org", ""),
    ("https://user:pw@console.example.org", ""),
    ("https://console.example.org\u202e", ""),
    ("https://consol\u00e9.example.org", ""),
    ("https://a b.example.org", ""),
    ("https://console.example.org\\@evil.test", ""),
    ("https://" + "a" * 60 + ".example.org", ""),
    ("https://console.example.org:99999", ""),
    ("javascript:alert(1)", ""),
    ("", ""),
])
def test_only_a_valid_short_address_is_shown(url: str, shown: str) -> None:
    assert knownconsoles.address(url) == shown


def test_another_console_gets_the_notice_and_the_same_console_none(host: Path) -> None:
    assert knownconsoles.notice(HERE) == ""  # nothing remembered
    _remembered()
    assert knownconsoles.notice(HERE) == NOTE
    assert "your" not in NOTE  # whose keys they are is not known before the login
    # the same console under another issuer or client: its memory names this address
    assert knownconsoles.notice(ORIGIN) == ""
    _remembered(HERE, name="owner_keys_here")
    assert knownconsoles.notice(HERE) == ""


def test_a_console_with_an_approved_login_is_never_warned_for(host: Path) -> None:
    """A console whose passkeys name another address than the join URL (CB_AUTH_CONSOLE_ORIGIN an
    alias) warns at most until the first approval."""
    _remembered()
    knownconsoles.remember(HERE + "/join")
    assert knownconsoles.notice(HERE) == ""
    assert not ownerkeys.is_memory(knownconsoles.SEEN)  # an older host never reads it as a memory
    for i in range(knownconsoles.SEEN_MAX):
        knownconsoles.remember(f"https://c{i}.example.test")
    assert len(knownconsoles._seen() or []) == knownconsoles.SEEN_MAX


@pytest.mark.parametrize("origin", ["https://console.example.org/path", "https://evil.test?x", "not an address"])
def test_an_origin_that_is_no_address_is_another_console(host: Path, origin: str) -> None:
    _remembered(origin)
    text = knownconsoles.notice(HERE)
    assert text.startswith("Note: this computer already knows passkeys from another console. ")
    assert origin not in text


def test_the_newest_record_names_the_console(host: Path) -> None:
    _remembered("https://old.example.test", name="owner_keys_old", iat=NOW - 100)
    _remembered(name="owner_keys_new")
    assert f"from console {ORIGIN}." in knownconsoles.notice(HERE)


@pytest.mark.parametrize("broken", ["junk", "fifo", "open", "link"])
def test_a_store_that_cannot_be_read_gives_no_notice(host: Path, broken: str) -> None:
    _remembered()
    memory = host / "owner_keys_other"
    if broken == "junk":
        memory.write_text("{")
    elif broken == "open":
        memory.chmod(0o666)
    else:
        memory.unlink()
        os.mkfifo(memory, 0o600) if broken == "fifo" else memory.symlink_to(host / "nowhere")
    assert knownconsoles.notice(HERE) == ""


@pytest.mark.parametrize("broken", ["junk", "object", "fifo"])
def test_a_list_of_logins_that_cannot_be_read_gives_no_notice(host: Path, broken: str) -> None:
    """The notice may be missing, never come back for a console already logged in through."""
    _remembered()
    seen = host / knownconsoles.SEEN
    if broken == "fifo":
        os.mkfifo(seen, 0o600)
    else:
        seen.write_text("{" if broken == "junk" else "{}")
        seen.chmod(0o600)
    assert knownconsoles.notice(HERE) == ""


async def test_a_store_that_does_not_answer_never_delays_a_login(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(knownconsoles, "WAIT_SEC", 0.05)
    monkeypatch.setattr(knownconsoles, "notice", lambda console: time.sleep(0.5) or "late")
    monkeypatch.setattr(knownconsoles, "remember", lambda console: time.sleep(0.5))
    started = time.monotonic()
    assert await knownconsoles.read() == ""
    await knownconsoles.approved()
    assert time.monotonic() - started < 0.4


class _Watch(login_notice.Shown):
    """The machine notice, keeping what the login shows while the grant waits."""

    def __init__(self) -> None:
        self.err = io.StringIO()
        super().__init__(err=self.err)
        self.lg: login.Login | None = None
        self.seen: dict[str, object] = {}

    async def waiting(self, grant: login.DeviceGrant) -> None:
        await super().waiting(grant)
        assert self.lg is not None
        state = self.lg.state()
        self.seen = {"info": login.describe(state), "line": hookapi._line_text(*self.lg.pending_line() or ("", "", 0),
                                                                              self.lg.elsewhere()),
                     "prompt": hookapi._code_line(state)}


async def test_the_waiting_approval_shows_the_notice_and_the_next_one_none(host: Path) -> None:
    _remembered()
    watch, script = _Watch(), Script()
    lg = mk(transport=httpx.MockTransport(script), notifier=watch)
    watch.lg = lg
    await lg.access_token()
    assert watch.err.getvalue().rstrip().endswith(NOTE)
    info = watch.seen["info"]
    assert isinstance(info, dict) and info["notice"] == NOTE and info["code"]
    for key in ("line", "prompt"):
        assert str(watch.seen[key]).endswith(NOTE)
    assert knownconsoles._seen() == [HERE]  # approved through it: not warned for again
    assert await knownconsoles.read() == ""


async def test_a_token_from_the_stored_refresh_token_remembers_no_console(
        host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second console of the same issuer and client gets its token without an approval: the next
    approval there still says it."""
    at = [ORIGIN]
    monkeypatch.setattr(knownconsoles, "console", lambda: at[0])
    _remembered()
    store, script, note = keystore.Ephemeral(), Script(), Note()
    await mk(store, transport=httpx.MockTransport(script), notifier=note).access_token()
    at[0] = HERE
    await mk(store, transport=httpx.MockTransport(script), notifier=note).access_token()
    assert note.events.count("waiting") == 1 and script.refreshed and knownconsoles._seen() == [ORIGIN]
    script.invalid_grant = True
    await mk(store, transport=httpx.MockTransport(script), notifier=note).access_token()
    assert note.events.count("waiting") == 2 and note.grants[-1].notice == NOTE
    assert knownconsoles._seen() == [ORIGIN, HERE]


LONG = "https://" + "a" * 50 + ".example.test"


def test_an_address_too_long_to_show_is_named_without_it(host: Path) -> None:
    _remembered(LONG)
    text = knownconsoles.notice(HERE)
    assert text.startswith("Note: this computer already knows passkeys from another console. ") and LONG not in text
    assert knownconsoles.notice(LONG) == ""  # compared whole: the same console
    _remembered()
    other = LONG.replace("aaa", "bbb", 1)
    assert knownconsoles.notice(other).endswith(
        f"from console {ORIGIN}. This login is for a different console. Approve only if you want to add it.")
    knownconsoles.remember(other)
    assert knownconsoles.notice(other) == ""


async def test_the_model_gets_the_notice_only_with_the_link_and_code(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    snap = login.LoginState("waiting", by="link", left=60, link="https://kc.test/device", code="ABCD-EFGH",
                            elsewhere=NOTE)

    class Running:
        def state(self) -> login.LoginState:
            return snap

    monkeypatch.setattr(login, "current", lambda: Running())
    monkeypatch.setattr(server.hostjoin, "keeps_code_out", lambda name: True)
    assert "notice" not in server.login_info(for_model=True)
    assert server.login_info()["notice"] == NOTE
    # a second session that waits for another one's approval: no link, no code, no notice
    assert "notice" not in login.describe(login.LoginState("waiting", by="other", left=60))


def test_the_dialog_says_it_first() -> None:
    flow = codeflow.Flow(authorize="https://kc.example.test/auth", client_id="agent-bus")
    assert jointool._message(flow, NOTE).startswith(NOTE + " Sign in to the agent bus")
    assert jointool._message(flow).startswith("Sign in to the agent bus")


def test_bus_info_names_the_other_console_after_the_login(host: Path) -> None:
    _see(_rec(_entry(OWN), origin=HERE, rp="console-b.example.test"))
    _state_now()
    assert "other_consoles" not in ownerkeys.info(NOW + 120)
    _remembered()
    _remembered("not an address", name="owner_keys_odd", iat=NOW - 100)
    assert ownerkeys.info(NOW + 120)["other_consoles"] == [ORIGIN, "another console"]


def test_bus_info_leaves_out_the_address_this_login_record_names(host: Path) -> None:
    """An alias: the record of this session's console names another address than the join URL."""
    _see(_rec(_entry(OWN)))
    _state_now()
    assert "other_consoles" not in ownerkeys.info(NOW + 120)
