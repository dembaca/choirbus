"""The settings a console serves, on the host's side (RT-6.48 steps 8 onward;
ADR-015, the addition of 2026-12-03, points 1, 2 and 4).

With ``CB_SETTINGS_URL`` set, the MCP server fetches the console's settings
once at its start (``entry.main``, before the server module is imported and reads any
setting), never during a session: up to 3 tries while nothing answers and no cache
applies, the start's lookups and tries within ``START_LIMIT``. A console or DNS that did
not answer is said as such, with a reconnect or a new session; another answer than the
settings goes to the console's operator; neither as a setting to change. It computes the fingerprint over
the values under the fingerprint as served, before a value set by hand replaces one, and compares
it with the one or two from the first source that gives one (ADR-028 point 2):
set by hand (``CB_SETTINGS_FINGERPRINT``), else the TXT record at
``_choirbus.<the console's host>`` (``dnsfp``). On a match the served values fill
the names not set by hand; on a mismatch, with none given, with an answer
refused or with no answer and no cache, none is used and the gate stays closed:
no bus client, no NATS, no login and no release check start (``gate``). Under
``tls-only`` (the operator's explicit choice: the record ``v=cb1 tls-only`` or
``CB_SETTINGS_FINGERPRINT=tls-only`` by hand) the values are followed without a
comparison and no cache is read; from 0.130.0 (ADR-038) no mark "fingerprint required" is
read, so a ``tls-only`` from DNS is taken too (RISK-50). Without ``CB_SETTINGS_URL``
nothing here runs.

The cache (``served_answer``) and the confirmed set (``served_confirmed``) lie
in the login's file store (``keystore.store_directory``), under corral in the
sandbox's home, one pair per console (``entries``; ADR-038 point 5, RT-6.57): a host
that serves several installations keeps each console's offline fallback, and the
changes since the last confirmed set are said against its own console only; the single
pair of the releases before 0.130.0 is still written beside it, for an older server on the
same host, and copied to a console's own pair at its first start. The
cache is read only when the console does not answer, only for the same address, and
checked against the given fingerprint like a fresh answer. Under corral it keeps only
what ``_cacheable`` names.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Iterator, Mapping, MutableMapping
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from . import config, dnsfp, hostjoin, keystore, login_notice, release, served, startstage

log = logging.getLogger(__name__)

URL_ENV = "CB_SETTINGS_URL"
FINGERPRINT_ENV = "CB_SETTINGS_FINGERPRINT"
ANSWER_ENTRY = "served_answer"
CONFIRMED_ENTRY = "served_confirmed"
# the five served values outside the fingerprint: followed at the next start, named in `changed`
OTHERS = tuple(n for n in served.SERVED if n not in served.FINGERPRINTED)
NATS_URL, NATS_EXTERNAL = "CB_NATS_URL", "CB_NATS_EXTERNAL_URL"
DROPPED_SHOWN = 60  # characters of a dropped CB_NATS_URL that bus_info shows
TLS_ONLY = dnsfp.TLS_ONLY
LOOKUP_PAUSES = (1.0, 2.0)  # the TXT lookup is tried 3 times at a start: pauses between the tries
# The whole start: DNS lookups, console tries and their pauses (RT-6.48 step 8). Claude Code and
# OpenCode wait 30 s for an MCP server's handshake by default; uv and the imports need the rest.
START_LIMIT = 20.0
FETCH_PAUSES = (1.0, 2.0)  # the console is asked up to 3 times while nothing answers: pauses between
TRY_LEAST = 1.0            # no further try with less than this left of START_LIMIT
# no "Code " in it: startstage.sanitise takes the word after "code" for a login code
_AGAIN = "reconnect the choirbus server (in Claude Code, and pi, with /mcp) or start a new session"
RECONNECT = f"; once it is back, your human can {_AGAIN}"
# something else than the settings or a 5xx (a 4xx, a redirect, a certificate): waiting does not help
OPERATOR = "; your human tells the console's operator"
OPERATOR_STEP = "tell the console's operator what the reason says came instead of the settings"
LATE_STEP = _AGAIN
CERT_KEY = "served:certificate"  # what POST /v1/notice/shown takes back for the line below
CERT_WARNING = ("the certificate of the console at {console} could not be verified, so this session runs "
                "on its cached settings; your human tells the console's operator")
TLS_WARNING = ("the TLS connection to the console at {console} failed, so this session runs on its cached "
               "settings; your human tells the console's operator")
CONSOLE_STEP = f"{_AGAIN} once the console answers again"
LOOKUP_STEP = (f"{_AGAIN} once DNS answers; the lookup is tried 3 times at each start; an operator "
               "can check the TXT record")
# where a fingerprint comes from, in every reason that shows one (RT-6.48 step 10)
WHERE = ("A fingerprint comes only from your operator: the TXT record they publish at "
         "_choirbus.<the console's host>, or by another way than the console (the hand-out, a "
         "message); the computed value is what this console serves and must never be copied "
         f"into {FINGERPRINT_ENV}. Until the operator's value matches, this session stays off the "
         "bus (RT-6.48).")
HOW = ("ask your operator for the TXT record at _choirbus.<the console's host>, or put the "
       f"fingerprint they handed out, by another way than the console, into {FINGERPRINT_ENV} "
       "(two, comma-separated, during a rotation) and restart; never the computed value. An "
       "agent proposes no such change: it tells its human")
# CB_SETTINGS_URL's notice at every start, its last release (ADR-028 point 1)
OLD_URL_NOTE = (f"{URL_ENV} is still read and a later release removes it: set CB_JOIN_URL in this "
                "project's environment instead (ADR-028)")
# the start notice under tls-only, at every start (ADR-028 point 2)
TLS_ONLY_NOTE = ("the settings from {console} are not checked against a fingerprint, by the "
                 "operator's choice (tls-only, from {where}); tls-only is never set on a post's word")


@dataclass
class State:
    """This start's served settings: where they came from and why the gate is closed."""

    source: str = "hand"          # hand (no CB_SETTINGS_URL), console, cache, none
    console: str = ""             # the URL fetched (served.settings_url)
    computed: str = ""
    given: tuple[str, ...] = ()
    differs: tuple[str, ...] | None = None   # the six a hand-set value overrides, with where it is set (#867); None: nothing compared
    moved: tuple[str, ...] | None = None     # the six that moved since the last confirmed set (the refusal's text only)
    changed: tuple[str, ...] = ()
    pin: dict[str, Any] = field(default_factory=dict)
    cached_at: int = 0
    unanswered: str = ""          # why the console did not answer (the cache was read)
    reason: str = ""              # not empty: the gate is closed
    silent: str = ""              # console or dns: it did not answer, so the gate is closed
    untrusted: bool = False       # the cache was read after a TLS or certificate failure
    cert_shown: bool = False      # the turn end showed certificate_warning()
    step: str = ""                # the next step where no settings were fetched or confirmed for another cause than a mismatch
    fingerprint_source: str = ""  # hand, dns, tls-only, none (ADR-028 point 2); '' without a console
    tls_from: str = ""            # under tls-only: hand or dns
    dns: dict[str, Any] | None = None  # the lookup at _choirbus.<host>, when one was made
    notices: tuple[str, ...] = ()  # the start's notices (tls-only; a hand-set one beside a record)
    nats: dict[str, str] | None = None  # which of the console's NATS addresses this host uses (#1280); None: none selected
    external: str = ""            # the external NATS address to try after the internal one (selected: both)


