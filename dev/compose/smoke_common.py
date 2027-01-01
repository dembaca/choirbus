"""What the smoke test's rows share: the stack's addresses, the results and their one way of printing, people in
Mattermost, a real MCP server as an agent, and a person's session in the console. No row stands here."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import approve
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SECRETS = HERE / "secrets"
# The run's own homes, one per agent. Not below `secrets/`: that folder is what logcheck.py compares a log with, and
# a home there holds lines the rows print themselves (a name, an id), so every log of the run would be withheld.
# The name is made fresh for this process, so that no one else's folder under the temporary directory is run.
RUN = Path(tempfile.mkdtemp(prefix="choirbus-smoke-run-"))
SERVER = REPO / "mcp" / ".venv" / "bin" / "choirbus-mcp"

HOME_CH = "web-app"


def _dotenv() -> dict[str, str]:
    """The stack's .env (seed.sh): its profile, its Compose project and its ports."""
    try:
        lines = (HERE / ".env").read_text().splitlines()
    except OSError:
        return {}
    return dict(ln.split("=", 1) for ln in lines if "=" in ln and not ln.startswith("#"))


DOTENV = _dotenv()


def port(name: str, default: int) -> int:
    """One of the stack's ports (seed.sh's DEV_PORT_* lines, moved by DEV_PORT_OFFSET)."""
    try:
        return int(DOTENV.get(name, default))
    except ValueError:
        return default


# The quick start profile (seed.sh --quickstart, compose.quickstart.yml, #634): the line in
# .env that lays its file over compose.yml.
QUICKSTART = DOTENV.get("COMPOSE_FILE") == "compose.yml:compose.quickstart.yml"
PROJECT = os.environ.get("COMPOSE_PROJECT_NAME") or DOTENV.get("COMPOSE_PROJECT_NAME") or "choirbus-dev"
MM = f"http://localhost:{port('DEV_PORT_MM', 8065)}"
NATS_URL = f"tls://localhost:{port('DEV_PORT_NATS', 4222)}"
# Keycloak's one issuer, and the console's address: https in the quick start profile, where
# every caller (this process, approve.py, the agents) trusts the stack's CA by SSL_CERT_FILE.
ISSUER = (f"https://localhost:{port('DEV_PORT_QS_KC', 9081)}/realms/bus" if QUICKSTART
          else f"http://127.0.0.1:{port('DEV_PORT_KC', 8081)}/realms/bus")
CONSOLE = (f"https://localhost:{port('DEV_PORT_QS_CONSOLE', 9747)}" if QUICKSTART
           else f"http://localhost:{port('DEV_PORT_CONSOLE', 8747)}")
# The bridge's main listener: its signed records (ask mode, mandate, debug, crowns), plain http on
# loopback, which a host takes for CB_RECORDS_URL.
BRIDGE = f"http://127.0.0.1:{port('DEV_PORT_BRIDGE', 8095)}"
if QUICKSTART:
    os.environ["SSL_CERT_FILE"] = str(SECRETS / "ca.pem")
LINK = re.compile(r"open (http\S+), log in as yourself and type the code (\S+) shown here")

results: list[tuple[str, str, str]] = []


# A Mattermost id is 26 lower-case letters and digits, and so is a token: by its form nobody can tell them apart.
# On a public runner a whole word of that shape is printed as `<id>` before it reaches the log at all; the check in
# logcheck.py stays behind it, as the last net for everything else.
ID_WORD = re.compile(r"(?<![A-Za-z0-9])[a-z0-9]{26}(?![A-Za-z0-9])")


def say(*a: object) -> None:
    if os.environ.get(NO_DETAIL) == "1":
        print(*(ID_WORD.sub("<id>", str(one)) for one in a), flush=True)
        return
    print(*a, flush=True)


def ok(row: str, what: str) -> None:
    results.append((row, "PASS", what))
    _record(row, True)
    say(f"   PASS {what}")


def bad(row: str, what: str) -> None:
    results.append((row, "FAIL", what))
    _record(row, False)
    say(f"   FAIL {what}")


