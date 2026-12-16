"""The host's pins and the gate around them (RT-6.52, ADR-024 points 1 and 2): `trust.json` and
its mark, fail closed, the pins as the only trusted people, unsigned approvals refused on a pinned
host, `bus_info` and the terminal's command. A host without either file runs as before."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

import pytest
from test_planb_piece4 import ALICE, HUMAN, _attest, _world

from choirbus import asks, channel, gate, joinfile, server, signedobj, trust, trustcmd
from choirbus.nats_port import NatsPort, person_id
from choirbus.natsbus import Attestation

pytestmark = pytest.mark.usefixtures("file_pins_only")  # the file's own reading, no key list record (RT-6.55)

NOW = 1_800_000_000


def _key(cred: str, label: str = "Laptop") -> dict[str, str]:
    return {"cred": signedobj.b64u(cred.encode()), "pub": signedobj.b64u(b"k" * 91), "alg": "ES256", "label": label}


def _pin(anchor: str = "u2", name: str = "bob", *, keys: list[dict[str, str]] | None = None, **kw: Any) -> dict[str, Any]:
    """The owner's pin as the file holds it; `owner=False` makes a pin of an invited person, as 0.122.0 wrote one."""
    return {"anchor": anchor, "name": name, "owner": True, "keys": keys if keys is not None else [_key("cred-" + anchor)],
            "classes": ["approach", "effect", "host"], "agents": [], "homes": [], "until": NOW + 86400 * 30,
            "confirmed": NOW, "invitation": "", **kw}


def _file(pins: list[dict[str, Any]], **kw: Any) -> bytes:
    return signedobj.canonical({"form": 1, "rp": "console.example.org", "origin": "https://console.example.org",
                                "removed": {}, "pins": pins} | kw)


@pytest.fixture()
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "choirbus"
    d.mkdir(mode=0o700)
    monkeypatch.setattr(joinfile, "directory", lambda: d)
    monkeypatch.setattr(trust, "_cache", None)
    monkeypatch.delenv("CORRAL_SANDBOX", raising=False)
    return d


def _write(folder: Path, body: bytes, *, mark: bool = True, mode: int = 0o600) -> Path:
    path = folder / trust.FILE
    path.write_bytes(body)
    path.chmod(mode)
    if mark:
        (folder / trust.MARK).write_text("pinned\n")
    return path


# --- the store -------------------------------------------------------------------------------

def test_a_host_without_the_file_or_the_mark_pins_nothing(folder: Path) -> None:
    st = trust.load()
    assert st == trust.UNPINNED and not trust.pinned() and trust.trusted() == {}
    assert trust.note() == "" and trust.info() == {"pinned": False, "warning": trust.UNPINNED_WARNING}


def test_the_pin_is_the_live_pin_of_the_file(folder: Path) -> None:
    _write(folder, _file([_pin("u2", "bob")]))
    st = trust.load()
    assert st.pinned and not st.problem and [p.anchor for p in st.pins] == ["u2"] and st.ignored == 0
    assert st.trusted(NOW) == {"u2": "bob"} and st.trusted(NOW + 86400 * 31) == {}  # a pin past its term trusts nobody (point 6)
    assert trust.pinned()
    shown = trust.info(NOW)
    assert shown["pins"][0]["ended"] is False and shown["pins"][0]["owner"] is True and shown["pins"][0]["keys"] == ["Laptop"]
    assert trust.info(NOW + 86400 * 31)["pins"][0]["ended"] is True and "ignored" not in shown
    assert "pub" not in json.dumps(shown) and "cred" not in json.dumps(shown)


def test_the_file_alone_pins_without_the_mark(folder: Path) -> None:
    _write(folder, _file([_pin()]), mark=False)
    assert trust.pinned() and trust.load().trusted(NOW) == {"u2": "bob"}


def test_the_mark_alone_leaves_nobody_trusted_never_back_to_names(folder: Path) -> None:
    (folder / trust.MARK).write_text("pinned\n")
    st = trust.load()
    assert st.pinned and "missing" in st.problem and st.trusted(NOW) == {}
    assert "nobody is trusted" in trust.note() and "problem" in trust.info()


def _two_people_one_key() -> bytes:
    return _file([_pin("u2", keys=[_key("same")]), _pin("u3", keys=[_key("same")], owner=False)])


