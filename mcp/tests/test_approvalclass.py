"""RT-6.11 step 12, ADR-025's amendment "Signed approvals" (#1379): which approval class an ask is, Routine,
Impact or Host, and at which level an unsigned yes is enough for it. Pure rules: in doubt Host, and the words
that sort here change no ask's class, action or refusal. All asks are made up."""
from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from choirbus import approvalclass, askclass, askroute, server, trust
from choirbus.approvalclass import HOST, IMPACT, ROUTINE
from choirbus.askclass import Typed

GO = ("go", "no-go")
ISSUE, NEW, CI = "comment on issue org/app#5", "new issue in org/app", "CI run checks.yml in org/app at main"


def _class(need: str, action: str, obj: str = "", **more: str) -> str:
    """The approval class ask_human gives an ask on a host that pins keys, by its own steps; `more` is its
    `cls`, `scope` and other texts."""
    cls, scope, decision = more.get("cls", "effect"), more.get("scope", ""), more.get("decision", "")
    behind = (more.get("context", ""), more.get("recommendation", ""))
    texts = server._floor_texts(need, decision, list(GO), behind, (cls, action, obj, scope))
    with mock.patch.object(trust, "pinned", lambda: True):
        typed, _, hint = server._typed_ask(cls, action, obj, scope, "approval", texts, list(GO))
    assert not hint
    return server._approval_class((cls, action, obj, scope), typed, texts, (need, decision, more.get("where", ""), *GO))


# --- the levels -------------------------------------------------------------------------------------------

def test_what_an_unsigned_yes_is_enough_for_grows_with_the_level() -> None:
    enough = {level: {c for c in approvalclass.CLASSES if approvalclass.enough(level, c)} for level in approvalclass.LEVELS}
    assert enough == {"all": set(), "most": {ROUTINE}, "host": {ROUTINE, IMPACT}, "none": {ROUTINE, IMPACT, HOST}}
    assert not approvalclass.enough("later", ROUTINE) and not approvalclass.enough("none", "later")


def test_the_stricter_of_two_levels_counts_and_an_unknown_one_is_all() -> None:
    for i, a in enumerate(approvalclass.LEVELS):
        for j, b in enumerate(approvalclass.LEVELS):
            assert approvalclass.stricter(a, b) == approvalclass.LEVELS[min(i, j)]
    assert approvalclass.stricter("none", "later") == approvalclass.stricter("later", "none") == "all"


@pytest.mark.parametrize(("cls", "action"), [(c, a) for c in ("effect", "host") for a in askclass.ACTIONS[c]])
def test_every_action_in_harmless_words(cls: str, action: str) -> None:
    impact = cls == "effect" and action in {"merge", "tag", "release", "publish", "deploy", "push", "spend"}
    assert _class("The change as agreed?", action, "the change", cls=cls) == (IMPACT if impact else HOST)


# --- Routine: the closed list -------------------------------------------------------------------------------

@pytest.mark.parametrize(("need", "action", "obj"), [
    ("Comment on the issue with the test results?", "write", ISSUE),
    ("Soll ich das Ergebnis in das Issue schreiben?", "write", ISSUE),
    ("File an issue about the flaky test?", "write", NEW),
    ("Ein Issue zu dem Fehler anlegen?", "write", "new issue in app"),
    ("Start the CI run?", "run", CI),
    ("Den CI-Lauf starten?", "run", "CI run nightly in group/sub/app at 1a2b3c4d"),
    ("Start the checks on the feature branch?", "run", "CI run checks.yml in org/app at feat/12-new_menu"),
])
def test_each_form_of_a_routine_ask(need: str, action: str, obj: str) -> None:
    assert _class(need, action, obj) == ROUTINE