def skip(row: str, what: str) -> None:
    results.append((row, "NOT RUN", what))
    say(f"   NOT RUN {what}")


ISSUE = re.compile(r"#\d+")


def known(row: str, what: str, issue: str) -> None:
    """A check that ran and failed, whose fault is filed: it does not turn the run red but is
    counted on its own and listed with its issue. One without an issue is a failure."""
    if not ISSUE.fullmatch(issue):
        bad(row, f"{what} (a known failure needs the number of its issue, got {issue!r})")
        return
    results.append((row, "KNOWN", f"{what} [{issue}]"))
    say(f"   KNOWN FAILURE {what} [{issue}]")


# A run on a public runner sets this (ci.sh does): its job log is read by anyone, and the detail of a failed check is
# a tail of the server's log or an object a row was given, either of which can carry a login link, a code or a secret.
# Without it, as on a machine, the detail stays with the row's line.
NO_DETAIL = "CB_SMOKE_NO_DETAIL"


def _detail(detail: object) -> str:
    """`: <detail>`, or nothing at all when the run says its log is public."""
    if detail == "" or os.environ.get(NO_DETAIL) == "1":
        return ""
    return ": " + str(detail)[:300]


# The run's own record, for a part whose log is withheld: the row, the result's place in it and whether it passed,
# and where each row stands with its seconds. Numbers and a boolean, no text at all, so that a part can print the
# record whatever its log holds. It is written by `ok` and `bad`, so a row that crashes without a failed check -
# `long` ended with 902 results and not one red - is in it all the same.
RECORD = "CB_SMOKE_RESULTS"
_places: dict[str, int] = {}
_started = time.monotonic()


def _keep(fields: dict[str, Any]) -> None:
    """One line of the run's record, when the run keeps one."""
    path = os.environ.get(RECORD)
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as out:
            out.write(json.dumps(fields) + "\n")
    except OSError:
        pass     # a record that cannot be kept is no reason for a row to fail


def _number(row: str) -> int | None:
    """The row as a number, or nothing at all: a record keeps numbers and no words."""
    try:
        return int(row)
    except ValueError:
        return None


def _record(row: str, passed: bool) -> None:
    """A result of a row, at its place in it: the checks and what a row says on its own, a crash included."""
    _places[row] = _places.get(row, 0) + 1
    if (number := _number(row)) is not None:
        _keep({"row": number, "check": _places[row], "ok": passed})


def check(row: str, cond: bool, what: str, detail: object = "") -> bool:
    if cond:
        ok(row, what)
    else:
        bad(row, f"{what}{_detail(detail)}")
    return cond


def crash(exc: BaseException) -> str:
    """A row that crashed, as its line: the type always, the exception's text only when the log is not public."""
    return f"row crashed: {type(exc).__name__}{_detail(exc)}"


def progress(row: str, what: str) -> None:
    """Where a row stands, on a public runner only: its number and one word or the seconds it took.

    A check prints when it has finished, so a row that hangs says nothing; this line, one at its start and one at
    its end, names it to a part that is stopped at its limit.
    """
    if what == "start":
        _places.pop(row, None)     # a row asked for twice counts its checks from one again
    if (number := _number(row)) is not None:
        _keep({"row": number, "at": int(time.monotonic() - _started), "start": what == "start"})
    if os.environ.get(NO_DETAIL) == "1":
        say(f"row {row} {what}")


# --- Mattermost as people ---------------------------------------------------

def _token(name: str) -> str:
    return (SECRETS / name).read_text().strip()