_state = State()


def gate() -> str:
    """Why this session stays off the bus by its served settings; '' when it may go on.
    Checked where the bus client is made (compose.client_from_env), where NATS starts
    (compose.start_nats), by login.start and by release.check_loop (RT-6.48 step 11). Also
    the join's reason found at the MCP handshake (hostjoin.client_named, RT-6.51 step 5)."""
    return _state.reason or hostjoin.state().reason


def _silent_dns(state: State) -> str:
    """The name of the TXT lookup that got no answer while it was to give the fingerprint; ''."""
    dns = state.dns or {}
    return dns["name"] if state.fingerprint_source == "none" and dns.get("failed") and dns.get("name") else ""


def _unanswered(state: State, got: _Got) -> served.Refused | None:
    """The reason of a comparison that did not match where something did not answer: the console
    (the cache was compared) or DNS; None where both did. A cache that does not match the given
    fingerprint is a mismatch like any other, with only what the console did said in front: it
    is the more serious finding and never looks like a network problem."""
    name, console = _silent_dns(state), served.shown(state.console)
    if got.source == "cache":
        head = _no_settings(state.console, got.unanswered, name, got.away)
        if state.given:
            return served.Refused(f"{head}, so its cached settings were compared: {_mismatch(state)}")
        return _unfetched(f"{head} and its cached settings are not confirmed", got.away, name)
    if name:
        return _Unfetched(f"the lookup of {name} failed ({(state.dns or {})['failed']}), so the settings of "
                          f"{console} are not confirmed{RECONNECT}", LOOKUP_STEP, "dns")
    return None


def _cacheable(corral: bool) -> tuple[str, ...]:
    """The served names the cache keeps and restores. Under corral option (a), the owner's
    decision of 2026-12-03 (bus ask n1:ai-agent-bus-dev:7836): only the values under the fingerprint, since a steered agent can
    rewrite the cache in the sandbox's home and the five others are under no fingerprint.
    Option (b), no cache under corral, is ``()``; option (c), the whole answer, is
    ``served.SERVED``."""
    return served.FINGERPRINTED if corral else served.SERVED


@dataclass(frozen=True)
class _Got:
    answer: served.Answer
    source: str                   # console or cache
    body: bytes
    at: int = 0
    unanswered: str = ""
    away: bool = True             # the cache is read because waiting may bring an answer (no answer, a 5xx)
    untrusted: bool = False       # after a TLS or certificate failure


class _Unfetched(served.Refused):
    """The gate closes with no fingerprint to act on: `step` is the next step, `silent` names
    what did not answer (console or dns; '' when something did)."""

    def __init__(self, why: str, step: str, silent: str = "") -> None:
        super().__init__(why)
        self.step, self.silent = step, silent


def hand_tls_only(text: str) -> bool:
    """CB_SETTINGS_FINGERPRINT=tls-only: the person's own choice on this host (ADR-028 point 2)."""
    return text.strip().lower() == TLS_ONLY