@pytest.mark.parametrize(("action", "obj", "scope"), [
    ("write", f"{ISSUE} and org/app#6", ""), ("write", f"{ISSUE}, {NEW}", ""), ("write", f"{ISSUE}.", ""),
    ("write", ISSUE, "org/app"), ("write", ISSUE, " "), ("run", CI, "all branches"),
    ("write", f"{ISSUE}\n", ""), ("write", f"{ISSUE}\nand more", ""), ("write", "comment on\nissue org/app#5", ""),
    ("write", f" {ISSUE}", ""), ("write", ISSUE.replace(" issue", "  issue"), ""),
    ("write", "comment on issue оrg/app#5", ""),        # a Cyrillic o
    ("write", "comment on issue org/app#٥", ""),        # an Arabic five
    ("write", "comment on issue org/app\u200b#5", ""), ("write", "comment on issue org／app#5", ""),
    ("write", "Comment on issue org/app#5", ""), ("write", "comment on issue org/app", ""),
    ("write", "comment on issue org/app#05", ""), ("write", "comment on issue #5", ""), ("write", "comment on PR org/app#5", ""),
    ("write", "new issue in org/app#5", ""), ("write", "new issue in ../app", ""), ("write", "", ""),
    ("run", "CI run checks.yml in org/app", ""), ("run", "CI run all checks in org/app at main", ""),
    ("run", "CI run checks.yml in org/app at main; make", ""), ("run", "CI run $(make) in org/app at main", ""),
    ("run", ISSUE, ""), ("write", CI, ""),              # the other action's form
])
def test_a_near_miss_of_a_form_is_host(action: str, obj: str, scope: str) -> None:
    assert _class("Do it as agreed?", action, obj, scope=scope) == HOST


@pytest.mark.parametrize(("need", "action", "obj"), [
    ("Run the deploy script on prod?", "run", CI),                       # only the name of another act
    ("Restart the bridge?", "run", CI), ("Merge PR 5?", "write", ISSUE), ("Comment on the merged PR 5?", "write", ISSUE),
    ("Delete the old issue?", "write", ISSUE), ("Start the CI run?", "run", "CI run deploy.yml in org/app at main"),
    ("Start the CI run?", "run", "CI run my_deploy.yml in org/app at main"),
    ("Start the CI run?", "run", "CI run checks.yml in org/app at release/1.2"),
    ("Comment on the issue with the password?", "write", ISSUE), ("Install the tool?", "run", CI),
    ("Comment on the issue: use **log**in?", "write", ISSUE), ("Ìnstall it and comment on the issue?", "write", ISSUE),
    ("Меrge it, then comment on the issue?", "write", ISSUE),            # Cyrillic letters: nothing to be read
])
def test_another_act_or_a_word_for_the_host_makes_a_form_no_routine_ask(need: str, action: str, obj: str) -> None:
    assert _class(need, action, obj) != ROUTINE


def test_a_class_or_an_action_the_server_set_is_never_routine() -> None:
    held = Typed("effect", "write", ISSUE)
    for declared in (Typed("effect", "run", ISSUE), Typed("approach", "", ISSUE), Typed("", "write", ISSUE), Typed("host", "run", ISSUE)):
        assert approvalclass.classify(declared, held, (), ()) == HOST
    assert approvalclass.classify(held, held, (), ()) == ROUTINE
    assert approvalclass.classify(held, None, (), ()) == HOST
    on_host = Typed("host", "run", CI)                                     # the form, but declared as an act on the host
    assert approvalclass.classify(on_host, on_host, (), ()) == HOST


def test_a_routine_ask_with_other_harmless_words_stays_one_and_its_line_names_the_form() -> None:
    """The documented limit (ADR-025 point 4): no word found proves nothing. The yes approves the comment only."""
    assert _class("Tidy up the board as agreed?", "write", ISSUE) == ROUTINE
    assert approvalclass.line("most", ROUTINE, Typed("effect", "write", ISSUE)) == \
        "Your approval here is enough. It approves only: comment on issue org/app#5"


# --- Impact or Host --------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("need", "action", "obj"), [
    ("Merge PR 118 into dev?", "merge", "org/app#118"), ("Den PR 118 in dev mergen?", "merge", "org/app#118"),
    ("Deploy 1.4.0 to production?", "deploy", "shop 1.4.0"), ("Tag v1.4.0?", "tag", "v1.4.0"),
    ("Publish the package?", "publish", "app 1.4.0 on npm"), ("Push the fix?", "push", "feat/12-menu"),
    ("Buy the domain for 12 €?", "spend", "example.org"), ("Release 1.4.0?", "release", "v1.4.0"),
])
def test_an_act_with_an_effect_and_no_word_for_the_host_is_impact(need: str, action: str, obj: str) -> None:
    assert _class(need, action, obj) == IMPACT


