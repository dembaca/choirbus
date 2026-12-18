"""Joining with one URL, on the host's side at the MCP server's start (ADR-028 points 1, 3
and 4; RT-6.51).

Once per start, in ``entry.main`` before the console's settings (``hostsettings``): the join
URL from ``CB_JOIN_URL`` in the environment the server was started with; no tool, hook route or
post sets it. Since 0.130.0 the host's join file (``~/.config/choirbus/join.json``) is no longer
read: one host serves several installations, each project names its own console (ADR-038 point 2,
RT-6.57); a join file that is there earns one start notice. From the URL:

- the console's address, everything before ``/join``: ``hostsettings`` fetches its settings
  and compares the fingerprint (``CB_SETTINGS_FINGERPRINT`` or the TXT record);
- the home, where none is set by hand: ``CB_AGENT_HOMES``, ahead of the default
  home the console serves; once the console's settings are applied, that home also runs over
  NATS (``nats_home``): with a join, the session's homes (home and guests from
  ``CB_AGENT_HOMES``, set by the join, by hand or by the project) join
  ``CB_NATS_HOMES``, which the console serves as a fixed list that a home made on the Homes
  page is not in (#318's walk, #814). The list is a pre-filter: the login service grants a
  home only to the directory's members (RT-6.39);
- the expected owner, from its ``?owner=``: the responsible human (``CB_RESPONSIBLE_HUMAN``)
  and always a trusted human (``CB_TRUSTED_HUMANS``, which a hand-set list adds to, never
  replaces). A hand-set responsible human or owner (``CB_OWNER``) that differs keeps the
  session off the bus. The login's check against the responsible human (RT-6.34 step 5)
  stays as it is, so a login approved by anyone else is refused and revoked. Without
  ``?owner=``, ``CB_JOIN_URL`` needs the responsible human set by hand beside it
  (``CB_RESPONSIBLE_HUMAN``, or today's fallback through the trusted humans and ``CB_OWNER``,
  RT-6.8 step 1).
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from typing import Any

from . import config, joinfile, served

RESPONSIBLE = "CB_RESPONSIBLE_HUMAN"
TRUSTED = "CB_TRUSTED_HUMANS"
OWNER = "CB_OWNER"
HOME = "CB_AGENT_HOMES"
NATS_HOMES = "CB_NATS_HOMES"
NATS_URL = "CB_NATS_URL"
# a channel's name as the bus takes it (natsbus.CHANNEL_RE, Go checkToken), lower case
NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
# where the person sets a join URL, in every line that says none is set
WHERE = ("your human sets CB_JOIN_URL, the join URL from the console's \"Add agent\" (its Homes or Agents "
         "page), in this project's environment, and, to have it checked, CB_SETTINGS_FINGERPRINT and "
         "CB_OWNER_PIN beside it; an agent never sets it (ADR-028, RT-6.57)")
# the start's notice where a join file is there (ADR-038 point 2)
FILE_NOTE = "join.json is no longer read (0.130.0): set CB_JOIN_URL in this project"


@dataclass
class State:
    """This start's join: where the URL came from and why the gate is closed."""

    source: str = "none"                   # env, none
    url: joinfile.JoinURL | None = None
    owner: str = ""                        # the URL's ?owner=, the expected owner
    owner_from: str = ""                   # url (?owner=), preset (set by hand)
    home_applied: bool = False             # the URL's home became CB_AGENT_HOMES
    nats_home: bool = False                # nats_home added any of the session's homes to CB_NATS_HOMES
    notices: tuple[str, ...] = ()
    reason: str = ""                       # not empty: the gate is closed


_state = State()


def state() -> State:
    return _state


def _names(text: str) -> list[str]:
    return [n.strip().lstrip("@") for n in text.split(",") if n.strip().lstrip("@")]


def _same(a: str, b: str) -> bool:
    """Two usernames as the login compares them: ignoring case (RT-6.34 step 5)."""
    return a.casefold() == b.casefold()


def _presets(env: Mapping[str, str]) -> tuple[str, str]:
    """The owner set by hand: CB_RESPONSIBLE_HUMAN and CB_OWNER's first name, each '' unset."""
    return (config.env(RESPONSIBLE, environ=env).strip().lstrip("@"),
            next(iter(_names(config.env(OWNER, environ=env))), ""))


def _apply_owner(owner: str, env: MutableMapping[str, str], what: str) -> None:
    """The URL's ?owner= (`what`) as the responsible human and a trusted human; Refused when a
    hand-set responsible human or owner differs (both names in the reason)."""
    hand, hand_owner = _presets(env)
    if hand and not _same(hand, owner):
        raise served.Refused(f"{what} is {owner}, but {RESPONSIBLE} is set by hand to "
                             f"{hand}: remove {RESPONSIBLE} or set {joinfile.ENV} with the right owner")
    if hand_owner and not _same(hand_owner, owner):
        raise served.Refused(f"{what} is {owner}, but {OWNER} is set by hand to "
                             f"{hand_owner}: remove {OWNER} or set {joinfile.ENV} with the right owner")
    config.put(RESPONSIBLE, owner, env)
    # read as owners._trusted_names reads it: CB_TRUSTED_HUMANS, else CB_OWNER's list
    trusted = _names(config.env(TRUSTED, environ=env) or config.env(OWNER, environ=env))
    names = trusted if any(_same(n, owner) for n in trusted) else [owner, *trusted]
    if names != _names(config.env(TRUSTED, environ=env)):
        config.put(TRUSTED, ",".join(names), env)