def given_fingerprints(text: str) -> tuple[str, ...]:
    """CB_SETTINGS_FINGERPRINT: one fingerprint, or two comma-separated (the current and
    the next) during a rotation; each as served.given_fingerprint takes it. () when unset
    or tls-only (hand_tls_only)."""
    if not text.strip() or hand_tls_only(text):
        return ()
    items = text.split(",")
    if len(items) > 2:
        raise served.Refused(f"{FINGERPRINT_ENV}: one fingerprint, or two separated by a comma "
                             "during a rotation (the current and the next)")
    try:
        return tuple(served.given_fingerprint(item) for item in items)
    except served.Refused:
        raise served.Refused(f"{FINGERPRINT_ENV}: a fingerprint is 64 hex characters, or "
                             f"{TLS_ONLY} alone") from None


def _read(body: bytes, what: str) -> served.Answer:
    """An answer, fresh or cached: form 1 (served.parse_answer) and no value with a blank,
    backslash, control or format character (served.check_values): else all of it refused."""
    try:
        answer = served.parse_answer(body)
        served.check_values(answer.settings)
    except served.Refused as exc:
        raise served.Refused(f"{what} is refused: {served.shown(str(exc))}") from None
    return answer


def _load_json(store: keystore.HostFile, name: str) -> dict[str, Any] | None:
    """A store entry as a JSON object; None when absent. A file the store refuses (a
    symlink, another owner, readable by others) or one that is no object refuses."""
    try:
        raw = store.load(name)
    except keystore.KeyStoreError as exc:
        raise served.Refused(f"the store's {name} is refused: {exc}") from None
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise served.Refused(f"the store's {name} is not readable: remove it")
    return data


def _restrict(answer: served.Answer, names: tuple[str, ...]) -> served.Answer:
    return served.Answer({k: v for k, v in answer.settings.items() if k in names},
                         answer.pin_tag, answer.pin_commit, answer.pin_status)


def entries(console: str) -> tuple[str, str]:
    """The cache's and the confirmed set's entries of one console (ADR-038 point 5, RT-6.57):
    the sha256 of its address, 16 hex spelled as the letters a to p, as keystore.refresh_entry
    spells its hash (entry names are letters and _ only, on every store)."""
    digest = hashlib.sha256(console.encode("utf-8")).hexdigest()[:16]
    key = "".join(chr(ord("a") + int(c, 16)) for c in digest)
    return f"{ANSWER_ENTRY}_{key}", f"{CONFIRMED_ENTRY}_{key}"


def _migrate(store: keystore.HostFile, console: str) -> None:
    """An entry of the single place before 0.130.0 is copied to its console's own entry at
    the first start whose console it names, where that one has none yet (RT-6.57); one that
    names no console belongs to none. The single entry stays: an older server on the same
    host still reads it. A failure is logged: the start goes on without the copy."""
    for old, new in zip((ANSWER_ENTRY, CONFIRMED_ENTRY), entries(console), strict=True):
        try:
            raw = store.load(old)
            if raw is None or json.loads(raw).get("console") != console:
                continue
            if store.load(new) is None:
                store.save(new, raw)
        except (OSError, ValueError, AttributeError, keystore.KeyStoreError) as exc:
            log.warning("the store's %s was not copied to its console's entry: %s", old, exc)


def _from_cache(url: str, store: keystore.HostFile, corral: bool, why: str, away: bool) -> _Got:
    """The cached answer when the console did not answer: only its own console's (RT-6.57)."""
    names = _cacheable(corral)
    name = entries(url)[0]
    entry = _load_json(store, name) if names else None
    if entry is None or entry.get("console") != url:
        raise served.Refused("no cache holds its settings")
    try:
        body = base64.b64decode(str(entry.get("answer", "")), validate=True)
        at = int(entry.get("at", 0))
    except (binascii.Error, ValueError):
        raise served.Refused(f"the store's {name} is not readable: remove it") from None
    answer = _restrict(_read(body, "the cached answer"), names)
    return _Got(answer, "cache", body, at, why, away)


def _no_settings(console: str, why: str, dns: str, away: bool) -> str:
    """That the console did not answer (`away`) or gave no settings, with what came; `dns`: the
    name of a TXT lookup that got no answer too."""
    at = f"the console at {served.shown(console)}"
    if not away:
        head = (f"the certificate of {at} could not be verified, someone may be in between ({why})"
                if "certificate verify failed" in why else f"{at} gave no settings ({why})")
        return head + (f", and the lookup of {dns} failed," if dns else "")
    return f"{at} did not answer ({why})" + (f", nor did the lookup of {dns}," if dns else "")


def _unfetched(why: str, away: bool, dns: str) -> _Unfetched:
    """A reconnect where waiting may help, else the console's operator: never a setting."""
    if not away:
        return _Unfetched(why + OPERATOR, OPERATOR_STEP)
    return _Unfetched(why + RECONNECT, LOOKUP_STEP if dns else CONSOLE_STEP, "console")


def _fetch_time(url: str, deadline: float) -> float:
    """What one request may take of the start's limit; Refused when nothing is left (a slow
    store read), before httpx gets no time or a negative one."""
    timeout = round(min(served.TIMEOUT, deadline - time.monotonic()), 1)
    if timeout <= 0:
        raise _Unfetched(f"the start's {START_LIMIT:g} s were used up before the console at "
                         f"{served.shown(url)} was asked; your human can "
                         f"{_AGAIN}", LATE_STEP)
    return timeout


