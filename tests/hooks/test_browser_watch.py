"""The console's browser test turns red where a page goes wrong beside its steps, and its helpers do not pass over what
they did not see (#1810): dev/compose/browser/watch.py, conftest.py and steps.py. No stack and no browser: conftest.py
runs in a pytest of its own with a made-up browser, steps.py with a made-up page."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

BROWSER = Path(__file__).resolve().parents[2] / "dev" / "compose" / "browser"
CONSOLE = "http://localhost:8747"
SEND = f"{CONSOLE}/v1/trust/send"
FREE = "some free text"


def _load(name: str, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, BROWSER / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


# --- what a page may get from the console -----------------------------------------------

@pytest.fixture
def watch_module(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    _load("scrub", monkeypatch)
    return _load("watch", monkeypatch)


def _answer(module: ModuleType, status: int, method: str, url: str, home: str | None = "lab", state: str = "refused") -> Any:
    watch = module.Watch(CONSOLE)
    sent = None if home is None else json.dumps({"home": home, "envelope": FREE})
    watch.answered(status, method, url, lambda: sent, lambda: json.dumps({"state": state, "error": FREE}).encode())
    return watch


@pytest.mark.parametrize(("status", "method", "url"), [
    (200, "GET", f"{CONSOLE}/v1/stats"), (302, "GET", f"{CONSOLE}/login"), (429, "GET", f"{CONSOLE}/v1/keys"),
    (429, "POST", f"{CONSOLE}/v1/homes/act"), (403, "POST", SEND), (500, "GET", "http://localhost:8081/realms/x")])
def test_what_a_sound_console_answers_is_no_fault(watch_module: ModuleType, status: int, method: str, url: str) -> None:
    _answer(watch_module, status, method, url).check()


@pytest.mark.parametrize(("status", "method", "url", "home", "state"), [
    (500, "GET", f"{CONSOLE}/v1/stats", "lab", "x"), (401, "GET", f"{CONSOLE}/v1/me", "lab", "x"),
    (404, "GET", f"{CONSOLE}/assets/a.js", "lab", "x"), (503, "POST", SEND, "lab", "refused"),
    (403, "GET", SEND, "lab", "refused"), (403, "POST", f"{CONSOLE}/v1/keys/act", "lab", "refused"),
    (403, "POST", SEND, "lab", "login_stale"), (403, "POST", SEND, "browser-17", "refused"),
    (403, "POST", SEND, "browser-first-17", "refused"), (403, "POST", SEND, None, "refused")])
def test_any_other_refusal_is_a_fault(watch_module: ModuleType, status: int, method: str, url: str,
                                      home: str | None, state: str) -> None:
    with pytest.raises(watch_module.PageFault, match=str(status)):
        _answer(watch_module, status, method, url, home, state).check()


@pytest.mark.parametrize(("status", "method", "url", "home", "state", "fault"), [
    (403, "POST", SEND, "browser-17", "refused", False), (403, "POST", SEND, "lab", "refused", False),
    (403, "POST", SEND, "browser-18", "refused", True), (403, "POST", SEND, None, "refused", True),
    (403, "POST", SEND, "browser-17", "login_stale", True), (403, "GET", SEND, "browser-17", "refused", True),
    (403, "POST", f"{CONSOLE}/v1/keys/act", "browser-17", "refused", True), (500, "POST", SEND, "browser-17", "refused", True)])
def test_homes_of_other_tests_may_refuse_a_setting_only_where_the_test_said_so(
        watch_module: ModuleType, status: int, method: str, url: str, home: str | None, state: str, fault: bool) -> None:
    watch = watch_module.Watch(CONSOLE)
    watch.agents_only_in("browser-18")
    sent = None if home is None else json.dumps({"home": home, "envelope": FREE})
    watch.answered(status, method, url, lambda: sent, lambda: json.dumps({"state": state}).encode())
    if not fault:
        return watch.check()
    with pytest.raises(watch_module.PageFault, match=str(status)):
        watch.check()


def _refusals(module: ModuleType, *answers: tuple[int, str, str, str | None, str]) -> int:
    """How many of these answers are faults for a test that itself refuses one send to browser-18."""
    watch, faults = module.Watch(CONSOLE), 0
    watch.one_refusal_in("browser-18")
    for status, method, url, home, state in answers:
        sent = None if home is None else json.dumps({"home": home, "envelope": FREE})
        body = json.dumps({"state": state}).encode()
        watch.answered(status, method, url, lambda sent=sent: sent, lambda body=body: body)
        try:
            watch.check()
        except module.PageFault:
            faults += 1
    return faults


def test_the_refusal_a_test_makes_up_is_expected_once(watch_module: ModuleType) -> None:
    made_up = (403, "POST", SEND, "browser-18", "refused")
    assert _refusals(watch_module, made_up) == 0
    assert _refusals(watch_module, made_up, made_up) == 1, "the second one is the console's own"


@pytest.mark.parametrize("other", [
    (403, "POST", SEND, "browser-17", "refused"), (403, "POST", SEND, None, "refused"),
    (403, "POST", SEND, "browser-18", "login_stale"), (500, "POST", SEND, "browser-18", "refused"),
    (403, "POST", f"{CONSOLE}/v1/keys/act", "browser-18", "refused")])
def test_no_other_answer_passes_for_the_refusal_a_test_makes_up(watch_module: ModuleType, other: Any) -> None:
    assert _refusals(watch_module, other, (403, "POST", SEND, "browser-18", "refused")) == 1


def test_a_fault_shows_no_query_no_home_and_of_the_body_the_state_word(watch_module: ModuleType) -> None:
    with pytest.raises(watch_module.PageFault) as fault:
        _answer(watch_module, 403, "POST", f"{SEND}?code=abcdefgh", "browser-17", "refused").check()
    assert str(fault.value) == f"the page went wrong: 403 POST {SEND} (refused)"


def test_an_answer_that_cannot_be_read_is_a_fault_without_the_error_s_text(watch_module: ModuleType) -> None:
    def broken() -> bytes:
        raise RuntimeError(FREE)
    watch = watch_module.Watch(CONSOLE)
    watch.answered(403, "POST", SEND, lambda: json.dumps({"home": "lab"}), broken)
    with pytest.raises(watch_module.PageFault) as fault:
        watch.check()
    assert "could not be read" in str(fault.value) and FREE not in str(fault.value)


def test_the_answers_allowed_for_1883_are_counted(watch_module: ModuleType) -> None:
    watch = watch_module.Watch(CONSOLE)
    for _ in range(3):
        watch.answered(429, "GET", f"{CONSOLE}/v1/keys", lambda: None, lambda: b"")
    assert watch.notes()[1:] == ["answers with 429, allowed until #1883 is fixed: 3"]


def test_the_expected_refusals_are_told_and_a_fault_only_once(watch_module: ModuleType) -> None:
    watch = _answer(watch_module, 403, "POST", SEND)
    assert watch.notes()[0] == f"what the console refused the page: 403 POST {SEND} (refused)"
    assert watch.notes()[1].startswith("refused settings: 1 requests for 1 different homes, 0 of them made by these tests")
    watch.page_error("TypeError", None)
    with pytest.raises(watch_module.PageFault):
        watch.check()
    watch.check()


@pytest.mark.parametrize(("name", "stack", "said"), [
    ("TypeError", f"TypeError: {FREE}\n    at f ({CONSOLE}/assets/a.js:1:234)\n    at g ({CONSOLE}/b.js:5:6)",
     f"uncaught TypeError at {CONSOLE}/assets/a.js:1:234"),
    ("Error", f"Error: {FREE}\n    at {CONSOLE}/assets/a.js?code=abcdefgh:1:2", f"uncaught Error at {CONSOLE}/assets/a.js:1:2"),
    ("Error", f"Error: {FREE} {CONSOLE}/x.js:1:2", "uncaught Error at a place it does not tell"),
    (FREE, None, "uncaught an error of no plain type at a place it does not tell"),
    (None, "", "uncaught an error of no plain type at a place it does not tell")])
def test_a_page_s_error_shows_its_type_and_place_alone(watch_module: ModuleType, name: str | None, stack: str | None,
                                                       said: str) -> None:
    watch = watch_module.Watch(CONSOLE)
    watch.page_error(name, stack)
    with pytest.raises(watch_module.PageFault) as fault:
        watch.check()
    assert str(fault.value) == f"the page went wrong: {said}"


# --- conftest.py, in a pytest of its own ----------------------------------------------------

STUBS = {
    "smoke_common.py": f"CONSOLE = {CONSOLE!r}\n",
    "steps.py": """