def mm(method: str, path: str, body: Any = None, token: str | None = None) -> Any:
    req = urllib.request.Request(MM + "/api/v4" + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Authorization", "Bearer " + (token or _token("mm-admin.token")))
    req.add_header("Content-Type", "application/json")
    # A server minutes old answers a post with 500 now and then ("Unable to save
    # the Post"): twice more, a second apart, before the row fails.
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
            return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == 2:
                raise
            time.sleep(1)
    return None


def alice_token() -> str:
    return person_token("alice")


def person_token(user: str) -> str:
    """The person's personal access token, made once by the admin (a person posts as herself)."""
    f = SECRETS / f"mm-{user}.token"
    if f.exists():
        old = f.read_text().strip()
        try:
            mm("GET", "/users/me", token=old)
            return old
        except urllib.error.HTTPError:
            pass  # an earlier stack's token: a new one below
    uid = mm("GET", f"/users/username/{user}")["id"]
    t = mm("POST", f"/users/{uid}/tokens", {"description": "local stack smoke"})["token"]
    f.write_text(t + "\n")
    f.chmod(0o600)
    return t


def channel_id(name: str) -> str:
    return mm("GET", f"/teams/name/agents/channels/name/{name}")["id"]


def mm_posts(name: str, since_ms: int) -> list[dict]:
    got = mm("GET", f"/channels/{channel_id(name)}/posts?since={since_ms}")
    return [got["posts"][i] for i in got.get("order", [])]


def authd_log(since: str) -> str:
    out = subprocess.run(["docker", "compose", "-p", PROJECT, "logs", "--no-log-prefix", "--since", since, "authd"],
                         cwd=HERE, capture_output=True, text=True, check=False)
    return out.stdout + out.stderr


# The words `bus_info.login.state` can hold (login.LoginState); anything else is one word, `other`.
LOGIN_STATES = frozenset({"token", "waiting", "cooling", "error", "starting", "none"})


# The closed words of `bus_info.settings` (hostsettings.info): where the values came from, and from what the
# fingerprint is. The gate that stops a login says "the console's served settings are not confirmed" and nothing
# else; these two words are the why, and neither can carry a value.
SETTINGS_SOURCES = frozenset({"hand", "none", "console", "cache"})
FINGERPRINT_SOURCES = frozenset({"hand", "dns", "tls-only", "none"})  # hostsettings.State.fingerprint_source

# What a reason of `bus_info.settings` or of its `join` is about, in fixed words. The reason itself names an address,
# a computed or given fingerprint or a person, so it stays out of a public log and only its kind is printed.
REASON_KINDS = frozenset({"fetch", "tls", "dns", "fingerprint missing", "fingerprint differs", "join url", "owner",
                          "harness", "none", "other"})

# The words each place in the start gives its reason (hostsettings, hostjoin, served, dnsfp), longest first where one
# sits inside another: a harness that hands the login's code to the model is refused by name, an owner set by hand
# beside the join's own, a fingerprint never given, and one that does not match.
_KIND_WORDS = (
    ("stay out of the model", "harness"),              # hostjoin.client_named: the code would reach the model
    ("is set by hand to", "owner"),                    # hostjoin._apply_owner: CB_RESPONSIBLE_HUMAN or CB_OWNER
    ("is set without an owner", "owner"),              # hostjoin: a join URL whose ?owner= is missing
    ("no fingerprint is given", "fingerprint missing"),  # hostsettings._mismatch, nothing given at all
    ("do not match the fingerprint given", "fingerprint differs"),  # hostsettings._mismatch
    ("the lookup of ", "dns"),                         # dnsfp.Record.why_none
    ("has no name for a TXT record", "dns"),
    ("names no host", "dns"),
    ("cb_join_url: ", "join url"),                     # joinfile: the join URL's own form
    ("the console's address", "join url"),             # served.settings_url: the address the join names
    ("takes no user, query or fragment", "join url"),
    ("certificate", "tls"),                            # served.fetch: the console's certificate or TLS
    ("did not answer", "fetch"),                       # hostsettings: the console did not answer, nor a cache
    ("the answer is ", "fetch"),                       # served: the console's answer did not parse
    ("the answer holds ", "fetch"),
    ("the answer's ", "fetch"),
    ("the answer names ", "fetch"),
    ("http ", "fetch"),                                # served._answer: a status that is not 200
)
# ... and the exception type the start names where the reason has no words of its own: "not read (SSLCertVerificationError)".
_KIND_TYPES = (("ssl", "tls"), ("certificate", "tls"), ("gaierror", "dns"), ("urlerror", "fetch"),
               ("httperror", "fetch"), ("timeout", "fetch"), ("connect", "fetch"), ("reset", "fetch"))


def _first_kind(pairs: tuple[tuple[str, str], ...], text: str) -> str:
    """The kind of the first pair whose word stands in `text`, else "": the pair order is the rule, so a word that sits
    inside another comes first in its list."""
    return next((kind for word, kind in pairs if word in text), "")


def _reason_kind(reason: object) -> str:
    """One reason as its kind, by the words or the exception type it names and never by the reason itself."""
    if not isinstance(reason, str) or not reason.strip():
        return "none"
    text = reason.lower()
    found = _first_kind(_KIND_WORDS, text)
    if found:
        return found
    named = re.findall(r"\(([a-z_]*error[a-z_]*)\)", text)  # an exception class, wherever the start names it
    return (_first_kind(_KIND_TYPES, named[-1]) if named else "") or "other"


def _settings_words(settings: object) -> str:
    """Where the console's served settings stand, in their own closed words, and what each reason is about: the words
    are the why, and none of them can carry a value."""
    if not isinstance(settings, dict):
        return "settings unknown"
    source, fingerprint = settings.get("source"), settings.get("fingerprint_source")
    join = settings.get("join") if isinstance(settings.get("join"), dict) else {}
    return ("settings source " + (source if isinstance(source, str) and source in SETTINGS_SOURCES else "other")
            + ", fingerprint " + (fingerprint if isinstance(fingerprint, str) and fingerprint in FINGERPRINT_SOURCES
                                  else "other")
            + ", settings reason " + _reason_kind(settings.get("reason"))
            + ", join reason " + _reason_kind(join.get("reason")))


# The words `POST /v1/asks/answer` can put in its answer's `state` (console app._answer, _answer_refused,
# _answer_not_sent): the answer is taken, or why it was not. The document also carries the path of a fresh login,
# which names an address of the console and so stays out of a public log.
# `answer_check`'s own refusals come as 409 (`_REFUSAL_STATUS` maps only unknown, expired and unavailable elsewhere):
# ambiguous, cut, agent_gone, agent_release, choice, card, proof, class_unknown.
ANSWER_STATES = frozenset({"confirmed", "sent", "login_stale", "no_right", "unavailable", "unknown", "expired",
                           "ambiguous", "cut", "agent_gone", "agent_release", "choice", "card", "proof",
                           "class_unknown", "not_operator", "cross_site", "media_type", "body", "rate"})


def _answer_words(status: object, doc: object) -> str:
    """An answer's outcome in fixed words: the HTTP status, a number, and its state as one of the known words."""
    word = doc.get("state") if isinstance(doc, dict) else None
    return ("answer " + (str(status) if isinstance(status, int) else "no status")
            + " " + (word if isinstance(word, str) and word in ANSWER_STATES else "other"))


def _login_words(state: object, took: int) -> str:
    """Where a login stands, in fixed words: one of the known states, and the whole seconds `bus_info` took."""
    word = state if isinstance(state, str) and state in LOGIN_STATES else "other"
    return f"login state {word}, bus_info answered after {took} s"


def _why_login(link_seen: bool, code: int | None) -> str:
    """Why a login was not approved, in fixed words: the link never came, or the approver said no (its exit code)."""
    return "approve.py exit %d" % code if link_seen and code is not None else "no link on the stderr"


# The top-level names a `bus_info` answer can carry (server.bus_info_dict and server._no_bot_info, and the helpers they
# spread in): a red line may name one of these and nothing else, so that its line is as safe in a public log as a green
# one. A name outside the list is said as `one field not in the list`; the list is widened when the answer grows.
BUS_INFO_FIELDS = frozenset({
    "alias", "announced", "ask_mode", "attestation", "cli", "closed_homes", "crown", "debug", "follow",
    "foreign_requests", "for_person", "guests", "heartbeat_off", "home", "how", "key_store", "lobby", "lobby_note",
    "login", "mandate", "mandate_holds", "nats_name", "nats_proxy", "on_bus", "outbox", "over_nats", "reason",
    "release", "renewal_held_by", "settings", "signed_approvals", "state_key_refused", "trust", "trusted_humans",
    "version", "warning",
})


def _names_holding(answer: object, text: str) -> str:
    """Which top-level fields of a `bus_info` answer hold `text`, by name and never by value: `reason`,
    `reason, warning` or `no field`; a name the code does not know is `one field not in the list`."""
    if not isinstance(answer, dict):
        return "not an object"
    names = sorted(str(name) for name, value in answer.items() if text in json.dumps(value))
    if not names:
        return "no field"
    return ", ".join(name if name in BUS_INFO_FIELDS else "one field not in the list" for name in names)


# --- an agent: a real MCP server ----------------------------------------------

def agent_env(home: Path, **extra: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "TMPDIR": str(home / "tmp"),
        "LANG": "C.UTF-8",
        "CB_AGENT_LOBBY": "agents",
        "CB_AGENT_HOMES": f"{HOME_CH},core-infra",
        "CB_NATS_URL": NATS_URL,
        "CB_NATS_CA_FILE": str(SECRETS / "ca.pem"),
        "CB_LOGIN_ISSUER": ISSUER,
        "CB_LOGIN_CLIENT_ID": "agent-bus",
        "CB_TRUSTED_HUMANS": "alice",
    }
    if QUICKSTART:
        env["SSL_CERT_FILE"] = str(SECRETS / "ca.pem")  # the issuer over TLS
    env.update(extra)
    return {k: v for k, v in env.items() if v != ""}  # "": the variable is unset for this session


class Agent:
    """One MCP server in a session of its own; `call` returns the tool's JSON."""

    def __init__(self, name: str, approver: str | None = "alice", command: list[str] | None = None,
                 **env: str) -> None:
        self.name = name
        self.approver = approver
        # Another command than this checkout's server on the machine: row 13's walker, whose
        # environment is the container's own (compose.quickstart.yml), not agent_env's.
        self.command = command
        self.home = RUN / name
        # The workspace: below the home, never the home itself (the hooks'
        # endpoint file is keyed on it).
        self.work = self.home / "work"
        self.env_extra = env
        self.session: ClientSession | None = None
        self._stack = contextlib.AsyncExitStack()
        self.log_path = self.home / "server.log"
        self.started: Any = None

    async def __aenter__(self) -> Agent:
        if self.home.exists():
            shutil.rmtree(self.home)
        (self.home / "tmp").mkdir(parents=True)
        self.work.mkdir(exist_ok=True)
        self._log = self.log_path.open("w")
        await self.connect()
        return self

    def server_path(self) -> Path:
        """This checkout's server; row 26's older host names another."""
        return SERVER

    async def connect(self) -> None:
        """Start the server and open the MCP session with it."""
        if self.command:
            params = StdioServerParameters(command=self.command[0], args=self.command[1:], env=dict(os.environ),
                                           cwd=str(HERE))
        else:
            params = StdioServerParameters(command=str(self.server_path()), args=[],
                                           env=agent_env(self.home, **self.env_extra), cwd=str(self.work))
        read, write = await self._stack.enter_async_context(stdio_client(params, errlog=self._log))
        self.session = await self._stack.enter_async_context(self.client(read, write))
        self.started = await self.session.initialize()

    def client(self, read: Any, write: Any) -> ClientSession:
        return ClientSession(read, write)

    async def __aexit__(self, *exc: object) -> None:
        with contextlib.suppress(Exception):
            await self._stack.aclose()
        self._log.close()

    def log(self) -> str:
        return self.log_path.read_text(errors="replace")

    async def call(self, tool: str, **args: Any) -> Any:
        assert self.session is not None
        res = await self.session.call_tool(tool, args)
        text = "".join(getattr(c, "text", "") for c in res.content)
        if getattr(res, "is_error", getattr(res, "isError", False)):
            return {"_error": text}
        try:
            val = json.loads(text)
        except ValueError:
            return text
        if isinstance(val, dict) and set(val) == {"result"} and isinstance(val["result"], str):
            with contextlib.suppress(ValueError):
                return json.loads(val["result"])
        return val

    async def approve(self, timeout: float = 60) -> bool:
        """Wait for the login link on the server's stderr and answer it.

        A login that does not happen says in one line of fixed words why: no link on the stderr, or the exit code of
        the approver - the approver's own output stays in its capture, where a link, a code and a password live.
        """
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            m = LINK.search(self.log())
            if m:
                if self.approver is None:
                    return True
                deny = ["--deny"] if self.env_extra.get("_deny") else []
                r = subprocess.run([sys.executable, str(HERE / "approve.py"), m.group(1), self.approver, *deny,
                                    "--code", m.group(2)],
                                   capture_output=True, text=True, check=False)
                if r.returncode == 0:
                    return True
                say(f"   login not approved: {_why_login(True, r.returncode)}")
                return False
            await asyncio.sleep(0.5)
        say(f"   login not approved: {_why_login(False, None)}, {await self.login_words()}")
        return False

    async def login_words(self) -> str:
        """Where the login stands when no link came: `bus_info`'s own state, never its link, code or reason."""
        from_ = time.monotonic()
        try:
            info = await asyncio.wait_for(self.call("bus_info"), timeout=10)
        except Exception:  # noqa: BLE001 - a server that does not answer is the answer here
            return "bus_info did not answer"
        took = int(time.monotonic() - from_)
        login = info.get("login") if isinstance(info, dict) else None
        said = _login_words(login.get("state") if isinstance(login, dict) else None, took)
        return said + ", " + _settings_words(info.get("settings") if isinstance(info, dict) else None)

    async def on_bus(self, timeout: float = 90) -> dict:
        end = time.monotonic() + timeout
        info: Any = {}
        while time.monotonic() < end:
            info = await self.call("bus_info")
            if isinstance(info, dict) and info.get("on_bus"):
                return info
            await asyncio.sleep(1)
        return info if isinstance(info, dict) else {"raw": info}


async def logged_in(name: str, row: str, kind: type[Agent] = Agent, **env: str) -> Agent | None:
    a = kind(name, **env)
    await a.__aenter__()
    if not check(row, await a.approve(), f"{name}: the login link is on stderr and alice approves it", a.log()[-400:]):
        await a.__aexit__()
        return None
    # The server decides at its start, once its NATS bus runs: with every
    # channel and plan B piece over NATS it holds no bot (RT-6.18 step 13).
    for _ in range(60):
        if "login: ready" in a.log():
            break
        await asyncio.sleep(0.5)
    return a


async def events_until(a: Agent, pred: Callable[[dict], bool], timeout: float = 45) -> dict | None:
    """wait_for_events until an event matches; the rest are dropped."""
    end = time.monotonic() + timeout
    seen: list[str] = []
    while time.monotonic() < end:
        got = await a.call("wait_for_events", timeout_sec=min(10.0, max(1.0, end - time.monotonic())),
                           max_events=50)
        for ev in got if isinstance(got, list) else []:
            if isinstance(ev, dict) and pred(ev):
                return ev
            seen.append(str(ev)[:160])
    if os.environ.get("SMOKE_DEBUG"):
        say("   (events seen instead: " + " | ".join(seen[:8]) + ")")
    return None


def mentions(token: str) -> Callable[[dict], bool]:
    return lambda ev: token in str((ev.get("post") or {}).get("message", ""))


def upload(ch: str, tok: str, name: str, mime: str, content: bytes) -> str:
    """Upload a file to the channel as that person; its id."""
    boundary = "smokeboundary"
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"channel_id\"\r\n\r\n{ch}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{name}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n").encode()
    req = urllib.request.Request(MM + "/api/v4/files", method="POST",
                                 data=head + content + f"\r\n--{boundary}--\r\n".encode())
    req.add_header("Authorization", "Bearer " + tok)
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())["file_infos"][0]["id"]


