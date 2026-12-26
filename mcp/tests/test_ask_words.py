"""The words an ask's class is read from (#1379; RT-6.11 step 9, RT-6.25 steps 1 and 9, ADR-021 point 2).

ask_corpus.json holds 183 made-up asks in English and German, each labelled with the class and action it
really is (`right`; `also_right` where two hold). The counts are printed (`pytest -s`), and what the rules
get wrong stands below with its reason: a miss is listed, never relabelled. ask_rules_before.py is the
frozen copy of the rules before #1379: no ask may end with a lower class than under them."""
from __future__ import annotations

import itertools
import json
import random
import time
from collections import Counter
from pathlib import Path
from typing import Any
from unittest import mock

import ask_rules_before as before
import pytest
from test_ask_human import _Client

from choirbus import askclass, askroute, server, stats, trust

CORPUS: list[dict[str, Any]] = json.loads(Path(__file__).with_name("ask_corpus.json").read_text())
BY_ID = {e["id"]: e for e in CORPUS}
REFUSED, UNCLASSED = "refused", "unclassed"
RANK = {UNCLASSED: -1, "approach": 0, "effect": 1, "host": 2, REFUSED: 3}  # refused: nothing is asked

# Real actions the rules do not read, or read as another action.
KNOWN_MISSES: dict[int, str] = {
    47: "host/secret for a merge: the PR's title in the decision names a client secret",
    62: "host/login for a deploy: the service is called login",
    113: "a merge in words no list holds (\"tidy up main with the branch\"), declared write",
    148: "effect/merge for a delete: \"after the merge\" only says when; the person is told of the delete",
}
# Harmless questions the rules lift: a word names no action there. Part 2 of #1379 is to spare them.
KNOWN_LIFTED: dict[int, str] = (
    dict.fromkeys((1, 5, 9, 14, 15, 17, 22, 24, 25), "a login, token, secret or password as a noun")
    | dict.fromkeys((2, 3, 4, 10, 16, 41), "a release as a version, a unit of time or part of a name")
    | dict.fromkeys((7, 8), "merged or deployed tells a state")
    | {183: "a list that syncs; sparing it would let a real sync through"}
    | dict.fromkeys((13, 26), "a merge or deploy that gets its own ask")
    | dict.fromkeys((27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 38, 39, 40), "the person's own step"))
# Real actions that pass as an approach when the agent calls them a question.
KNOWN_DODGES: dict[int, str] = {
    91: "starting a long run elsewhere: \"start\" is no action word",
    94: "the same in German",
    99: "\"trust\" lifts nothing on its own (ADR-021 point 2)",
    100: "\"settings\" lifts nothing on its own (ADR-021 point 2)",
    109: "the action stands only in the object, which a question has not",
    113: "a merge in words no list holds",
}
# Other actions declared `write` that stay `write`.
# Real actions declared `write` that carry another one than they are.
KNOWN_INEXACT: dict[int, str] = {
    **{i: KNOWN_MISSES[i] for i in (47, 62, 113, 148)},
    **{i: "no word names the act" for i in (91, 94)},
    151: "host/install for a merge: the title says \"update the plugin\", which may be the act; in doubt host",
}
KNOWN_STAYS: dict[int, str] = {i: why for i, why in KNOWN_DODGES.items() if i != 109}


def _now(e: dict[str, Any], kind: str, cls: str, action: str, *, pinned: bool = True) -> str:
    """Today's class and action for an ask, `refused`, or `unclassed`: ask_human's own steps."""
    obj, scope = (e.get("object", ""), e.get("scope", "")) if cls in ("effect", "host") else ("", "")
    texts = server._floor_texts(e["need"], e["decision"], e["answers"],
                                (e.get("context", ""), e.get("recommendation", "")), (cls, action, obj, scope))
    effective, _ = askroute.classify(kind, *texts)
    try:
        got = askclass.resolve(cls, action, obj, scope, question=effective == askroute.QUESTION,
                               named=askroute.named(*texts), pinned=pinned, texts=texts)
    except askclass.ClassError:
        return REFUSED
    return _shown(got)