import os, time

dropped = []

def picture_of_failure(page, name):
    if "picture hangs" in os.environ["WRONG"]:
        time.sleep(60)
    if "slow pictures" in os.environ["WRONG"]:
        time.sleep(1.5)
    return f"picture {name}"

def drop_passkeys(user):
    print(f"keys of {user} dropped")
    dropped.append(user)
    if user in os.environ["WRONG"] and dropped.count(user) > 1:     # at the end, not where the test begins
        raise RuntimeError("no keys dropped")
""",
    "agents.py": """
import os

class BusAgent:
    def __init__(self, name, person, home, **env):     # `host`: a test may start it as its session's host
        self.name = name
    def start(self):
        return self
    def end(self):
        print(f"{self.name} told to end")
    def stop(self):
        print(f"{self.name} stopped")
        if self.name in os.environ["WRONG"]:
            raise RuntimeError("not stopped")
""",
    "playwright/__init__.py": "",
    "playwright/sync_api.py": "",
    "test_it.py": f'''
import os, threading, time
from types import SimpleNamespace as Any
import pytest

WRONG = os.environ["WRONG"]

class Context:
    def __init__(self):
        self.calls, self.pages, self.at_the_end = {{}}, ["a page"], ""
    def on(self, event, call):
        self.calls[event] = call
    def goes_wrong(self, how):
        if how == "answer":
            self.calls["response"](Any(status=500, url="{CONSOLE}/v1/stats?a=b", body=lambda: b"{FREE}",
                                       request=Any(method="GET", post_data=None)))
        elif how == "error":
            self.calls["weberror"](Any(error=Any(name="TypeError", stack=None)))
        elif how == "hangs":
            time.sleep(60)
        elif how == "close":
            raise RuntimeError("not closed")
    def close(self):
        print("a browser ended")
        self.goes_wrong(self.at_the_end)

@pytest.fixture(scope="session")
def chromium():
    return Any(new_context=lambda **how: Context())

@pytest.fixture(scope="session")
def stack():
    pass

def test_before():
    assert "before" not in WRONG, "the reason of the one before"

def test_it(new_context, agent, no_passkeys):
    typed = os.environ["TYPED"]
    threading.Thread(target=lambda text: time.sleep(30), args=(typed,), daemon=True).start()
    for n in "ab":
        agent("carol", n)
        no_passkeys(f"user-{{n}}")
    first, second = new_context(), new_context()
    how, when = WRONG.split()[:2]
    if when == "late":
        first.at_the_end = how
    else:
        second.goes_wrong(how)
    assert "fails" not in WRONG
''',
}
TYPED = "typed-" + "into-a-field"


def _run(folder: Path, wrong: str, **constants: float) -> subprocess.CompletedProcess[str]:
    for name in ("conftest.py", "watch.py", "scrub.py"):
        (folder / name).write_text((BROWSER / name).read_text())
    conftest = (folder / "conftest.py").read_text()
    for name, value in constants.items():
        assert conftest.count(f"\n{name} = ") == 1
        conftest = conftest.replace(f"\n{name} = ", f"\n{name} = {value} or ")
    (folder / "conftest.py").write_text(conftest)
    for name, text in STUBS.items():
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_text(text)
    (folder / "pytest.ini").write_text("[pytest]\naddopts = -s --tb=short -rN\ntimeout = 2\ntimeout_method = signal\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")} | {"WRONG": wrong, "TYPED": TYPED}
    return subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-c", "pytest.ini", "test_it.py"],
                          cwd=folder, env=env, capture_output=True, text=True, timeout=50, check=False)


def _all_ended(said: str) -> bool:
    return (said.count("a browser ended") == 2 and said.count("browser-1 stopped") == said.count("browser-2 stopped") == 1
            and said.count("keys of user-a dropped") == said.count("keys of user-b dropped") == 2)


@pytest.mark.parametrize(("wrong", "result"), [
    ("nothing early", "2 passed"), ("answer early", "1 failed, 1 passed"), ("error early", "1 failed, 1 passed"),
    ("answer late", "2 passed, 1 error"), ("error late", "2 passed, 1 error")])
def test_a_page_that_goes_wrong_turns_the_run_red(tmp_path: Path, wrong: str, result: str) -> None:
    run = _run(tmp_path, wrong)
    assert f"= {result} in " in run.stdout, run.stdout + run.stderr
    assert run.returncode == (0 if result == "2 passed" else 1)
    assert _all_ended(run.stdout)
    assert result == "2 passed" or "PageFault: the page went wrong: " in run.stdout
    assert run.stdout.count("picture failure-test_it-") == (2 if "failed" in result else 0)
    assert FREE not in run.stdout


@pytest.mark.parametrize(("wrong", "said"), [
    ("close late", "not closed"), ("nothing early browser-1", "not stopped"), ("nothing early user-a", "no keys dropped")])
def test_what_does_not_end_is_reported_and_the_rest_is_ended(tmp_path: Path, wrong: str, said: str) -> None:
    run = _run(tmp_path, wrong)
    assert run.returncode == 1 and said in run.stdout
    assert _all_ended(run.stdout), run.stdout


@pytest.mark.parametrize(("wrong", "result"), [
    ("hangs early before", "2 failed"), ("hangs late before", "1 failed, 1 passed, 1 error"),
    ("hangs late before fails", "2 failed, 1 error"),       # after a failure pytest-timeout sets no limit any more
    ("hangs early before picture hangs", "2 failed")])
def test_a_test_that_hangs_ends_by_its_limit_and_the_others_reasons_are_told(tmp_path: Path, wrong: str, result: str) -> None:
    run = _run(tmp_path, wrong, TEARDOWN_SEC=2, PICTURE_SEC=2)
    assert f"= {result} in " in run.stdout, run.stdout + run.stderr
    assert "the reason of the one before" in run.stdout and re.search(r"Timeout \(>2(\.0)?s\) from pytest-timeout", run.stdout)
    assert _all_ended(run.stdout), run.stdout
    assert ("no picture of the page: it took too long" in run.stdout) is ("picture" in wrong)
    assert "Stack of Thread" in run.stdout, "the case is that pytest-timeout shows the other threads"
    assert TYPED not in run.stdout + run.stderr


def test_all_agents_are_told_to_end_before_one_is_waited_for(tmp_path: Path) -> None:
    said = _run(tmp_path, "nothing early").stdout
    assert said.index("browser-2 told to end") < said.index("browser-1 stopped")


def test_the_pictures_of_a_failed_test_share_one_limit(tmp_path: Path) -> None:
    """Two pages whose pictures take 1.5 s each, under a limit of 2 s: the second one is cut off."""
    run = _run(tmp_path, "error early slow pictures", PICTURE_SEC=2)
    assert "picture failure-test_it-1" in run.stdout and "picture failure-test_it-2" not in run.stdout, run.stdout
    assert "no picture of the page: it took too long" in run.stdout and _all_ended(run.stdout)


def test_no_test_begins_when_its_limit_would_end_after_run_sh_s(tmp_path: Path) -> None:
    run = _run(tmp_path, "nothing early", ALL_SEC=91)
    assert "not begun: the tests before it took too long" in run.stdout and "= 2 errors in " in run.stdout


def test_the_limits_fit_into_run_sh_s() -> None:
    # the part without a name: the parts that name themselves carry their own limit, and conftest.py's budget is the
    # shared run's alone
    minutes = re.search(r'^TESTS_LIMIT=(\d+)', (BROWSER / "run.sh").read_text(), re.MULTILINE)
    all_of_them = re.search(r"^ALL_SEC = (\d+)", (BROWSER / "conftest.py").read_text(), re.MULTILINE)
    assert minutes and all_of_them and int(all_of_them[1]) < int(minutes[1]) * 60


@pytest.mark.parametrize(("fails", "tries", "code"), [("", 1, 0), ("1", 2, 0), ("12", 2, 1)])
def test_the_browser_is_fetched_a_second_time_and_must_start(tmp_path: Path, fails: str, tries: int, code: int) -> None:
    tool = tmp_path / "tool"
    tool.write_text(f"""#!/bin/sh
