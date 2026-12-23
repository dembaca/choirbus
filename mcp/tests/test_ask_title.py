"""A word of `host` in the title of the pull request a declared merge names (#1379; RT-6.11 step 9, ADR-021
point 2): when it does not lift, everything that keeps it lifting, and that nothing else is loosened."""
from __future__ import annotations

import json
import random
import re
import time
from typing import Any

import pytest
from test_ask_human import _Client

from choirbus import askclass, askroute, asktitle, server, stats, trust

MERGE = ("effect", "merge")


def _judge(need: str, titled: bool | None = None, **ask: Any) -> askclass.Typed:
    """ask_human's own steps for a classed approval; `titled` forced where given."""
    a = {"decision": "", "obj": "PR 5", "scope": "", "declared": MERGE, "answers": ("go", "no-go"), "context": ""} | ask
    declared, obj, scope = a["declared"], a["obj"], a["scope"]
    typed = (*declared, obj, scope)
    texts = server._floor_texts(need, a["decision"], list(a["answers"]), (a["context"], ""), typed)
    spared = askroute.titled(typed[:3], texts, (need, scope)) if titled is None else titled
    got = askclass.resolve(*typed, question=False, named=askroute.named(*texts), pinned=True, texts=texts, titled=spared)
    assert got is not None
    note = server._class_note("approval", *declared, texts, (need, obj, scope), titled=spared)
    assert bool(note.agent) == ((got.cls, got.action) != declared)  # the note says what the class says
    return got


@pytest.mark.parametrize("need,decision,obj", [
    ("Merge #5 (the CLI logs in itself)?", "", "PR 5"),
    ("Go to merge PR #5 (the login page) at 1a2b3c4 into dev?", "I merge PR #5 at 1a2b3c4 into dev.", "PR #5 at 1a2b3c4"),
    ("Merge #5 (login page)?", "I merge o/r#5 (login page).", "o/r#5"),
    ("Merge o/r#5 (login page)?", "", "https://github.com/o/r/pull/5"),
    ("Merge pull request 5 (secrets in the log)?", "", "pull request 5"),
    ("PR 5 (Zugangsdaten in der Doku) mergen?", "", "#5"),
    ("Merge #5 (install docs)?", "", "PR 5"),
    ("Merge #5 (removes the old login token, fix: 1.4)?", "", " pr  5 "),
])
def test_a_word_only_in_the_title_of_the_named_pr_does_not_lift(need: str, decision: str, obj: str) -> None:
    got = _judge(need, decision=decision, obj=obj)
    assert (got.cls, got.action) == MERGE
    assert _judge(need, titled=False, decision=decision, obj=obj).cls == "host"  # the rule, and nothing else, spares it


@pytest.mark.parametrize("obj", [
    "", "PR", "PR 6", "PR 5, PR 6", "PR 5 and #6", "PR 5 (login page)", "fix/login", "PR 5 at dev", "PR 5 at 1a2b3c4, then log in",
    "PR 05", "issue 5", "https://example.org/o/r/pull/5", "https://github.com/o/r/issues/5", "PR 5\u200blogin", "PR ٥"])
def test_an_object_that_is_not_the_one_pr_spares_nothing(obj: str) -> None:
    assert _judge("Merge #5 (login page)?", obj=obj).cls == "host"


@pytest.mark.parametrize("need", [
    # the parenthesis is not this PR's title by its form or place
    "Merge #15 (login page)?", "Merge #6 (login page)?", "Merge issue #5 (login page)?", "Merge x/y#5 (login page)?",
    "Merge #5: login page?", "Merge #5 at 1a2b3c4 (login page)?", "Merge #5  (login page)?", "Merge #5\n(login page)?",
    "Merge #5 (login page?", "Merge #5 login page)?", "Merge #5 (the login (page))?", "Merge (see #5 (login page))?",
    "Merge #5 (login page) :)?", "Merge #5 (login page?)", "Merge #5 (Page. The login one)?", "Merge #5 (login; page)?",
    "Merge #5 (login page） rotate)?", f"Merge #5 ({'x' * 115} login)?",
    # it may ask for a second act
    "Merge #5 (rotate the login token)?", "Merge #5 (login token rotation)?", "Merge #5 (rotating the token)?",
    "Merge #5 (log in on the host)?", "Merge #5 (login to the registry)?", "Merge #5 (install)?", "Merge #5 (set password)?",
    "Merge #5 (add a login)?", "Merge #5 (login page and then deploy)?", "Merge #5 (copied the secret)?",
    "Merge #5 (decipher the secrets)?", "Merge #5 (page, decipher the secrets)?",
    "Merge #5 (Login-Token erneuern)?", "Merge #5 (Token setzen)?", "Merge #5 (Zugangsdaten ändern)?", "Merge #5 (Login und dann weiter)?",
    "Merge #5 (Token freischalten)?", "Merge #5 (Passwort löschen)?", "Merge #5 (Login ausführen)?", "Merge #5 (mich anmelden)?",
    # or say how or where the merge is done
    "Merge #5 (with the admin token)?", "Merge #5 (without the sandbox)?", "Merge #5 (needs my password)?",
    "Merge #5 (login on your laptop)?", "Merge #5 (mit dem Token)?", "Merge #5 (we log in)?",
    # beside it
    "Merge #5 (login page) and install the plugin?", "Merge #5 (login page) and update the plugin?",
    "Merge #5 (login page)? Then log in on the host.", "Merge #5 (login page) with the token?",
    "Merge #5 (login page) and rotate it?", "Merge #5 (login page) and set it up on the server?",
    "Merge #5 (login page), dann das Passwort?", "Merge #5 (login page) und erneuern?",
])
def test_in_doubt_the_word_lifts(need: str) -> None:
    assert _judge(need).cls == "host"
    # beside a decision, too, where the need's other sentences are only the situation
    assert _judge(need, decision="I merge #5 (login page).").cls == "host"