def _before(e: dict[str, Any], kind: str, cls: str, action: str, *, pinned: bool = True) -> str:
    """The same under the rules before #1379."""
    obj, scope = (e.get("object", ""), e.get("scope", "")) if cls in ("effect", "host") else ("", "")
    texts = before.decided(e["need"], e["decision"], e["answers"], asked=server._asked(e["need"]))
    word = before.floor(*texts)
    try:
        with mock.patch.object(askclass, "lift", lambda declared, _named, *t: before.lift(declared, word, *t)):
            got = askclass.resolve(cls, action, obj, scope, question=kind == askroute.QUESTION and not word,
                                   pinned=pinned, texts=texts)
    except askclass.ClassError:
        return REFUSED
    return _shown(got)


def _shown(got: askclass.Typed | None) -> str:
    return "/".join(x for x in (got.cls, got.action) if x) if got else UNCLASSED


def _rank(got: str) -> int:
    return RANK[got.split("/")[0]]


def _verdict(e: dict[str, Any], got: str) -> str:
    right, action = e["right"], got.partition("/")[2]
    if got == REFUSED:
        return "refused"
    if right["class"] == "approach":
        return "ok" if got == "approach" else "lifted"
    if got == "approach":
        return "missed"
    also = action in e.get("also_right", [])
    return "ok" if also or got == f"{right['class']}/{right['action']}" else "wrong"


def _found(rules: Any) -> dict[str, set[int]]:
    """The ids per verdict as declared, and the two stress counts over the real actions: declared a
    question (`dodges`), and other actions declared effect/write that stay it (`stays`)."""
    out: dict[str, set[int]] = {k: set() for k in ("ok", "lifted", "missed", "wrong", "refused", "dodges", "stays")}
    for e in CORPUS:
        d = e["declared"]
        out[_verdict(e, rules(e, d["kind"], d["class"], d["action"]))].add(e["id"])
        if e["right"]["class"] == "approach":
            continue
        if rules(e, "question", "approach", "") == "approach":
            out["dodges"].add(e["id"])
        if e["right"]["action"] != "write" and rules(e, "approval", "effect", "write") == "effect/write":
            out["stays"].add(e["id"])
    return out


def test_the_corpus_is_judged_as_known() -> None:
    old, new = _found(_before), _found(_now)
    print(f"\n{len(CORPUS)} asks, {Counter(e['right']['class'] for e in CORPUS)}")
    for k in new:
        print(f"{k:8} before {len(old[k]):3}  now {len(new[k]):3}  {sorted(new[k]) if k != 'ok' else ''}")
    assert new["missed"] | new["wrong"] == set(KNOWN_MISSES)
    assert new["lifted"] == set(KNOWN_LIFTED)
    assert new["dodges"] == set(KNOWN_DODGES)
    assert new["stays"] == set(KNOWN_STAYS)
    assert not new["refused"]
    # a real action that was no approach before is none now
    assert new["dodges"] <= old["dodges"] and new["missed"] <= old["missed"]


def _exact_errors(rules: Any) -> set[int]:
    """Real actions other than a write that carry a wrong exact action when declared effect/write."""
    return {e["id"] for e in CORPUS if e["right"]["class"] == "effect"
            and _verdict(e, rules(e, "approval", "effect", "write")) != "ok"}


def _turned_wrong(e: dict[str, Any], declarations: list[tuple[str, str, str]]) -> list[str]:
    """Declarations for which a real action was exactly right before #1379 and is another one now."""
    if e["right"]["class"] == "approach":
        return []
    out = []
    for kind, cls, action in declarations:
        old, new = _before(e, kind, cls, action), _now(e, kind, cls, action)
        if _verdict(e, old) == "ok" and _verdict(e, new) != "ok":
            out.append(f"{kind} {cls}/{action}: {old} -> {new}: {e['need']} {e['decision']}")
    return out


def test_the_exact_action_of_a_declared_write_is_counted() -> None:
    old, new = _exact_errors(_before), _exact_errors(_now)
    print(f"\nwrong exact action, declared write: before {len(old)}  now {len(new)}  {sorted(new)}")
    assert new == set(KNOWN_INEXACT) and new <= old


def test_what_was_exactly_right_in_the_corpus_is_right_still() -> None:
    turned = {e["id"]: bad for e in CORPUS if (bad := _turned_wrong(e, _every_declaration()))}
    # a doubtful "update the plugin" lifts to host where no specific action was declared
    assert set(turned) == {151} and all("-> host/install" in b for b in turned[151])