def _cached(exc: served.Refused, url: str, store: keystore.HostFile, corral: bool, cache: str) -> _Got | str:
    """The cache in place of an answer that did not come (`exc`), else why none applies."""
    if cache:
        return cache
    try:
        got = _from_cache(url, store, corral, served.shown(str(exc)), isinstance(exc, served.Unavailable))
    except served.Refused as no_cache:
        return str(no_cache)
    return replace(got, untrusted=isinstance(exc, served.Untrusted))


def _retry_pause(exc: served.Refused, pauses: Iterator[float], deadline: float) -> float | None:
    """The pause before the next try, None for no further one: only while nothing answers at
    all, with a pause left and TRY_LEAST of the time to `deadline` after it."""
    pause = next(pauses, None)
    if not isinstance(exc, served.NoAnswer) or pause is None:
        return None
    return pause if deadline - time.monotonic() >= pause + TRY_LEAST else None


def _answered(body: bytes) -> _Got:
    """The console's answer as read; _Unfetched where it is not taken."""
    try:
        return _Got(_read(body, "the console's answer"), "console", body)
    except served.Refused as exc:  # it came and is not taken: the operator's, never a setting here
        raise _Unfetched(f"{exc}{OPERATOR}", OPERATOR_STEP) from None


def _obtain(url: str, env: Mapping[str, str], store: keystore.HostFile, corral: bool,
            transport: Any, deadline: float, cache: str = "", dns: str = "") -> _Got:
    """A fresh answer; the cache only when none came (no connection, a timeout, a status
    not 200, over the size), and never where `cache` says why not (_cache_read). While
    nothing answers at all (served.NoAnswer) and no cache applies, the console is asked up
    to 3 times before `deadline` (RT-6.48 step 8). A malformed answer is an answer: refused,
    no cache read."""
    pauses = iter(FETCH_PAUSES)
    while True:
        try:
            body = served.fetch(url, timeout=_fetch_time(url, deadline), transport=transport, environ=env)
            break
        except _Unfetched:
            raise
        except served.Refused as exc:
            got = _cached(exc, url, store, corral, cache)
            if isinstance(got, _Got):
                return got
            pause = _retry_pause(exc, pauses, deadline)
            if pause is None:
                why, away = served.shown(str(exc)), isinstance(exc, served.Unavailable)
                raise _unfetched(f"{_no_settings(url, why, dns, away)} and {got}", away, dns) from None
            time.sleep(pause)
    return _answered(body)


def _canon(name: str, value: str) -> str:
    return served.canonical_keys(value) if name == served.KEYS else value


def _same(name: str, hand: str, console: str) -> bool:
    """Whether a hand-set value names what the console serves. The NATS URLs compare as sets of
    entries, the case and a closing `/` aside (#1280); the others as `_canon` reads them."""
    if name == "CB_NATS_URL":
        def key(v: str) -> frozenset[str]:
            return frozenset(e.rstrip("/").lower() for e in re.split(r"[,\s]+", v) if e)
        return key(hand) == key(console)
    return _canon(name, hand) == _canon(name, console)


def _moved(values: Mapping[str, str], confirmed: Mapping[str, Any]) -> tuple[str, ...] | None:
    """Which of the six differ from the last confirmed set; None without one. Only the text of a
    refusal names them (`_mismatch`): a console that moved one is not an override."""
    kept = confirmed.get("settings")
    if not isinstance(kept, dict):
        return None
    return tuple(n for n in served.FINGERPRINTED
                 if _canon(n, values.get(n, "")) != _canon(n, str(kept.get(n, ""))))


def _overrides(values: Mapping[str, str], env: Mapping[str, str]) -> tuple[str, ...]:
    """The six a value set in the environment replaces (#867, RT-6.48 step 13): the host's
    setting is not empty, the console serves a value for it and the two differ; each as the host's
    name with where it is set. A console that serves none is no override, and neither is a
    setting that agrees. Read before `_apply`, which leaves such a value as it is."""
    out = []
    for name in served.FINGERPRINTED:
        if name in (NATS_URL, NATS_EXTERNAL):
            continue  # the host's value only selects among the console's two (`_select_nats`)
        host = served.HOST_NAME.get(name, name)
        try:
            hand = config.env(host, environ=env)
        except config.EnvConflict:  # an old name set alone: the settings' own start refuses it, not this look
            continue
        console = values.get(name, "")
        try:
            moved = bool(hand and console and not _same(name, hand, console))
        except served.Refused:  # a control character in the hand-set keys: its use refuses it, not this look
            continue
        if moved:
            out.append(f"{host} (set in the environment)")
    return tuple(out)


def _pin(answer: served.Answer, env: Mapping[str, str]) -> dict[str, Any]:
    """The pin beside the running version: it informs, nothing runs, installs or blocks by
    it. The tag is compared, and the commit too when a harness's package names the one it
    started this server from (`CB_RUNNING_COMMIT`); a checkout does not know its own."""
    running = f"v{release.VERSION}"
    commit = release.running_commit(env)
    if answer.pin_tag and commit:
        return {"tag": answer.pin_tag, "commit": answer.pin_commit, "running": running,
                "running_commit": commit, "compared": "tag and commit",
                "differs": answer.pin_tag != running or answer.pin_commit != commit}
    if answer.pin_tag:
        return {"tag": answer.pin_tag, "commit": answer.pin_commit, "running": running,
                "differs": answer.pin_tag != running, "compared": "tag"}
    return {"status": answer.pin_status, "running": running,
            **({"running_commit": commit} if commit else {})}