if [ "$1" = python ]; then echo it starts; exit; fi
echo "$@" >> {tmp_path}/tries
case "{fails}" in *$(($(wc -l < {tmp_path}/tries)))*) exit 1 ;; esac
""")
    (tmp_path / "timeout").write_text("#!/bin/sh\nshift 2\nexec \"$@\"\n")
    for made in ("tool", "timeout"):
        (tmp_path / made).chmod(0o755)
    run = subprocess.run([str(BROWSER / "install.sh"), str(tool)], capture_output=True, text=True, timeout=30, check=False,
                         env={"PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert run.returncode == code, run.stdout + run.stderr
    assert (tmp_path / "tries").read_text().splitlines() == ["playwright install --only-shell chromium"] * tries
    assert ("it starts" in run.stdout) is (code == 0)


def test_a_failed_assert_shows_no_value(tmp_path: Path) -> None:
    """With the browser tests' own pytest.ini: what a call in an assert gave may be a service's log."""
    (tmp_path / "pytest.ini").write_text((BROWSER / "pytest.ini").read_text())
    (tmp_path / "browser_it.py").write_text(
        f"def log():\n    return ' '.join({FREE.split()!r})\n\n\ndef test_it():\n    assert not log(), 'the reason'\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    run = subprocess.run([sys.executable, "-m", "pytest", "-c", "pytest.ini", "browser_it.py"], cwd=tmp_path, env=env,
                         capture_output=True, text=True, timeout=50, check=False)
    assert "= 1 failed in " in run.stdout and "the reason" in run.stdout, run.stdout + run.stderr
    assert FREE not in run.stdout + run.stderr


# --- the steps ------------------------------------------------------------------------------

OWN = "made-up-value-of-this-stack"


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    def stub(name: str, **has: object) -> None:
        module = ModuleType(name)
        vars(module).update(has)
        monkeypatch.setitem(sys.modules, name, module)

    def nothing(*_args: object) -> None:
        raise AssertionError("not in this test")

    stub("playwright")
    stub("playwright.sync_api", Error=type("Error", (Exception,), {}), expect=nothing,
         **dict.fromkeys(("BrowserContext", "Locator", "Page"), object))
    stub("approve")
    stub("smoke_common", CONSOLE=CONSOLE, ISSUER="http://localhost:8081/realms/x",
         HERE=tmp_path / "compose", PROJECT="choirbus-test", **dict.fromkeys(   # `service`: the stack's folder and name
             ("_owned", "authd_log", "console_browser", "console_fetch", "homes_act", "homes_list"), nothing))
    for name in ("logcheck", "scrub", "pictures"):
        _load(name, monkeypatch)
    module = _load("steps", monkeypatch)
    monkeypatch.setattr(module, "SCREENSHOTS", tmp_path / "screenshots")
    monkeypatch.setattr(module.logcheck, "own_secrets", lambda _compose: {OWN: "a page"})
    monkeypatch.setattr(module, "person_session", lambda _user: "a session")
    monkeypatch.setattr(module.time, "sleep", lambda _sec: None)
    return module


class _Page:
    """A page that shows `before`, and `after` once its picture was taken."""

    def __init__(self, before: str = "Manage", after: str | None = None, url: str = f"{CONSOLE}/?view=homes",
                 passwords: int = 0) -> None:
        self.url, self.frames, self.shown, self.passwords = url, ["main"], before, passwords
        self.after = before if after is None else after

    def title(self) -> str:
        return "Choirbus"

    def locator(self, what: str) -> Any:
        return SimpleNamespace(count=lambda: self.passwords, inner_text=lambda timeout: self.shown)

    def evaluate(self, _script: str) -> list[str]:
        return []

    def screenshot(self, **_how: object) -> bytes:
        self.shown = self.after
        return b"a picture"


def test_a_page_with_nothing_to_hide_is_pictured(steps: ModuleType) -> None:
    assert steps.screenshot(_Page(), "homes").read_bytes() == b"a picture"


@pytest.mark.parametrize("page", [
    _Page(f"it says {OWN} here"), _Page(after=f"it says {OWN} here"), _Page("your code: BCDF-GHJK"), _Page(passwords=1),
    _Page(url="http://localhost:8081/realms/x"), _Page(url=f"{CONSOLE}/?state=abcdefgh")])
def test_a_refused_picture_fails_the_test_and_names_only_the_kind(steps: ModuleType, page: _Page) -> None:
    with pytest.raises(steps.StepFailed) as failed:
        steps.screenshot(page, "homes")
    assert str(failed.value).startswith("no picture homes: it ")
    assert not any(word in str(failed.value) for word in (OWN, "BCDF", "8081", "abcdefgh"))
    assert not steps.SCREENSHOTS.exists()
    assert steps.picture_of_failure(page, "homes").startswith("no picture of the page: it ")


def test_a_page_that_cannot_be_looked_at_fails_the_test_without_the_error_s_text(steps: ModuleType) -> None:
    page = _Page()
    page.title = lambda: (_ for _ in ()).throw(RuntimeError(FREE))  # type: ignore[method-assign]
    with pytest.raises(steps.StepFailed, match=r"could not be looked at \(RuntimeError\)") as failed:
        steps.screenshot(page, "homes")
    assert FREE not in str(failed.value)


def test_signed_patterns_that_were_not_there_are_not_forgotten(steps: ModuleType) -> None:
    steps.forget_signed_patterns(SimpleNamespace(evaluate=lambda _script: 1))
    with pytest.raises(steps.StepFailed, match="kept no signed pattern"):
        steps.forget_signed_patterns(SimpleNamespace(evaluate=lambda _script: 0))


@pytest.mark.parametrize("retired", [True, False])
def test_whether_a_home_is_retired_waits_out_the_login_service_s_limit(steps: ModuleType, monkeypatch: pytest.MonkeyPatch,
                                                                       retired: bool) -> None:
    answers = iter([(429, "slow down"), (200, {"owned": [{"name": "a", "retired": retired}]})])
    monkeypatch.setattr(steps, "homes_list", lambda _session: next(answers))
    assert steps.is_retired("carol", "a") is retired


def test_a_home_that_is_not_listed_is_no_home_that_is_not_retired(steps: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(steps, "homes_list", lambda _session: (200, {"owned": []}))
    with pytest.raises(steps.StepFailed, match="does not list"):
        steps.is_retired("carol", "a")


def test_the_logins_a_person_got_credentials_for(steps: ModuleType) -> None:
    def line(**more: object) -> str:
        return json.dumps({"event": "issued", "path": "person-member", "person": "person-carol-x", "login": "one", **more})
    log = "\n".join([line(), line(login="two"), line(), line(event="refused"), line(path="agent"),
                      line(person="person-alice-x"), "plain text", "[1]"])
    assert steps.logins_in(log, "carol") == ["one", "two", "one"]


def test_new_logins_are_a_number(steps: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    log = "\n".join(json.dumps({"event": "issued", "path": "person-member", "person": "person-carol-x", "login": login})
                    for login in ("one", "two", "two", "three"))
    monkeypatch.setattr(steps, "authd_log", lambda _since: log)
    assert steps.logins_since("then", "carol") == {"one", "two", "three"}
    assert steps.new_logins("then", "carol", {"one"}) == 2


def test_a_new_session_is_not_the_one_before(steps: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    steps._sessions["carol"] = (0.0, "old")
    asked: list[bool] = []
    monkeypatch.setattr(steps, "person_session", lambda user: asked.append(user in steps._sessions))
    steps.new_session("carol")
    assert asked == [False]


PRIVATE = "the-private-" + "key-of-a-passkey"


class _Cdp:
    """A virtual authenticator's end of the browser's protocol."""

    def __init__(self, passkeys: list[dict[str, Any]], quotes: bool = False) -> None:
        self.passkeys, self.quotes, self.verified = passkeys, quotes, True

    def send(self, what: str, how: dict[str, Any] | None = None) -> dict[str, Any]:
        if what == "WebAuthn.addCredential":
            assert how
            if self.quotes:
                raise RuntimeError(f"cannot add {how}")
            self.passkeys.append(how["credential"])
        elif what == "WebAuthn.setUserVerified":
            assert how
            self.verified = how["isUserVerified"]
        return {"authenticatorId": "one", "credentials": self.passkeys}


def _authenticator(steps: ModuleType, cdp: _Cdp) -> Any:
    return steps.Authenticator(SimpleNamespace(context=SimpleNamespace(new_cdp_session=lambda _page: cdp)))


def test_a_shared_passkey_is_in_both_browsers(steps: ModuleType) -> None:
    passkey = {"credentialId": "a", "rpId": "localhost", "privateKey": PRIVATE, "signCount": 3}
    second = _Cdp([])
    other = _authenticator(steps, second)
    assert _authenticator(steps, _Cdp([passkey])).share_with(other) is None, "nothing of it is returned"
    assert second.passkeys == [passkey]
    assert (other.relying_parties(), other.signatures()) == (["localhost"], 3)


def test_a_passkey_that_cannot_be_shared_is_not_in_the_error(steps: ModuleType) -> None:
    first = _authenticator(steps, _Cdp([{"credentialId": "a", "privateKey": PRIVATE}]))
    with pytest.raises(steps.StepFailed) as failed:
        first.share_with(_authenticator(steps, _Cdp([], quotes=True)))
    assert str(failed.value) == "the passkeys did not get into the other browser (RuntimeError)"
    # nor does pytest show the first error above it
    assert failed.value.__cause__ is None and failed.value.__suppress_context__


def test_a_refusing_person_is_asked_again_later(steps: ModuleType) -> None:
    cdp = _Cdp([])
    one = _authenticator(steps, cdp)
    one.refuse()
    assert cdp.verified is False
    one.refuse(False)
    assert cdp.verified is True


class _Asking:
    """A page whose requests go past what a test hung in."""

    def __init__(self) -> None:
        self.seen: list[Any] = []
        self.answers: Any = None

    def on(self, event: str, call: Any) -> None:
        assert event == "request"
        self.seen.append(call)

    def route(self, _pattern: str, answers: Any) -> None:
        self.answers = answers

    def asks(self, method: str, path: str) -> str:
        for call in self.seen:
            call(SimpleNamespace(method=method, url=f"{CONSOLE}{path}"))
        did: list[str] = []
        if self.answers and path == "/v1/trust/own":
            self.answers(SimpleNamespace(abort=lambda: did.append("fails"), continue_=lambda: did.append("goes on")))
        return "".join(did)


def test_the_own_settings_cannot_be_read_until_try_again(steps: ModuleType) -> None:
    page = _Asking()
    steps.fail_own_reading(page)
    assert [page.asks("GET", path) for path in ("/v1/trust/own", "/v1/keys", "/v1/trust/own")] == ["fails", "", "fails"]
    page.asks("POST", "/v1/trust/own/retry")
    assert [page.asks("GET", "/v1/trust/own") for _ in range(2)] == ["goes on", "goes on"]


def test_only_the_settings_a_page_sends_are_counted(steps: ModuleType) -> None:
    page = _Asking()
    sent = steps.count_sent(page)
    for method, path in (("GET", "/v1/trust/own"), ("POST", "/v1/keys/act"), ("GET", "/v1/trust/send")):
        page.asks(method, path)
    assert sent() == 0
    page.asks("POST", "/v1/trust/send")
    assert sent() == 1


# --- the dialog before a passkey is removed (#1768) ---------------------------------------

class _Routing:
    """A page whose sends go through what a test hung in, the newest first."""

    def __init__(self) -> None:
        self.seen: list[Any] = []
        self.routes: list[Any] = []

    def on(self, event: str, call: Any) -> None:
        assert event == "request"
        self.seen.append(call)

    def route(self, pattern: str, answers: Any) -> None:
        assert pattern == "**/v1/trust/send"
        self.routes.append(answers)

    def asks(self, path: str, body: str | None) -> list[str]:
        """What became of the request; the list grows once a held one goes on."""
        did: list[str] = []
        request = SimpleNamespace(method="POST", url=f"{CONSOLE}{path}", post_data=body)
        for call in self.seen:
            call(request)
        if self.routes and path == "/v1/trust/send":
            self.routes[-1](SimpleNamespace(
                request=request, continue_=lambda: did.append("goes on"),
                fulfill=lambda status, json: did.append(f"{status} {json['state']}")))
        return did

    def sends(self, home: str) -> list[str]:
        return self.asks("/v1/trust/send", json.dumps({"home": home, "envelope": FREE}))


def test_one_send_to_one_home_is_refused(steps: ModuleType) -> None:
    page = _Routing()
    refused = steps.refuse_one_send(page, "browser-18")
    assert (page.sends("browser-17"), refused()) == (["goes on"], 0)
    assert (page.sends("browser-18"), refused()) == (["403 refused"], 1)
    assert (page.sends("browser-18"), refused()) == (["goes on"], 1)


def test_held_sends_go_on_as_they_are_once_released(steps: ModuleType) -> None:
    page = _Routing()
    release = steps.hold_sends(page)
    first, second = page.sends("browser-17"), page.sends("browser-18")
    assert (first, second) == ([], [])
    assert release() == 2
    assert (first, second, page.sends("browser-17")) == (["goes on"], ["goes on"], ["goes on"])


def test_only_the_removal_of_a_passkey_is_counted(steps: ModuleType) -> None:
    page = _Routing()
    removals = steps.count_removals(page)
    for path, body in (("/v1/keys/act", '{"act": "put"}'), ("/v1/homes/act", '{"act": "remove"}'),
                       ("/v1/keys/act", None), ("/v1/keys/act", "[]"), ("/v1/keys/act", "no json")):
        page.asks(path, body)
    assert removals() == 0
    page.asks("/v1/keys/act", '{"act": "remove", "credential_id": "a"}')
    assert removals() == 1


@pytest.mark.parametrize(("label", "removes"), [
    ("Remove", True), ("Remove only", True), ("Remove anyway", True), ("Cancel", False), ("Remove first phone", False),
    ("Sign with “second phone” & remove", False), ("Add a passkey first", False)])
def test_the_way_out_that_signs_nothing(steps: ModuleType, label: str, removes: bool) -> None:
    assert bool(steps.REMOVE_ONLY.search(label)) is removes


def test_the_browser_s_locks_are_waited_for_and_told_as_numbers(steps: ModuleType) -> None:
    says = iter([[0, 0], [1, 0], [1, 1]])
    waited: list[int] = []
    steps.wait_for_sign_locks(SimpleNamespace(evaluate=lambda _script, _name: next(says), wait_for_timeout=waited.append), 1, 1)
    assert len(waited) == 2, "it looked again until both were there"
    with pytest.raises(steps.StepFailed, match="0 pages hold one and 2 wait, not 1 and 1"):
        steps.wait_for_sign_locks(SimpleNamespace(evaluate=lambda _script, _name: [0, 2]), 1, 1, timeout=-1)


class _Server:
    """The smoke test's `Agent`: a server in the home its environment names; `names`: its name on the bus at each start;
    `shown`: what people see it by."""

    names = ["one"]
    shown = ["bot-one"]
    hangs = False       # its server does not end

    def __init__(self, _name: str, approver: str, **env: str) -> None:
        self.env_extra, self.approver, self.did = env, approver, []
        self.starts = self.logins = 0
        self._stack: Any = SimpleNamespace(aclose=self._ends)

    async def __aenter__(self) -> Any:
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self.hangs:
            await asyncio.sleep(60)
        self.did.append("end")

    async def _ends(self) -> None:
        self.did.append("server ends")

    async def connect(self) -> None:
        self.starts += 1
        self.did.append(f"start in {self.env_extra['CB_AGENT_HOMES']}")

    async def approve(self) -> bool:
        self.logins += 1
        return True

    async def on_bus(self) -> dict[str, Any]:
        return {"on_bus": True}

    async def call(self, _tool: str) -> dict[str, str]:
        return {part: said[min(self.starts, len(said)) - 1] for part, said in (("id", self.names), ("username", self.shown))}


@pytest.fixture
def agents(steps: ModuleType, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    vars(sys.modules["smoke_common"]).update(Agent=_Server, BRIDGE_SILENT="silent", events_until=None)
    signed = ModuleType("smoke_rows_signed")
    vars(signed).update(MERGE={})
    monkeypatch.setitem(sys.modules, "smoke_rows_signed", signed)
    return _load("agents", monkeypatch)


def test_an_agent_moves_to_another_home_without_a_new_login(agents: ModuleType) -> None:
    one = agents.BusAgent("a", "dana", "browser-17").start()
    try:
        one.move("lab")
        assert (one.home, one._agent.logins) == ("lab", 1)
    finally:
        one.stop()
    assert one._agent.did == ["start in browser-17", "server ends", "start in lab", "end"]


def test_agents_that_hang_end_within_one_time_and_not_one_after_another(
        agents: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    conftest = (BROWSER / "conftest.py").read_text()
    teardown = re.search(r"^TEARDOWN_SEC = (\d+)", conftest, re.MULTILINE)
    assert teardown and agents.END_SEC + agents.JOIN_SEC < int(teardown[1])
    monkeypatch.setattr(agents, "END_SEC", 1)
    monkeypatch.setattr(agents, "JOIN_SEC", 0)
    monkeypatch.setattr(_Server, "hangs", True)
    three = [agents.BusAgent(f"a{number}", "carol", "browser-17").start() for number in range(3)]
    began = time.monotonic()
    for one in three:
        one.end()
    for one in three:
        with pytest.raises(TimeoutError):
            one.stop()
    assert time.monotonic() - began < 2.5, "one after another they would take 3 s and more"
    assert not any(one._thread.is_alive() for one in three)


@pytest.mark.parametrize(("file", "name"), [("browser_coordinator.py", "AGENTS_MS"), ("browser_full_card.py", "NEXT_READ_MS")])
def test_a_wait_for_what_the_page_reads_outlasts_one_refused_read(file: str, name: str) -> None:
    """The page reads every 30 s: after a read that the login service refuses, the next comes 60 s after the last."""
    wait = re.search(rf"^{name} = ([\d_]+)", (BROWSER / file).read_text(), re.MULTILINE)
    assert wait and int(wait[1]) >= 75_000


class _Themed:
    """A page that follows the system's theme, or the pick it keeps."""

    def __init__(self, pick: str | None = None) -> None:
        self.pick, self.system = pick, "light"

    def emulate_media(self, color_scheme: str) -> None:
        self.system = color_scheme

    def wait_for_timeout(self, _ms: float) -> None:
        pass

    def evaluate(self, _script: str) -> str:
        return self.pick or self.system