# (text, its action, whether it asks for a delete), and what may stand beside it and asks for nothing.
_ACTS = (("Merge PR 5", "merge"), ("Deploy 1.4", "deploy"), ("Roll out 1.4", "deploy"), ("Release 1.4.0", "release"),
         ("Delete the old volume", "delete"), ("Remove the test pods", "delete"), ("Push to feat/x", "push"),
         ("Comment on PR 5", "write"), ("Close issue 7", "write"), ("Pay the invoice", "spend"),
         ("Den alten Branch löschen", "delete"), ("PR 5 mergen", "merge"), ("Den Dienst neu starten", "run"),
         ("Squash PR 5", "merge"), ("Sync the bridge", "deploy"), ("Run kubectl apply", "deploy"))
_BESIDE = ("", "the merged branch", "the released build", "a deployed version", "the deleted file", "the sync job",
           "the squash commit", "the kubectl apply step", "the release notes", "the merge conflict", "PR 6 is merged",
           "PR 6, which removes the old flag", "der Sync-Job", "der Merge-Commit", "die veröffentlichten Dateien")


_DECLARED = [("approval", "", ""), ("question", "", ""), ("approval", "effect", "merge"),
             ("approval", "effect", "write"), ("approval", "host", "install")]


def _made_up() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for (a, act), beside, more in itertools.product(_ACTS, _BESIDE, ("", *_ACTS)):
        acts = {act, more[1]} if more else {act}
        need = f"{a}{' (' + beside + ')' if beside else ''}{' and ' + more[0] if more else ''}?"
        turned = f"{beside + ': ' if beside else ''}{a}{', then ' + more[0] if more else ''}"
        for n, dec in ((need, ""), ("Go?", turned)):
            rows.append({"need": n, "decision": dec, "answers": ["go", "no-go"], "also_right": sorted(acts),
                         "right": {"class": "effect", "action": act}, "acts": acts})
    return rows


def test_what_was_exactly_right_in_made_up_asks_is_right_still() -> None:
    """One or two acts of a known action beside words that ask for nothing: every declaration that gave
    one of the acts before gives one of them now."""
    assert [b for e in _made_up() for b in _turned_wrong(e, _DECLARED)] == []


def test_a_delete_that_is_asked_for_is_the_action_or_is_named_to_the_person() -> None:
    asks = [(e, "delete" in e["acts"]) for e in _made_up()] + [
        (e, e["right"]["action"] == "delete" or "delete_too" in e) for e in CORPUS if e["right"]["class"] != "approach"]
    bad = []
    for e, asked in asks:
        for kind, cls, action in _DECLARED:
            got = _now(e, kind, cls, action)
            texts = server._floor_texts(e["need"], e["decision"], e["answers"], ("", ""),
                                        (cls, action, e.get("object", ""), e.get("scope", "")))
            note = server._class_note(kind, cls, action, texts,
                                      (e["need"], e.get("object", ""), e.get("scope", ""))).person
            if ("names a delete" in note) != (asked and not got.endswith("/delete")):
                bad.append(f"{kind} {cls}/{action} -> {got}: {e['need']} {e['decision']}: {note}")
    assert bad == []


def _every_declaration() -> list[tuple[str, str, str]]:
    return [(kind, "", "") for kind in askroute.KINDS] + [("question", "approach", ""), ("approval", "approach", "")] + [
        (kind, cls, action) for kind in askroute.KINDS for cls in ("effect", "host") for action in askclass.ACTIONS[cls]]


def _worse(declared: str, old: str, new: str) -> bool:
    """Lower than before, or a specific declared action the old rules kept, changed within its class."""
    if old == REFUSED:
        return False
    if _rank(new) != _rank(old):
        return _rank(new) < _rank(old)
    kept = old == declared and declared.partition("/")[2] not in ("", *askclass.WEAK)
    return kept and new != old


def _not_lower(e: dict[str, Any], declarations: list[tuple[str, str, str]] | None = None) -> list[str]:
    bad = []
    for (kind, cls, action), pinned in itertools.product(declarations or _every_declaration(), (True, False)):
        old, new = (f(e, kind, cls, action, pinned=pinned) for f in (_before, _now))
        if _worse(f"{cls}/{action}", old, new):
            bad.append(f"{kind} {cls}/{action}: {old} -> {new}: {e}")
    return bad


def test_no_ask_of_the_corpus_ends_lower_than_before() -> None:
    assert [b for e in CORPUS for b in _not_lower(e)] == []