@pytest.mark.parametrize("why, body", [
    ("not JSON", b"{"),
    ("a duplicate key", b'{"form":1,"form":1,"origin":"","pins":[],"removed":{},"rp":""}'),
    ("another form", _file([], form=2)),
    ("an extra key", _file([], x=1)),
    ("a removal note that is no time", _file([], removed={"u2": "soon"})),
    ("two owners", _file([_pin("u2", owner=True), _pin("u3", owner=True)])),
    ("a float", b'{"form":1,"origin":"","pins":[],"removed":{},"rp":"","x":1.5}'),
    ("a pin with an extra key", _file([_pin(extra="x")])),
    ("a pin without keys", _file([_pin(keys=[])])),
    ("a ninth key", _file([_pin(keys=[_key(f"c{i}") for i in range(9)])])),
    ("a person twice", _file([_pin("u2"), _pin("u2", keys=[_key("other")], owner=False)])),
    ("a key twice for one person", _file([_pin(keys=[_key("a"), _key("a")])])),
    ("a credential for two people", _two_people_one_key()),
    ("a class outside ADR-021", _file([_pin(classes=["root"])])),
    ("a class outside ADR-021 in a pin that is not kept", _file([_pin(), _pin("u3", owner=False, classes=["root"])])),
    ("a text with a bidi override", _file([_pin(name="bo‮b")])),
    ("an invitation digest that is none", _file([_pin(invitation="abc")])),
    ("owner as a number", _file([_pin(owner=1)])),
])
def test_a_file_that_does_not_decode_leaves_nobody_trusted(folder: Path, why: str, body: bytes) -> None:
    _write(folder, body)
    st = trust.load()
    assert st.pinned and st.problem.startswith(trust.FILE), why
    assert st.trusted(NOW) == {} and trust.trusted(NOW) == {}