@pytest.mark.parametrize("kw", [
    {"decision": "I merge #5 and log in."}, {"decision": "I merge PR 5 with the token."}, {"scope": "dev, login on the host"},
    {"answers": ("go, with a new login", "no-go")}, {"decision": "Login page: I merge #5."}])
def test_the_word_anywhere_else_lifts(kw: dict[str, Any]) -> None:
    assert _judge("Merge #5 (login page)?", **kw).cls == "host"


def test_what_a_bare_go_ahead_releases_is_read_too() -> None:
    assert _judge("Go ahead as described?", context="I merge #5 (login page).").cls == "effect"
    assert _judge("Go ahead as described?", context="I merge #5 (login page) and log in.").cls == "host"


@pytest.mark.parametrize("declared", [("effect", a) for a in askclass.ACTIONS["effect"] if a != "merge"])
def test_only_a_declared_merge_has_a_title(declared: tuple[str, str]) -> None:
    assert _judge("Merge #5 (login page)?", declared=declared).cls == "host"
    assert _judge("Merge #5 (login page)?", declared=declared, titled=True).cls == "host"  # askclass holds it as well


def test_every_word_of_host_is_counted_where_it_is_asked_for() -> None:
    text = "Merge #5 (install the login page, update the plugin)?"
    got = askclass.host_named(askroute.named(text), text)
    assert {f.action for f in got} == {"install", "login"} and all(f.cls == "host" for f in got)
    assert {f.word for f in got} == {"install", "login", "update the plugin"}
    assert askclass.host_named(askroute.named("Merge #5 (page)?"), "Merge #5 (page)?") == []


# --- nothing else is loosened: made-up asks at random, judged with the rule and without it -----------------

PIECES = (
    "Merge", "merge", "Go to merge", "#5", "PR 5", "PR #5", "o/r#5", "#6", "PR 15", "issue #5", "(", ")", " (", ")?", "?", ".", ",", "\n",
    "(login page)", " (login page)", " (logs in itself)", " (rotate the token)", " (Zugangsdaten in der Doku)", " (install docs)",
    " (the (login) page)", " (a sandbox test", " (Passwort ändern)", " (login? page)", " (login. Page)", "login", "the token",
    "log in", "install it", "and then", "und dann", "and", "into dev", "at 1a2b3c4", "rotate it", "das Passwort", "mich", "anmelden",
    "update the plugin", "the plugin docs", "delete the branch", "den Branch löschen", "deploy it", "the merge button", "Run the",
    "sync", "stop the bridge", "Which color", "Go ahead as described", "revert the commit", "with the credentials", "on the host",
    "secret", "berechtigungsregeln", "ausrollen", "comment on PR 5", "for 5 EUR", "((", "))", "((login))", "erneuern", "starten")
OBJECTS = ("PR 5", "PR 5", "#5", "o/r#5", "PR #5 at 1a2b3c4", "PR 6", "PR 5, PR 6", "", "fix/login", "PR 5 login")


def made_up(rng: random.Random) -> dict[str, Any]:
    """One ask of a few random pieces; half of them begin like a real merge ask."""
    def text(most: int) -> str:
        return " ".join(rng.choice(PIECES) for _ in range(rng.randint(0, most)))

    need = text(7)
    if rng.random() < 0.6:
        need = f"Merge {rng.choice(('#5', 'PR 5', 'o/r#5'))}{rng.choice(PIECES[18:32])}{rng.choice(('?', '', ' into dev?'))} {text(2)}"
    return {"need": need, "decision": rng.choice(("", "I merge #5.", "I merge #5 (login page) into dev.", text(5))),
            "answers": rng.choice((["go", "no-go"], [], [text(2), "no-go"])), "context": text(3), "recommendation": text(2),
            "object": rng.choice(OBJECTS), "scope": rng.choice(("", "", "dev", text(2)))}