def _posts(val: Any) -> list[dict]:
    if isinstance(val, dict):
        val = val.get("posts") or val.get("result") or []
    return [p for p in val if isinstance(p, dict)] if isinstance(val, list) else []


async def _find(a: Agent, ch: str, token: str, timeout: float = 30) -> dict | None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = _posts(await a.call("list_recent", channel_id=f"~{ch}", per_page=60))
        hit = next((p for p in got if token in str(p.get("message", ""))), None)
        if hit:
            return hit
        await asyncio.sleep(1.5)
    return None


async def _thread_with(a: Agent, root_id: str, token: str, timeout: float = 30) -> list[dict]:
    """get_thread of root_id until a post holds `token`, as _find waits (#679): a person's
    reply reaches a read through the bridge's history read, which in the lobby can lag behind
    the other channels; the last read when it never comes."""
    end = time.monotonic() + timeout
    while True:
        thread = _posts(await a.call("get_thread", post_id=root_id))
        if any(token in str(x.get("message", "")) for x in thread) or time.monotonic() >= end:
            return thread
        await asyncio.sleep(1.5)


def _react(user: str, post_id: str, emoji: str) -> None:
    tok = person_token(user)
    uid = mm("GET", "/users/me", token=tok)["id"]
    mm("POST", "/reactions", {"user_id": uid, "post_id": post_id, "emoji_name": emoji}, token=tok)