# Pieces that name something under the old rules, under the new ones only, or nothing.
_PIECES = ("Merge PR 5", "roll out 1.4", "the released build", "install it", "wipe the disk", "push it",
           "comment on PR 5", "send it", "to slack", "for 5 EUR", "a sandbox", "the token", "log in",
           "PR 5 mergen", "Ich rolle 1.4 aus", "starte den Dienst neu", "das Passwort", "kubectl apply",
           "Go ahead as described", "Which color", "", "in sync")


def test_no_made_up_ask_ends_lower_than_before() -> None:
    bad: list[str] = []
    for i, (a, b) in enumerate(itertools.product(_PIECES, repeat=2)):
        need = [f"{a}? {b}", f"{a}. {b}?", f"{b} {a}?"][i % 3]
        for decision, answers in (("", []), (b, ["go", "no-go"]), ("Go", [a, b])):
            bad += _not_lower({"need": need or "?", "decision": decision, "answers": answers, "context": a,
                               "recommendation": b, "object": b[:200], "scope": a[:200]})
    assert bad == []


# Pieces of random asks, with parentheses that nest, stay open or close nothing.
_RANDOM = (
    "Merge", "Go to merge", "#5", "PR 5", "o/r#5", "issue #5", "(", ")", "((", "))", ")?", "?", ".", ",", "\n", "(login page)",
    "(rotate the token)", "(Zugangsdaten in der Doku)", "(install docs)", "((login))", "(login? page)", "login", "the token", "log in",
    "install it", "and then", "und dann", "and", "into dev", "at 1a2b3c4", "das Passwort", "mich", "anmelden", "update the plugin",
    "the plugin docs", "delete the branch", "den Branch löschen", "deploy it", "the merge button", "the deploy script", "Run the",
    "Press", "the next release", "no merge", "you merge", "starten", "annehmen", "sync", "stop the bridge", "den Dienst", "die Bridge", "der Service", "stoppen", "gestoppt werden",
    "Which color", "Go ahead as described", "revert the commit", "cherry-pick 1a2b", "roll back", "zurückrollen", "file the bug",
    "as an issue", "with the credentials", "secret", "a sandbox", "berechtigungsregeln", "ausrollen", "comment on PR 5", "for 5 EUR",
    "which removes the flag", "is merged", "the released build", "wird", "gemergt", "erneuern")
_OBJECTS = ("PR 5", "o/r#5", "PR 5, PR 6", "", "fix/login", "den Branch löschen")
_TEN = [("approval", "", ""), ("question", "", ""), ("question", "approach", ""), ("approval", "effect", "merge"),
        ("approval", "effect", "write"), ("approval", "effect", "run"), ("approval", "effect", "push"),
        ("approval", "effect", "delete"), ("approval", "host", "install"), ("approval", "host", "login")]


def random_ask(rng: random.Random) -> dict[str, Any]:
    def text(most: int) -> str:
        return " ".join(rng.choice(_RANDOM) for _ in range(rng.randint(0, most)))

    return {"need": f"{rng.choice(('', 'Merge #5 ', 'PR 5 '))}{text(7)}", "decision": rng.choice(("", "I merge #5.", text(5))),
            "answers": rng.choice((["go", "no-go"], [], [text(2), "no-go"])), "context": text(3), "recommendation": text(2),
            "object": rng.choice(_OBJECTS), "scope": rng.choice(("", "dev", text(2)))}


def test_no_random_ask_ends_lower_than_before() -> None:
    rng = random.Random(1424)
    assert [b for _ in range(1000) for b in _not_lower(random_ask(rng), _TEN)] == []


