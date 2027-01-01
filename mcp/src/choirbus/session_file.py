"""Session file: the bot a session registered itself, for `claude --continue`.

session_start writes it (0600), session_end removes it; the server's exit
touches it, and the next server of the same Claude Code session takes the bot
over from it (RT-6.10). It lives next to the corral session files, so
``choirbus-sweep.sh`` sees it too: it records CB_SESSION_PID, which the sweep
uses to tell a live session from an abandoned one. No shell reads its token:
hooks and scripts ask the server's hook API (RT-6.17), whose endpoint file is
keyed the same way (keyed_path).

Two sessions must never share a key. Under Claude Code it is the session
(CLAUDE_CODE_SESSION_ID), which Claude Code puts into the environment of the
MCP server, the hooks and every command the agent starts. Under Vibe it is the
app server's process and the folder it serves (CB_VIBE_PID, workspace_key, #532):
Vibe gives neither the server nor the hooks a session id, and a process number
alone comes round again after a reboot. Elsewhere (Cursor, OpenCode, Codex)
nothing names a session, so it is the workspace (workspace()): one MCP server
per workspace, one bot per workspace. Keyed on the project alone, a second
Claude Code session in the same checkout overwrote the first one's file: the
first agent's hooks and listener then ran as the second bot and never saw the
messages for its own (RT-6.10).
"""

from __future__ import annotations

import base64
import errno
import fcntl
import hashlib
import logging
import os
import re
import stat
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import config

DEFAULT_AGENT_PREFIX = "agent-"


def agent_prefix(values: Mapping[str, str] | None = None) -> str:
    """The username prefix of the agents (BOT_USERNAME_PREFIX of the registrar, arc42 §7.1):
    MM_AGENT_PREFIX when set, else "agent-". ``values`` is the environment by default, or a
    session file's keys. Must match cb_agent_prefix in cli/choirbus-lib.sh.
    """
    v = os.environ if values is None else values
    return v.get("MM_AGENT_PREFIX") or DEFAULT_AGENT_PREFIX


@dataclass
class SessionInfo:
    url: str
    name: str
    username: str
    user_id: str
    # The registrar's signed owner claim (RT-6.24); '' when it sent none.
    attestation: str = ""


# A transcript larger than this is not read at all (RT-6.9).
TRANSCRIPT_MAX = 64 << 20