def _origin(state: State) -> str:
    """Where the given fingerprint came from, for a reason."""
    if state.fingerprint_source == "dns" and state.dns:
        return f"the TXT record at {state.dns['name']}"
    return FINGERPRINT_ENV


def _mismatch(state: State, why_none: str = "") -> str:
    """The reason on a mismatch or with none given: computed and given side by side."""
    console = served.shown(state.console)
    if state.given:
        head = (f"the settings {console} serves do not match the fingerprint given in "
                f"{_origin(state)}: computed {state.computed}, given {', '.join(state.given)}")
    else:
        none = f"none is set by hand ({FINGERPRINT_ENV})" + (f" and {why_none}" if why_none else "")
        head = (f"no fingerprint is given: {none}, so nothing {console} serves is "
                f"used: computed {state.computed}, given none")
    if state.moved:
        head += f"; differs from the last confirmed set: {', '.join(state.moved)}"
    return f"{head}. {WHERE}"


class _Nats(NamedTuple):
    """What `_select_nats` decided: the info shown (None: the console serves no internal address,
    nothing changes here), the value CB_NATS_URL then holds and the external address to try after it."""

    info: dict[str, str] | None = None
    value: str = ""
    external: str = ""


def _hand_nats(env: Mapping[str, str]) -> str:
    """The CB_NATS_URL set in the environment; '' when none (or an old name set alone: the settings'
    own start refuses it, not this look)."""
    try:
        return config.env(NATS_URL, environ=env)
    except config.EnvConflict:
        return ""


def _select_nats(values: Mapping[str, str], env: Mapping[str, str]) -> _Nats:
    """Which of the console's NATS addresses this host uses (#1280, RT-6.48 step 13): the internal
    one (CB_NATS_URL) and the external one (CB_NATS_EXTERNAL_URL, optional). A CB_NATS_URL in the
    environment only selects: naming the internal one, that alone; naming the external one, that
    alone; any other value is dropped (the settings say so and why) and none is set, which leaves
    the internal one first and, when served, the external one after it. Nothing changes (an empty
    `_Nats`) when the console serves no internal address."""
    internal, external = values.get(NATS_URL, ""), values.get(NATS_EXTERNAL, "")
    if not internal:
        return _Nats()
    hand = _hand_nats(env)
    if _names(hand, internal):
        return _Nats({"selected": "internal"}, internal)
    if _names(hand, external):
        return _Nats({"selected": "external"}, external)
    info = {"selected": "both" if external else "internal"}
    if hand:
        info |= {"dropped": _address_shown(hand), "reason": NATS_DROPPED}
    return _Nats(info, internal, external)


def _address_shown(value: str) -> str:
    """A dropped value as bus_info shows it: the first entry's scheme, host and port only, never a user,
    a password, a path or a query (a secret may sit there); '(unreadable)' when it has no host."""
    entry = next((e for e in re.split(r"[,\s]+", value) if e), "")
    try:
        parts = urlsplit(entry)
        host, port = parts.hostname, parts.port
    except ValueError:
        return "(unreadable)"
    if not host or not parts.scheme:
        return "(unreadable)"
    return served.shown(f"{parts.scheme.lower()}://{host}{f':{port}' if port else ''}")[:DROPPED_SHOWN]


def _names(hand: str, served_value: str) -> bool:
    """Whether a hand-set CB_NATS_URL names a served address (both given)."""
    return bool(hand and served_value) and _same(NATS_URL, hand, served_value)


def _apply(values: Mapping[str, str], env: MutableMapping[str, str], nats: _Nats | None = None) -> None:
    """The served values fill only the names not set by hand: a value set by hand wins. A
    label is applied under its host setting's name (served.HOST_NAME, #671). The two NATS
    addresses are the exception: `_select_nats` says what CB_NATS_URL holds, and the external one
    is never put into the environment."""
    nats = nats or _Nats()
    if nats.info is not None:
        config.put(NATS_URL, nats.value, env)
    skipped = (NATS_EXTERNAL,) if nats.info is None else (NATS_URL, NATS_EXTERNAL)
    for name in served.SERVED:
        if name in skipped:
            continue
        value = values.get(name, "")
        host = served.HOST_NAME.get(name, name)
        if value and not config.env(host, environ=env):
            config.put(host, value, env)


def _followed(got: _Got, corral: bool) -> tuple[str, ...]:
    """The five others this answer speaks for: from a cache only those it keeps."""
    if got.source == "cache":
        return tuple(n for n in OTHERS if n in _cacheable(corral))
    return OTHERS


def _changed(values: Mapping[str, str], before: Any, names: tuple[str, ...]) -> tuple[str, ...]:
    """Which of the five others changed since the last start; none without a record."""
    if not isinstance(before, dict):
        return ()
    return tuple(n for n in names if str(values.get(n) or "") != str(before.get(n) or ""))