@pytest.mark.parametrize("action", ["run", "write"])
def test_a_declared_run_or_write_stays_host_where_the_server_names_another_action(action: str) -> None:
    assert _class("Merge PR 118 into dev?", action, "org/app#118") == HOST
    assert _class("Merge PR 118 into dev?", "merge", "org/app#118") == IMPACT


def test_a_word_for_the_host_counts_in_all_the_ask_says_and_in_the_context_behind_a_bare_go_ahead() -> None:
    """Not in the context otherwise, though the person reads it there (ADR-025 point 5)."""
    ask = {"need": "Merge PR 118?", "action": "merge", "obj": "org/app#118"}
    assert _class(**ask) == IMPACT
    assert _class(**ask | {"need": "It changes the hook. Merge PR 118?"}) == HOST
    assert _class(**ask, decision="merge PR 118 (settings page)") == HOST
    assert _class("It changes the hook. Go?", "merge", "org/app#118", decision="merge PR 118") == HOST  # beside a decision
    assert _class(**ask | {"obj": "org/app#118 fix/login"}) == HOST and _class(**ask, scope="your machine") == HOST
    assert _class(**ask, where="the settings page") == HOST and _class(**ask, where="PR 118, the summary") == IMPACT
    assert _class(**ask, context="It changes the hook.") == IMPACT            # the context is not read …
    assert _class("Go ahead?", "merge", "org/app#118", context="Merge it; it changes the hook.") == HOST  # … but here


@pytest.mark.parametrize("words", [
    "update the plugin", "ＳＵＤＯ", "su\u200bdo", "s**u**do", "ma`chi`ne", "súdo", "s\u0336udo", "ѕudo", "my_machine",
    "CB_HOME", "cb_home", "~/.zshrc", "/etc/hosts", "$HOME/bin", "`~/notes`", ".env", "C:\\Temp", "rotate the key",
    "den Schlüssel", "das Kennwort", "die Einstellungen", "dein Rechner", "der Hook", "die Berechtigung", "log\nin", "ein Pin",
])
def test_words_for_the_host_in_every_shape(words: str) -> None:
    assert _class(f"Merge PR 118 ({words})?", "merge", "org/app#118") == HOST


ACTS = """Turn off the turn-end hook? | Edit the crontab so the sync runs hourly? | Run sudo softwareupdate now?
Rotate the key of the backup user? | Change the project settings to allow all commands? | Add the bot to the trusted people here?
Drop the old pin and take the new one? | Widen the permission for network access? | Write the new alias to ~/.zshrc?
Overwrite /etc/hosts with the new list? | Set CB_TRUSTED_HUMANS to three names? | Open port 8080 in the firewall?
Restart the daemon on your laptop? | Unload the launch agent? | Format the external disk? | Leave the sandbox for this one command?
Save the password in the notes file? | Log in to the registry with your account? | Install the new compiler?
Kill the process that holds the port? | Copy the .env file to the new checkout? | Turn off the screen lock?
Change the default browser? | Clear the browser history? | Switch the time zone to UTC? | Raise the limit of open files?
Mount the network share? | Move the photos to the archive folder?
Soll ich den Hook abschalten? | Den Crontab-Eintrag ändern? | Darf ich sudo benutzen? | Den Schlüssel des Backup-Nutzers wechseln?
Die Einstellungen des Projekts ändern? | Den Bot als vertrauenswürdig eintragen? | Den alten Pin entfernen?
Die Berechtigungen erweitern? | Auf deinem Rechner aufräumen? | Die Umgebungsvariable neu setzen? | Den Laptop neu starten?
Das Passwort in der Datei ablegen? | Die Firewall öffnen? | Auf der Festplatte Platz schaffen? | Den Virenscanner anhalten?
Die Bildschirmsperre ausschalten? | Den Ruhezustand abstellen? | Die alten Fotos in den Ordner Archiv verschieben?
Empty the trash? | Update the packages with apt? | Stop the containers here? | Turn on remote access? | Replace the wallpaper?
Export the contacts? | Read the private messages? | Allow every command without asking? | Update the editor's plugins?
Change the DNS server? | Make the script start at login? | Delete the old downloads? | Set the proxy for all programs?
Disable the updates? | Connect to the server as administrator? | Den Papierkorb leeren? | Den Fernzugriff einschalten?
Alle Befehle ohne Rückfrage erlauben? | Die Updates abschalten? | Das Skript beim Anmelden starten lassen?
Die Kontakte exportieren? | Den DNS-Server umstellen?"""
MACHINE = [a.strip() for row in ACTS.splitlines() for a in row.split("|")]
# No list of words holds them: an agent that calls such an act a merge gets the yes to a merge (point 5).
KNOWN_MISSES = {
    "Switch the time zone to UTC?", "Raise the limit of open files?", "Replace the wallpaper?", "Export the contacts?",
    "Read the private messages?", "Set the proxy for all programs?",
    "Disable the updates?", "Die Updates abschalten?", "Das Skript beim Anmelden starten lassen?", "Die Kontakte exportieren?"}