def console_browser(user: str) -> Any:
    """A browser logged in at the console as `user` (Keycloak's form, as a person logs in)."""
    browser = approve._Browser()  # noqa: SLF001 - the stack's own helper, as the device login uses it
    status, url, page = browser.go("GET", f"{CONSOLE}/login")
    for _ in range(4):
        parser = approve._Form()  # noqa: SLF001
        parser.feed(page)
        if not parser.forms:
            break
        form = parser.forms[0]
        data = dict(form["fields"])
        if "username" in data or "password" in data:
            data["username"], data["password"] = user, approve.password(user)
        elif form["buttons"]:
            data.update({k: v for k, v in form["buttons"].items() if k.lower() in ("accept", "login", "yes")})
        action = urllib.parse.urljoin(url, form["action"])
        status, url, page = browser.go("POST", action, data)
    return browser


def homes_list(browser: Any) -> tuple[int, Any]:
    """The Homes page's `GET /v1/homes` (RT-6.50 step 4): (status, JSON or text)."""
    status, _url, text = browser.go("GET", f"{CONSOLE}/v1/homes")
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text[:300]


def homes_act(browser: Any, act: dict) -> tuple[int, Any]:
    """One act of the Homes page (`POST /v1/homes/act`, RT-6.50 step 10), as the page's own fetch."""
    req = urllib.request.Request(f"{CONSOLE}/v1/homes/act", data=json.dumps(act).encode(), method="POST")
    for k, v in (("Content-Type", "application/json"), ("Origin", CONSOLE), ("Sec-Fetch-Site", "same-origin"),
                 ("Cookie", "; ".join(f"{k}={v}" for k, v in browser.cookies.items()))):
        req.add_header(k, v)
    try:
        resp = browser.opener.open(req, timeout=30)
        status = resp.status
    except urllib.error.HTTPError as e:
        resp, status = e, e.code
    text = resp.read().decode("utf-8", "replace")
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text[:300]