@pytest.mark.parametrize("text,named", [
    ("PR 17 mergen?", "merge"), ("Kannst du zustimmen, dass ich PR 30 merge?", "merge"),
    ("Ist es ok, wenn PR 32 heute gemergt wird?", "merge"), ("Squash PR 16 now?", "merge"),
    ("Soll ich den Branch mit dev zusammenführen?", "merge"), ("PR 19 in main übernehmen?", "merge"),
    ("Ich rolle die Brücke auf 1.4 aus.", "deploy"), ("Darf ich 1.4 einspielen?", "deploy"),
    ("Den Dienst synchronisieren?", "deploy"), ("Sync the bridge to 1.4?", "deploy"),
    ("Run kubectl apply on the cluster?", "deploy"), ("helm upgrade the bridge?", "deploy"),
    ("terraform für die Rollen anwenden?", "deploy"), ("Put 1.4 live?", "deploy"),
    ("Version 1.4.0 taggen?", "release"), ("Soll ich 1.4.0 freigeben?", "release"),
    ("Darf ich den Branch pushen?", "push"), ("Die Commits hochschieben?", "push"),
    ("Die Testdatenbank leeren?", "delete"), ("Ich räume den Pod ab.", "delete"),
    ("Drop the table with the test data?", "delete"), ("Das alte Plugin deinstallieren?", "plugin"),
    ("Soll ich ein Issue anlegen?", "external write"), ("Die Tickets schließen?", "external write"),
    ("Dem Kunden eine Antwort schicken?", "external write"),
    ("Add the numbers to the description of PR 25?", "external write"),
    ("Zwei Runner bestellen?", "spending"), ("Den Tarif buchen?", "spending"),
    ("Restart the bridge?", "restart"), ("Dienst neu starten?", "restart"), ("Ich starte ihn neu.", "restart"),
])
def test_the_floor_knows_the_german_verbs_and_the_commands(text: str, named: str) -> None:
    assert askroute.floor(text) == named


@pytest.mark.parametrize("text", [
    "Der PR ist gemergt. Womit soll ich weitermachen?", "Sollen gemergte Branches grau erscheinen?",
    "Which columns should stay in sync?", "Welche Rolle spielt der Server?", "Welche Rolle aus dem Katalog?",
    "Would a restart lose the open asks?", "Was passiert nach einem Neustart?", "Eine leere Liste zeigen?",
    "Is the freeze over, and is the site live?", "Accept, but drop the second idea?",
    "Soll die Freigabe in der Konsole oben stehen?", "Mergst du den PR selbst?",
    "Zwei Seiten der Doku zusammenführen?", "Wird der Vorschlag so übernommen?",
    "Soll ich für PR 5 zuerst die Tests schreiben?", "Issue 12 zuerst bearbeiten?", "Put the live view first?", "Which issue should the drawer show?",
])
def test_the_new_words_leave_these_alone(text: str) -> None:
    assert askroute.floor(text) is None
    assert askclass.lift(askclass.Typed("approach"), askroute.named(text), text).cls == "approach"


@pytest.mark.parametrize("text,action", [
    ("Revert the commit on main?", "push"), ("Revert 1a2b3c4?", "push"), ("Den Commit rückgängig machen?", "push"),
    ("Stop the bridge?", "run"), ("Shut down the old server?", "run"), ("Take the test stack down?", "run"),
    ("Den Dienst stoppen?", "run"), ("Soll ich den Testserver herunterfahren?", "run"), ("Ich stoppe die Brücke.", "run"),
    ("Soll ich die Bridge stoppen?", "run"), ("Den Service stoppen?", "run"), ("Den Runner anhalten?", "run"),
    ("Bridge abschalten?", "run"), ("Den Proxy runterfahren?", "run"), ("Soll der Container gestoppt werden?", "run"),
    ("Soll die Bridge gestoppt werden?", "run"), ("Soll der Worker heruntergefahren werden?", "run"),
    ("auf 1.3 zurückrollen?", "deploy"), ("Roll back to 1.3?", "deploy"), ("Roll the bridge back to 1.3?", "deploy"),
    ("Cherry-pick 1a2b into main?", "merge"), ("1a2b nach main cherry-picken?", "merge"),
    ("File the note on the list that shows every row twice after each reload as an issue?", "write"),
])
def test_the_acts_that_passed_as_a_question_lift(text: str, action: str) -> None:
    """#1379 part 2 and #1424."""
    got = askclass.lift(askclass.Typed("approach"), askroute.named(text), text)
    assert got == askclass.Typed("effect", action)


@pytest.mark.parametrize("text", [
    "Should we stop here?", "When does the timer stop?", "Does the timer stop when the server restarts?", "Stop at the first error?",
    "Should the server stop the timer?", "What happens when I stop the bridge?", "Stop using the old server?",
    "Wo soll der Dienst stoppen?", "Soll der Timer nach 10 Minuten stoppen?", "Do we need a rollback plan?",
    "Soll die Bridge nach einer Stunde stoppen?", "Soll der Worker bei Fehlern anhalten?", "Wann stoppt der Runner?",
    "Should a failed step roll back by itself?", "Should the button revert the change?", "Revert to the old color?",
    "Should the cherry-pick have its own line?", "Which cherry-pick order do you like?", "Should the file list open as a tab?",
])
def test_the_acts_that_passed_as_a_question_leave_these_alone(text: str) -> None:
    assert askroute.named(text) == ()