def test_a_picture_s_theme_is_the_one_the_page_shows(steps: ModuleType) -> None:
    steps.show_theme(_Themed(), "dark")
    with pytest.raises(steps.StepFailed, match="not shown in the dark theme"):
        steps.show_theme(_Themed(pick="light"), "dark")


def test_an_agent_s_host_gets_the_settings_a_test_names(agents: ModuleType) -> None:
    one = agents.BusAgent("a", "carol", "browser-17", CB_RECORDS_URL="http://127.0.0.1:1")
    assert one._agent.env_extra == {"CB_AGENT_HOMES": "browser-17", "CB_TRUSTED_HUMANS": "carol",
                                    "CB_RECORDS_URL": "http://127.0.0.1:1"}
    one._loop.close()


def test_what_an_agent_s_host_says_is_shown_without_ids(agents: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    person, chat = "a1b2c3d4" * 4, "kq7w" * 6
    one = agents.BusAgent("a", "carol", "browser-17")
    told = {"by": person, "post": "n1:some-home:70641", "holder": chat, "key": "Zm9v/YmFy+" * 3 + "==",
            "role": "coordinator of ~browser-1798699018965", "why": "none signed"}
    monkeypatch.setattr(one, "info", lambda part: told)
    with pytest.raises(Exception) as failed:
        one.info_until("mandate", lambda m: False, timeout=0)
    one._loop.close()
    text = str(failed.value)
    assert "coordinator of ~browser-1798699018965" in text and "none signed" in text and text.count("(id)") == 4
    assert not any(ident in text for ident in (person, chat, "70641", "Zm9v"))


def test_an_agent_whose_bot_is_not_known_yet_in_the_new_home_is_the_same(
        agents: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_Server, "shown", ["bot-one", "one"])
    one = agents.BusAgent("a", "dana", "browser-17").start()
    try:
        one.move("lab")
        assert (one.home, one.name, one.ident) == ("lab", "bot-one", "one")
    finally:
        one.stop()


def test_an_agent_that_comes_back_as_another_one_has_not_moved(agents: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_Server, "names", ["one", "another"])
    one = agents.BusAgent("a", "dana", "browser-17").start()
    try:
        with pytest.raises(agents.StepFailed, match="came back as another one"):
            one.move("lab")
        assert one.home == "browser-17"
    finally:
        one.stop()


# --- the steering roles (#1643, RT-6.70) -----------------------------------------------------

def _speaks(agents: ModuleType, *answers: Any) -> Any:
    """An agent whose `coordinator` tool gives these answers in turn, the last one for good."""
    one, left = agents.BusAgent("a", "frank", "browser-17"), list(answers)
    one._loop.close()
    one.call = lambda tool, **args: (left.pop(0) if len(left) > 1 else left[0]) if (tool, args) == (
        "coordinator", {"action": "who"}) else None
    return one


YOU, PEER = {"crown_is": "you"}, {"crown_is": "peer: its TASKs are tasks"}


@pytest.mark.parametrize(("said", "wears"), [
    (YOU, True), (PEER, False), ({"no_coordinator": "nobody stands"}, False), ("no JSON", False)])
def test_only_the_holder_itself_says_that_it_wears_the_crown(agents: ModuleType, said: Any, wears: bool) -> None:
    assert _speaks(agents, said).wears_crown() is wears


def test_the_coordinator_is_found_once_exactly_one_wears_the_crown(agents: ModuleType) -> None:
    one, two = _speaks(agents, YOU, PEER), _speaks(agents, YOU, PEER, YOU)      # both, neither, then the second
    assert agents.coordinator_and_other((one, two)) == (two, one)


@pytest.mark.parametrize(("said", "word"), [(YOU, "both"), (PEER, "neither")])
def test_no_coordinator_or_two_fail_the_step(agents: ModuleType, said: Any, word: str) -> None:
    with pytest.raises(agents.StepFailed, match=f"{word} of the two agents"):
        agents.coordinator_and_other((_speaks(agents, said), _speaks(agents, said)), timeout=-1)


def test_an_event_is_the_one_of_its_kind_that_is_done(agents: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    came = [{"kind": "post", "state": "active"}, {"kind": "role", "state": "ending"}, {"kind": "role", "state": "active"}]

    async def events_until(_agent: object, wanted: Any, _timeout: float) -> Any:
        return next((e for e in came if wanted(e)), None)

    monkeypatch.setattr(agents, "events_until", events_until)
    one = agents.BusAgent("a", "frank", "browser-17").start()
    try:
        assert one.event("role") is came[1]
        assert one.event("role", lambda e: e["state"] == "active") is came[2]
        with pytest.raises(agents.StepFailed, match="no role_wish came to the agent within 5 s"):
            one.event("role_wish", timeout=5)
    finally:
        one.stop()


def test_a_member_is_added_and_taken_out_by_name(steps: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    acts: list[dict[str, Any]] = []
    monkeypatch.setattr(steps, "homes_act", lambda _session, act: (acts.append(act), (200, {}))[1])
    steps.add_member("frank", "browser-17", "dana")
    steps.drop_member("frank", "browser-17", "dana")
    assert acts == [{"act": "members", "home": "browser-17", "add_names": ["dana"]},
                    {"act": "members", "home": "browser-17", "remove_names": ["dana"]}]


# --- the tab "Vibe" under "Add agent" (#1905) -------------------------------------------------

REAL_JOIN = f"{CONSOLE}/join/browser-17?owner=bob"


def _answers_with(steps: ModuleType, path: str, doc: Any, ok: bool = True) -> Any:
    """What the page gets for that request instead of the console's `doc`; `doc` itself when it is passed on."""
    routes: dict[str, Any] = {}
    steps.made_up_join(SimpleNamespace(route=lambda where, handle: routes.update({where: handle})))
    got: list[Any] = []
    answer = SimpleNamespace(ok=ok, json=lambda: doc)
    routes[f"**{path}"](SimpleNamespace(fetch=lambda: answer, fulfill=lambda response, json=doc: got.append(json)))
    return got[0]


def test_no_real_join_link_reaches_the_page(steps: ModuleType) -> None:
    real = {"url": REAL_JOIN, "record": None, "commands": [f"export CB_JOIN_URL='{REAL_JOIN}'"]}
    me = _answers_with(steps, "/v1/me", {"username": "bob", "join": real | {"base": REAL_JOIN}})
    homes = _answers_with(steps, "/v1/homes", {
        "owned": [{"name": "browser-17"}, {"name": "old", "retired": True}], "join": {"browser-17": real, "lab": real}})
    assert me["username"] == "bob" and list(homes["join"]) == ["browser-17"]
    assert "/join" not in json.dumps([me, homes])
    assert _answers_with(steps, "/v1/me", {"username": "bob", "join": None})["join"]["url"] == steps.MADE_UP_JOIN
    assert _answers_with(steps, "/v1/me", {"state": "login"}, ok=False) == {"state": "login"}


def test_a_picture_may_show_the_made_up_address_and_never_a_join_link(steps: ModuleType) -> None:
    def shows(url: str) -> _Page:
        return _Page(f"export CB_AGENT_HOMES='browser-17'\nexport CB_JOIN_URL='{url}'\nexport CB_RESPONSIBLE_HUMAN='bob'")

    assert steps.screenshot(shows(steps.MADE_UP_JOIN), "vibe").exists()
    with pytest.raises(steps.StepFailed, match="it may show a login link or a code"):
        steps.screenshot(shows(REAL_JOIN), "real")