def _hand_responsible(env: Mapping[str, str]) -> str:
    """The responsible human set by hand, as owners.responsible_human reads it."""
    hand = config.env(RESPONSIBLE, environ=env).strip().lstrip("@")
    trusted = _names(config.env(TRUSTED, environ=env) or config.env(OWNER, environ=env))
    return hand or (trusted[0] if trusted else "")


def _file_there(state: State) -> None:
    """A join file is no longer read (ADR-038 point 2, RT-6.57): one that is there earns a notice.
    Under corral an ungranted path may look absent: then nothing is said."""
    try:
        there = os.path.lexists(joinfile.file_path())
    except OSError:  # no home in the user database
        return
    if there:
        state.notices += (FILE_NOTE,)


def _from_env(state: State, env: MutableMapping[str, str]) -> None:
    raw = config.env(joinfile.ENV, environ=env)
    if not raw.strip():
        return
    try:
        state.url = joinfile.parse_url(raw)
    except served.Refused as exc:
        raise served.Refused(f"{joinfile.ENV}: {exc}") from None
    state.source = "env"
    owner = state.url.owner
    if owner:
        # ADR-028's amendment of 2026-12-11: the URL's ?owner= is the expected owner where the
        # login's code stays out of the model; client_named closes the gate where it does not
        preset = any(_presets(env))  # read before _apply_owner puts the owner into the environment
        _apply_owner(owner, env, f"{joinfile.ENV}'s ?owner=")
        state.owner = owner
        state.owner_from = "preset" if preset else "url"
        return
    if not _hand_responsible(env):
        raise served.Refused(f"{joinfile.ENV} is set without an owner: use the join URL from the "
                             f"console's Homes page, which names you (?owner=), or set {RESPONSIBLE} "
                             "beside it in this project's environment")
    state.owner_from = "preset"


def _start(env: MutableMapping[str, str]) -> State:
    state = State()
    try:
        _file_there(state)
        _from_env(state, env)
        if state.url is not None and state.url.home and not config.env(HOME, environ=env):
            config.put(HOME, state.url.home, env)
            state.home_applied = True
    except served.Refused as exc:
        state.reason = str(exc)
    except Exception as exc:  # noqa: BLE001 — fail closed, never a traceback at the start
        state.reason = f"the join settings were not read ({type(exc).__name__})"
    return state


def start(environ: MutableMapping[str, str] | None = None) -> State:
    """Once per process start (entry.main), before hostsettings.start; never during a
    session. Its reason, when set, closes the gate (hostsettings.gate)."""
    global _state, _ui, _ui_frozen
    _ui, _ui_frozen = None, False  # the hook API, where a plugin reports its UI, starts after this
    _state = _start(os.environ if environ is None else environ)
    return _state


def _names_of(text: str) -> list[str]:
    """CB_NATS_HOMES as a list: comma or space separated channel names
    (entries as given, a leading ~ kept)."""
    return [n for n in re.split(r"[,\s]+", text) if n.lstrip("~")]


def _session_homes(env: Mapping[str, str]) -> list[str]:
    """The homes nats_home may add: every entry of ``CB_AGENT_HOMES``, the home and the guests,
    whoever set it (no session holds a Mattermost bot since 0.118.0, ADR-032), read as
    compose.channel_names_from_env reads it (comma-separated, a leading ~ dropped). A name that is
    no channel name (``NAME_RE``) is never added."""
    names = [n.strip().lstrip("~").strip() for n in config.env(HOME, environ=env).split(",")]
    return [n for n in names if NAME_RE.fullmatch(n.lower())]


def nats_home(environ: MutableMapping[str, str] | None = None) -> None:
    """After the console's settings are applied (``hostsettings.start``): the session's homes
    run over NATS. The console serves ``CB_NATS_HOMES`` as a fixed list, which a home made
    on the Homes page is not in, so its session would stay on Mattermost and start no NATS
    login (RT-6.51 step 6; #814). With a usable join (the join file or ``CB_JOIN_URL`` read,
    the gate open) and a NATS address, the homes of ``_session_homes`` that the list does not
    name are appended to it; the lobby only where ``CB_AGENT_HOMES`` names it. Without
    a join nothing is added. The list is a pre-filter: the login service grants a home only to
    the directory's members (RT-6.39)."""
    env = os.environ if environ is None else environ
    s = _state
    if s.reason or s.url is None or not config.env(NATS_URL, environ=env).strip():
        return
    listed = _names_of(config.env(NATS_HOMES, environ=env))
    seen = {n.lstrip("~").lower() for n in listed}
    added: list[str] = []
    for n in _session_homes(env):
        if n.lower() not in seen:
            seen.add(n.lower())
            added.append(n)
    if added:
        config.put(NATS_HOMES, ",".join([*listed, *added]), env)
        s.nats_home = True