def _save(store: keystore.HostFile, state: State, got: _Got, others: dict[str, str],
          corral: bool) -> None:
    """The confirmed set, and the cache from a fresh answer (none under tls-only, which
    never reads one); a failure is logged, the values were confirmed all the same."""
    values = got.answer.settings
    names = _cacheable(corral) if state.fingerprint_source != "tls-only" else ()
    answer_entry, confirmed_entry = entries(state.console)
    try:
        if got.source == "console" and names:
            body = got.body if set(values) <= set(names) else _reduced(got.answer, names)
            cached = json.dumps({"console": state.console, "at": int(time.time()),
                                 "answer": base64.b64encode(body).decode("ascii")})
            for name in (answer_entry, ANSWER_ENTRY):  # the single one for a server before 0.130.0
                store.save(name, cached)
        confirmed = json.dumps({
            "console": state.console, "fingerprint": state.computed,
            "settings": {n: values.get(n, "") for n in served.FINGERPRINTED
                         if values.get(n) or n not in served.OPTIONAL_LINE},  # as before without an external NATS address
            "others": others})
        for name in (confirmed_entry, CONFIRMED_ENTRY):
            store.save(name, confirmed)
    except (OSError, keystore.KeyStoreError) as exc:
        log.warning("the served settings were not kept for the next start: %s", exc)


def _reduced(answer: served.Answer, names: tuple[str, ...]) -> bytes:
    """An answer of form 1 holding only `names` (the cache under corral, _cacheable)."""
    pin: dict[str, Any] = ({"pin": {"tag": answer.pin_tag, "commit": answer.pin_commit}}
                           if answer.pin_tag else {"pin": None, "pin_status": answer.pin_status})
    settings = {k: v for k, v in answer.settings.items() if k in names}
    return json.dumps({"form": served.FORM, "settings": settings, **pin}).encode()


def _compare(state: State, got: _Got, store: keystore.HostFile, env: MutableMapping[str, str],
             corral: bool, why_none: str = "") -> None:
    """The fingerprint over the six as served, before a hand-set value replaces one;
    on a match, or under tls-only, the values go into the environment, else Refused with
    the reason."""
    values = got.answer.settings
    state.computed = served.fingerprint(values)
    state.pin = _pin(got.answer, env)
    confirmed = _load_json(store, entries(state.console)[1]) or {}  # its own console's only (RT-6.57)
    state.moved = _moved(values, confirmed)
    state.differs = _overrides(values, env)
    nats = _select_nats(values, env)
    if state.fingerprint_source != "tls-only" and state.computed not in state.given:
        raise _unanswered(state, got) or served.Refused(_mismatch(state, why_none))
    _apply(values, env, nats)
    state.nats, state.external = nats.info, nats.external
    names = _followed(got, corral)
    before = confirmed.get("others")
    state.changed = _changed(values, before, names)
    others = {str(k): str(v) for k, v in before.items()} if isinstance(before, dict) else {}
    others.update({n: str(values.get(n) or "") for n in names})
    _save(store, state, got, others, corral)


def _fingerprint(state: State, env: Mapping[str, str], resolve: dnsfp.Resolve | None,
                 deadline: float) -> str:
    """The fingerprint's source, in order (ADR-028 point 2): set by hand, else the TXT
    record. Sets state.given, fingerprint_source, tls_from, dns and the notices; returns why
    no source gave one ('' when one did). Refused: a hand-set value or a record of the wrong
    form."""
    text = config.env(FINGERPRINT_ENV, environ=env)
    state.given = given_fingerprints(text)
    if state.given or hand_tls_only(text):
        state.fingerprint_source = "hand" if state.given else "tls-only"
        state.tls_from = "" if state.given else "hand"
        _beside(state, resolve)
        return ""
    state.fingerprint_source = "none"
    try:
        record = _lookup(state.console, resolve, deadline)
    except served.Refused as exc:
        state.dns = {"name": dnsfp.record_name(state.console), "refused": str(exc)}
        raise
    state.dns = record.info()
    if record.tls_only:  # taken from DNS too: no mark refuses it from 0.130.0 (ADR-038, RISK-50)
        state.fingerprint_source, state.tls_from = "tls-only", "dns"
    elif record.fingerprints:
        state.fingerprint_source, state.given = "dns", record.fingerprints
    return record.why_none()


def _lookup(url: str, resolve: dnsfp.Resolve | None, deadline: float) -> dnsfp.Record:
    """The record, tried again after LOOKUP_PAUSES when the lookup got no answer (a record
    that answers, also 'no record', is final; at most 3 x dnsfp.TIMEOUT plus the pauses, and
    never past `deadline`)."""
    def once() -> dnsfp.Record:
        return dnsfp.lookup(url, timeout=min(dnsfp.TIMEOUT, deadline - time.monotonic()), resolve=resolve)

    record = once()
    for pause in LOOKUP_PAUSES:
        if not record.failed or not record.name or deadline - time.monotonic() < pause + TRY_LEAST:
            break
        time.sleep(pause)
        record = once()
    return record


BESIDE_TIMEOUT = 1.5  # the lookup beside a hand-set fingerprint only informs: kept short