def test_a_file_that_is_a_link_or_writable_by_others_or_too_big_is_refused(folder: Path, tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_bytes(_file([_pin()]))
    real.chmod(0o600)
    (folder / trust.FILE).symlink_to(real)
    assert "link" in trust.load().problem
    (folder / trust.FILE).unlink()
    _write(folder, _file([_pin()]), mode=0o660)
    assert "writable by group or others" in trust.load().problem
    _write(folder, b" " * (trust.FILE_MAX + 1))
    assert "over" in trust.load().problem


def test_a_folder_others_can_write_is_refused(folder: Path) -> None:
    _write(folder, _file([_pin()]))
    folder.chmod(0o770)
    try:
        assert "writable by group or others" in trust.load().problem
    finally:
        folder.chmod(0o700)


def test_a_folder_nobody_may_search_trusts_nobody_and_does_not_crash(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(folder, _file([_pin()]))
    folder.chmod(0)
    try:
        st = trust.load()
        assert st.pinned and "cannot be read" in st.problem and st.trusted(NOW) == {}
        monkeypatch.setenv("CORRAL_SANDBOX", "1")  # a path the sandbox was not granted: as unpinned, as before
        assert trust.load() == trust.State(hidden=True)
    finally:
        folder.chmod(0o700)


def test_a_folder_that_became_writable_later_is_read_again(folder: Path) -> None:
    _write(folder, _file([_pin()]))
    assert trust.trusted(NOW) == {"u2": "bob"}
    folder.chmod(0o770)
    try:
        assert trust.trusted(NOW) == {} and "writable by group or others" in trust.load().problem
    finally:
        folder.chmod(0o700)
    assert trust.trusted(NOW) == {"u2": "bob"}


def test_a_change_at_the_terminal_is_read_at_the_next_look(folder: Path) -> None:
    _write(folder, _file([_pin("u2", "bob")]))
    assert trust.trusted(NOW) == {"u2": "bob"}
    _write(folder, _file([_pin("u4", "dee"), _pin("u5", "eve", owner=False)]))
    assert trust.trusted(NOW) == {"u4": "dee"}
    (folder / trust.FILE).unlink()
    (folder / trust.MARK).unlink()
    assert not trust.pinned()


def test_the_server_warns_when_it_could_write_the_pins(folder: Path) -> None:
    _write(folder, _file([_pin()]))
    st = trust.load()
    assert str(folder / trust.FILE) in st.writable  # the test process owns it: it could write
    assert "protect against nobody" in trust.note() and "writable" in trust.info()


def test_reset_removes_the_file_then_the_mark(folder: Path) -> None:
    _write(folder, _file([_pin()]))
    assert trust.reset() == [trust.FILE, trust.MARK]
    assert not trust.pinned() and trust.reset() == []


# --- a file of 0.122.0 that holds pins of invited persons ----------------------------------------

def _invited(anchor: str = "u3", name: str = "cy", **kw: Any) -> dict[str, Any]:
    """A pin of an invited person as 0.122.0 wrote it: its classes, agents, homes and invitation digest."""
    return _pin(anchor, name, owner=False, classes=["approach", "effect"], agents=["agent-a"], homes=["home"],
                invitation="ab" * 32, **kw)


def test_a_file_with_the_owner_and_an_invited_person_keeps_the_owner_alone(folder: Path) -> None:
    _write(folder, _file([_pin("u2", "bob"), _invited()]))
    st = trust.load()
    assert st.pinned and st.problem == "" and [p.anchor for p in st.pins] == ["u2"] and st.ignored == 1
    assert st.trusted(NOW) == {"u2": "bob"} and trust.trusted(NOW) == {"u2": "bob"}
    shown = trust.info(NOW)
    assert [p["anchor"] for p in shown["pins"]] == ["u2"] and "u3" not in json.dumps(shown["pins"])
    assert "1 pin(s) of other persons" in shown["ignored"]
    # the next write leaves the invited person out, and what it keeps the owner's fixed values
    again = trust._decode(trust.encode_file(st))
    assert [p.anchor for p in again[3][0]] == ["u2"] and again[3][1] == 0
    written = json.loads(trust.encode_file(st))["pins"]
    assert [p["anchor"] for p in written] == ["u2"] and written[0]["owner"] is True
    assert written[0]["classes"] == ["approach", "effect", "host"] and written[0]["agents"] == [] and written[0]["homes"] == []
    assert written[0]["invitation"] == ""


def test_a_file_with_only_an_invited_person_trusts_nobody_never_back_to_names(folder: Path) -> None:
    _write(folder, _file([_invited()]))
    st = trust.load()
    assert st.pinned and st.problem == "" and st.pins == () and st.ignored == 1
    assert st.trusted(NOW) == {} and trust.trusted(NOW) == {} and trust.pinned()
    assert trust.info(NOW)["pins"] == [] and "ignored" in trust.info(NOW)
    assert [p.anchor for p in trust._decode(trust.encode_file(st))[3][0]] == []


# --- the gate on the port --------------------------------------------------------------------

async def test_an_unpinned_host_is_as_before() -> None:
    port, _inner, _fake = _world()
    assert await port.trusted_humans() == {HUMAN: "alice", person_id("u1"): "alice"}
    assert port.permission_approves("u1") is True


async def test_on_a_pinned_host_the_pins_alone_say_who_is_trusted(folder: Path) -> None:
    _write(folder, _file([_pin("u2", "bob", until=4_000_000_000)]))
    port, _inner, fake = _world()
    fake.accounts["b" * 26] = "u2"
    # the login service attests alice (u1); the pin names bob (u2): only bob is trusted
    assert await port.trusted_humans() == {"b" * 26: "bob", person_id("u2"): "bob"}
    assert await port.may_approve(person_id("u2")) is True
    assert await port.may_approve(person_id("u1")) is False and await port.may_approve(HUMAN) is False
    assert await port.own_anchors() == frozenset({"u2"})


async def test_on_a_host_with_an_invited_persons_pin_that_person_approves_nothing(folder: Path) -> None:
    _write(folder, _file([_pin("u2", "bob", until=4_000_000_000), _invited("u1", "alice", until=4_000_000_000)]))
    port, _inner, fake = _world()  # the login service attests alice (u1), the file still pins her as invited
    fake.accounts["b" * 26] = "u2"
    assert await port.trusted_humans() == {"b" * 26: "bob", person_id("u2"): "bob"}
    assert await port.may_approve(person_id("u2")) is True
    assert await port.may_approve(person_id("u1")) is False and await port.may_approve(HUMAN) is False
    assert await port.own_anchors() == frozenset({"u2"})


def test_the_pinned_attestation_names_the_owner_and_never_an_invited_person(folder: Path) -> None:
    _write(folder, _file([_pin("u2", "bob", until=4_000_000_000), _invited("u3", "cy", until=4_000_000_000)]))
    att = Attestation("u2", "bob", (("u3", "cy"), ("u9", "mallory")), False, 1e9)
    pinned = NatsPort._pinned(att)
    assert pinned is not None and pinned.trusted == (("u2", "bob"),)


async def test_on_a_pinned_host_with_a_broken_file_nobody_is_trusted(folder: Path) -> None:
    (folder / trust.MARK).write_text("pinned\n")
    port, _inner, _fake = _world()
    assert await port.trusted_humans() == {}
    assert await port.may_approve(person_id("u1")) is False and await port.own_anchors() == frozenset()


async def test_a_pinned_host_trusts_nobody_the_attestation_adds_and_needs_the_attestation_to_be_on_the_bus(
        folder: Path) -> None:
    _write(folder, _file([_pin("u2", "bob", until=4_000_000_000)]))
    port, _inner, fake = _world()
    _attest(fake, fake.name, ("u1", "alice"), ALICE + (("u9", "mallory"),))
    assert set(await port.trusted_humans()) == {person_id("u2")}  # never u1 or u9
    del fake.attestations[fake.name]
    assert await port.trusted_humans() == {}  # no attestation: not on the bus, nobody


async def test_an_unsigned_permission_verdict_approves_nothing_on_a_pinned_host(folder: Path) -> None:
    _write(folder, _file([_pin("u1", "alice", until=4_000_000_000)]))
    port, _inner, _fake = _world()
    assert await port.may_approve(person_id("u1")) is True  # a pinned person's words still count...
    assert port.permission_approves("u1") is False  # ...but an unsigned verdict never (ADR-022 point 5)


# --- the unsigned approvals the server refuses -----------------------------------------------

def _ask(uid: str, post_id: str, **kw: Any) -> None:
    asks.add(uid, post_id, "dembaca", **kw)


@pytest.mark.parametrize("kind, item, expected", [
    ("post", {}, True),                                    # a reply in an approval ask's thread
    ("reaction", {"answer": "yes"}, True),                 # 👍
    ("reaction", {"choice": 2}, True),                     # a keycap
    ("reaction", {"answer": "no"}, False),                 # a plain refusal needs no signature
    ("reaction", {"answer": "no", "chosen": "no, ask @x"}, True),  # on a two-answer ask 👎 picks an answer
    ("reaction", {}, False),                               # a remark answers nothing
])
def test_an_unsigned_answer_to_an_approval_counts_nothing_on_a_pinned_host(
        folder: Path, kind: str, item: dict[str, Any], expected: bool) -> None:
    _write(folder, _file([_pin()]))
    _ask("bot1", "ask1")
    assert server._unsigned_approval("bot1", "ask1", kind, item) is expected


def test_a_question_and_a_post_that_is_no_ask_are_of_the_class_approach(folder: Path) -> None:
    _write(folder, _file([_pin()]))
    _ask("bot1", "q1", kind="question")
    assert server._unsigned_approval("bot1", "q1", "post", {}) is False
    assert server._unsigned_approval("bot1", "no-ask", "post", {}) is False


def test_an_unpinned_host_refuses_no_answer(folder: Path) -> None:
    _ask("bot1", "ask1")
    assert server._unsigned_approval("bot1", "ask1", "post", {}) is False


def test_an_unsigned_yes_says_where_the_signed_answer_comes_from_also_in_the_pushed_tag(folder: Path) -> None:
    """RT-6.52 (#1153): `unsigned` alone was read as "no right": the event carries `unsigned_hint`
    (the console's Asks page with a passkey, or the go at the terminal), and a pushed tag carries
    both, which it did not carry before."""
    _write(folder, _file([_pin()]))
    _ask("bot1", "ask1")
    item: dict[str, Any] = {"kind": "reaction", "answer": "yes", "post": {"id": "r1", "root_id": "ask1"}}
    server._mark_unsigned("bot1", "ask1", gate.TRUSTED, "reaction", item)
    assert item["not_approver"] is True and item["unsigned"] is True
    assert "console's Asks page" in item["unsigned_hint"] and "terminal" in item["unsigned_hint"]
    meta = channel.notification(item)["meta"]
    assert meta["unsigned"] == "true" and meta["not_approver"] == "true"
    assert meta["unsigned_hint"] == server.UNSIGNED_HINT
    plain: dict[str, Any] = {"kind": "reaction", "answer": "no", "post": {"id": "r2", "root_id": "ask1"}}
    server._mark_unsigned("bot1", "ask1", gate.TRUSTED, "reaction", plain)  # a plain 👎: no hint
    assert "unsigned_hint" not in channel.notification(plain)["meta"]


async def test_bus_info_names_an_attested_person_without_a_name_by_the_anchor() -> None:
    """#1153 (RT-6.52, RT-6.42): an attestation that names an anchor without a name showed
    `username: null`, read as a missing account record; a person over NATS shows the anchor."""
    class _Client:
        trusted_source = "the login service's attestation of this session"

        async def trusted_humans(self) -> dict[str, str]:
            return {person_id("dembaca"): "", "mm-account": "", person_id("carol"): "Carol"}

    humans = (await server._no_bot_trust(_Client()))["trusted_humans"]["humans"]  # type: ignore[arg-type]
    assert humans == [{"id": person_id("dembaca"), "username": "dembaca"},
                      {"id": "mm-account", "username": None},
                      {"id": person_id("carol"), "username": "Carol"}]


# --- bus_info and the terminal's command -----------------------------------------------------

def test_bus_info_shows_the_pins_on_a_host_that_pins(folder: Path) -> None:
    _write(folder, _file([_pin()]))
    line = server._trust_line()
    assert line["trust"]["pinned"] is True and line["trust"]["pins"][0]["anchor"] == "u2"
    assert "warning" not in line["trust"]


def test_bus_info_warns_on_a_host_without_a_pin_and_names_the_keys_page(folder: Path) -> None:
    """RT-6.52 step 1, ADR-024 point 9: an unpinned host says so in bus_info, names
    `choirbus-trust init` for the human, and tells the agent never to run it."""
    line = server._trust_line()["trust"]
    assert line["pinned"] is False
    assert "pins nobody" in line["warning"] and "Your keys" in line["warning"] and "choirbus-trust" not in line["warning"]
    assert "never you" in line["warning"]
    assert trust.note() == ""  # the session's start line stays as it was: bus_info says it


def test_bus_info_does_not_warn_where_the_pins_cannot_be_seen(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Under corral without the settings directory the host may pin: no warning to pin, the
    advice to grant the directory instead."""
    monkeypatch.setattr(joinfile, "directory", lambda: folder / "absent")
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    line = server._trust_line()["trust"]
    assert "warning" not in line and "providers.paths.ro" in line["hidden"]


class _Tty(io.StringIO):
    """A terminal: what the person types is read, what the command asks is written."""

    def __init__(self, typed: str) -> None:
        super().__init__()
        self.typed = io.StringIO(typed)
        self.shown = ""

    def readline(self, size: int = -1, /) -> str:
        return self.typed.readline(size)

    def write(self, text: str, /) -> int:
        self.shown += text
        return len(text)


def _run(argv: list[str], typed: str = "") -> tuple[int, str, str]:
    tty = _Tty(typed)
    out = io.StringIO()
    code = trustcmd.run(argv, tty, out)
    return code, out.getvalue(), tty.shown


def test_list_says_a_host_without_pins_trusts_by_names(folder: Path) -> None:
    code, out, _ = _run(["list"])
    assert code == 0 and "pins no key" in out


def test_list_shows_each_pin_with_its_labels_and_never_a_key(folder: Path) -> None:
    _write(folder, _file([_pin("u2", "bob", keys=[_key("c1", "YubiKey"), _key("c2", "Phone")])]))
    code, out, _ = _run(["list"])
    assert code == 0 and "bob <u2>" in out and "YubiKey" in out and "Phone" in out
    assert signedobj.b64u(b"k" * 91) not in out


def test_list_names_the_problem_of_a_broken_file(folder: Path) -> None:
    (folder / trust.MARK).write_text("pinned\n")
    _, out, _ = _run(["list"])
    assert "PROBLEM" in out and "choirbus-trust reset" in out


def test_reset_needs_the_typed_yes_from_the_terminal(folder: Path) -> None:
    _write(folder, _file([_pin()]))
    assert _run(["reset"], "no\n")[0] == 1 and trust.pinned()
    assert _run(["reset"], "")[0] == 2 and trust.pinned()  # no answer at all
    code, out, _ = _run(["reset"], "yes\n")
    assert code == 0 and "Removed" in out and not trust.pinned()


def test_init_without_a_join_file_says_so_and_writes_nothing(folder: Path) -> None:
    code, out, _ = _run(["init"])
    assert code == 1 and "choirbus join" in out and not list(folder.iterdir())


def test_the_command_never_runs_inside_the_sandbox(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    _write(folder, _file([_pin()]))
    for cmd in ("list", "reset", "init"):
        code, out, _ = _run([cmd], "yes\n")
        assert code == 2 and "never inside the sandbox" in out
    assert (folder / trust.FILE).exists()


def test_the_start_note_and_the_hooks_carry_a_broken_file(folder: Path) -> None:
    from choirbus import hookapi
    assert not any(n.startswith("trust:") for n in hookapi.start_notes())
    (folder / trust.MARK).write_text("pinned\n")
    assert any(n.startswith("trust:") and "nobody is trusted" in n for n in hookapi.start_notes())


def test_the_module_reads_the_pins_but_never_writes_them() -> None:
    src = Path(trust.__file__).read_text()
    for word in ("os.replace", "os.O_WRONLY", "write_bytes", "write_text", ".chmod("):
        assert word not in src, word
    assert os.path.basename(trustcmd.__file__) == "trustcmd.py"
