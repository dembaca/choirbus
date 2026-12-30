"""RT-6.52 step 10a (#1595): the console's page picks a person's settings out of their own trust subjects by the
hosts' rules. Here the host's own modules answer the vectors the page's reader is held to
(`tests/vectors/own-settings.json`, `ownSettings.test.ts`): what each record is refused for, which one counts, and what
holds in a home."""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import own_settings_vectors
import pytest
from own_settings_vectors import APPROVALS, FOLLOW, MANDATE, ME, PATTERN, REQUESTS
from test_follow import world  # noqa: F401 — the pinned host, for every test here
from test_pinning import DAY, NOW

from choirbus import approvallevel, follow, foreignrecord, mandate, natsbus, ownerkeys, pattern, pinning, signedobj, trust, unsigned
from choirbus.signedobj import SignedObjectError

ROOT = Path(__file__).resolve().parents[2]
FILE = ROOT / "tests" / "vectors" / "own-settings.json"
if os.environ.get("CB_WRITE_OWN_SETTINGS_VECTORS") == "1":
    FILE.write_text(json.dumps(own_settings_vectors.build(), indent=1, ensure_ascii=False) + "\n")
VECTORS = json.loads(FILE.read_text())
Obj = dict[str, Any]
PER_HOME = {FOLLOW: pinning.follow, PATTERN: pinning.pattern, MANDATE: pinning.mandate}  # what holds for the one home it names
Rows = list[tuple[str, bytes]]  # (the home of the subject, the envelope), in the stream's order
ELSEWHERE = "elsewhere"  # a home no record names: a `foreign-requests` gives it "members", which hides no reason

# Every reason a record may be refused for: the vectors hold at least one case of each.
REASONS = {"size", "json", "duplicate-key", "number", "envelope", "base64url", "version", "kind", "schema", "life", "term",
           "not-canonical", "proof", "signer", "signer-key", "signature", "challenge", "client-data", "client-type",
           "cross-origin", "origin", "auth-data", "rp-id", "presence", "user-verification", "key", "not-pinned",
           "iat-future", "home"}
# What the host says of a setting (`why`), as the state it stands for.
WHYS = (("no signed setting", "none"), ("no follow record", "none"), ("no pattern record", "none"), ("none signed", "none"),
        ("does not count here", "suspended"), ("expired", "ended"), ("cannot be used", "none"),
        ("suspended", "suspended"), ("ended", "ended"), ("has run out", "ended"), ("ran out", "ended"), ("of the future", "future"),
        ("cannot read", "unreadable"), ("same second", "same-second"))


def _rows(case: Obj) -> Rows:
    return [(r["home"], signedobj.unb64u(r["raw"])) for r in case["records"] for _ in range(r.get("times", 1))]


def _state(keys: Obj) -> trust.State:
    """The pins of a host that holds every key of the list, as `ownerkeys` makes them."""
    gone = {r["credential_id"] for r in keys["removed"]}
    pins = [{"cred": k["credential_id"], "pub": k["public_key"], "alg": k["alg"], "label": k["label"]}
            for k in keys["keys"] if k["credential_id"] not in gone]
    rec: Any = SimpleNamespace(exp=NOW + 60 * DAY, rp=keys["rp_id"], origin=keys["origin"])
    return ownerkeys._pin_state(ME, pins, frozenset(p["cred"] for p in pins), rec, NOW - DAY)