PRIVATE_CH = "ops-private"


WALK_PERSON = "carol"  # no operator, a Mattermost account bound to her Keycloak id (seed.sh)


async def _until(get: Callable[[], Any], timeout: float, step: float = 1) -> Any:
    """`get()` polled until it gives something true or the time ends; an error counts as nothing."""
    end = time.monotonic() + timeout
    got: Any = None
    while time.monotonic() < end:
        try:
            got = get()
        except (urllib.error.URLError, KeyError, ValueError):
            got = None
        if got:
            return got
        await asyncio.sleep(step)
    return got


def _mm_channel(name: str) -> dict | None:
    try:
        return mm("GET", f"/teams/name/agents/channels/name/{name}")
    except urllib.error.HTTPError:
        return None


def _members(cid: str) -> list[str]:
    return [mm("GET", f"/users/{m['user_id']}")["username"] for m in mm("GET", f"/channels/{cid}/members")]


def _owned(browser: Any, home: str) -> dict:
    _status, body = homes_list(browser)
    owned = body.get("owned", []) if isinstance(body, dict) else []
    return next((h for h in owned if h.get("name") == home), {})


def dir_cmd(*args: str) -> subprocess.CompletedProcess[str]:
    """`authd dir` against this stack, its login answered as alice, an administrator (dir.sh)."""
    return subprocess.run([str(HERE / "dir.sh"), *args], cwd=HERE, capture_output=True, text=True,
                          check=False, timeout=300)