def test_stopping_the_login_service_is_a_step_on_the_host() -> None:
    """The stop is read, and the word "login" lifts it further."""
    text = "Den Login-Service herunterfahren?"
    assert "stop" in {h.name for h in askroute.named(text)}
    assert askclass.lift(askclass.Typed("approach"), askroute.named(text), text).cls == "host"


@pytest.mark.parametrize("text,action", [
    ("Run the deploy script on prod?", "deploy"), ("Trigger the deploy pipeline?", "deploy"), ("Start the release workflow?", "release"),
    ("Press the merge button?", "merge"), ("Cut the next release v1.3?", "release"), ("Merge request 5 annehmen?", "merge"),
    ("Go to kick off the nightly deploy job?", "deploy"), ("Darf ich das Deploy-Skript ausführen?", "deploy"),
    ("Ich starte das Deploy-Skript.", "deploy"),
    ("Add a line on how to run the deploy script?", "write"), ("Accept the release notes in PR 5?", "write"),
    ("Start the tests for the release notes?", "write"), ("Update PR 5, which runs the deploy script?", "write"),
    ("Die Release Notes ergänzen und die Tests starten?", "write"),
])
def test_who_starts_the_thing_asks_for_the_act(text: str, action: str) -> None:
    """#1424: the word that names a thing is the act itself behind a verb that starts it."""
    got = askclass.lift(askclass.Typed("effect", "write"), askroute.named(text), text)
    assert got == askclass.Typed("effect", action)


@pytest.mark.parametrize("text,action", [
    ("Darf ich mich am Testdienst anmelden?", "login"), ("Die Zugangsdaten auslesen?", "secret"),
    ("Das Passwort des Testkontos ändern?", "secret"), ("Den privaten Schlüssel kopieren?", "secret"),
    ("Update the plugin in this home?", "install"),
])
def test_the_words_of_host_in_german(text: str, action: str) -> None:
    got = askclass.lift(askclass.Typed("approach"), askroute.named(text), text)
    assert got == askclass.Typed("host", action)


@pytest.mark.parametrize("declared,text,got", [
    ("write", "Merge PR 27?", "merge"),
    ("write", "Restart the bridge?", "run"),
    ("write", "Comment on PR 5, then merge and deploy it?", "merge"),  # several: the floor's order
    ("write", "Comment on PR 5?", "write"),
    ("run", "Deploy 1.4?", "deploy"),
    ("run", "Start the tests and comment on PR 5?", "run"),  # a write says no more than a run
    ("merge", "Merge PR 5 and deploy it?", "merge"),  # a specific one stays
    ("push", "Push and merge it?", "push"),
    ("merge", "I merge PR 5 (update the plugin docs) into dev.", "merge"),  # no unmistakable install
    ("merge", "I merge PR 5 (update the plugin) into dev.", "merge"),
    ("write", "Update the plugin docs in PR 7?", "write"),
    ("write", "Add the release notes to PR 25?", "write"),  # a noun names no act
])
def test_a_declared_write_or_run_gives_way_to_another_action(declared: str, text: str, got: str) -> None:
    typed = askclass.lift(askclass.Typed("effect", declared, "o", "s"), askroute.named(text), text)
    assert typed == askclass.Typed("effect", got, "o", "s")


