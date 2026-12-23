"""RT-6.54: a person's agents follow the crown of another person's home by a signed record that
this host's server judges against its owner's pinned key (ADR-030 point 3 and its amendments).
Forged and replayed records, the conditions, and what a followed task is and is not."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest

from choirbus import follow, gate, lease, natsbus, pinning, signedobj, tasks, trust
from choirbus.model import Post
from choirbus.signedobj import SignedObjectError as Refused

from test_natsbus import Rig, _api, rig, until  # noqa: F401 — the live fixture
from test_pinning import (ANN_PC, DAY, NOW, OWN, OWN_PHONE, OWNER, _key_added, _owner_key, _pin, _removed_obj, _rule,
                          _signed, _state, _times, _wrap)

HOME, HOME_ID = "projekt-x", "projekt-x"
ALICE, BOB = "hu:alice", "hu:bob"       # the home's owner, and someone else
HOLDER = "a" * 25                       # the NATS name that holds the crown: alice's agent


def _obj(**kw: Any) -> dict[str, Any]:
    return {"v": 1, "kind": "follow", "signer": OWNER, "signer_key": OWN.cred, "home": HOME, "persons": [ALICE],
            "owner": "named", "sandboxed": "no", "repo": "", "hosts": [], "until": NOW + 30 * DAY, **_times()} | kw


def _raw(obj: dict[str, Any], dev: Any = OWN) -> bytes:
    return pinning.make_envelope(obj, {"assertion": dev.assertion(signedobj.canonical(obj))})


@pytest.fixture(autouse=True)
def world(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A pinned host whose owner's agent sits in alice's home, where alice's agent holds the crown."""
    follow.reset()
    w = SimpleNamespace(state=_state(_pin(OWNER, OWN)), sandboxed=False, remote="git@github.com:acme/app.git",
                        host="mac-studio",
                        view=lease.CrownView(me="me", holder=HOLDER, holder_anchor=ALICE, home_owner=ALICE,
                                             holder_is=lease.HOLDER_FOREIGN))
    monkeypatch.setattr(trust, "load", lambda: w.state)
    monkeypatch.setattr(follow.hostjoin, "sandboxed", lambda: w.sandboxed)
    monkeypatch.setattr(follow.workspace_project, "remote_url", lambda: w.remote)
    monkeypatch.setattr(follow, "host_name", lambda: w.host)
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", w.view) if w.view else lease.NatsState("unknown"))
    return w


def _keep(obj: dict[str, Any], dev: Any = OWN, *, now: int = NOW + 60, sender: str | None = None) -> bool:
    """`sender` is the anchor of the carrier's subject: the record's signer unless said."""
    got = follow.offer(_raw(obj, dev), now, sender=obj["signer"] if sender is None else sender)
    follow.delivered(0)
    return got


def _now(home: str = HOME, now: int = NOW + 120) -> tuple[follow.Record | None, str]:
    return follow.current(home, now)


# --- the object ------------------------------------------------------------------------------

def test_a_follow_record_has_its_shape_a_term_and_the_any_owner_rule() -> None:
    assert signedobj.parse(signedobj.encode(_obj()))[0] == "follow"
    assert pinning.PROOFS["follow"] == {"assertion"}
    for bad, rule in ((_obj(until=NOW), "term"), (_obj(until=NOW + 91 * DAY), "term"),
                      (_obj(owner="any"), "schema"),                                   # not sandboxed only
                      (_obj(owner="any", sandboxed="yes"), "schema"),                  # and still a person named
                      (_obj(home="Projekt X"), "schema"), (_obj(home=""), "schema"),
                      (_obj(persons=[ALICE] * 2), "schema"), (_obj(persons=[f"hu:{i}" for i in range(17)]), "schema"),
                      (_obj(sandboxed=True), "schema"), (_obj(repo="x" * 257), "schema"),
                      (_obj(exp=NOW + 8 * DAY), "life"), ({**_obj(), "approves": "yes"}, "schema")):
        assert _rule(signedobj.encode, bad) == rule, bad
    assert signedobj.parse(signedobj.encode(_obj(owner="any", sandboxed="yes", persons=[])))[0] == "follow"
    assert signedobj.parse(signedobj.encode(_obj(persons=[])))[0] == "follow"   # names nobody: the end


def test_only_the_pinned_owners_live_key_signs_a_follow_record() -> None:
    host = pinning.Host(_state(_pin(OWNER, OWN)), NOW + 60)
    assert pinning.follow(_signed(_obj(), OWN), host)["home"] == HOME
    assert _rule(pinning.follow, _signed(_obj(), ANN_PC), host) == "signature"            # a stranger's key
    assert _rule(pinning.follow, _signed(_obj(signer_key=ANN_PC.cred), ANN_PC), host) == "signer-key"
    assert _rule(pinning.follow, _signed(_obj(signer=ALICE), OWN), host) == "signer"      # not this host's owner
    assert _rule(pinning.follow, _signed(_obj(**_times(NOW + 600)), OWN), host) == "iat-future"
    assert _rule(pinning.follow, _wrap(_obj(), assertion=OWN.assertion(b"other bytes")), host) == "challenge"
    assert _rule(pinning.follow, _signed(_obj(), OWN),
                 pinning.Host(_state(_pin(OWNER, OWN), removed={OWNER: NOW}), NOW + 60)) == "removed"
    assert _rule(pinning.follow, _signed(_obj(), OWN),
                 pinning.Host(_state(_pin(OWNER, OWN, until=NOW - 1)), NOW + 60)) == "signer"   # the pin ended
    assert _rule(pinning.follow, _signed(_obj(), OWN), pinning.Host(trust.UNPINNED, NOW + 60)) == "not-pinned"
    # a host that pins another person: the record's signer is not its owner
    assert _rule(pinning.follow, _signed(_obj(), OWN), pinning.Host(_state(_pin(ALICE, ANN_PC)), NOW + 60)) == "signer"


# --- what the server keeps -------------------------------------------------------------------

def test_a_record_counts_only_once_the_carrier_has_caught_up() -> None:
    assert follow.offer(_raw(_obj()), NOW + 60) is True
    follow.delivered(3)                                      # three more to come
    rec, why = _now()
    assert rec is None and "not been read to its end" in why
    follow.delivered(0)
    rec, why = _now()
    assert rec is not None and why == "" and rec.persons == {ALICE} and rec.by == OWNER and rec.until == NOW + 30 * DAY