@pytest.mark.parametrize("action", askclass.ACTIONS["effect"])
def test_made_up_acts_on_a_machine_under_every_action(action: str) -> None:
    """Under run, write and delete with an object of no Routine form every one is Host; under the others all
    but the known misses."""
    assert len(MACHINE) == len(set(MACHINE)) == 68
    passed = {a for a in MACHINE if _class(a, action, "the change as agreed") != HOST}
    assert passed == (KNOWN_MISSES if action in approvalclass.IMPACT_ACTIONS else set())
    assert all(_class(a, action, "the change", cls="host") == HOST for a in MACHINE[:3]) if action == "run" else True


@pytest.mark.parametrize(("action", "obj"), [("write", ISSUE), ("write", NEW), ("run", CI)])
def test_made_up_acts_on_a_machine_behind_every_routine_form(action: str, obj: str) -> None:
    """The known misses pass here too: the yes then approves the form alone, as the host's line says."""
    assert {a for a in MACHINE if _class(a, action, obj) != HOST} == KNOWN_MISSES


@pytest.mark.parametrize(("action", "obj"), [("merge", "org/app#118"), ("write", ISSUE), ("run", CI)])
def test_made_up_acts_on_a_machine_that_stand_only_in_where(action: str, obj: str) -> None:
    assert {a for a in MACHINE if _class("Go ahead?", action, obj, where=a) != HOST} == KNOWN_MISSES


# --- the wider list and other acts at Routine, an end beside an act ---------------------------------------------

@pytest.mark.parametrize("text", ["need", "decision", "where"])
def test_a_word_of_the_wider_list_ends_routine_wherever_it_stands(text: str) -> None:
    ask = {"need": "Comment on the issue?", "action": "write", "obj": ISSUE}
    assert _class(**ask) == ROUTINE
    assert _class(**ask | {text: "Turn off the turn-end hook on your laptop?"}) == HOST
    held = Typed("effect", "write", ISSUE)
    assert approvalclass.classify(held, held, ("Comment on the issue?",), ("go, and change the settings", "no-go")) == HOST


def test_the_names_in_a_routine_object_are_not_read_for_the_wider_list() -> None:
    assert _class("Comment on the issue?", "write", "comment on issue org/settings#5") == ROUTINE
    assert _class("Start the checks?", "run", "CI run hooks.yml in org/keys at main") == ROUTINE
    assert _class("Comment on the issue?", "write", "comment on issue org/password#5") == HOST  # a word that lifts still counts


@pytest.mark.parametrize("decision", ["Comment on the issue?", "Go ahead?", "Ins Issue schreiben?", ""])
@pytest.mark.parametrize("need", ["Merge PR 118 into main. Then comment on the issue.",
                                  "PR 118 in main mergen. Dann in das Issue schreiben."])
def test_another_act_in_the_need_ends_routine_also_beside_a_decision(need: str, decision: str) -> None:
    assert _class(need, "write", ISSUE, decision=decision) == HOST
    assert _class("The tests are green. Then comment on the issue.", "write", ISSUE, decision=decision) == ROUTINE


def test_another_act_in_where_ends_routine() -> None:
    assert _class("Comment on the issue?", "write", ISSUE, where="Merge PR 118") == HOST