def _beside(state: State, resolve: dnsfp.Resolve | None) -> None:
    """With a fingerprint set by hand the record decides nothing; one that holds a v=cb1
    record earns the start notice that the hand-set one wins (ADR-028 point 2, the way over)."""
    try:
        record = dnsfp.lookup(state.console, timeout=BESIDE_TIMEOUT, resolve=resolve)
    except served.Refused as exc:
        state.dns = {"name": dnsfp.record_name(state.console), "refused": str(exc)}
        return
    state.dns = record.info()
    if state.fingerprint_source == "tls-only":
        if record.fingerprints:
            state.notices += (f"{TLS_ONLY} is set by hand ({FINGERPRINT_ENV}), but {record.name} "
                              "publishes a fingerprint: remove the setting and this host compares "
                              "again (ADR-028)",)
        return
    if record.tls_only:
        state.notices += (f"{record.name} says {TLS_ONLY}, but a fingerprint is set by hand "
                          f"({FINGERPRINT_ENV}), which decides: the comparison stays on. Your human keeps "
                          f"{FINGERPRINT_ENV} unless the operator tells them by another way that "
                          "they chose TLS only (ADR-028)",)
    elif record.fingerprints:
        state.notices += (f"a fingerprint is set by hand ({FINGERPRINT_ENV}) and {record.name} "
                          f"holds {len(record.fingerprints)} fingerprint record(s): the hand-set "
                          "one wins, so a changed fingerprint needs a new one by hand on this host; "
                          f"your human keeps {FINGERPRINT_ENV}: without it a forged tls-only from DNS would "
                          "switch the comparison off (ADR-028, RISK-50)",)


def _cache_read(state: State, corral: bool) -> str:
    """Why no cache may be read at this start; '' when it may. Never under tls-only: no
    fingerprint checks a rewritten cache. Under corral never with a fingerprint from DNS:
    there a steered agent can rewrite the cache in the sandbox's home, and an attacker on
    the host's resolver forges a record that matches it, with no console breach and no
    certificate (the cross-review of ADR-028's build); a fingerprint set by hand, which no
    agent sets, still checks it."""
    if state.fingerprint_source == "tls-only":
        return f"under {TLS_ONLY} no cache is read"
    if corral and state.fingerprint_source == "dns":
        return "under corral no cache is read with a fingerprint from DNS"
    return ""


def _start(env: MutableMapping[str, str], store: keystore.HostFile | None,
           transport: Any, resolve: dnsfp.Resolve | None = None) -> State:
    joined = hostjoin.state()
    if joined.reason:  # the join keeps the session off the bus (RT-6.51)
        return State(source="none", reason=joined.reason)
    old = config.env(URL_ENV, environ=env)
    if joined.url is not None:
        raw = joined.url.console
        notes = (f"{URL_ENV} is ignored: the join URL names the console",) if old else ()
    elif old:
        raw, notes = old, (OLD_URL_NOTE,)
    else:
        return State()
    try:
        url = served.settings_url(raw)
    except served.Refused as exc:
        return State(source="none", reason=f"{URL_ENV}: {exc}", notices=notes)
    state = State(source="none", console=url, notices=notes)
    return _follow(state, env, store, transport, resolve)


def _follow(state: State, env: MutableMapping[str, str], store: keystore.HostFile | None,
            transport: Any, resolve: dnsfp.Resolve | None) -> State:
    """The fingerprint's source, the fetch (or the cache) and the comparison for the console
    in `state`; any failure is the state's reason, never a traceback at the start."""
    url = state.console
    deadline = time.monotonic() + START_LIMIT
    try:
        why_none = _fingerprint(state, env, resolve, deadline)
        store = store if store is not None else keystore.HostFile(keystore.store_directory(env))
        corral = keystore.under_corral(env)
        _migrate(store, url)
        got = _obtain(url, env, store, corral, transport, deadline, cache=_cache_read(state, corral),
                      dns=_silent_dns(state))
        state.source, state.cached_at, state.unanswered = got.source, got.at, got.unanswered
        state.untrusted = got.untrusted
        _compare(state, got, store, env, corral, why_none)
    except _Unfetched as exc:
        state.reason, state.step, state.silent = str(exc), exc.step, exc.silent
    except served.Refused as exc:
        state.reason = str(exc)
    except Exception as exc:  # noqa: BLE001 — fail closed, never a traceback at the start
        state.reason = f"the console's settings were not read ({type(exc).__name__})"
    if state.fingerprint_source == "tls-only":  # at every start, also one that stays off
        where = "your own setting" if state.tls_from == "hand" else (state.dns or {}).get("name", "DNS")
        state.notices += (TLS_ONLY_NOTE.format(console=served.shown(state.console), where=where),)
        if state.moved:  # nothing is compared here, and the set confirmed now replaces the old one (#867)
            state.notices += (f"{', '.join(state.moved)} of the console's settings changed since the last "
                              "confirmed set, and tls-only compares nothing",)
    return state


def start(environ: MutableMapping[str, str] | None = None, *, store: keystore.HostFile | None = None,
          transport: Any = None, resolve: dnsfp.Resolve | None = None) -> State:
    """Once per process start, before the server module is imported (entry.main); never
    during a session. Returns this start's state; its reason, when set, closes the gate.
    `resolve`: the TXT lookup (dnsfp._resolve by default; tests hand in their own)."""
    global _state
    env = os.environ if environ is None else environ
    _state = _start(env, store, transport, resolve)
    if _state.reason:
        log.warning("served settings: %s", _state.reason)
        startstage.report("settings", _state.reason, how())
    else:
        startstage.clear("settings")
    for line in _state.notices:
        log.warning("served settings: %s", line)
    return _state


def how() -> str:
    """The next step while the served settings keep the gate closed (bus_info's `how`, the start
    stage): where no settings were fetched or confirmed for another cause than a mismatch, never
    a setting to change."""
    return _state.step or HOW


def unfetched() -> bool:
    """The gate is closed with no fingerprint to act on (how())."""
    return bool(_state.step)


# Why a CB_NATS_URL of the environment is not used (#1280): it names neither of the console's addresses
NATS_DROPPED = ("CB_NATS_URL in the environment names neither of the console's NATS addresses; it is "
                "ignored, the console's internal one is used")