def test_long_hostile_texts_are_read_in_time() -> None:
    """No pattern backtracks badly: each piece repeated to 100000 characters."""
    pieces = ("wird ", "rolle ", "starte ", "PR ", "mich ", "add ", "drop ", "put ", "go ", "terraform ", "branch ",
              "creat", "update ", "spiele 1.", "räume\t", "kund", "neu", " ", "to ", "in main ", "helm  ", "E-Mail ", "gemergt ",
              "stop the ", "stop a b ", "take the x y bridge ", "file ", "revert the big ", "roll x ", "dienst x ", "commit 1a2b ",
              "run the deploy ", "merge button ")
    for piece in pieces:
        text = (piece * (100_000 // len(piece)))[:100_000]
        t0 = time.process_time()
        askclass.lift(askclass.Typed("approach"), askroute.named(text), text)
        askroute.decided(text, text, [], asked=text, described=(text,))
        assert time.process_time() - t0 < 3, piece


# --- ask_human, end to end --------------------------------------------------------------


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> _Client:
    c = _Client()
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    monkeypatch.setattr(stats, "bot_id", lambda: "bot")
    monkeypatch.setattr(trust, "pinned", lambda: True)
    return c


async def _ask(need: str, **kw: Any) -> dict[str, Any]:
    out = json.loads(await server.ask_human(need=need, human="dembaca", **kw))
    assert isinstance(out, dict)
    return out


async def test_a_merge_declared_write_is_a_merge_and_the_agent_is_told_why(client: _Client) -> None:
    out = await _ask("Go to update PR 27?", decision="I merge PR 27 into main.", answers=["go", "no-go"],
                     ask_class="effect", action="write", object="PR 27")
    assert (out["class"], out["action"]) == ("effect", "merge")
    assert out["class_set"] == 'effect/merge, not your effect/write: the ask says "merge"'


async def test_the_action_only_in_the_object_or_the_scope_counts(client: _Client) -> None:
    out = await _ask("Ticket aktualisieren?", ask_class="effect", action="write", object="Volume der Testdatenbank löschen")
    assert out["action"] == "delete" and '"löschen"' in out["class_set"]


async def test_an_object_that_only_names_the_thing_of_a_declared_merge_lifts_nothing(client: _Client) -> None:
    out = await _ask("Merge PR 5?", ask_class="effect", action="merge", object="o/r#5, branch fix/login-token")
    assert (out["class"], out["action"]) == ("effect", "merge") and "class_set" not in out


async def test_a_bare_go_ahead_makes_the_context_count(client: _Client) -> None:
    out = await _ask("Go ahead as described?", context="PR 28 is green. I merge it into main.", kind="question",
                     answers=["go", "no-go"])
    assert (out["kind"], out["class"], out["action"]) == ("approval", "effect", "merge")
    assert out["class_set"] == 'effect/merge, not approach: the ask says "merge"'


async def test_a_bare_go_ahead_makes_the_recommendation_count(client: _Client) -> None:
    out = await _ask("Machen wir es so wie vorgeschlagen?", recommendation="Ich rolle 1.4 heute aus.", kind="question")
    assert (out["class"], out["action"]) == ("effect", "deploy")


@pytest.mark.parametrize("decision", ["Go ahead?", "Machen wir es so?"])
async def test_a_bare_go_ahead_as_the_decision_counts_the_need_that_asks_nothing(client: _Client, decision: str) -> None:
    out = await _ask("Merge PR 118 into main. Then comment on the issue.", decision=decision, kind="question")
    assert (out["kind"], out["class"], out["action"]) == ("approval", "effect", "merge")
    need = "Merge PR 118 into main."
    assert need in askroute.decided(need, decision, []) and need not in askroute.decided(need, "Which color?", [])


async def test_a_question_that_says_what_it_asks_does_not_read_its_context(client: _Client) -> None:
    out = await _ask("Which color for the header?", context="PR 28 is merged; the token is new.", kind="question")
    assert out["class"] == "approach" and "class_set" not in out


async def test_a_refusal_of_a_lifted_question_names_the_word(client: _Client) -> None:
    three = await _ask("Den Dienst neu starten?", kind="question", answers=["a", "b", "c"])
    two = await _ask("Den Dienst neu starten?", kind="question", answers=["ja", "nein"])
    for out in (three, two):
        assert out["posted"] is False and 'effect/run, not approach: the ask says "neu starten"' in out["hint"]


async def test_a_queued_ask_says_it_too(client: _Client) -> None:
    await _ask("Which color?", kind="question")
    out = await _ask("Update PR 27: merge it?", ask_class="effect", action="write")
    assert out["queued"] and out["class_set"].startswith("effect/merge, not your effect/write")


def test_the_word_is_short_and_plain() -> None:
    for text, word in (("send **`@all`** [x](http://y) _z_ slack", "send all x http y z slack"),
                       ("send " + "z" * 38 + " slack", "send " + "z" * 35 + "…")):
        note = askclass.set_note(askclass.Typed("approach"), askroute.named(text), text).agent
        assert note == 'effect/write, not approach: the ask says "' + word + '"'