@pytest.fixture
def host(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:  # noqa: F811
    """A host that holds the person's keys and looked for their settings a day before anything was signed."""
    world.state = _state(VECTORS["keys"])
    monkeypatch.setattr(ownerkeys, "_login", lambda: ME)
    approvallevel.reset()
    foreignrecord.reset()
    approvallevel.bind(lambda: ELSEWHERE)
    asyncio.run(approvallevel.current(NOW - DAY))
    asyncio.run(foreignrecord.current(NOW - DAY))
    return world


def _rule(check: Any, *args: Any) -> str:
    try:
        check(*args)
    except SignedObjectError as exc:
        return exc.rule
    return ""


def _judged(home: str, raw: bytes, at: pinning.Host) -> tuple[str, str]:
    """(why the host refuses the record, "" when it does not; its kind where it has no signature)."""
    try:
        c = pinning.parse_envelope(raw)
    except SignedObjectError as exc:
        if _rule(unsigned.parse, raw):
            return exc.rule, ""
        c = unsigned.parse(raw)
        return _rule(unsigned._check, c, ME, at.now) or _astray(c, home), c.kind
    if not natsbus._take_trust_object(raw, ME, home):
        return "kind", ""
    if c.kind in PER_HOME:
        return _astray(c, home) or _rule(PER_HOME[c.kind], c, at), ""
    return _rule(pinning.chat_approvals if c.kind == APPROVALS else pinning.foreign_requests, c, at), ""


def _astray(c: pinning.Checked, home: str) -> str:
    """A host asks for its own home's follow, pattern and mandate alone and reads its own home's subject alone."""
    return "home" if c.kind in PER_HOME and c.obj["home"] != home else ""


def _found(why: str, digest: str, iat: int) -> Obj:
    """What the host says of the setting in force, in the vectors' words."""
    state = next((s for text, s in WHYS if text in why), "in-force")
    if state == "none":
        return {"state": "none"}
    if state not in ("in-force", "ended"):
        return {"state": "doubt", "why": state, "iat": iat}
    return {"state": state, "digest": digest}


def _digest(raw: bytes) -> str:
    return signedobj.digest(signedobj.unb64u(json.loads(raw)["object"]))


def _follow_of(home: str, rows: Rows, now: int) -> Obj:
    follow.reset()
    for at, raw in rows:
        if at == home:
            follow.offer(raw, now, sender=ME)
    follow.delivered(0, first=True)
    _, why = follow.current(home, now)
    held, aside = follow._kept.get(home), follow._suspended.get(home, (0, ""))[0]
    return _found(why, held.digest if held else "", aside)


def _pattern_of(home: str, rows: Rows, now: int) -> Obj:
    """The same for the home's pattern (pattern.py), in a home the person owns."""
    follow.reset()
    pattern.reset()
    own: Any = SimpleNamespace(home=home, home_owner=ME, owner_anchor=ME)
    pattern.bind(lambda: own)
    for at, raw in rows:
        if at == home:
            pattern.offer(raw, now, sender=ME)
    follow.delivered(0, first=True)
    _, why = pattern.current(now)
    held, aside = pattern._kept.get(home), pattern._suspended.get(home, (0, ""))[0]
    pattern.reset()
    return _found(why, held.digest if held else "", aside)


class _Home:
    """What the mandate's reader asks of the session: its home's name, and the ids of the homes."""

    def __init__(self, name: str) -> None:
        self.work_channel_name = name

    async def work_channel_id(self) -> str:
        return "own"

    async def get_channel_id(self, name: str) -> str:
        return f"id-{name}"


def _mandate_of(home: str, rows: Rows, now: int) -> Obj:
    """The same for the home's mandate (mandate.py): by whom the person's agents there are given tasks."""
    follow.reset()
    mandate._person_kept.clear()
    for at, raw in rows:
        if at == home:
            mandate.offer(raw, now, sender=ME, home=home)
    follow.delivered(0, first=True)
    client: Any = _Home(home)
    _, why = asyncio.run(mandate.current(client, now))
    held = mandate._person_kept.get((home, ME))
    mandate._person_kept.clear()
    return _found(why, held.digest if held else "", held.obj["iat"] if held else 0)


def _whole(module: Any, rows: Rows, now: int) -> None:
    follow.reset()
    for _, raw in rows:
        module.offer(raw, sender=ME, now=now)
    follow.delivered(0, first=True)


def _at(home: str, module: Any, now: int) -> Any:
    approvallevel.bind(lambda: home)
    return asyncio.run(module.current(now))


def _setting(module: Any, rows: Rows, now: int, state: trust.State) -> Obj:
    got = _at(ELSEWHERE, module, now)
    top = module._newest(state, now)
    return _found(got.why, top[0].digest if top else "", top[0].obj["iat"] if top else 0)


def _want(found: Obj, rows: Rows) -> Obj:
    """The vectors' answer as the host can give it: the record by its digest, and nothing known of a full subject."""
    if found["state"] == "unknown":
        return {"state": "none"}
    return {"state": found["state"], "digest": _digest(rows[found["at"]][1])} if "at" in found else found


def test_the_vectors_are_the_ones_the_generator_makes() -> None:
    assert VECTORS == json.loads(json.dumps(own_settings_vectors.build()))


def test_every_reason_has_a_case_and_no_case_another_reason() -> None:
    assert {r["reason"] for c in VECTORS["cases"] for r in c["want"]["refused"]} == REASONS


def test_a_subject_keeps_as_many_records_as_the_stream() -> None:
    go = (ROOT / "services/auth/internal/consumers/streams.go").read_text()
    kept = re.search(r"\bTrustMaxMsgsPerSubject\b[^=\n]*= (\d+)", go)
    assert kept is not None and int(kept[1]) == VECTORS["subject_keeps"] == unsigned.KEPT_MAX


@pytest.mark.parametrize("case", VECTORS["cases"], ids=lambda c: c["why"])
def test_the_host_gives_the_vectors_answers(case: Obj, host: SimpleNamespace) -> None:
    rows, now, want = _rows(case), case["now"], case["want"]
    host.state = state = _state(case.get("keys", VECTORS["keys"]))
    judged = [_judged(home, raw, pinning.Host(state, now)) for home, raw in rows]
    assert [{"at": i, "reason": rule} for i, (rule, _) in enumerate(judged) if rule] == want["refused"]
    assert [{"at": i, "kind": kind} for i, (rule, kind) in enumerate(judged) if kind and not rule] == want["unsigned"]
    homes = list(dict.fromkeys(home for home, _ in rows))
    assert {h: _follow_of(h, rows, now) for h in homes} == {h: _want(f, rows) for h, f in want[FOLLOW].items()}
    assert {h: _pattern_of(h, rows, now) for h in homes} == {h: _want(f, rows) for h, f in want[PATTERN].items()}
    assert {h: _mandate_of(h, rows, now) for h in homes} == {h: _want(f, rows) for h, f in want[MANDATE].items()}
    levels: dict[str, list[Any]] = {h: [] for h in homes}
    approvallevel.reset()  # what `_judged` handed the modules is gone
    foreignrecord.reset()
    for kind, module in ((APPROVALS, approvallevel), (REQUESTS, foreignrecord)):
        _whole(module, rows, now)
        assert _setting(module, rows, now, state) == _want(want[kind], rows), kind
        for h in homes:
            got = _at(h, module, now)
            levels[h] += [got.level] if module is approvallevel else [got.level, list(got.people)]
    assert levels == want["levels"]
    assert [h for h in homes if sum(r[0] == h for r in rows) >= VECTORS["subject_keeps"]] == want["full"]