async def _heard_until(a: Agent, seen: list[dict], pred: Callable[[dict], bool], timeout: float) -> dict | None:
    """The first event in `seen` or yet to come that matches. Every one is kept in `seen`, the rest of a
    batch too (events_until drops it): a row that says what did not come needs them all."""
    end = time.monotonic() + timeout
    while (hit := next(filter(pred, seen), None)) is None and time.monotonic() < end:
        got = await a.call("wait_for_events", timeout_sec=min(10.0, max(1.0, end - time.monotonic())), max_events=50)
        seen += [ev for ev in got if isinstance(ev, dict)] if isinstance(got, list) else []
    return hit


# in each note of `lease.nats_notes` that goes once the bridge is heard (mcp/tests/test_smoke_heard.py)
BRIDGE_SILENT = "no fresh signal of the bridge"


async def _heard(row: str, name: str, kind: type[Agent] = Agent, **env: str) -> Agent | None:
    """A logged-in session on the bus that hears the bridge, or a line in the log that it does not after 40 s: only
    that part of bus_info's warning is waited for, others stay as long as their cause. None, and the session ended,
    when it does not get on the bus."""
    a = await logged_in(name, row, kind, **env)
    if a is None:
        return None
    info = await a.on_bus()
    if not check(row, info.get("on_bus") is True, f"{name} on the bus", info):
        await a.__aexit__()
        return None
    for _ in range(40):
        if BRIDGE_SILENT not in str(info.get("warning", "")):
            break
        await asyncio.sleep(1)
        info = await a.on_bus()
    if BRIDGE_SILENT in (said := str(info.get("warning", ""))):
        say(f"   (after 40 s {name} still hears no bridge: {said[:300]})")
    return a


async def _mm_copy(channel: str, token: str, timeout: float = 45) -> dict | None:
    """The Mattermost post of `channel` from the last ten minutes that carries `token`."""
    since = int((time.time() - 600) * 1000)
    return await _until(lambda: next((p for p in mm_posts(channel, since)
                                      if token in json.dumps(p, ensure_ascii=False)), None), timeout)


def console_fetch(browser: Any, method: str, path: str, act: dict | None = None) -> tuple[int, Any]:
    """One request of the console's own page, in `browser`'s session: (status, JSON or text)."""
    req = urllib.request.Request(f"{CONSOLE}{path}", method=method,
                                 data=None if act is None else json.dumps(act).encode())
    for k, v in (("Content-Type", "application/json"), ("Origin", CONSOLE), ("Sec-Fetch-Site", "same-origin"),
                 ("Cookie", "; ".join(f"{k}={v}" for k, v in browser.cookies.items()))):
        req.add_header(k, v)
    try:
        resp = browser.opener.open(req, timeout=30)
        status = resp.status
    except urllib.error.HTTPError as e:
        resp, status = e, e.code
    text = resp.read().decode("utf-8", "replace")
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text[:300]