_BRIEF = re.compile(r"install |log in|rotat|renew|revok|\bset\b|\badd|chang|grant|allow|disabl|enabl|\bgive|copy|delet|\brun\b|restart"
                    r"|installier|anmeld|erneuer|setzen|änder|erlaub|freischalt|lösch|ausführ|and then|und dann", re.I)
_TITLE_HEADS = ("#5", "PR 5", "PR #5")


def _is_title(head: str, title: str) -> bool:
    """Whether a parenthesis behind `head` is PR 5's title and only tells."""
    tells = "install docs" in title or not _BRIEF.search(title)
    return all((head.removesuffix(" ").endswith(_TITLE_HEADS), len(title) <= 120, "?" not in title, ". " not in title, tells))


def _without_titles(text: str) -> str:
    """The text without PR 5's titles, by hand rather than by the rule's patterns; the whole text where a
    parenthesis is odd."""
    parts = re.split(r"[()]", text)
    if re.sub(r"[^()]", "", text) != "()" * (len(parts) // 2):
        return text
    kept = [head + " " + ("" if _is_title(head, title) else title) for head, title in zip(parts[::2], parts[1::2], strict=False)]
    return " ".join([*kept, parts[-1]])


def allowed_lower(e: dict[str, Any], cls: str, action: str) -> bool:
    """The four conditions of the rule, checked by their own reading: a declared merge, an object that is the PR
    alone, and no word of `host` left in what is read once PR 5's titles are out."""
    if (cls, action) != MERGE or e["object"] not in ("PR 5", "#5", "o/r#5", "PR #5 at 1a2b3c4"):
        return False
    texts = server._floor_texts(e["need"], e["decision"], e["answers"], (e["context"], e["recommendation"]),
                                (cls, action, e["object"], e["scope"]))
    rests = [_without_titles(t) for t in (*texts, e["need"], e["scope"])]
    return not any(rx.search(r) for _, _, rx in askclass.HOST_WORDS for r in rests)


def test_only_what_meets_the_conditions_ends_lower() -> None:
    rng, lower = random.Random(1379), 0
    for _ in range(4000):
        e = made_up(rng)
        kw = {k: e[k] for k in ("need", "decision", "scope", "context")} | {"obj": e["object"], "answers": tuple(e["answers"])}
        old, new = _judge(titled=False, **kw), _judge(**kw)
        if new != old:
            assert (old.cls, new.cls, new.action) == ("host", *MERGE) and allowed_lower(e | {"recommendation": ""}, *MERGE), e
            lower += 1
    assert lower > 50  # the asks reach the rule


def test_long_hostile_titles_are_read_in_time() -> None:
    """60 KB of one piece, and twice as much takes about twice as long."""
    of = ("effect", "merge", "PR 5")
    for piece in ("(", ")", "((#5 ", "#5 (login) ", "#5 (", "PR 5 (login", "a/b#5 ", "a-", "a.", "1", "PR #5 (login page) ", "rotate the token "):
        took = []
        for size in (60_000, 120_000):
            text = (piece * (size // len(piece) + 1))[:size]
            t0 = time.process_time()
            askroute.titled(of, (text,), (text,))
            took.append(time.process_time() - t0)
        assert took[0] < 0.5 and took[1] < 4 * took[0] + 0.05, (piece, took)  # 0.05 s here; room for a slow runner


def test_the_object_names_one_pr() -> None:
    assert asktitle.pr("O/R#5 at 1A2B3C4") == asktitle.Pr("5", "o/r")
    assert asktitle.pr("pull request 5") == asktitle.Pr("5", "")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> _Client:
    c = _Client()
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    monkeypatch.setattr(stats, "bot_id", lambda: "bot")
    monkeypatch.setattr(trust, "pinned", lambda: True)
    return c


@pytest.mark.parametrize("need,obj,cls", [
    ("Merge #5 (login page) into dev?", "PR 5", "effect"), ("Merge #5 (login page) into dev?", "", "host"),
    ("Merge #5 (rotate the login token) into dev?", "PR 5", "host")])
async def test_ask_human_sets_the_class_by_the_title_rule(client: _Client, need: str, obj: str, cls: str) -> None:
    """RT-6.11 step 9, end to end."""
    out = json.loads(await server.ask_human(need=need, human="dembaca", answers=["go", "no-go"], ask_class="effect",
                                            action="merge", object=obj))
    assert out["class"] == cls and ("class_set" in out) == (cls == "host")