# What a failed start and the session start say when such a value was dropped: the session may have been
# started with another NATS in mind, and the console's address is what is dialled
NATS_HINT = ("CB_NATS_URL in the environment names neither of the console's NATS addresses and is ignored: the "
             "console's internal one is used; if the start fails, take it out of the environment and restart")


def nats_hint() -> str:
    """NATS_HINT when this start's environment holds a CB_NATS_URL that names neither of the console's
    NATS addresses (it is dropped, RT-6.48 step 13), else ''; never beside a refusal of the settings
    (`reason`), which is the cause then. The failed stages `nats` and `home`, bus_info's `settings` and
    the session start's notices carry it."""
    return NATS_HINT if not _state.reason and "dropped" in (_state.nats or {}) else ""


def certificate_warning() -> str:
    """For bus_info and the turn-end notice of a session that runs on cached settings after a
    TLS or certificate error (RT-6.48 step 12); else ''."""
    if not _state.untrusted or _state.reason:
        return ""
    # served._tls_cause says this of an ssl.SSLCertVerificationError alone
    text = CERT_WARNING if "certificate verify failed" in _state.unanswered else TLS_WARNING
    return text.format(console=served.shown(_state.console))


def certificate_notice() -> str:
    """certificate_warning() as a terminal line, until the turn end showed it once in this
    server process."""
    line = "" if _state.cert_shown else certificate_warning()
    return login_notice.THEFT_PREFIX + line if line else ""


def certificate_shown() -> bool:
    """The harness put the line into its terminal; whether there was one to mark."""
    marked = bool(certificate_notice())
    _state.cert_shown = True
    return marked


def external_servers() -> str:
    """The external NATS address to try after the internal one, from this start's console ('' for none:
    no console, none served, or a CB_NATS_URL of the environment that selected one address)."""
    return "" if _state.reason else _state.external


def with_nats_hint(step: str) -> str:
    """A failed start's next step, led by the hint where one holds."""
    return f"{hint}; then: {step}" if (hint := nats_hint()) else step


def _beside_info(s: State) -> dict[str, Any]:
    """The optional keys of `info`: `nats` (selected internal|external|both; dropped and reason for a
    foreign value, #1280), `dns` when a lookup was made and the start's `notices`."""
    return ({"nats": dict(s.nats)} if s.nats is not None else {}) | (
        {"dns": s.dns} if s.dns is not None else {}) | ({"notices": list(s.notices)} if s.notices else {})


def info() -> dict[str, Any]:
    """bus_info's `settings` (RT-6.48 step 13): where the values came from, the console,
    the computed and given fingerprints, which of the six a value set in the environment overrides (each with where it is set),
    which of the five others changed since the last start, the pin, and the reason."""
    s = _state
    join = {"join": hostjoin.info()}  # RT-6.51
    if s.source == "hand":
        return {"source": "hand", "fingerprint_source": "none"} | join
    out: dict[str, Any] = {"source": s.source, "console": served.shown(s.console),
                           "fingerprint_source": s.fingerprint_source or "none",
                           "computed": s.computed or None, "given": list(s.given),
                           "differs": None if s.differs is None else list(s.differs),
                           "changed": list(s.changed), "pin": s.pin or None}
    if s.fingerprint_source == "tls-only" and s.moved:  # names only; with a fingerprint a matching change is the operator's
        out["changed_since_confirmed"] = list(s.moved)
    out |= _beside_info(s)
    if s.source == "cache":
        out |= {"cached_at": s.cached_at, "unanswered": s.unanswered}
    if s.reason:
        out["reason"] = s.reason
    return out | join | ({"hint": hint} if (hint := nats_hint()) else {})


def console_address(environ: Mapping[str, str] | None = None) -> str:
    """The console's address this start follows: the join URL's (RT-6.51), else
    CB_SETTINGS_URL; '' without either. For the header's console link (RT-6.6 step 7) and
    the MCP instructions."""
    joined = hostjoin.state().url
    if joined is not None:
        return joined.console
    return config.env(URL_ENV, environ=os.environ if environ is None else environ).strip()


def note() -> str:
    """The session start's line while the gate is closed (hookapi.start_notes); no value."""
    if not _state.reason:
        return ""
    if _state.silent:
        what = "DNS" if _silent_dns(_state) else "the console"
        return (f"Choirbus is off in this session: {what} did not answer at the start (bus_info's settings "
                f"say why); tell your human: once it is back, {_AGAIN}")
    return ("Choirbus is off in this session: the console's settings are not confirmed "
            "(bus_info's settings say why); tell your human")


def notices() -> list[str]:
    """The start's notices for the session start's line (hookapi.start_notes): tls-only at
    every start, a hand-set fingerprint beside a record (ADR-028 point 2); the join's
    (RT-6.51): its own notices (a join file no longer read, RT-6.57), and, on a host that
    follows no console, that no join URL is set. Never a value an agent should copy."""
    joined = hostjoin.state()
    lines = [*joined.notices, *_state.notices, *([hint] if (hint := nats_hint()) else [])]
    if joined.source == "none" and _state.source == "hand" and not joined.reason:
        lines.append(f"no join URL is set: {hostjoin.WHERE}")
    return lines  # the hook puts "Bus settings: " in front (hooks/session-start-link.sh)