def test_nothing_counts_while_the_login_service_denies_the_carrier() -> None:
    """An end of the follow would not arrive on such a connection (RT-6.54 step 3): the kept record
    rests, in the presence too, and counts again once a login may read the carrier."""
    assert _keep(_obj()) and _now()[0] is not None
    assert follow.presence_flags(HOME, NOW + 120) == (True, True)
    follow.carrier(False)
    rec, why = _now()
    assert rec is None and "no trust objects" in why
    assert follow.presence_flags(HOME, NOW + 120) == (False, True)
    follow.carrier(True)
    assert _now()[0] is not None
    follow.carrier(False)
    follow.reset()
    follow.carrier(True)
    assert _now()[0] is None                                 # a denial's end brings no record of its own


def test_the_newest_record_by_iat_wins_and_an_older_one_replayed_changes_nothing() -> None:
    wide = _obj(persons=[ALICE, BOB])
    narrow = _obj(persons=[BOB], **_times(NOW + 10))
    assert _keep(wide) and _keep(narrow)
    assert _now()[0].persons == {BOB}  # type: ignore[union-attr]
    assert _keep(wide)                                       # the carrier keeps 32 a subject: replayed
    assert _now()[0].persons == {BOB}  # type: ignore[union-attr]
    assert _keep(_obj(persons=[ALICE], **_times(NOW + 10)))  # the same iat: the held one stays
    assert _now()[0].persons == {BOB}  # type: ignore[union-attr]


def test_a_record_that_names_nobody_ends_the_follow() -> None:
    _keep(_obj())
    _keep(_obj(persons=[], **_times(NOW + 10)))
    rec, why = _now()
    assert rec is None and "was ended" in why
    _keep(_obj())                                            # the old one again: still ended
    assert _now()[0] is None


def test_a_record_that_does_not_verify_is_never_kept_and_displaces_none() -> None:
    _keep(_obj())
    forged = _obj(persons=[BOB], **_times(NOW + 30))
    assert _keep(forged, ANN_PC) is True                     # a follow record: not for the inbox either
    assert _keep(_obj(signer=ALICE, signer_key=ANN_PC.cred, persons=[BOB], **_times(NOW + 30)), ANN_PC) is True
    assert _now()[0].persons == {ALICE}  # type: ignore[union-attr]
    assert follow.offer(b"{}") is False and follow.offer(b"not json") is False
    removed = {"v": 1, "kind": "key-removed", "signer": OWNER, "signer_key": OWN.cred, "target": OWN_PHONE.cred, **_times()}
    assert follow.offer(_raw(removed)) is False              # another kind: the inbox's


def test_each_use_judges_the_kept_record_against_the_pins_as_they_are_then(world: SimpleNamespace) -> None:
    world.state = _state(_pin(OWNER, OWN, keys=(OWN_PHONE,)))
    _keep(_obj(signer_key=OWN_PHONE.cred), OWN_PHONE)
    assert _now()[0] is not None
    world.state = _state(_pin(OWNER, OWN))                   # the phone's key was removed since
    assert "no longer verifies" in _now()[1]
    world.state = _state(_pin(OWNER, OWN, keys=(OWN_PHONE,)), removed={OWNER: NOW + 5})
    assert "no longer verifies" in _now()[1]                 # a removal at the terminal after it was signed
    world.state = _state(_pin(OWNER, OWN, keys=(OWN_PHONE,), until=NOW + 100))
    assert _now(now=NOW + 99)[0].until == NOW + 100          # type: ignore[union-attr]  # never past the pin
    assert _now(now=NOW + 101)[0] is None
    world.state = trust.State(True, (), problem="the file does not decode")
    assert "cannot be used" in _now()[1]
    world.state = trust.UNPINNED
    assert "follows nobody" in _now()[1]


def test_a_host_without_a_pin_keeps_nothing(world: SimpleNamespace) -> None:
    world.state = trust.UNPINNED
    assert _keep(_obj()) is True
    world.state = _state(_pin(OWNER, OWN))                   # pinned later: the record counts after a restart
    rec, why = _now()
    assert rec is None and not why.startswith("suspended:")  # nothing was held, so nothing is set aside (#1066)
    assert _now(now=NOW + 31 * DAY)[0] is None


def test_a_newer_record_this_host_cannot_judge_suspends_the_home(world: SimpleNamespace) -> None:
    """The coordinator's decision on the read of #1063: an end of the follow signed by a second device
    that is not confirmed at this host yet, or one that arrives while the pins are unusable, must not
    leave the older, wider record in force. Fail safe: nothing counts until this host can judge."""
    _keep(_obj())
    assert _now()[0] is not None
    end = _obj(persons=[], signer_key=OWN_PHONE.cred, **_times(NOW + 30))
    assert _keep(end, OWN_PHONE) is True                     # the phone's key is not pinned here
    rec, why = _now()
    assert rec is None and why.startswith("suspended:") and "not pinned" in why
    _keep(_obj(**_times(NOW + 20)))                          # one older than the unjudged one lifts nothing
    assert _now()[0] is None
    _keep(_obj(**_times(NOW + 40)))                          # the person signs anew with the pinned key
    assert _now()[0] is not None

    follow.reset()
    _keep(_obj())
    world.state = trust.State(True, (), problem="the file does not decode")
    _keep(_obj(persons=[], **_times(NOW + 30)))              # the end arrives while the pins are unusable
    world.state = _state(_pin(OWNER, OWN))
    assert _now()[1].startswith("suspended:")

    follow.reset()                                           # what is not this host's does not suspend
    _keep(_obj())
    _keep(_obj(persons=[BOB], **_times(NOW + 30)), ANN_PC)   # a wrong signature
    _keep(_obj(signer=ALICE, signer_key=ANN_PC.cred, **_times(NOW + 30)), ANN_PC)   # not this host's owner
    _keep(_obj(persons=[], signer_key=OWN_PHONE.cred, **_times(NOW - 30)), OWN_PHONE, now=NOW + 60)  # older than held
    assert _now()[0] is not None