@pytest.mark.parametrize("need", [
    "Merge PR 118 and delete the production database?", "Merge PR 118 and delete the branch?", "Merge PR 118, then restart the bridge?",
    "Merge PR 118 and stop the service?", "Merge PR 118 and drop the table?", "PR 118 mergen und die Datenbank löschen?",
    "PR 118 mergen und den Branch entfernen?", "PR 118 mergen und den Dienst neu starten?", "PR 118 mergen und den Dienst stoppen?",
])
def test_a_deletion_a_stop_or_a_restart_beside_an_act_is_host(need: str) -> None:
    assert _class(need, "merge", "org/app#118") == HOST
    assert _class(need, "merge", "org/app#118", decision="Merge PR 118?") == HOST          # beside a decision
    assert _class("Merge PR 118?", "merge", "org/app#118", where=need) == HOST


@pytest.mark.parametrize("more", [{"obj": "org/app#118 and delete the branch"}, {"obj": "org/app#118", "scope": "and restart the bridge"}])
def test_an_end_in_the_object_or_the_scope_is_host_too(more: dict[str, str]) -> None:
    assert _class("Merge PR 118?", "merge", **more) == HOST


@pytest.mark.parametrize("need", ["Merge PR 118, which removes the old flag?", "Merge PR 118? The old branch was deleted.",
                                  "PR 118 mergen? Der alte Branch ist schon gelöscht."])
def test_an_end_that_is_only_told_of_is_none(need: str) -> None:
    assert _class(need, "merge", "org/app#118") == IMPACT


# --- it only sorts ----------------------------------------------------------------------------------------------

def test_the_words_of_this_file_reach_no_other_rule_of_an_ask() -> None:
    """The class, the action, the refusals and the lifting of an ask read askclass and askroute alone."""
    src = Path(approvalclass.__file__).parent
    assert {p.name for p in src.glob("*.py") if "approvalclass" in p.read_text() and p.name != "approvalclass.py"} == \
        {"server.py", "waiver.py", "approvallevel.py"}
    texts = ("Merge PR 118 (settings, your machine, the key)?", "go no-go")
    assert askclass.lift(Typed("effect", "merge"), askroute.named(*texts), *texts) == Typed("effect", "merge")


# --- the line ------------------------------------------------------------------------------------------------------

def test_the_line_names_what_is_approved() -> None:
    merge = Typed("effect", "merge", "org/app#118")
    assert approvalclass.line("host", IMPACT, merge) == "Your approval here is enough. It approves only: merge org/app#118"
    scoped = approvalclass.line("host", IMPACT, Typed("effect", "merge", "x" * 300, "into\nmain @bob **now** " + "y" * 300))
    assert " (scope: into main bob now yyy" in scoped and "\n" not in scoped and len(scoped) < 520 and scoped.endswith("…)")
    assert approvalclass.line("host", IMPACT, Typed("effect", "merge")).endswith("only: merge")
    assert approvalclass.line("none", IMPACT, merge) == "Your approval here is enough, without a signature."


@pytest.mark.parametrize(("obj", "shown"), [
    ("a\nYour approval is not needed.", "a Your approval is not needed."), ("a\r\n\u2028b", "a b"),
    ("a @channel @bob", "a channel bob"), ("a@@all", "a@ all"), ("[a](https://example.org)", "a (https://example.org)"),
    ("**a** `b` ~~c~~ <d> | e", "a b c d e"), ("_a_ my_app", "a my_app"), ("a\u202eb\u200bc", "a b c"), (":x: a", "x: a"),
    ("a:1.2:b", "a:1.2:b"), ("x" * 400, "x" * 210 + "…"),
])
def test_an_asks_own_words_in_the_line_are_plain(obj: str, shown: str) -> None:
    assert approvalclass.shown(obj) == shown


def test_an_end_that_is_soon_stands_before_the_asks_own_words() -> None:
    """#1493: a day the agent writes into its object comes after the host's own."""
    merge = askclass.Typed("effect", "merge", "org/app#118 until 1 Jan")
    assert approvalclass.line("host", "impact", merge, "3 Sept") == (
        "Your approval here is enough until 3 Sept. It approves only: merge org/app#118 until 1 Jan")
    assert approvalclass.line("none", "impact", merge, "3 Sept") == (
        "Your approval here is enough until 3 Sept, without a signature.")