# The harnesses that show the login's link and code to their person outside the model (ADR-028's
# amendment of 2026-12-11, per harness): Claude Code on the person's machine (its hooks'
# systemMessage), OpenCode (its terminal) and pi (its UI). stats.harness's labels, which it takes
# from the handshake name by prefix ("claude-code…", "opencode…", "pi" or "pi-…"): a client named
# so passes here as that harness (iykn's read of #784).
KEEPS_CODE_OUT = ("claude-code", "opencode", "pi")


# OpenCode and pi show the login only with a UI: their plugin says so (#788, POST /v1/client/ui).
REPORTS_UI = ("opencode", "pi")
_ui: bool | None = None  # what the plugin reported; None: nothing yet
_ui_frozen = False  # the ?owner= decision was made on it: a later word changes nothing


def ui_reported(shown: bool) -> None:
    """The plugin's word whether a UI shows the login's line (hookapi.client_ui). Once a ?owner=
    join was decided on it (client_named, final), a later word is ignored: a late `false` would
    hand the code to the model under the URL's owner (iykn's read of #791)."""
    global _ui
    if not _ui_frozen:
        _ui = shown


def _label(name: str) -> str:
    from . import stats  # the labels the stats use (RT-6.9); imported late, as the start is early
    return stats.harness(name) if name.strip() else ""


def awaits_ui(name: str) -> bool:
    """Whether the decision on CB_JOIN_URL's ?owner= waits for the plugin's report: an OpenCode
    or pi client that has not said yet whether a UI shows the login (#788)."""
    return _state.owner_from == "url" and _label(name) in REPORTS_UI and _ui is None


def keeps_code_out(name: str, environ: Mapping[str, str] | None = None) -> bool:
    """Whether the MCP client `name` shows the login's link and code to its person outside the
    model. Fails closed: an unknown or missing name counts as one that reaches its person only
    through the model, and so does a Claude Code cloud session (CLAUDE_CODE_REMOTE=true, an
    environment variable, not the harness's own word: the environment that could clear it could
    as well name another ?owner=), and OpenCode or pi until their plugin reported a UI that
    shows the login (#788: `opencode run`, the desktop app, a cloud session, pi in print or RPC
    mode have none)."""
    label = _label(name)
    if label not in KEEPS_CODE_OUT:
        return False
    if label in REPORTS_UI:
        return _ui is True
    env = os.environ if environ is None else environ
    return env.get("CLAUDE_CODE_REMOTE", "").strip().lower() != "true"


def client_named(name: str, environ: Mapping[str, str] | None = None, *, final: bool = True) -> str:
    """At the MCP handshake: where the expected owner came from CB_JOIN_URL's ?owner= alone and
    this client hands the login's code to the model, the session stays off (the reason, kept in
    the state; hostsettings.gate reads it). '' otherwise. `final=False` (the handshake itself)
    leaves an OpenCode or pi client undecided until its plugin reports (awaits_ui); the
    deferred login decides with `final=True` once the report came or its wait ended."""
    global _ui_frozen
    s = _state
    if final and s.owner_from == "url" and _label(name) in REPORTS_UI:
        _ui_frozen = True  # decided on the word as it is now
    if s.owner_from != "url" or s.reason or keeps_code_out(name, environ):
        return ""
    if not final and awaits_ui(name):
        return ""
    who = name.strip() or "a client that names no harness"
    if _label(name) in REPORTS_UI:
        who += " without a UI that shows the login (none reported)" if _ui is None else " without a UI that shows the login"
    s.reason = (f"{joinfile.ENV}'s ?owner= names the owner only where the login's link and code "
                f"stay out of the model, and {who} hands them to the model: set {RESPONSIBLE}="
                f"{s.owner} beside it yourself, in the environment you set for this agent "
                "(ADR-028's amendment of 2026-12-11)")
    return s.reason


def sandboxed(environ: Mapping[str, str] | None = None) -> bool:
    return bool((os.environ if environ is None else environ).get("CORRAL_SANDBOX", "").strip())


def info(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """bus_info's `settings.join` (RT-6.51): where the join URL came from, the console, the
    home and the expected owner; without one, where to set one; without a sandbox, that the
    agent could change the environment itself."""
    s = _state
    out: dict[str, Any] = {"source": s.source, "line": f"{config.JOIN_LINE} '<url>'"}
    if s.url is not None:
        out |= {"url": served.shown(s.url.url), "console": served.shown(s.url.console),
                "home": s.url.home or None,
                "home_used": s.home_applied, "home_added_to_nats": s.nats_home}
    if s.source == "env":
        out |= {"owner": s.owner or None, "owner_from": s.owner_from or None}
    if s.reason:
        out["reason"] = s.reason
    if s.notices:
        out["notices"] = list(s.notices)
    if s.source == "none":
        out["note"] = f"no join URL is set: {WHERE}"
    if not sandboxed(environ):
        out["sandbox"] = ("none: the agent runs as the person and could change this project's "
                          "environment itself; only the harness's permission prompt stands in "
                          "between (ADR-028 point 4)")
    return out