def read_transcript(path: str | os.PathLike[str]) -> str | None:
    """A transcript's text, or None when it may not or cannot be read (RT-6.9).

    The path came from the agent's side. Never through a symlink in its last
    part, never a FIFO or device (opened non-blocking, a regular file only),
    nothing over TRANSCRIPT_MAX.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except (OSError, ValueError):
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > TRANSCRIPT_MAX:
            return None
        chunks: list[bytes] = []
        size = 0
        while size <= TRANSCRIPT_MAX:
            chunk = os.read(fd, min(1 << 20, TRANSCRIPT_MAX + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size > TRANSCRIPT_MAX:
            return None
        return b"".join(chunks).decode("utf-8")
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)


# The state folder under ${XDG_STATE_HOME:-~/.local/state} (#356, the rename to Choirbus).
# Since 0.113.0 it is the only one read: `mm-agent-bus`, written before 0.111.0, was read until
# 0.112.0, and its login store is removed once (keystore.remove_old_login). The same name:
# cli/choirbus-lib.sh (cb_state_names), opencode/plugin and pi (STATE_NAMES).
STATE_DIR_NAME = "choirbus"
STATE_DIR_NAMES = (STATE_DIR_NAME,)
# The folder before the rename: no longer read; attach still denies it (its login may remain).
OLD_STATE_DIR_NAME = "mm-agent-bus"


def state_dir() -> Path:
    return host_state_dir()


def state_base() -> Path:
    """Where the state folders lie: $XDG_STATE_HOME, else ~/.local/state."""
    return Path(os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state"))


def host_state_dir() -> Path:
    """The host's state directory, shared by every server of this user: the
    session files and the endpoint files."""
    return state_base() / STATE_DIR_NAME


def state_dirs() -> list[Path]:
    """Every state folder a file of another process may lie in, newest name first."""
    base = state_base()
    return [base / name for name in STATE_DIR_NAMES]


def dir_problem(st: os.stat_result, mask: int) -> str:
    """Why a directory with this lstat result is not this user's own, '' when it is: a real
    directory (not a link), owned by this user, with none of `mask`'s mode bits. The one rule
    for the state folders a reader trusts (0o022), the login store (0o077, keystore.HostFile)
    and the copy of it (copy_dir_once)."""
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return "is a link or not a directory"
    if st.st_uid != os.geteuid():
        return "is not owned by this user"
    if st.st_mode & mask:
        return "is open to group or world"
    return ""


def file_problem(st: os.stat_result) -> str:
    """Why a stored file (fstat of the descriptor opened with O_NOFOLLOW) is refused, ''
    when it is not: a regular file of this user, nothing for group or world. The login
    store's rule (keystore.HostFile.load), and the copy's (copy_dir_once)."""
    if not stat.S_ISREG(st.st_mode):
        return "not a regular file"
    if st.st_uid != os.geteuid():
        return "not owned by this user"
    if st.st_mode & 0o077:
        return "readable by group or world"
    return ""


def trusted_dir(path: Path, mask: int = 0o022) -> bool:
    """Whether `path` is this user's own directory by dir_problem's rule."""
    try:
        return not dir_problem(os.lstat(path), mask)
    except OSError:
        return False


def written_dir_problem(path: Path) -> str:
    """Why the state folder this release writes is refused, '' when it is not (#356): owner
    only, a real directory (not a link) of this user; the group's write bit stays allowed,
    since a shell's `mkdir -p` under umask 002 makes it 0775. Without this, someone who can
    write the state base could make the new folder first and have it taken as this user's.
    The same rule: cb_state_dirs in cli/choirbus-lib.sh (`-O`), busFile in the OpenCode and
    pi plugins. The other folders keep trusted_dir's stricter one."""
    try:
        return dir_problem(os.lstat(path), 0)
    except OSError as exc:
        return f"cannot be read ({type(exc).__name__})"


def judge_written(d: Path) -> None:
    """Before a write into directory `d`: when it is the state folder this release writes,
    refuse it (OSError) unless written_dir_problem passes it (#356)."""
    if d == host_state_dir() and (why := written_dir_problem(d)):
        raise OSError(errno.EPERM, f"the state folder {why}", str(d))


# The workspace the client named in roots/list, when the environment names none.
_roots_dir: str | None = None
# Where the workspace may come from, before roots and cwd (RT-6.17 step 2).
# Read through config.env, which refuses MM_WORKSPACE set alone since 0.106.0 (docs/env-names.md).
WORKSPACE_VARS = ("CLAUDE_PROJECT_DIR", "CB_WORKSPACE")


def workspace() -> tuple[str, str]:
    """The directory a session without a session id is keyed on, and its source:
    CLAUDE_PROJECT_DIR, CB_WORKSPACE (Cursor: ``${workspaceFolder}``), the
    first file:// root the client named (roots), else the server's working
    directory (cwd; OpenCode starts its servers there). Resolved, so a shell
    that walks up from its real directory meets the same name. Must match
    cb_bus_file in cli/choirbus-lib.sh (RT-6.17 step 2)."""
    for var in WORKSPACE_VARS:
        value = config.env(var).strip()
        if value:
            return os.path.realpath(value), var
    if _roots_dir:
        return _roots_dir, "roots"
    return os.path.realpath(os.getcwd()), "cwd"


def too_broad(path: str) -> bool:
    """/, the home directory or a directory above it: no workspace to key an
    endpoint file on (RT-6.17 step 2), a shell anywhere below would find it."""
    home = os.path.realpath(str(Path.home()))
    path = os.path.realpath(path)
    return path == home or home.startswith(path.rstrip("/") + "/")


def unkeyed() -> str:
    """The directory the endpoint file is not keyed on, or '': without a
    session id the working directory or the client's root, when it is / or
    the home directory (or above it). A variable that names it is taken."""
    if session_id() or vibe_pid():
        return ""
    path, source = workspace()
    return path if source in ("cwd", "roots") and too_broad(path) else ""


def project_dir() -> str:
    return workspace()[0]


def workspace_key() -> str:
    """The first 16 hex of sha1 of the workspace (project_dir), as keyed_path and
    cb_workspace_key in cli/choirbus-lib.sh hash it (RT-6.57)."""
    return hashlib.sha1(project_dir().encode()).hexdigest()[:16]


def root_path(uri: str) -> str | None:
    """A client's file:// root as the real path of a directory, else None."""
    parts = urlsplit(uri)
    if parts.scheme != "file" or parts.netloc not in ("", "localhost"):
        return None
    path = unquote(parts.path)
    if not os.path.isabs(path) or not os.path.isdir(path):
        return None
    return os.path.realpath(path)


def set_roots_dir(path: str) -> bool:
    """Key on the client's first root from now on, where neither a session id
    nor the environment names the workspace. True when the key changed."""
    global _roots_dir
    if session_id() or workspace()[1] not in ("cwd", "roots"):
        return False
    before = keyed_path("mcp")
    _roots_dir = path
    return keyed_path("mcp") != before


# --- writing state files --------------------------------------------------------

def ensure_private_dir(path: Path) -> None:
    """A directory of this user, not a symlink, writable by nobody else."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise OSError(errno.ENOTDIR, "not a real directory", str(path))
    if st.st_uid != os.geteuid():
        raise OSError(errno.EPERM, "not this user's directory", str(path))
    if st.st_mode & 0o022:
        raise OSError(errno.EPERM, "writable by others", str(path))


def make_state_dir() -> str:
    """Make the state folder this release writes, 0700, at the server's start before
    anything else writes there (#356): a shell's `mkdir -p` under umask 002 would make it
    0775, and the login store (keystore.HostFile) refuses a folder open to the group.
    One that is there already is judged, never tightened (another may have put files in it):
    ensure_private_dir's reason, '' when it passes."""
    d = host_state_dir()
    try:
        d.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass
        ensure_private_dir(d)
    except OSError as exc:
        return exc.strerror or type(exc).__name__
    return ""


def _state_parent(path: Path) -> Path:
    d = path.parent
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    judge_written(d)
    if os.path.islink(path):
        raise OSError(errno.ELOOP, "state file is a symlink", str(path))
    return d


def write_private(path: Path, text: str) -> None:
    """Replace a state file, 0600: a new file in its directory (mkstemp,
    exclusive), then renamed over it. Refuses a symlink in its place: nothing
    written here may land in the file it points to (RT-6.18)."""
    d = _state_parent(path)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def append_private(path: Path, text: str, create: bool = True) -> None:
    """Append to a state file, 0600, never through a symlink (O_NOFOLLOW). With `create=False`
    a file that is not there is not created (FileNotFoundError): a file another process removed
    must not come back holding only this text."""
    _state_parent(path)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | (os.O_CREAT if create else 0) | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as fh:
        fh.write(text)


def session_id() -> str:
    return os.environ.get("CLAUDE_CODE_SESSION_ID", "").strip()


# The Vibe app server's pid, handed on by vibe/server.sh (#532): Vibe starts a plugin's MCP
# server and its hooks as children of one process and gives none of them a session id. One app
# server is one session; the number stays across /clear and /resume, which change only the
# session. It never names one alone: after a reboot process numbers repeat, so the folder it
# serves is in every name too (keyed_path, session_tie).
VIBE_PID_VAR = "CB_VIBE_PID"


def vibe_pid() -> str:
    """The pid of the Vibe process this server serves, or '' when the variable names none
    (#532). A plain pid of ASCII digits, checked before `int` reads it (which would raise for
    "²"), written as the number it is, so no leading zero reaches a file name: it goes into file
    names and, hashed with the folder, into CB_TIE (RT-6.10), as cb_vibe_pid in
    cli/choirbus-lib.sh takes it too."""
    value = os.environ.get(VIBE_PID_VAR, "").strip()
    if not (value.isascii() and value.isdigit()) or int(value) <= 1:
        return ""
    return str(int(value))


def keyed_path(prefix: str, sid: str | None = None) -> Path:
    """A file of this session in the state dir: <prefix>-sid-<key>.env keyed on
    the session id (`sid`, else the environment's), <prefix>-vibe-<folder key>-<pid>.env on a
    Vibe process (CB_VIBE_PID, #532), else <prefix>-<key>.env keyed on the workspace. A Vibe
    name holds the folder and the process both: after a reboot process numbers repeat, and two
    sessions in one checkout share the folder, so neither alone names one (RT-6.10). Must match
    cb_bus_file and cb_start_file in cli/choirbus-lib.sh."""
    sid = session_id() if sid is None else sid.strip()
    if sid:
        return state_dir() / f"{prefix}-sid-{hashlib.sha1(sid.encode()).hexdigest()[:16]}.env"
    if pid := vibe_pid():
        return state_dir() / f"{prefix}-vibe-{workspace_key()}-{pid}.env"
    key = hashlib.sha1(project_dir().encode()).hexdigest()[:16]
    return state_dir() / f"{prefix}-{key}.env"


# --- the kept state's key (RT-6.2, ADR-014 phase 5 piece 2b) ---------------------

_BOT_ID_RE = re.compile(r"[a-z0-9]{26}")
# The session's NATS name and the home it is the name in, once the bus has it (use_nats_name).
_nats_name: tuple[str, str] | None = None
# The kinds of kept state the MCP server reads, copied to the new key once (piece 2b: last,
# threads, unanswered; piece 14c-1: the rest). A bare kind is <kind>-<key>.env, one with a dot
# names its extension. Not copied: the locks (a lock belongs to its process), channel- (this
# process's channel confirmation, moved by latch), nonce- (an input of the name itself, so it
# stays keyed by the bot id) and the files of one turn the hooks keep (listen-, update-, turn-).
# askmode- went in 0.134.0 (#1867): no ask mode is kept; choirbus-sweep.sh still removes old ones.
STATE_KINDS = ("last", "posts", "threads", "mine", "unanswered", "asks", "read", "remind", "gate", "stall", "notice", "theft",
               "presence", "coord", "receipts", "stats.jsonl", "crown.log", "permission.log", "context.json")
# Moved, not copied: the counters, so no part publishes them twice (RT-6.9 step 2).
MOVED_KINDS = frozenset({"stats.jsonl"})


def _kind_file(kind: str, key: str) -> str:
    """The file name of a STATE_KINDS entry under `key`."""
    base, dot, ext = kind.partition(".")
    return f"{base}-{key}.{ext}" if dot else f"{kind}-{key}.env"


def use_nats_name(name: str, home: str) -> None:
    """The bus knows the session's NATS name `name` (as the agent of `home`): the kept state is
    keyed by it from now on, for the rest of the process (RT-6.2 step 9), so the bus stopping
    (before the exit handler's BYE) moves no file. A name that is no key leaves the key as it was."""
    global _nats_name
    _nats_name = (name, home) if name and key_ok(name) else None
    if _nats_name is not None and _key_listener is not None:
        try:
            _key_listener()
        except Exception as exc:  # noqa: BLE001 — bookkeeping (the endpoint file)
            logging.getLogger(__name__).debug("state key not announced: %s", type(exc).__name__)


# Told once the key is latched: the hook API writes it into its endpoint file (CB_STATE_KEY),
# so choirbus-sweep.sh keeps the name's files while this server runs (RT-6.1 step 7).
_key_listener: Callable[[], None] | None = None


def on_state_key(listener: Callable[[], None] | None) -> None:
    """Call `listener` when use_nats_name latches a NATS name (one per process: the last set)."""
    global _key_listener
    _key_listener = listener


# The agent's readable name from the login service's record (#413): latched once per
# process when the session's own attestation states one, so the endpoint file and the
# status line can show it without reading the record again.
_alias: list[str] = []
_alias_listener: Callable[[], None] | None = None


def on_alias(listener: Callable[[], None] | None = None) -> None:
    """Call `listener` when use_alias latches a readable name (once per process)."""
    global _alias_listener
    _alias_listener = listener


def use_alias(alias: str) -> None:
    """The session's own record states the readable name `alias` (#413): shown beside the
    NATS name, never a key of anything. A form check first: a malformed record fields
    nothing."""
    if not isinstance(alias, str) or not _ALIAS_RE.fullmatch(alias) or "-" not in alias:
        return  # #523's read, 6: no bare reserved or NATS-name form
    if _alias and _alias[0] == alias:
        return
    if _alias:
        _alias[0] = alias  # a re-formed name follows (#523's whole read, 3)
    else:
        _alias.append(alias)
    if _alias_listener is not None:
        try:
            _alias_listener()
        except Exception as exc:  # noqa: BLE001 — bookkeeping (the endpoint file)
            logging.getLogger(__name__).debug("readable name not announced: %s", type(exc).__name__)


def nats_alias() -> str:
    """The readable name the own record stated (#413), "" without one."""
    return _alias[0] if _alias else ""


_ALIAS_RE = re.compile(r"[a-z][a-z0-9._-]{1,31}")


def nats_state_key() -> str:
    """The NATS name the kept state is keyed by (RT-6.2 step 9), "" while that is the bot id."""
    return _nats_name[0] if _nats_name else ""


# A state key's two forms (RT-6.2 step 9), the same as cb_state_key_re in cli/choirbus-lib.sh:
# a Mattermost bot id (26 [a-z0-9]) or a NATS name (25 lower-case base32, natsbus.agent_name).
_STATE_KEY_RE = re.compile(r"[a-z0-9]{26}|[a-z2-7]{25}")


def key_ok(key: str) -> bool:
    """Whether `key` may name a state file: exactly a Mattermost bot id (26 [a-z0-9]) or a
    NATS name (25 [a-z2-7]), as the scripts' cb_state_key checks it. The key names files, so
    nothing looser: no capitals (on a case-insensitive file system two names differing in
    case would share one file), no path part, dot, underscore or dash."""
    return isinstance(key, str) and bool(_STATE_KEY_RE.fullmatch(key))


def state_key(uid: str, nats_name: str | None = None, home: str | None = None) -> str:
    """The key of the session's kept state (RT-6.2 step 9): the NATS name when use_nats_name
    latched it (plan B piece 2 was on at the start), else `uid`, the bot's Mattermost id.
    An empty `uid` (no bot) is the latched name too, else empty: no key, no state (piece 14c-1).
    `nats_name` is the session's own, unless named (tests); `home` is unused then."""
    name = nats_name if nats_name is not None else (_nats_name[0] if _nats_name else None)
    if name is not None and key_ok(name):
        return name
    return uid


def copy_state_once(uid: str, name: str, kinds: tuple[str, ...] = STATE_KINDS, *, since: int | None = -1) -> list[str]:
    """Copy the kept state keyed by the bot id `uid` to the files keyed by the NATS name
    `name` (RT-6.2 step 9), per kind: a missing `<kind>-<name>.env` is made from an existing
    `<kind>-<uid>.env`, unless the marker says it was copied and the session deleted it
    since (the source is then not newer than the marker); an existing one is replaced only
    by a source with a newer mtime (a switch that was off in between wrote the bot id's
    file), never by an older source. A symlink as source or target is refused, and so is a
    file that is not UTF-8 (a warning, the latch goes on). A copied source stays where it
    is, so the old plugin still finds its copy. The marker `copied-<name>.env` holds the
    source ids. The source is a bot id or, at a takeover (_copy_source), the name of a
    predecessor. The counters (MOVED_KINDS) are moved instead, resumable after a kill
    (_move): no part publishes them twice, and the source is gone afterwards. `since` is
    the marker's time of an earlier copy from `uid` (-1: read it from the marker; _take
    passes what the marker said before it wrote its intent). Returns the kinds copied."""
    if not (key_ok(uid) and key_ok(name)) or uid == name:
        return []
    d = state_dir()
    marker = d / f"copied-{name}.env"
    marked_at = _marked_at(marker, uid) if since == -1 else since
    done: list[str] = []
    for kind in kinds:
        src, dst = d / _kind_file(kind, uid), d / _kind_file(kind, name)
        try:
            if kind in MOVED_KINDS:
                if _move(src, dst, marker):
                    done.append(kind)
                continue
            if dst.is_symlink() or src.is_symlink() or not src.is_file():
                continue
            src_at = src.stat().st_mtime_ns
            if dst.exists():
                if src_at <= dst.stat().st_mtime_ns:
                    continue
            elif marked_at is not None and src_at <= marked_at:
                continue
            try:
                text = src.read_text()
            except UnicodeDecodeError:
                logging.getLogger(__name__).warning("session: %s is not UTF-8: not copied, the latch goes on",
                                                    src.name)
                continue
            write_private(dst, text)
            done.append(kind)
        except OSError:
            continue
    if done or uid not in _marker_ids(marker):
        _mark(marker, add_ids=[uid])
    return done


def _marked_at(marker: Path, uid: str) -> int | None:
    """When `marker` says the state of `uid` was copied (its mtime), None when it does not
    say so or the copy from `uid` is still under way (CB_TAKING=<uid>, _take)."""
    lines = _marker_lines(marker)
    if f"CB_COPIED_FROM={uid}" not in lines or f"CB_TAKING={uid}" in lines:
        return None
    try:
        return marker.stat().st_mtime_ns
    except OSError:
        return None


# The counter claims (<src>.moving-<pid>) this process made: a leftover with this process's
# pid that it did not make is a dead process's whose pid came back.
_claims: set[str] = set()


def _utf8(path: Path) -> bytes | None:
    """The bytes of `path`, None (and a warning) when they are not UTF-8: such a counters file
    stays where it is and the latch goes on."""
    data = path.read_bytes()
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        logging.getLogger(__name__).warning("session: %s is not UTF-8: not moved, the latch goes on", path.name)
        return None
    return data


def _journal(marker: Path | None) -> dict[str, int]:
    """The appends `marker` says were started: claim file name -> the target's size before."""
    out: dict[str, int] = {}
    for line in _marker_lines(marker) if marker is not None else []:
        if line.startswith("CB_APPENDING="):
            claim, _, size = line.removeprefix("CB_APPENDING=").rpartition(":")
            if claim and size.isdigit():
                out[claim] = int(size)
    return out


def _appended(marker: Path | None) -> set[str]:
    """The claims `marker` says were appended whole and only their removal failed
    (CB_APPENDED=<claim>, written at the narrowing, _narrow): removed, never appended again."""
    return {ln.removeprefix("CB_APPENDED=") for ln in _marker_lines(marker) if ln.startswith("CB_APPENDED=")}


def _journaled_elsewhere(claim: str, marker: Path | None) -> bool:
    """Whether another name's marker journals an append of `claim` (CB_APPENDING or
    CB_APPENDED): that name's takeover resolves it against its own file, not this one."""
    for other in state_dir().glob("copied-*.env"):
        if other != marker and not other.is_symlink() and (claim in _journal(other) or claim in _appended(other)):
            return True
    return False


# The predecessors' locks this process holds through _claim, fd -> name, while a takeover finishes them.
_claimed: dict[int, str] = {}


def _claim_owners(claim: str) -> list[str]:
    """The names whose markers say they made `claim` (CB_CLAIM=<claim>, written before the rename,
    _move_own): the takers, each holding key-<name>.lock for its whole run. More than one when a
    line outlived its claim (a take-along leaves it) and a later taker's pid came round again. Empty
    for a claim no marker names (one from before this line): the pid alone then decides."""
    return [m.name.removeprefix("copied-").removesuffix(".env") for m in sorted(state_dir().glob("copied-*.env"))
            if not m.is_symlink() and f"CB_CLAIM={claim}" in _marker_lines(m)]


def _lock_held(name: str) -> bool:
    """Whether a process holds key-<name>.lock now (a process holds it for its whole run). A lock
    that is not there is not held; one that cannot be looked at counts as held, so a claim is
    never taken along on a doubt."""
    if name in _claimed.values() or name in _key_fds:
        # This process holds it itself, as a predecessor it finishes (_claim) or as its own name (a quick
        # --resume gets the name of a killed taker again): a second handle would meet its own flock as
        # busy, or on an emulated flock (NFS) take it and drop the real one with its close.
        return False
    path = state_dir() / f"key-{name}.lock"
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        return not _flock(fd)  # taken here: nobody held it
    except OSError:
        return True
    finally:
        os.close(fd)  # and the flock with it


def _claim_alive(claim: str, pid: str) -> bool:
    """Whether the taker that made `claim` still works on it. Not by its pid alone, which a
    process that has nothing to do with it may have got since (#341): a claim the taker's marker
    names is alive while one of those names' key-<name>.lock is held; one no marker names (from before
    CB_CLAIM, or whose line could not be written) falls back to the pid."""
    owners = _claim_owners(claim)
    return any(_lock_held(o) for o in owners) if owners else _pid_alive(pid)


def _append_bytes(path: Path, data: bytes) -> None:
    _state_parent(path)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
    finally:
        os.close(fd)


def _append(claim: Path, data: bytes, dst: Path, marker: Path | None) -> None:
    """Put the claim's counters `data` into `dst` and remove the claim. With no `dst` one
    rename. Else `dst`'s size goes into the marker first (CB_APPENDING=<claim>:<size>), then
    the append, then the claim goes: a takeover after a kill in between tells from the size
    whether the append was done, in part or not at all (_move)."""
    if not dst.exists() and not dst.is_symlink():
        os.rename(claim, dst)
        return
    size = dst.stat().st_size
    if marker is None or not _mark(marker, add=[f"CB_APPENDING={claim.name}:{size}"]):
        raise OSError(errno.EIO, "the counter move cannot be journaled", str(marker))
    try:
        _append_bytes(dst, data)
    except OSError:
        # A short write (a full disk) leaves no fragment for the next line to glue onto, and
        # the retry appends the claim whole: cut back to the journaled size, if that works.
        try:
            os.truncate(dst, size)
        except OSError:
            pass
        raise
    claim.unlink()


def _move(src: Path, dst: Path, marker: Path | None = None) -> bool:
    """Move the counters `src` into `dst` (RT-6.2 step 9), claimed on the source side: `src`
    is renamed to `<src>.moving-<pid>` first, then renamed to `dst` or appended to it
    (_append, journaled in `marker`, the target name's, which also says who made the claim:
    CB_CLAIM=<claim>, so a later start tells a live taker from a pid that came back, #341). A
    claim a killed process left (`<src>.moving-<pid>` of a dead taker, not journaled by another name) is taken along
    first: one this marker journals is appended only as far as `dst` lacks it, so a kill
    between the append and the removal doubles nothing. The caller holds the lock of the
    source's name. Whether anything moved. A claim it leaves behind that is not another
    name's to finish (a pid that runs again, a claim under this pid it did not make, an
    append that failed) goes into _stranded: the takeover is then not done (_take)."""
    moved = False
    journal, appended = _journal(marker), _appended(marker)
    for left in sorted(src.parent.glob(f"{src.name}.moving-*")):
        pid = left.name.rpartition("-")[2]
        if left.is_symlink() or not left.is_file() or not pid.isdigit() or left.name in _claims:
            continue
        if left.name in appended:  # counted in the name's file already: only its removal is left
            try:
                left.unlink()
                moved = True
            except OSError:
                _stranded.append(left.name)
            continue
        if _journaled_elsewhere(left.name, marker):
            continue  # that name's takeover resolves it
        if int(pid) != os.getpid() and _claim_alive(left.name, pid):
            _stranded.append(left.name)  # a taker that still runs: later (not its pid alone, #341)
            continue
        if (data := _utf8(left)) is None:
            continue
        if left.name in journal and dst.is_file() and not dst.is_symlink():
            have = dst.read_bytes()[journal[left.name]:]
            if have[:len(data)] == data:  # appended before the kill: only the removal was left
                left.unlink()
                moved = True
                continue
            if have and data.startswith(have):  # appended in part: that part goes, then the whole
                os.truncate(dst, journal[left.name])
        _append_or_strand(left, data, dst, marker)
        moved = True
    return _move_own(src, dst, marker) or moved


# The counter claims the last _move left behind (it fills them, _take resets them): while one
# is there the takeover keeps its intent, and a later start's _finish tries again.
_stranded: list[str] = []


def _move_own(src: Path, dst: Path, marker: Path | None) -> bool:
    """The source's own counters into `dst`: renamed to `<src>.moving-<pid>` (this process's claim,
    named in the marker first, CB_CLAIM, #341), then appended or renamed, and the claim's line
    dropped. Whether anything moved."""
    if src.is_symlink() or dst.is_symlink() or not src.is_file() or _utf8(src) is None:
        return False
    claim = src.with_name(f"{src.name}.moving-{os.getpid()}")
    if claim.exists() or claim.is_symlink():
        _stranded.append(claim.name)  # a dead process's claim under this pid: never overwritten
        return False
    if marker is not None:  # who made the claim, for a later start to tell a live taker from a reused pid
        _mark(marker, add=[f"CB_CLAIM={claim.name}"])
    os.rename(src, claim)
    _claims.add(claim.name)
    _append_or_strand(claim, claim.read_bytes(), dst, marker)
    if marker is not None:
        _mark(marker, drop=(f"CB_CLAIM={claim.name}",))  # done: the claim is gone
    return True


def _append_or_strand(claim: Path, data: bytes, dst: Path, marker: Path | None) -> None:
    try:
        _append(claim, data, dst, marker)
    except OSError:
        _stranded.append(claim.name)
        raise


def _marker_lines(marker: Path | None) -> list[str]:
    try:
        return marker.read_text().splitlines() if marker is not None and not marker.is_symlink() else []
    except (OSError, ValueError):
        return []


def _mark(marker: Path, add_ids: tuple[str, ...] | list[str] = (), add: tuple[str, ...] | list[str] = (),
          drop: tuple[str, ...] = ()) -> bool:
    """Rewrite `marker` (copied-<name>.env) with the ids `add_ids` among its CB_COPIED_FROM
    lines and the lines `add`, keeping every line it has (CB_TIE, CB_TAKEN_BY) but those
    starting with one of `drop`. Never raises: whether it was written."""
    lines = [ln for ln in _marker_lines(marker) if not (drop and ln.startswith(drop))]
    ids = [ln for ln in lines if ln.startswith("CB_COPIED_FROM=")]
    rest = [ln for ln in lines if ln and not ln.startswith("CB_COPIED_FROM=")]
    ids += [f"CB_COPIED_FROM={i}" for i in add_ids if f"CB_COPIED_FROM={i}" not in ids]
    rest += [ln for ln in add if ln not in rest]
    try:
        write_private(marker, "".join(f"{ln}\n" for ln in ids + rest))
    except OSError:
        return False
    return True


# --- the latch: one holder per name (plan B piece 14c-1, RT-6.2 step 9) ---------------

# The open lock file key-<name>.lock this process holds for its whole run, so no second
# process keys its state by the same name; and why the latch was refused, for bus_info.
_key_fds: dict[str, int] = {}
_refused = ""

# A non-blocking flock that meets a holder is tried again this many times, this far apart:
# the sweep's probe (a shared lock, RT-6.1 step 7) or another start's claim holds a lock only
# for an instant, and a start must not lose its name or its predecessor to that instant.
LOCK_RETRIES = 3
LOCK_RETRY_SEC = 0.05

# How long a start that keeps its part waits for the lock beside its nonce file (_hold_nonce,
# nonce(wait=...)): an MCP reconnect or a quick `--resume` starts the new server while the old
# one still does its exit work (its BYE and last STATS part on NATS, up to about 5 s), and the
# new one must not get a new name for that overlap. Waited in a thread (server._nats_start).
NONCE_LOCK_WAIT_SEC = 6.0


def _flock(fd: int, wait: float = 0.0) -> bool:
    """LOCK_EX | LOCK_NB on `fd`, tried again LOCK_RETRIES times LOCK_RETRY_SEC apart while
    another holds it, and LOCK_RETRY_SEC apart until `wait` seconds have passed: True when
    taken, False while held. Other errors raise OSError. It sleeps: a `wait` belongs in a
    thread, never in the event loop."""
    deadline = time.monotonic() + wait
    attempt = 0
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise
        attempt += 1
        if attempt > LOCK_RETRIES and time.monotonic() >= deadline:
            return False
        time.sleep(LOCK_RETRY_SEC)


def _hold_key(name: str) -> str:
    """Take key-<name>.lock (flock, a few short retries, _flock) for the rest of the process.
    "" when held, else why not: another live process holds it, or the lock cannot be made
    (fail-safe: a key no process can lock is no key)."""
    if name in _key_fds:
        return ""
    path = state_dir() / f"key-{name}.lock"
    try:
        _state_parent(path)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        return f"the lock key-{name}.lock cannot be made ({type(exc).__name__})"
    try:
        held = _flock(fd)
    except OSError as exc:
        os.close(fd)
        return f"the lock key-{name}.lock cannot be taken ({type(exc).__name__})"
    if not held:
        os.close(fd)
        return "another running MCP server keys its state by the same NATS name"
    _key_fds[name] = fd
    return ""


def lock_key(uid: str) -> str:
    """The key of a lock meant for one sender per bot (the reminders, the ask queue, the stats
    part): the bot id whenever there is one, so two servers of one bot (one latched on the
    name, one refused) still take turns; else the state key."""
    return uid if _BOT_ID_RE.fullmatch(uid) else state_key(uid)


# The bot-id files this process wrote as mirrors of its name-keyed ones (mixed versions,
# RT-6.2 step 9): path -> (text, mtime_ns). A mirror is rewritten or removed only while it is
# still what this process wrote: a second server of the bot, refused the name, keys its own
# state by the bot id and owns the file then.
_mirrors: dict[str, tuple[str, int]] = {}


def _mine(path: Path) -> bool:
    kept = _mirrors.get(str(path))
    try:
        return kept is not None and path.stat().st_mtime_ns == kept[1] and path.read_text() == kept[0]
    except OSError:
        return False


def write_mirror(path: Path, text: str) -> None:
    """Write the bot-id mirror `path`, unless another process's file is there."""
    if path.is_symlink() or (path.exists() and not _mine(path)):
        return
    try:
        write_private(path, text)
        _mirrors[str(path)] = (text, path.stat().st_mtime_ns)
    except OSError:
        pass


def drop_mirror(path: Path) -> None:
    """Remove the bot-id mirror `path`, only if this process wrote it."""
    if _mine(path):
        path.unlink(missing_ok=True)
    _mirrors.pop(str(path), None)


def session_tie() -> tuple[str, str]:
    """Which session this process serves, across its restarts (RT-6.2 step 9, the takeover):
    ("claude", CLAUDE_CODE_SESSION_ID), ("opencode", OPENCODE_SESSION_ID, the OpenCode
    session the plugin bound, RT-6.20), ("pi", PI_SESSION_ID, the pi session's id the
    extension passes, RT-6.27), ("vibe", "<pid>\\0<folder>", the Vibe app server this process
    serves and the folder it serves, #532; it holds while /clear or /resume changes the
    session, and both parts are needed: after a reboot process numbers repeat, and two sessions
    of one checkout share the folder, so the two together name one session), else
    ("workspace", the workspace keyed_path keys on). Only read: keyed_path and session_id are
    unchanged, so no endpoint, session or nonce file moves."""
    for harness, var in (("claude", "CLAUDE_CODE_SESSION_ID"), ("opencode", "OPENCODE_SESSION_ID"),
                         ("pi", "PI_SESSION_ID")):
        if value := os.environ.get(var, "").strip():
            return harness, value
    if pid := vibe_pid():
        return "vibe", f"{pid}\0{project_dir()}"
    return "workspace", project_dir()


def tie() -> str:
    """CB_TIE as the marker holds it: `<harness>:<first 16 hex of sha1(id)>`, the hash
    keyed_path uses, so no raw session id or directory goes into a file."""
    harness, value = session_tie()
    return f"{harness}:{hashlib.sha1(value.encode()).hexdigest()[:16]}"


def install() -> str:
    """CB_INSTALL as the marker holds it (#1333): the first 16 hex of the sha256 of the login's
    issuer and client, as keystore.nkey_seed_entry keys the device key, so the state of one
    Choirbus installation is never taken over by another on the same host; "" without both."""
    issuer = config.env("CB_LOGIN_ISSUER").strip().rstrip("/")
    client = config.env("CB_LOGIN_CLIENT_ID").strip()
    if not issuer or not client:
        return ""
    return hashlib.sha256(f"{issuer}\0{client}".encode()).hexdigest()[:16]


def _ties() -> list[str]:
    """The lines that tie a latched name to its session and its installation: CB_TIE (none for a
    second bot-less server of the workspace, _hold_tie) and CB_INSTALL, also added to a marker of
    0.130.0 whose name goes on across the update (#1333)."""
    tied = [] if _tie_refused else [f"CB_TIE={tie()}"]
    if mine := install():
        tied.append(f"CB_INSTALL={mine}")
    return tied


def _same_install(lines: list[str], mine: str) -> bool:
    """Whether a marker's lines name this installation and no other (#1333): a marker without
    CB_INSTALL (written before 0.131.0) or with two is never taken over."""
    named = {ln.partition("=")[2] for ln in lines if ln.startswith("CB_INSTALL=")}
    return bool(mine) and named == {mine}


# Without a bot on the workspace tie, the open lock file tie-<hash>.lock this process holds for
# its whole run (the hash as in CB_TIE): only its holder takes a predecessor over and ties its
# own name; and why another server of the workspace did not get it, for bus_info.
_tie_fd: int | None = None
_tie_refused = ""


def _hold_tie() -> bool:
    """Take tie-<hash>.lock (flock, _flock) for the rest of the process: True when held. A
    second server without a bot in the same workspace does not get it: it starts with fresh
    state under its own name, takes nothing over and writes no CB_TIE (tie_refused says so)."""
    global _tie_fd, _tie_refused
    if _tie_fd is not None:
        return True
    path = state_dir() / f"tie-{tie().partition(':')[2]}.lock"
    try:
        _state_parent(path)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        _tie_refused = f"the lock {path.name} cannot be made ({type(exc).__name__})"
        return False
    try:
        held = _flock(fd)
    except OSError:
        held = False
    if not held:
        os.close(fd)
        _tie_refused = "another MCP server without a bot runs in this workspace"
        return False
    _tie_fd = fd
    return True


def tie_refused() -> str:
    """Why this process took no predecessor over and tied nothing ("" when it did not refuse)."""
    return _tie_refused


# A marker older than this with no lock file beside it is a name whose process is gone: the
# latch makes the lock before it writes the marker, so a younger one may only belong to a
# process whose lock the sweep removed meanwhile. About a process's start, not its run.
GONE_SEC = 3600


def _has_session(bot: str) -> bool:
    """Whether a session or endpoint file in the state dir names the bot `bot`."""
    line = re.compile(rf"^(?:export )?(?:CB_)?MM_BOT_USER_ID=['\"]?{re.escape(bot)}['\"]?$", re.M)
    for f in state_dir().glob("*.env"):
        if f.name.startswith("copied-") or f.is_symlink():
            continue
        try:
            if line.search(f.read_text(errors="replace")):
                return True
        except OSError:
            continue
    return False


def _gone_without_lock(marker: Path) -> bool:
    """A name with no lock file is gone once its marker is older than GONE_SEC, or once none of
    the bots its marker names has a session file left."""
    try:
        if time.time() - marker.stat().st_mtime >= GONE_SEC:
            return True
    except OSError:
        return False
    bots = [i for i in _marker_ids(marker) if _BOT_ID_RE.fullmatch(i)]
    return bool(bots) and not any(_has_session(b) for b in bots)


def _claim(name: str) -> int | None:
    """Take key-<name>.lock (flock, a few short retries, _flock) of a predecessor `name`, for
    the copy and its CB_TAKEN_BY mark: the open fd while held, None while its process runs.
    A missing lock file counts as gone by _gone_without_lock; it is made then. A symlink or
    an unreadable lock is not gone."""
    path, marker = state_dir() / f"key-{name}.lock", state_dir() / f"copied-{name}.env"
    flags = os.O_RDWR | os.O_NOFOLLOW
    if not path.exists() and not path.is_symlink():
        if not _gone_without_lock(marker):
            return None
        flags |= os.O_CREAT
    try:
        fd = os.open(path, flags, 0o600)
    except OSError:
        return None
    try:
        held = _flock(fd)
    except OSError:
        held = False
    if not held:
        os.close(fd)
        return None
    _claimed[fd] = name
    return fd


def _value(name: str, key: str) -> str | None:
    """The last `key=` value in copied-<name>.env, None without one."""
    lines = [ln for ln in _marker_lines(state_dir() / f"copied-{name}.env") if ln.startswith(f"{key}=")]
    return lines[-1].partition("=")[2] if lines else None


def _of_this_session(lines: list[str], me: str, bot_id: str) -> bool:
    """Whether a marker's lines name this session as one not yet taken over: its CB_TIE, no
    CB_TAKEN_BY and, with a bot id, CB_COPIED_FROM=<that bot id>."""
    if me not in lines or any(ln.startswith("CB_TAKEN_BY=") for ln in lines):
        return False
    return not _BOT_ID_RE.fullmatch(bot_id) or f"CB_COPIED_FROM={bot_id}" in lines


def _candidates(bot_id: str, name: str) -> list[str]:
    """The other names this session ran under, newest marker first: the marker carries this
    process's CB_TIE and no CB_TAKEN_BY, and, with a bot id, CB_COPIED_FROM=<that bot id>
    (the bot is the lineage across --resume and the workspace's next server, so another
    session on a shared tie is never one). Without a bot the tie alone decides: on the
    workspace tie only the holder of tie-<hash>.lock gets here (_hold_tie). A name another
    name's unfinished takeover is taking (its CB_TAKING or CB_MOVING) is that one's to finish
    (_finish)."""
    me, out, mine, skipped = f"CB_TIE={tie()}", [], install(), 0
    taking: set[str] = set()
    markers: list[tuple[Path, list[str]]] = []
    for marker in state_dir().glob("copied-*.env"):
        if marker.is_symlink():
            continue
        lines = _marker_lines(marker)
        taking.update(ln.partition("=")[2] for ln in lines if ln.startswith(_INTENTS))
        markers.append((marker, lines))
    for marker, lines in markers:
        pred = marker.name.removeprefix("copied-").removesuffix(".env")
        if pred == name or pred in taking or not key_ok(pred) or _BOT_ID_RE.fullmatch(pred):
            continue
        if not _of_this_session(lines, me, bot_id):
            continue
        if not _same_install(lines, mine):
            skipped += 1  # another installation's, or one before 0.131.0 (#1333)
            continue
        try:
            out.append((marker.stat().st_mtime_ns, pred))
        except OSError:
            continue
    if skipped:
        logging.getLogger(__name__).info("session: %d earlier state of this session not taken over: its "
                                         "marker names another installation or none (#1333)", skipped)
    return [pred for _, pred in sorted(out, reverse=True)]


def _take(src: str, name: str, add_ids: list[str] | None = None,
          add: list[str] | None = None) -> tuple[list[str], str]:
    """Copy the state `src` kept (a predecessor's name or the bot id) to `name`, resumable
    after a kill (RT-6.2 step 9): the intent goes into name's marker first (CB_TAKING=<src>,
    with `add_ids` and `add`: the tie and the bot), then the copy and the counter move, then
    src's CB_TAKEN_BY=<name> and the end of the intent (CB_TAKING and CB_APPENDING go). A
    later start that finds the intent finishes it under name's lock (_finish). A counter
    claim the move left behind (_stranded) leaves src unmarked and narrows the intent to the
    counters (CB_MOVING=<src>, its journal resolved while name still owns its file, _narrow):
    name runs on and may delete files of its own, so that later start moves only the
    counters, never copies again. Returns the kinds copied and "done", "open" (narrowed) or
    "failed" (the narrowing could not be written: the caller must not run under the name,
    latch refuses); nothing copied when the marker cannot be written."""
    d = state_dir()
    marker = d / f"copied-{name}.env"
    since = _marked_at(marker, src)
    if not _mark(marker, add_ids=add_ids or [], add=[*(add or []), f"CB_TAKING={src}"]):
        return [], "failed"
    _stranded.clear()
    copied = copy_state_once(src, name, since=since)
    if _stranded:
        logging.getLogger(__name__).warning("session: the counter move from %s stays open: %s left behind",
                                            src, ", ".join(_stranded))
        return copied, ("open" if _narrow(src, name, marker) else "failed")
    if not _BOT_ID_RE.fullmatch(src):
        _mark(d / f"copied-{src}.env", add=[f"CB_TAKEN_BY={name}"])
    _mark(marker, drop=("CB_TAKING=", "CB_APPENDING=", "CB_APPENDED="))
    return copied, "done"


def _narrow(src: str, name: str, marker: Path) -> bool:
    """Narrow name's open takeover to its counters (CB_MOVING=<src> instead of CB_TAKING),
    resolving every CB_APPENDING line now, while name has not run yet and owns its file:
    once it runs, its own appends and the part cut (stats.cut, which replaces the file) make
    the sizes meaningless. A claim appended whole whose removal failed gets CB_APPENDED
    (removed later, never appended); one not appended, or cut back to its size, becomes a
    plain claim (its line goes). False, and nothing written, when a claim cannot be told
    apart or the marker not written: then name must not run (latch refuses)."""
    d = state_dir()
    dst = d / _kind_file("stats.jsonl", name)
    appended: list[str] = []
    for claim_name, size in _journal(marker).items():
        claim = d / claim_name
        if claim.is_symlink() or not claim.is_file():
            continue  # appended and removed
        try:
            data = claim.read_bytes()
            have = dst.read_bytes()[size:] if dst.is_file() and not dst.is_symlink() else b""
        except OSError:
            return False
        if data and have[:len(data)] == data:
            try:
                claim.unlink()
            except OSError:
                appended.append(f"CB_APPENDED={claim_name}")
            continue
        if have:
            if not data.startswith(have):
                return False
            try:
                os.truncate(dst, size)  # a part appended: cut back, the claim stays whole
            except OSError:
                return False
    return _mark(marker, add=[f"CB_MOVING={src}", *appended], drop=("CB_TAKING=", "CB_APPENDING="))


# The two intents a marker can carry (RT-6.2 step 9): a whole takeover under way
# (CB_TAKING, _take), and only its counter move (CB_MOVING, left open by a stranded claim).
_INTENTS = ("CB_TAKING=", "CB_MOVING=")


def _move_only(src: str, name: str, mark_taken: bool) -> bool:
    """Only the counter move of an open intent, src's `stats-` into name's (journaled in
    name's marker), then, with `mark_taken`, src's CB_TAKEN_BY=<name>, and the intent goes.
    False while a claim stays behind."""
    d = state_dir()
    marker = d / f"copied-{name}.env"
    _stranded.clear()
    try:
        _move(d / _kind_file("stats.jsonl", src), d / _kind_file("stats.jsonl", name), marker)
    except OSError:
        return False
    if _stranded:
        return False
    if mark_taken and not _BOT_ID_RE.fullmatch(src):
        _mark(d / f"copied-{src}.env", add=[f"CB_TAKEN_BY={name}"])
    _mark(marker, drop=(*_INTENTS, "CB_APPENDING=", "CB_APPENDED="))
    return True


def _finish(name: str, held: list[int], depth: int = 0) -> bool:
    """An intent `name`'s marker still carries, under name's lock (the caller holds it; the
    source's is taken here, into `held`): CB_TAKING, a takeover its process began and did
    not finish (it was killed in its latch, before it used the name), is done again, first
    the one its source began, if any; CB_MOVING, a takeover whose counter move a stranded
    claim left open while the name ran on, gets only that move (_move_only), since the name
    may have deleted files of its own since. False when a source's process still runs, a
    counter claim stays behind, or the chain is too long. A source another name took over
    meanwhile (its CB_TAKEN_BY names another) is not taken again: only the counter claims
    this marker journals are resolved into name's file, then the intent goes."""
    src, moving = _value(name, "CB_TAKING"), False
    if src is None:
        src, moving = _value(name, "CB_MOVING"), True
    if src is None:
        return True
    if depth >= 8 or src == name or not key_ok(src):
        return False
    if not _BOT_ID_RE.fullmatch(src):
        fd = _claim_of_this_install(src)
        if fd is None:
            return False
        held.append(fd)
        if (by := _value(src, "CB_TAKEN_BY")) is not None and by != name:
            return _move_only(src, name, mark_taken=False)
        if not moving and not _finish(src, held, depth + 1):
            return False
    if moving:
        return _move_only(src, name, mark_taken=True)
    return _take(src, name)[1] == "done"


def _claim_of_this_install(src: str) -> int | None:
    """_claim(src), but None for a name whose marker names another installation or none: another
    installation's takeover is not this one's to finish (#1333)."""
    if not _same_install(_marker_lines(state_dir() / f"copied-{src}.env"), install()):
        return None
    return _claim(src)


def _being_taken(name: str) -> bool:
    """Whether another name's marker carries CB_TAKING=<name> or CB_MOVING=<name>: that
    takeover is its to finish."""
    lines = {f"{intent}{name}" for intent in _INTENTS}
    return any(lines & set(_marker_lines(m)) for m in state_dir().glob("copied-*.env")
               if m.name != f"copied-{name}.env" and not m.is_symlink())


def _takes_no_predecessor(bot_id: str) -> bool:
    """Whether this start takes no predecessor's name over: on a Vibe tie never (#532; see
    below), without a bot on the workspace tie when another server of the workspace holds the
    tie (_hold_tie), and without a known installation (#1333: no issuer or client), which is
    one line in the log. A bot id's state may still be copied: it is that bot's installation's.

    A Vibe tie is the process number and the folder it serves, and after a reboot a new session
    comes up with the number of one that died in the same folder: its marker names this very tie,
    so that session's open asks and threads would pass for this one's. It never does: a restarted
    server of one session keeps its nonce and latches the name it had, which needs no takeover,
    and any other name under this tie is a session this process is not."""
    harness, _ = session_tie()
    if harness == "vibe":
        return True
    if not _BOT_ID_RE.fullmatch(bot_id) and harness == "workspace" and not _hold_tie():
        return True
    if not install():
        logging.getLogger(__name__).info("session: no predecessor's state taken over: the login's "
                                         "issuer or client is not known, so neither is the installation (#1333)")
        return True
    return False


def _copy_source(bot_id: str, name: str) -> tuple[str | None, list[int]]:
    """The key whose kept state the latch copies to `name` (RT-6.2 step 9), and the lock fds
    it holds for that. Decided by the owner (#328): the state carries over across a restart
    for every harness, CB_LOGIN_NKEY is ephemeral there
    by default (every process a new name; host without a bot since #412). So: the
    newest predecessor (_candidates) whose lock this process can take (_claim: its process is
    gone), checked again under that lock for a CB_TAKEN_BY another start wrote meanwhile, its
    own unfinished takeover finished first (_finish); a predecessor still running is passed
    over, not waited for. Else the bot id, or None without one. Without a bot on the
    workspace tie only the holder of tie-<hash>.lock takes a predecessor (_hold_tie), and a
    Vibe tie takes none: its names are another session's (#532, _takes_no_predecessor)."""
    for pred in ([] if _takes_no_predecessor(bot_id) else _candidates(bot_id, name)):
        fd = _claim(pred)
        if fd is None:
            continue
        held = [fd]
        # Read again under the lock: another start may have taken it, or begun to take it
        # (its CB_TAKING or CB_MOVING, written after this process listed the candidates).
        if _value(pred, "CB_TAKEN_BY") is not None or _being_taken(pred) or not _finish(pred, held):
            for h in held:
                _claimed.pop(h, None)
                os.close(h)
            continue
        return pred, held
    return (bot_id if _BOT_ID_RE.fullmatch(bot_id) and bot_id != name else None), []


def latch(name: str, home: str, uid: str) -> list[str]:
    """The bus has the session's NATS name `name` in `home` (RT-6.2 step 9): take the name's lock, write the marker with the tie and the bot id even without
    a copy (so choirbus-sweep.sh's day rule applies to the name's files), copy the state the
    predecessor or the bot `uid` kept (_take, the intent in the marker before the copy), move
    this process's channel confirmation, and only then latch the key (use_nats_name): a hook
    that learns the key appends to a file that already holds the copy. A second process with
    the same name refuses: its key stays the bot id (or none) and latch_refused() says why.
    Returns the kinds copied."""
    global _refused
    if not (name and key_ok(name)):
        return []
    first = _nats_name is None  # the latch is once per process; a repeat moves nothing
    if _refused:
        return []  # refused once: the key stays the bot id for the rest of the process
    if why := _hold_key(name):
        _refused = why
        logging.getLogger(__name__).warning("session: the kept state stays keyed by the bot id: %s", why)
        return []
    src_key, held = _copy_source(uid, name) if first else (None, [])
    d = state_dir()
    copied: list[str] = []
    try:
        marker = d / f"copied-{name}.env"
        if first and not marker.is_symlink():
            # The tie names the session for its next restart (not for a second bot-less server
            # of the workspace, _hold_tie); the bot id ties the name to the bot for the sweep
            # (RT-6.1 step 7), also after a takeover from a predecessor name.
            ids = [uid] if _BOT_ID_RE.fullmatch(uid) else []
            tied = _ties()
            if src_key:
                copied, state = _take(src_key, name, add_ids=ids, add=tied)
                if state == "failed" and _value(name, "CB_TAKING") is not None:
                    # The open takeover could not be narrowed to its counters: running under
                    # the name with CB_TAKING would let the next start copy back what this
                    # process deletes. The name stays unused, its lock held, the key the bot id.
                    _refused = "the open counter move could not be recorded (the state directory may be full)"
                    logging.getLogger(__name__).warning("session: the kept state stays keyed by the bot id: %s",
                                                        _refused)
                    return copied
            else:
                _mark(marker, add_ids=ids, add=tied)
    finally:
        for h in held:
            _claimed.pop(h, None)
            os.close(h)  # the predecessors' locks, held through the copy and the marks
    # channel-<key>.env says this process confirmed the channel (RT-6.12): an earlier process
    # of the name left nothing that counts, and a confirmation made under the bot id moves.
    src, dst = d / f"channel-{uid}.env", d / f"channel-{name}.env"
    try:
        if first and not dst.is_symlink():
            dst.unlink(missing_ok=True)
            if _BOT_ID_RE.fullmatch(uid) and src.is_file() and not src.is_symlink():
                text = src.read_text()
                write_private(dst, text)
                # Made before the latch, by this process (the start removed any older one):
                # from now on its mirror.
                _mirrors[str(src)] = (text, src.stat().st_mtime_ns)
    except (OSError, ValueError):
        pass
    use_nats_name(name, home)
    return copied


def latch_refused() -> str:
    """Why this process keys its state by the bot id although piece 2 is on ("" when not)."""
    return _refused


def _marker_ids(marker: Path) -> list[str]:
    try:
        lines = marker.read_text().splitlines()
    except (OSError, ValueError):
        return []
    return [line.partition("=")[2] for line in lines if line.startswith("CB_COPIED_FROM=")]


NONCE_RE = re.compile(r"^[a-z2-7]{26}$")


def _nonce_in(path: Path) -> str:
    """The kept part in a state file, "" for none (a damaged file warns)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in text.splitlines():
        k, _, v = line.partition("=")
        if k == "CB_SESSION_NONCE" and NONCE_RE.fullmatch(v):
            return v
    if text.strip():
        logging.getLogger(__name__).warning("session: the nonce file is damaged: a new part is "
                                            "made, so this session gets a new name")
    return ""


def _keep_nonce(path: Path, value: str) -> None:
    try:
        write_private(path, f"CB_SESSION_NONCE={value}\n")
    except OSError as exc:  # not kept: a restart gets a new name, the log says so
        logging.getLogger(__name__).warning("session: the nonce was not kept (%s): a restart "
                                            "gets a new name", type(exc).__name__)


# The open lock files <nonce file>.lock this process holds for its whole run (a session id's
# tie): a second live server of the same session id makes its own part, not kept.
_nonce_fds: dict[str, int] = {}


def _hold_nonce(path: Path, *, wait: float = 0.0) -> bool:
    """Take the lock beside the nonce file `path` (flock, _flock) for the rest of the process,
    waiting up to `wait` seconds for a predecessor's exit work. False while another live
    process holds it, or when it cannot be made (fail-safe: no lock, no kept part)."""
    lock = path.with_suffix(".lock")
    if str(lock) in _nonce_fds:
        return True
    try:
        _state_parent(lock)
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        return False
    try:
        held = _flock(fd, wait)
    except OSError:
        held = False
    if not held:
        os.close(fd)
        return False
    _nonce_fds[str(lock)] = fd
    return True


def fresh_nonce() -> str:
    """A part of the name of its own, kept nowhere: a restart gets a new name."""
    return base64.b32encode(os.urandom(16)).decode().lower().rstrip("=")


def _unbound_nonce_path(*, wait: float = 0.0) -> Path | None:
    """Where a server without a bot id keeps its part: keyed on the harness's session id
    (session_tie: Claude Code's and Vibe's as keyed_path, OpenCode's and pi's of their own), and
    then only for the holder of the lock beside the nonce file (_hold_nonce); with no session id,
    on the workspace, and then only for the holder of its tie lock (_hold_tie), never on a
    workspace too broad to key (unkeyed: / or the home directory). So two live servers never
    share a part. None: a second live server, or no workspace to key, which gets a part of
    its own that is not kept (#412). Read only once the client named
    itself and its roots came (server._settle_session, RT-6.2 step 9). `wait`: how long the
    lock beside a session id's nonce file is waited for (NONCE_LOCK_WAIT_SEC). A Vibe session's
    file is named as keyed_path names everything of it, folder and process both (#532): the
    plugin's session_start hook removes it by that name, or moves a resumed session's part to
    the new process (#1908), without this module, and a name of its own would let an old
    session's be adopted."""
    harness, _ = session_tie()
    if harness == "workspace":
        if unkeyed():
            return None
        return keyed_path("nonce") if _hold_tie() else None
    path = (keyed_path("nonce") if harness in ("claude", "vibe")
            else state_dir() / f"nonce-{tie().replace(':', '-')}.env")
    return path if _hold_nonce(path, wait=wait) else None


def nonce(*, wait: float = 0.0) -> str:
    """The session's own part of the agent name (#163, RT-6.36): 16 random bytes as
    26 lower-case base32 characters, made once and kept per session (_unbound_nonce_path),
    so a resumed session (`--resume`, `--continue`) and a restarted server keep their name
    while two live sessions never share one: two have two session ids or, in one workspace
    without any, one tie lock (since #412 a session shares the host key by default,
    CB_LOGIN_NKEY). `wait`: how long a server waits for the lock beside its session's nonce
    file (_hold_nonce); it sleeps, so a wait is for a thread (NatsPort.settle_session from
    server._nats_start)."""
    unbound = _unbound_nonce_path(wait=wait)
    if unbound is None:  # a second live server, or no workspace to key: its own part, not kept
        return fresh_nonce()
    path = unbound
    if value := _nonce_in(path):
        return value
    value = fresh_nonce()
    _keep_nonce(path, value)
    return value


def session_file_path() -> Path:
    return keyed_path("mcp")


def parse(path: Path) -> dict[str, str]:
    """KEY=value lines of a session file, in the order of their last lines; {} when unreadable."""
    try:
        text = path.read_text()
    except OSError:
        return {}
    out: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            out.pop(k, None)  # a key sits at its last line: config.value takes the last spelling
            out[k] = v
    return out


def _pid_alive(pid: str) -> bool:
    if not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def remove() -> None:
    try:
        session_file_path().unlink()
    except FileNotFoundError:
        pass