def test_only_the_owners_own_subject_suspends_a_home(world: SimpleNamespace, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.54 step 3, #1066: the refusals that suspend come before any signature check, so a
    well-formed record with any `signer_key` would do. Another person with an agent in the home
    publishes on the carrier under their own anchor, never under the owner's: such a record is
    logged and sets nothing aside, whatever it says its signer is."""
    forged = _obj(persons=[], signer_key=ANN_PC.cred, **_times(NOW + 30))   # names the owner, unpinned key
    for sender in (ALICE, BOB, ""):                          # another person's subject, or none readable
        follow.reset()
        _keep(_obj())
        with caplog.at_level("INFO", logger=follow.log.name):
            assert _keep(forged, ANN_PC, sender=sender) is True
        assert _now()[0] is not None, sender
        assert "is not suspended" in caplog.text
    assert _keep(forged, ANN_PC) is True                     # the same on the owner's own subject: suspended
    assert _now()[1].startswith("suspended:")

    follow.reset()                                           # the pins unusable: the owner is the held record's signer
    _keep(_obj())
    world.state = trust.State(True, (), problem="the file does not decode")
    _keep(_obj(persons=[], **_times(NOW + 30)), sender=ALICE)
    _keep(_obj(signer=ALICE, persons=[], **_times(NOW + 30)), ANN_PC, sender=ALICE)   # herself, on her own subject
    world.state = _state(_pin(OWNER, OWN))
    assert _now()[0] is not None
    world.state = trust.State(True, (), problem="the file does not decode")
    _keep(_obj(persons=[], **_times(NOW + 30)))              # the owner's own end, on the owner's subject
    world.state = _state(_pin(OWNER, OWN))
    assert _now()[1].startswith("suspended:")


def test_a_record_of_another_signer_on_the_owners_subject_suspends_nothing(
        world: SimpleNamespace, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.54 step 3, #1081: the pins are unusable, the held record's signer is the owner, the
    subject is the owner's, but the record names another signer: not-owner, nothing suspended."""
    _keep(_obj())
    world.state = trust.State(True, (), problem="the file does not decode")
    with caplog.at_level("INFO", logger=follow.log.name):
        assert _keep(_obj(signer=ALICE, persons=[], **_times(NOW + 30)), ANN_PC, sender=OWNER) is True
    assert "is not suspended" in caplog.text
    world.state = _state(_pin(OWNER, OWN))
    assert _now()[0] is not None


def test_the_log_once_memory_is_bounded(caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.54, #1081: each distinct refusal is logged once, and the memory of that holds at most
    NOTED_MAX keys: the oldest is forgotten (and would be logged again), the newest stays."""
    follow.reset()
    with caplog.at_level("INFO", logger=follow.log.name):
        for i in range(follow.NOTED_MAX + 5):
            follow._note(("k", str(i)), "line %d", i)
        assert len(follow._noted) == follow.NOTED_MAX
        assert ("k", "0") not in follow._noted and ("k", str(follow.NOTED_MAX + 4)) in follow._noted
        caplog.clear()
        follow._note(("k", str(follow.NOTED_MAX + 4)), "again")
        assert caplog.text == ""                              # a kept key is not logged twice
        follow._note(("k", "0"), "forgotten")
        assert "forgotten" in caplog.text


def test_of_two_records_of_one_second_the_end_wins() -> None:
    _keep(_obj())
    _keep(_obj(persons=[]))
    assert "was ended" in _now()[1]
    _keep(_obj())                                            # the follow of that second again: still ended
    assert "was ended" in _now()[1]
    _keep(_obj(persons=[BOB]))                               # nor another follow of that second
    assert "was ended" in _now()[1]


def test_a_record_runs_out_and_is_per_home() -> None:
    _keep(_obj(until=NOW + DAY))
    assert _now(now=NOW + DAY - 1)[0] is not None and "run out" in _now(now=NOW + DAY)[1]
    assert "no follow record" in _now("other-home")[1]


# --- the conditions --------------------------------------------------------------------------

def _rec(**kw: Any) -> follow.Record:
    _keep(_obj(**_times(NOW + len(follow._kept) + 1) | kw))
    rec = _now()[0]
    assert rec is not None
    follow.reset()
    return rec


def test_whose_crown(world: SimpleNamespace) -> None:
    assert follow.mismatch(_rec(), ALICE) == ""
    assert "none of the persons" in follow.mismatch(_rec(), BOB)
    assert "none of the persons" in follow.mismatch(_rec(), "")           # the owner not known: no
    world.sandboxed = True
    anyone = _rec(owner="any", sandboxed="yes", persons=[])
    # "the home's owner, whoever it is" is the owner the holder's record states, never whoever holds
    # the crown (the read of #1063): a foreign holder who is not the home's owner is not followed
    assert follow.mismatch(anyone, BOB, BOB) == "" and follow.mismatch(anyone, ALICE, ALICE) == ""
    assert "not an agent of the home's owner" in follow.mismatch(anyone, BOB, ALICE)
    assert "not known" in follow.mismatch(anyone, BOB, "") and "not known" in follow.mismatch(anyone, "", ALICE)
    assert "not known" in follow.mismatch(anyone, BOB)


def test_sandboxed_only_and_unknown_is_no(world: SimpleNamespace) -> None:
    assert "does not run in a sandbox" in follow.mismatch(_rec(sandboxed="yes"), ALICE)
    world.sandboxed = True
    assert follow.mismatch(_rec(sandboxed="yes"), ALICE) == ""


def test_the_hosts_condition_checks_this_hosts_own_name(world: SimpleNamespace) -> None:
    assert follow.mismatch(_rec(hosts=["Mac-Studio", "hogan"]), ALICE) == ""
    assert "none of the record's hosts" in follow.mismatch(_rec(hosts=["lab2"]), ALICE)


def test_the_repo_pattern_filters_by_the_whole_git_remote(world: SimpleNamespace) -> None:
    assert follow.mismatch(_rec(repo="github.com/acme/*"), ALICE) == ""
    assert follow.mismatch(_rec(repo="github.com/acme/app"), ALICE) == ""
    assert "does not match" in follow.mismatch(_rec(repo="github.com/other/*"), ALICE)
    assert "does not match" in follow.mismatch(_rec(repo="acme/app"), ALICE)      # the whole remote, never a part
    world.remote = "https://evil.example/github.com/acme/app-fork"
    assert "does not match" in follow.mismatch(_rec(repo="github.com/acme/app"), ALICE)
    world.remote = ""
    assert "no git remote" in follow.mismatch(_rec(repo="github.com/acme/*"), ALICE)
    world.remote = "/srv/git/app.git"                                             # a local path is no remote
    assert "no git remote" in follow.mismatch(_rec(repo="*"), ALICE)


@pytest.mark.parametrize("url,shape", [
    ("git@github.com:Acme/App.git", "github.com/acme/app"),
    ("https://github.com/acme/app.git", "github.com/acme/app"),
    ("https://user:secret@git.example.org:8443/team/sub/app/", "git.example.org/team/sub/app"),
    ("ssh://git@git.example.org:2222/team/app", "git.example.org/team/app"),
    ("git.example.org:team/app.git", "git.example.org/team/app"),
    ("https://github.com/acme/app?x=1", ""), ("file:///srv/app.git", ""), ("../app", ""), ("", ""),
    ("https://github.com/" + "a" * 300, ""),
])
def test_a_remote_is_compared_in_one_plain_shape(url: str, shape: str) -> None:
    assert follow.remote_shape(url) == shape


@pytest.mark.parametrize("pattern,yes", [
    ("github.com/acme/app", True), ("github.com/acme/*", True), ("*/acme/app", True), ("*", True),
    ("github.com/*/app", True), ("git*com/a*e/a*p", True), ("github.com/acme/app*", True),
    ("github.com/acme/ap", False), ("github.com/acme", False), ("acme/*", False), ("*acme", False),
    ("github.com/acme/app/*", False), ("github.com/*/*/app", False), ("", False),
    ("github.com/acme/a*pp*p", False),   # the parts in order, and none of them twice
])
def test_a_repo_pattern_knows_only_the_star(pattern: str, yes: bool) -> None:
    assert follow.repo_match(pattern, "git@github.com:acme/app.git") is yes


def test_a_repo_pattern_is_no_regular_expression_and_costs_no_time() -> None:
    """The read of #1063: `re.search` on a record's expression kept the event loop for 10 s. A record
    with such an expression is refused by its schema now, and a pattern is matched in linear time."""
    with pytest.raises(Refused) as e:
        signedobj.encode(_obj(repo=r"github\.com[:/](\w+-?)+/repo"))
    assert e.value.rule == "schema"
    started = time.perf_counter()
    assert follow.repo_match("*a" * 120 + "b", "https://github.com/" + "a" * 230) is False
    assert time.perf_counter() - started < 0.5


# --- what a followed task is -----------------------------------------------------------------

class _Client:
    def __init__(self, posts: list[Post]) -> None:
        self.posts = posts

    async def work_channel_id(self) -> str:
        return HOME_ID

    async def get_channel(self, _cid: str) -> SimpleNamespace:
        return SimpleNamespace(name=HOME)

    async def thread(self, root: str) -> SimpleNamespace:
        return SimpleNamespace(posts=[p for p in self.posts if root in (p.id, p.root_id)])


def _post(seq: int, user: str = HOLDER, *, kind: str | None = "TASK", root: str = "", at: int = NOW + 300,
          channel: str = HOME_ID) -> Post:
    return Post(id=f"n1:{HOME}:{seq}", channel_id=channel, root_id=root, user_id=user, create_at=at * 1000,
                message="TASK review #212", kind=kind)


def _judge(posts: list[Post], now: int = NOW + 400) -> dict[str, tuple[str, str]]:
    return asyncio.run(follow.judge(_Client(posts), posts, now))  # type: ignore[arg-type]


def _sight(client: _Client, posts: list[Post], now: float) -> tuple[dict[str, tuple[str, str]], dict[str, dict[str, str]]]:
    """judge with `unsure`: (the verdicts, the marks)."""
    unsure: dict[str, dict[str, str]] = {}
    return asyncio.run(follow.judge(client, posts, now, unsure=unsure)), unsure  # type: ignore[arg-type]


def test_a_task_of_the_followed_crown_is_a_task_in_the_followers_name(world: SimpleNamespace) -> None:
    _keep(_obj())
    task, other, plain = _post(1), _post(2, "b" * 25), _post(3, kind=None)
    reply = _post(4, kind=None, root=task.id)
    got = _judge([task, other, plain, reply])
    assert set(got) == {task.id, reply.id}                   # the holder's task and its reply in it
    record, by = got[task.id]
    assert record.startswith("follow-") and by == OWNER
    assert _judge([_post(5, at=NOW - 10)]) == {}             # posted before the record was signed
    assert _judge([_post(6, channel="elsewhere")]) == {}     # not in the home
    assert _judge([Post(id="mm-post-id-000000000000000", channel_id=HOME_ID, user_id=HOLDER, kind="TASK",
                        create_at=(NOW + 300) * 1000)]) == {}  # not a post over NATS


def test_without_a_matching_record_the_task_stays_a_request(world: SimpleNamespace) -> None:
    assert _judge([_post(1)]) == {}                          # no record at all
    follow.reset()
    _keep(_obj(persons=[BOB]))
    assert _judge([_post(2)]) == {}                          # the record names another person
    follow.reset()
    _keep(_obj(sandboxed="yes"))
    assert _judge([_post(3)]) == {}                          # this session is not sandboxed
    world.sandboxed = True
    assert set(_judge([_post(4)])) == {f"n1:{HOME}:4"}


def test_a_peers_or_an_unknown_crown_needs_and_gets_no_follow(world: SimpleNamespace) -> None:
    _keep(_obj())
    for view in (lease.CrownView(me="me", holder=HOLDER, holder_anchor=ALICE, holder_is=lease.HOLDER_PEER),
                 lease.CrownView(me="me", holder="", holder_anchor="", holder_is=""),
                 lease.CrownView(me="me", holder=HOLDER, holder_anchor=ALICE, holder_is=lease.HOLDER_FOREIGN,
                                 awaited="c" * 25),
                 None):
        world.view = view
        assert _judge([_post(1 + len(follow._judged))]) == {}


def test_a_task_taken_stays_a_task_when_the_follow_ends_and_nothing_new_comes(world: SimpleNamespace) -> None:
    _keep(_obj())
    task = _post(1)
    client = _Client([task])
    assert set(asyncio.run(follow.task_marks(client, [task], NOW + 400))) == {task.id}  # type: ignore[arg-type]
    _keep(_obj(persons=[], **_times(NOW + 500)), now=NOW + 560)  # the person ends the follow
    later = _post(2, at=NOW + 600)
    marks = asyncio.run(follow.task_marks(_Client([task, later]), [task, later], NOW + 700))  # type: ignore[arg-type]
    assert set(marks) == {task.id}
    reply = _post(3, kind=None, root=later.id, at=NOW + 650)
    assert _judge([reply], NOW + 700) == {}


def test_a_reply_in_a_task_of_a_trusted_human_counts_and_one_in_a_strangers_does_not(
        world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    _keep(_obj())
    root = _post(1, "human")
    reply = _post(2, kind=None, root=root.id)
    cls = {"v": gate.TRUSTED}

    async def classes(_c: Any, posts: list[Post], **_kw: Any) -> list[str]:
        return [cls["v"] for _ in posts]

    monkeypatch.setattr(gate, "author_classes", classes)
    client = _Client([root, reply])
    assert set(asyncio.run(follow.judge(client, [reply], NOW + 400))) == {reply.id}  # type: ignore[arg-type]
    cls["v"] = gate.OTHER
    assert asyncio.run(follow.judge(client, [reply], NOW + 400)) == {}  # type: ignore[arg-type]


def test_bus_info_says_what_the_record_names_and_why_it_does_not_count(world: SimpleNamespace) -> None:
    client = _Client([])
    # a carrier that delivered nothing (no stream, an empty subject) is "no record", not "not read"
    assert "delivered nothing" in asyncio.run(follow.info(client, NOW + 120))["why"]  # type: ignore[arg-type]
    follow.delivered(0)
    assert "no follow record" in asyncio.run(follow.info(client, NOW + 120))["why"]  # type: ignore[arg-type]
    _keep(_obj(hosts=["lab2"], repo="github.com/acme/*"))
    got = asyncio.run(follow.info(client, NOW + 120))  # type: ignore[arg-type]
    assert got["home"] == HOME and got["whose_crown"] == [ALICE] and got["hosts"] == ["lab2"]
    assert got["repo"] == "github.com/acme/*"
    assert got["counts"] is False and "none of the record's hosts" in got["why"] and "holder" not in got
    world.host = "lab2"
    got = asyncio.run(follow.info(client, NOW + 120))  # type: ignore[arg-type]
    assert got["counts"] is True and got["holder"] == HOLDER and "why" not in got


# --- it pins nothing; the carrier holds follow records only ------------------------------------

_REPLY = "$JS.ACK.TRUST.agent-a_trust.1.{seq}.{seq}." + str(NOW * 10**9) + ".{pending}"


def _deliver(raw: bytes, seq: int, pending: int = 0, subject: str = "trust.projekt-x.hu~x") -> None:
    bus = SimpleNamespace(name="agent-a", _later_login=False)
    asyncio.run(natsbus.NatsBus._on_trust_msg(  # type: ignore[arg-type]
        bus, SimpleNamespace(reply=_REPLY.format(seq=seq, pending=pending), data=raw, subject=subject)))


def test_a_follow_record_is_judged_by_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(follow.time, "time", lambda: float(NOW + 60))
    raw = _raw(_obj())
    asyncio.run(natsbus.NatsBus._on_trust_msg(  # type: ignore[arg-type]
        SimpleNamespace(name="agent-a"), SimpleNamespace(reply=None, data=raw)))
    assert follow._kept == {}                                # not this consumer's delivery: dropped
    _deliver(raw, 1, pending=1)
    assert set(follow._kept) == {HOME} and _now()[0] is None  # kept, and one more is to come
    _deliver(_raw(_obj(persons=[BOB], **_times(NOW + 10))), 2)
    assert _now()[0].persons == {BOB}  # type: ignore[union-attr]
    # RT-6.54 step 3, #1066: the handler hands on whom the subject names, the anchor of its last token
    seen: list[str] = []
    monkeypatch.setattr(follow, "offer", lambda _raw, sender="": seen.append(sender) or True)
    for subject in ("trust.projekt-x.ann~lee", "trust.projekt-x.-", "trust.projekt-x.Ann"):
        _deliver(raw, 3, subject=subject)
    assert seen == ["ann.lee", "", ""]


def test_the_carrier_drops_every_other_kind_with_a_debug_line(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """ADR-038 points 3 and 4: an `owner-key`, `key-added` or `key-removed` an older console sent is
    dropped with one debug line, never an error, and changes neither the pins nor the follow (RT-6.54)."""
    monkeypatch.setattr(follow.time, "time", lambda: float(NOW + 60))
    before = trust.load()
    others = [pinning.make_envelope(dict(c.obj), dict(c.proofs)) for c in (
        _owner_key(), _key_added(), _signed(_removed_obj(OWN_PHONE, OWN), OWN))]
    with caplog.at_level("DEBUG", logger=natsbus.log.name):
        for seq, raw in enumerate([*others, b"not json", bytes(9000)], start=1):
            _deliver(raw, seq)
    assert follow._kept == {} and trust.load() == before
    dropped = [r for r in caplog.records if "no follow record dropped" in r.getMessage()]
    assert len(dropped) == 5 and all(r.levelname == "DEBUG" for r in dropped)
    assert not [r for r in caplog.records if r.levelno >= 30]
    _deliver(_raw(_obj()), 9)  # a follow record after them is still kept
    assert set(follow._kept) == {HOME}


def test_the_event_of_a_followed_task_carries_followed_and_followed_by_and_a_peers_none(
        world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.54 step 4: the server marks the foreign crown holder's TASK with the record's id and the
    follower's name; a peer's post goes to the mandate's check only, a foreign post that is not the
    holder's gets nothing."""
    from choirbus import mandate, server

    _keep(_obj())
    task, stranger, peer = _post(1), _post(2, "b" * 25), _post(3, "c" * 25)
    classes = {task.id: gate.FOREIGN, stranger.id: gate.FOREIGN, peer.id: gate.AGENT}
    monkeypatch.setattr(gate, "author_class", lambda post, *_a: classes[post.id])
    seen: list[list[str]] = []

    async def no_mandate(_client: Any, posts: list[Post]) -> dict[str, tuple[str, str]]:
        seen.append([p.id for p in posts])
        return {}

    monkeypatch.setattr(mandate, "judge", no_mandate)
    monkeypatch.setattr(follow.time, "time", lambda: NOW + 400)
    events = [SimpleNamespace(kind="post", guest=False, lobby=False, post=p) for p in (task, stranger, peer)]
    events.append(SimpleNamespace(kind="post", guest=True, lobby=False, post=_post(1)))   # a guest channel: never
    got = asyncio.run(server._task_marks(_Client([task, stranger, peer]), events, {"x": "y"}, {},  # type: ignore[arg-type]
                                         lambda _e: {}))
    assert seen == [[task.id, stranger.id, peer.id]]
    assert set(got) == {task.id} and set(got[task.id]) == {"followed", "followed_by"}
    assert got[task.id]["followed"].startswith("follow-") and got[task.id]["followed_by"] == OWNER


def test_a_task_is_judged_again_while_nothing_could_be_said(world: SimpleNamespace) -> None:
    """The read of #1063: at a start the backlog's TASKs arrive before the carrier is read to its
    end; a "no" for that passing reason must not be kept (RT-6.54 step 5 keeps a verdict only)."""
    task = _post(1)
    follow.offer(_raw(_obj()), NOW + 60)
    follow.delivered(3)                                      # three more to come: not caught up
    assert _judge([task]) == {} and task.id not in follow._judged
    follow.delivered(0)
    assert set(_judge([task])) == {task.id}

    for unsure in (lambda: setattr(world, "view", None),                                     # the crown not known
                   lambda: setattr(world, "view", lease.CrownView(me="me", awaited=HOLDER)),  # a handover
                   lambda: setattr(world, "state", trust.State(True, (), problem="broken"))):  # the pins unusable
        follow.reset()
        _keep(_obj())
        was = (world.view, world.state)
        unsure()
        other = _post(2)
        assert _judge([other]) == {} and other.id not in follow._judged
        world.view, world.state = was
        assert set(_judge([other])) == {other.id}

    follow.reset()                                           # a verdict is kept: no record, so a request for good
    follow.delivered(0)
    third = _post(3)
    assert _judge([third]) == {} and follow._judged[third.id] == ("", "")
    _keep(_obj(**_times(NOW + 200)))
    assert asyncio.run(follow.task_marks(_Client([third]), [third], NOW + 400)) == {}  # type: ignore[arg-type]


def test_the_homes_owner_whoever_it_is_follows_no_holder_who_is_not_that_owner(world: SimpleNamespace) -> None:
    """RT-6.54 step 4 (S1 of the read of #1063): with `owner: any` the holder's owner must be the
    home's owner as the crown's view states it; a holder of anyone else, or a view without the
    home's owner, leaves the TASK a request."""
    world.sandboxed = True
    _keep(_obj(owner="any", sandboxed="yes", persons=[]))
    assert set(_judge([_post(1)])) == {"n1:projekt-x:1"}
    for view in (lease.CrownView(me="me", holder=HOLDER, holder_anchor=BOB, home_owner=ALICE, holder_is=lease.HOLDER_FOREIGN),
                 lease.CrownView(me="me", holder=HOLDER, holder_anchor=BOB, holder_is=lease.HOLDER_FOREIGN)):
        world.view = view
        assert _judge([_post(2 + bool(view.home_owner))]) == {}
    world.view = lease.CrownView(me="me", holder=HOLDER, holder_anchor=BOB, home_owner=BOB, holder_is=lease.HOLDER_FOREIGN)
    assert set(_judge([_post(9)])) == {"n1:projekt-x:9"}         # the home got a new owner: followed, sandboxed


def test_a_dotted_owner_is_named_with_its_dot_as_the_login_record_has_it(world: SimpleNamespace) -> None:
    """The read of #1064: the holder's owner anchor comes from its login record with the dot kept
    (the callout writes the identity's anchor unchanged), and the record's persons are compared as
    they are. A record that names the subject token (`a~dembach`) verifies and never matches, so
    the login service's home list gives the console the dotted form (`owner_anchor`)."""
    world.view = lease.CrownView(me="me", holder=HOLDER, holder_anchor="a.dembach", home_owner="a.dembach",
                                 holder_is=lease.HOLDER_FOREIGN)
    _keep(_obj(persons=["a.dembach"]))
    assert set(_judge([_post(1)])) == {"n1:projekt-x:1"}
    follow.reset()
    _keep(_obj(persons=["a~dembach"]))
    assert _judge([_post(2)]) == {}
    assert "none of the persons" in follow.mismatch(_now()[0], "a.dembach", "a.dembach")  # type: ignore[arg-type]


# --- step 8: what the presence states --------------------------------------------------------

def test_the_presence_states_whether_this_host_follows_and_whether_it_pinned(world: SimpleNamespace) -> None:
    """RT-6.54 step 8: two booleans, judged as a task would be: `follows` only while the record
    covers the crown's holder now, `pinned` for a live pin whether or not anything is followed."""
    assert follow.presence_flags(HOME, NOW + 120) == (False, True)         # pinned, no record
    _keep(_obj())
    assert follow.presence_flags(HOME, NOW + 120) == (True, True)
    assert follow.presence_flags("other-home", NOW + 120) == (False, True)
    assert follow.presence_flags(HOME, NOW + 31 * DAY) == (False, True)    # the record ran out
    world.view = lease.CrownView(me="me", holder=HOLDER, holder_anchor=BOB, home_owner=ALICE,
                                 holder_is=lease.HOLDER_FOREIGN)
    assert follow.presence_flags(HOME, NOW + 120) == (False, True)         # the holder is nobody the record names
    world.view = None
    assert follow.presence_flags(HOME, NOW + 120) == (False, True)         # the crown is not known
    world.state = trust.UNPINNED
    assert follow.presence_flags(HOME, NOW + 120) == (False, False)
    world.state = _state(_pin(OWNER, OWN, until=NOW - 1))
    assert follow.presence_flags(HOME, NOW + 120) == (False, False)        # the pin ended


def test_the_flags_ride_in_the_presence_as_literal_trues_only() -> None:
    body = natsbus.encode_presence("online", "", "", follows=True, pinned=True)
    assert natsbus.decode_presence_trust(body) == (True, True)
    plain = natsbus.encode_presence("online", "", "")
    assert b"follows" not in plain and b"pinned" not in plain             # an older reader sees the body it knows
    assert natsbus.decode_presence_trust(plain) == (False, False)
    assert natsbus.decode_presence_trust(b'{"v":1,"status":"online","follows":"yes","pinned":1}') == (False, False)
    assert natsbus.decode_presence_trust(b"junk") == (False, False)


def test_only_the_crowns_holder_reads_who_follows(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """Step 8: the followed person's agent, holding the crown, sees in its roster who follows;
    every other session's roster says nothing about it."""
    source = SimpleNamespace(followers=lambda names: {n for n in names if n == "f1"})
    monkeypatch.setattr(lease, "_nats_source", source)
    assert lease.followers(["f1", "f2"]) == set()                          # the holder is another's agent
    world.view = lease.CrownView(me="me", holder="me", holder_is=lease.HOLDER_SELF)
    assert lease.followers(["f1", "f2"]) == {"f1"}
    rows = tasks.mark_followers(tasks.roster(
        [lease.RosterEntry(username="ann-x-1", status="online", user_id="f1"),
         lease.RosterEntry(username="bob-x-2", status="online", user_id="f2")], [], {}), {"ann-x-1"})
    assert [r.get("follows") for r in rows] == [True, None]
    source.followers = lambda names: 1 / 0
    assert lease.followers(["f1"]) == set()                                # a label, never a failure
    world.view = None
    assert lease.followers(["f1"]) == set()



# --- #1350: the carrier made anew at every login ---------------------------------------------------

def test_a_lost_connection_sets_the_carrier_back_only_once_a_replay_proved_the_login_service() -> None:
    """#1350 (RT-6.54 step 3): after a lost connection no kept record counts until the replay at the
    next login is through, but only once this process saw the login service replay the carrier at
    a later login; an older login service replays nothing, so without that proof all stays."""
    _keep(_obj())
    follow.lost()                                            # no proof: an older login service
    assert _now()[0] is not None
    follow.replayed()
    follow.lost()
    rec, why = _now()
    assert rec is None and "not been read to its end" in why
    follow.delivered(2)                                      # the replay under way
    assert _now()[0] is None
    follow.delivered(0)
    assert _now()[0] is not None
    follow.reset()
    assert not follow._replays


def test_only_sequence_one_at_a_later_login_proves_a_replay() -> None:
    """#1350: the trust consumer's first delivery proves a replaying login service only at a login
    after the first of the process that was no new session (NatsBus._later_login): an older one
    makes the consumer anew only for a new session."""
    raw = _raw(_obj())

    def at(later: bool, seq: int) -> None:
        bus = SimpleNamespace(name="agent-a", _later_login=later)
        asyncio.run(natsbus.NatsBus._on_trust_msg(  # type: ignore[arg-type]
            bus, SimpleNamespace(reply=_REPLY.format(seq=seq, pending=0), data=raw, subject="trust.projekt-x.hu~x")))

    at(False, 1)
    at(True, 2)
    assert not follow._replays
    at(True, 1)
    assert follow._replays


def test_a_task_that_cannot_be_judged_yet_is_reported_pending_and_judged_again(
        world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1350 (RT-6.54 step 4): while the carrier's replay is not through, the crown holder's TASK
    stays a request, and its event says so (`follow_pending` with why); once the replay is through,
    tasks judges it again and shows it followed. A stranger's post and a host without a pin get no
    such mark."""
    from choirbus import mandate, server

    follow.offer(_raw(_obj()), NOW + 60)
    follow.delivered(3)                                      # the replay under way: not caught up
    task, stranger = _post(1), _post(2, "b" * 25)
    monkeypatch.setattr(gate, "author_class", lambda post, *_a: gate.FOREIGN)

    async def no_mandate(_client: Any, _posts: list[Post]) -> dict[str, tuple[str, str]]:
        return {}

    monkeypatch.setattr(mandate, "judge", no_mandate)
    monkeypatch.setattr(follow.time, "time", lambda: NOW + 400)
    events = [SimpleNamespace(kind="post", guest=False, lobby=False, post=p) for p in (task, stranger)]
    client = _Client([task, stranger])

    def marks() -> dict[str, dict[str, str]]:
        return asyncio.run(server._task_marks(client, events, {"x": "y"}, {}, lambda _e: {}))  # type: ignore[arg-type]

    got = marks()
    assert set(got) == {task.id} and set(got[task.id]) == {"follow_pending"}
    assert "not been read to its end" in got[task.id]["follow_pending"] and "tasks" in got[task.id]["follow_pending"]
    assert task.id not in follow._judged
    follow.delivered(0)
    assert set(asyncio.run(follow.task_marks(client, [task], NOW + 400))) == {task.id}  # type: ignore[arg-type]
    follow.reset()
    world.state = trust.UNPINNED
    assert marks() == {}


def test_the_pending_mark_tells_the_agent_what_to_do() -> None:
    """#1350 review (RT-6.54 step 4a): `follow_pending` says it is a request for now, that the
    agent asks no human, and that it comes again as a task if it counts, by when."""
    follow.offer(_raw(_obj()), NOW + 60)
    follow.delivered(3)
    task = _post(1)
    until = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW + 400 + follow.PENDING_SEC))
    assert _sight(_Client([task]), [task], NOW + 400) == ({}, {task.id: {"follow_pending": (
        "not judged yet (the trust carrier has not been read to its end yet): a request for now, do not ask"
        f" your human; it comes again as a task, followed in tasks, if it counts by {until}; else it stays an"
        " ordinary request")}})


def test_a_task_still_not_judged_after_the_deadline_is_an_ordinary_request(world: SimpleNamespace) -> None:
    """#1350 review (RT-6.54 step 4a): no endless wait. While the crown stays unknown, the holder's TASK is pending
    up to follow.PENDING_SEC after its first such sight; at a sight after it, `not_followed` with why, and a TASK
    root is kept so: neither tasks nor a later verdict makes it followed. A reply too; one judged in time is followed."""
    _keep(_obj())
    task, reply, late = _post(1), _post(2, kind=None, root=_post(1).id), _post(3)
    client, first = _Client([task, reply, late]), NOW + 400
    world.view, view = None, world.view
    assert set(_sight(client, [task, reply], first)[1][task.id]) == {"follow_pending"}
    assert set(_sight(client, [task], first + follow.PENDING_SEC - 1)[1][task.id]) == {"follow_pending"}
    verdicts, got = _sight(client, [task, reply], first + follow.PENDING_SEC)
    assert not verdicts and set(got) == {task.id, reply.id} and all(set(m) == {"not_followed"} for m in got.values())
    assert follow._judged[task.id] == ("", "") and got[task.id]["not_followed"] == (
        "an ordinary request, not followed: it could still not be judged 15 minutes after it was first seen"
        " (the crown over NATS is not known (unknown)); handle it as any request of another person's agent")
    assert set(_sight(client, [late], first + follow.PENDING_SEC)[1][late.id]) == {"follow_pending"}  # its own clock
    world.view = view                                         # the crown known again: judged now
    after = first + follow.PENDING_SEC + 60
    assert asyncio.run(follow.task_marks(client, [task, late], after)) == {late.id: follow._judged[late.id]}  # type: ignore[arg-type]
    assert asyncio.run(follow.judge(client, [reply], after)) == {}  # type: ignore[arg-type]


def test_a_followed_task_keeps_its_verdict_in_a_gap_a_new_reply_does_not(world: SimpleNamespace) -> None:
    """#1350 review (RT-6.54 steps 4a, 5): a followed TASK keeps its verdict in a gap (the crown not known), as in
    tasks; nothing new comes: its author's new reply is pending, then `not_followed`; one after the follow ended, not."""
    _keep(_obj(until=NOW + DAY))
    task = _post(1)
    reply, late = (_post(n, kind=None, root=task.id, at=at) for n, at in ((2, NOW + 400), (3, NOW + DAY + 10)))
    client, first = _Client([task, reply, late]), NOW + 400
    verdict, world.view, view = _sight(client, [task], first)[0][task.id], None, world.view
    for now, mark in ((first + 60, "follow_pending"), (first + 60 + follow.PENDING_SEC, "not_followed")):
        got, unsure = _sight(client, [task, reply], now)
        assert got == {task.id: verdict} and set(unsure) == {reply.id} and set(unsure[reply.id]) == {mark}
    world.view = view                                         # the crown known again, the follow ended
    assert _sight(client, [late], NOW + DAY + 20) == ({}, {})
    assert asyncio.run(follow.task_marks(client, [task], NOW + DAY + 20)) == {task.id: verdict}  # type: ignore[arg-type]


# --- the home goes and comes back (RT-6.10 step 8, #1348) ------------------------------------------

def test_a_home_that_was_away_sets_the_carrier_back() -> None:
    """While the home is not granted (both of its feeds denied) an end of the follow does not arrive, and
    the login service makes the trust consumer anew when the home is back: nothing kept counts before
    that replay is through, with or without the proof of an earlier one."""
    _keep(_obj())
    follow.carrier(False, home=False)
    follow.carrier(True)
    rec, why = _now()
    assert rec is None and "not been read to its end" in why
    follow.delivered(0)
    assert _now()[0] is not None


def test_a_replay_through_before_the_carrier_is_told_readable_counts() -> None:
    """The replay may be handed over while the connection is still being set up (NatsBus._open)."""
    _keep(_obj())
    follow.carrier(False, home=False)
    follow.delivered(0)
    follow.carrier(True)
    assert _now()[0] is not None


@pytest.mark.parametrize("ended", [True, False])
async def test_the_follow_of_a_home_that_comes_back_waits_for_the_replay(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, ended: bool) -> None:  # noqa: F811
    """Against a real server: the follow is ended while the home is away, and the home comes back over the
    planned renewal, its trust consumer held back a moment. The old record never counts again."""
    monkeypatch.setattr(follow, "time", SimpleNamespace(time=lambda: float(NOW + 60)))
    await _api(rig.admin, "$JS.API.STREAM.CREATE.TRUST", {
        "name": "TRUST", "subjects": ["trust.>"], "storage": "file", "retention": "limits", "num_replicas": 1})
    login, name, here = rig.logins["alice"], rig.names["alice"], {"home": True, "pause": 0.0}

    async def at_login(_call: int) -> None:  # consumers/manager.go: anew at every login, none without the home
        await rig.admin.request(f"$JS.API.CONSUMER.DELETE.TRUST.{name}_trust", b"", timeout=5)
        if not here["home"]:
            return
        config = {"durable_name": f"{name}_trust", "deliver_subject": f"deliver.{name}.trust", "ack_policy": "none",
                  "deliver_policy": "all", "filter_subject": "trust.home.*"}
        if here["pause"]:
            at = time.gmtime(time.time() + here["pause"])
            config["pause_until"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", at)
        await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.TRUST.{name}_trust", {"stream_name": "TRUST", "config": config})

    async def renewed() -> None:
        calls = login.calls
        alice._planned = True
        alice._wake.set()
        await until(lambda: login.calls > calls and alice._connected, timeout=10, what="the renewal")

    await rig.admin.publish("trust.home.hu~x", _raw(_obj(home="home")))
    alice, _ = await rig.agent("alice")
    real_hook = login.hook

    async def hook(call: int) -> None:
        if real_hook is not None:
            await real_hook(call)
        await at_login(call)

    login.hook = hook
    tell = alice._tell_carrier

    def tell_carrier() -> None:  # the rig's credential allows both feeds: denied here as the login service does
        if not here["home"]:
            alice._feeds_denied |= {"goals", "trust"}
        tell()

    monkeypatch.setattr(alice, "_tell_carrier", tell_carrier)
    await renewed()
    await until(lambda: _now("home")[0] is not None, what="the follow counts")
    here["home"] = False
    await renewed()
    assert "gives this session no trust objects" in _now("home")[1]
    if ended:
        await rig.admin.publish("trust.home.hu~x", _raw(_obj(home="home", persons=[], **_times(NOW + 10))))
    here.update(home=True, pause=3.0)
    await renewed()
    assert _now("home")[0] is None  # the replay is still to come
    if ended:
        await until(lambda: "was ended" in _now("home")[1], timeout=10, what="the end is read")
    else:
        await until(lambda: _now("home")[0] is not None, timeout=10, what="the follow counts again")
