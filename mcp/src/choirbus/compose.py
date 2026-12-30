"""The composition root: the one place that builds the session's chat port (arc42 §5.2).

The entry point (server.py) holds a BusClient, the chat port on one object, and gets it from
client_from_env; the WebSocket inbox gets its live events from event_source. Since 0.118.0 the
only chat port is the NATS one (nats_port.py, ADR-032): there is no Mattermost adapter.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from urllib.parse import urlsplit
from typing import TYPE_CHECKING, Any, Protocol, cast

from . import a2a, identity, lease, ownpost, threadread, unanswered
from .buserror import BusRuntimeError
from .config import env
from .port import ChatPort

if TYPE_CHECKING:
    from .events import EventSource
    from .nats_port import NatsPort
    from .nats_port import ChannelNames
    from .natsbus import NatsSettings
    from .model import Post
    from .session_file import SessionInfo

log = logging.getLogger(__name__)


class BusClient(ChatPort, Protocol):
    """What the entry points hold: the chat port, with what the server asks of a session at its
    start and exit (no bot is registered since 0.118.0: these answer "none")."""

    @property
    def session(self) -> SessionInfo | None:
        """The bot this server took over: none since 0.118.0."""
        ...

    @property
    def bot_id(self) -> str:
        """The bot's id as far as it is known: none since 0.118.0."""
        ...

    def shutdown_sync(self) -> str: ...


class Remembered:
    """A ChatPort that keeps the bot's own posts as the bus's own (#255):
    `post` is the one place the bus logic, lease.py, departed.py, askroute.py,
    mandate.py, remind.py, stats.py and the inbox's replies all go
    through, so the bookkeeping holds for any chat port.

    The members named here are explicit, not handed on by `__getattr__`, and
    that matters: `isinstance` against a `runtime_checkable` Protocol looks the
    members up with `inspect.getattr_static`, which does not see `__getattr__`."""

    def __init__(self, port: BusClient) -> None:
        self.port = port

    @property
    def token(self) -> str | None:
        return self.port.token

    @property
    def permalink_base(self) -> str:
        return self.port.permalink_base

    @property
    def bot_id(self) -> str:
        """The bot's user id as the port names it, read live: the adapter takes
        it from its session or the environment, a fake from its registrar."""
        return self.port.bot_id

    @property
    def session(self) -> SessionInfo | None:
        return self.port.session

    def __getattr__(self, name: str) -> Any:
        # Everything else the port has, handed on unchanged. Not found by
        # isinstance against a runtime_checkable Protocol (see the class
        # docstring): a member a protocol test depends on belongs above.
        return getattr(self.port, name)

    async def post(self, message: str, *, channel_id: str | None = None,
                   root_id: str | None = None, props: dict[str, Any] | None = None,
                   file_ids: Sequence[str] = ()) -> Post:
        post: Post = await self.port.post(message, channel_id=channel_id, root_id=root_id,
                                          props=props, file_ids=file_ids)
        # The chat resolved the channel (the home when none was named): the
        # post carries it, so no request is repeated here.
        if not a2a.is_context_reset(props):  # RT-6.68: the server's ask undoes no IDLE of the agent's
            await _remember(self.port, identity.key_now(self.port), post.channel_id, post)
        return post


async def _remember(port: ChatPort, bot_id: str, channel_id: str, post: Post) -> None:
    """Keep the bot's latest post in the work channel for the Stop hook and the
    exit handler (ownpost.py); a post in a thread (or DM) answers the posts
    there that waited for it (unanswered.py, RT-6.2 step 2) — not a line the
    server writes on its own, nor a pure status such as an IDLE
    (unanswered.answers). A post in the work channel shows at once: the presence that states it goes out
    now (RT-6.37 step 6, #1644), but for a goodbye, whose presence is the bye that follows. Bookkeeping:
    never fails the post (#255)."""
    try:
        if not bot_id:
            return
        unanswered.answered(bot_id, channel_id, post)
        ownpost.keep_own(bot_id, post)  # before the record: a new HELLO would hide the one before it (#1858)
        if channel_id == await port.work_channel_id():
            ownpost.record(bot_id, channel_id, post)
            nats = nats_port_of(port)
            if nats is not None and post.kind not in a2a.SERVER_OWN and a2a.status_word(post.message) != "BYE":
                nats.presence_soon()
    except Exception as exc:  # noqa: BLE001
        log.info("own post not remembered: %s", exc)


def client_from_env() -> BusClient:
    """The session's chat port the environment names (CB_NATS_URL, CB_AGENT_HOMES,
    CB_AGENT_LOBBY, the login's CB_LOGIN_*): the NATS port (nats_port.py, RT-6.36), wrapped so
    that its posts are kept as the bus's own (#255). Raises BusRuntimeError, with the reason, when
    the session has no NATS home to run on (no home, the login, CB_NATS_URL), and while the
    served settings keep the session off the bus (RT-6.48)."""
    from . import hostsettings

    if hostsettings.gate():  # the one gate where the bus client is made (RT-6.48 step 11)
        # A fixed text a tool's error shows whole (#408): the reason itself names the
        # console and the computed fingerprint, so it stays in bus_info, the start line and
        # the log, never in a tool's error
        raise BusRuntimeError("the console's served settings are not confirmed, so this agent"
                              " stays off the bus; bus_info's settings say why (RT-6.48)")
    return Remembered(_nats_port())


def _channel_list(value: str) -> list[str]:
    """CB_AGENT_HOMES as a list (ADR-002, RT-6.22): comma-separated names, each trimmed of
    blanks and a leading ~, empty and repeated ones dropped. The first is the home, the others
    guest channels."""
    names = (n.strip().lstrip("~").strip() for n in value.split(","))
    return list(dict.fromkeys(n for n in names if n))


def channel_names_from_env(environ: Mapping[str, str] | None = None) -> ChannelNames:
    """The session's channels as configured: the home (the first CB_AGENT_HOMES entry, else the
    lobby), the lobby (CB_AGENT_LOBBY; none when unset, no name is assumed since 0.132.0, #1326),
    the project channel (the first entry) and the guests (the others). Without either the home is
    empty: the session has no channel to run on."""
    from .nats_port import ChannelNames

    lobby = configured_lobby(environ)
    listed = _channel_list(env("CB_AGENT_HOMES", environ=environ))
    project = listed[0] if listed else ""
    return ChannelNames(project or lobby, lobby, project, tuple(listed[1:]))


def configured_lobby(environ: Mapping[str, str] | None = None) -> str:
    """CB_AGENT_LOBBY, trimmed of blanks and a leading ~; "" when unset: no lobby (#1326), and ""
    when it is no channel name of the bus: the session starts without one (lobby_problem)."""
    return "" if lobby_problem(environ) else _lobby_value(environ)


def _lobby_value(environ: Mapping[str, str] | None) -> str:
    return env("CB_AGENT_LOBBY", environ=environ).strip().lstrip("~").strip()


LOBBY_NO_NAME = "no lobby: CB_AGENT_LOBBY is not a channel name (lower case a-z, 0-9, _ and -, at most 64)"
LOBBY_INVALID = f"{LOBBY_NO_NAME}, so this session runs with its home and guests alone (#1326)"


def lobby_problem(environ: Mapping[str, str] | None = None) -> str:
    """Why the configured lobby is left out, or "": the setting is named, never its value."""
    from .natsbus import CHANNEL_RE

    value = _lobby_value(environ)
    return "" if not value or CHANNEL_RE.fullmatch(value.lower()) else LOBBY_INVALID


# Since 0.132.0 (#1326) every home runs over NATS and no list is asked: a CB_NATS_HOMES a host
# still sets (a console before that release serves it) is read by nothing, and said once.
NATS_HOMES_IGNORED = ("CB_NATS_HOMES is set, but this release reads it no more: every channel of "
                      "the session runs over NATS (#1326)")
_nats_homes_said = False


def say_nats_homes_ignored(environ: Mapping[str, str] | None = None) -> None:
    """One log line when CB_NATS_HOMES is set, at most once per process."""
    global _nats_homes_said
    if _nats_homes_said or not env("CB_NATS_HOMES", environ=environ).strip():
        return
    _nats_homes_said = True
    log.info(NATS_HOMES_IGNORED)


def session_channels(client: Any) -> list[str]:
    """The session's channels by name, lower case: the home, the guests, the lobby."""
    port = nats_port_of(client)
    if port is None:
        return []
    names = [getattr(port, "work_channel_name", ""), *getattr(port, "guest_channel_names", ()),
             getattr(port, "channel_name", "")]
    return list(dict.fromkeys(n.strip().lstrip("~").lower() for n in names if n and n.strip()))


def has_nats_side(client: Any) -> bool:
    """A NATS side (compose built a NatsPort) with a home: the session can be on the bus
    (ADR-032). Whether it is on the bus takes its NATS login; since 0.132.0 no list of channels
    is asked (#1326)."""
    return nats_port_of(client) is not None and bool(session_channels(client))


def nats_settings_from_env(home: str, lobby: str = "",
                           environ: Mapping[str, str] | None = None,
                           guests: Sequence[str] = ()) -> NatsSettings | None:
    """The NATS settings of a session whose home channel is `home` (the lobby, CB_AGENT_LOBBY,
    is `lobby`; the guest channels CB_AGENT_HOMES names after the home, `guests`):
    CB_NATS_URL (one or more URLs, comma or space separated, all one scheme:
    tls:// or wss://, or nats:///ws:// to a loopback host), CB_NATS_CA_FILE (optional),
    CB_PROPS_PREFIX. None
    without a URL; raises ValueError for a URL or prefix that is not allowed.

    The hello asks the login service for every guest and the lobby too (plan B piece 12,
    RT-6.22 step 7; since 0.132.0 no CB_NATS_HOMES decides, #1326). A guest that is
    no channel name of the bus, the home or the lobby is not asked for, nor any past
    natsbus.MAX_GUESTS; the login service grants only the channels the directory makes the
    human a member of."""
    from .natsbus import CHANNEL_RE, MAX_GUESTS, NatsSettings

    def get(name: str) -> str:
        return env(name, environ=environ).strip()

    urls = tuple(u for u in re.split(r"[,\s]+", get("CB_NATS_URL")) if u)
    if not urls:
        return None
    asked = tuple(dict.fromkeys(
        g for g in (n.strip().lstrip("~").lower() for n in guests)
        if g and g not in (home, lobby) and CHANNEL_RE.fullmatch(g)))[:MAX_GUESTS]
    external = _external_urls()
    from . import machine
    return NatsSettings(servers=urls, home=home, guests=asked, external=external,
                        lobby=bool(lobby) and lobby != home,
                        lobby_channel=lobby or "lobby",
                        props_prefix=a2a.user_prefix(environ), tls_ca_file=get("CB_NATS_CA_FILE") or None,
                        ws_proxies=nats_proxies((*urls, *external), environ),
                        trusted=tuple((get("CB_TRUSTED_HUMANS") or get("CB_OWNER")).split(",")),
                        machine=machine.name_of(environ))


def _external_urls() -> tuple[str, ...]:
    """The console's external NATS address, tried after the internal one (#1280); () without a
    console that serves one, or when the host's CB_NATS_URL selected one address."""
    from . import hostsettings

    return tuple(u for u in re.split(r"[,\s]+", hostsettings.external_servers()) if u)


def nats_proxies(urls: Sequence[str], environ: Mapping[str, str] | None = None) -> tuple[tuple[str, str], ...]:
    """(host, proxy) for each wss:// server that goes through HTTPS_PROXY / https_proxy, by
    the release record's rule (release.proxy_for: NO_PROXY / no_proxy names the hosts that
    do not; #658, RT-6.36 step 1). tls:// never goes through a proxy: an HTTPS proxy
    carries no raw TLS to port 4222."""
    import os

    from . import release

    env_ = os.environ if environ is None else environ
    out: dict[str, str] = {}
    for url in urls:
        norm = url.strip()
        if norm[:6].lower() != "wss://":
            continue
        norm = "wss://" + norm[6:]
        host = (urlsplit(norm).hostname or "").lower()
        if host and (proxy := release.proxy_for(norm, env_)):
            out.setdefault(host, proxy)
    return tuple(out.items())


def nats_proxy_info(environ: Mapping[str, str] | None = None) -> list[str]:
    """bus_info's `nats_proxy`: the proxies the NATS connection goes through, host and port
    only, never a user or a password; [] without one (#658)."""
    from .natsbus import proxy_shown

    urls = tuple(u for u in re.split(r"[,\s]+", env("CB_NATS_URL", environ=environ).strip()) if u)
    return sorted({proxy_shown(p) for _, p in nats_proxies(urls, environ)})


def _nats_port() -> BusClient:
    """The session's NATS port. Without a home, the login (CB_LOGIN_*) or a usable CB_NATS_URL
    there is no bus to run on and no Mattermost to fall back to (ADR-032): BusRuntimeError with
    the reason, which bus_info and the start line show; the lease keeps it as why the home has no
    crown (lease.use_nats). Every channel runs over NATS (#1326): no list is asked."""
    say_nats_homes_ignored()
    if problem := lobby_problem():
        log.warning("%s", problem)
    names = channel_names_from_env()
    home = names.work.lower()
    if not home:
        lease.use_nats("", None)
        if problem:  # a BusError's text is a literal (test_bus_error.py), so two of them
            raise BusRuntimeError("the session has no home: the join URL names no ?home=, the console serves "
                                  "no home, CB_AGENT_HOMES is empty, and CB_AGENT_LOBBY is not a channel "
                                  "name (lower case a-z, 0-9, _ and -, at most 64) (#1326)")
        raise BusRuntimeError("the session has no home: the join URL names no ?home=, the console "
                              "serves no home and no lobby, and CB_AGENT_HOMES is empty (#1326)")
    from . import login
    from .nats_port import DEFAULT_MEMORY, NatsPort

    def refuse(why: str) -> None:
        """The home is named but has no NATS side: no crown and no election (RT-6.38 step 6);
        the lease keeps `why`, the log the home. The caller raises the error with its literal text."""
        log.error("the home ~%s runs over NATS, but %s: no bus, no crown and no election (RT-6.38)", home, why)
        lease.use_nats(home, None, why)

    if login.settings_from_env() is None:
        refuse("the login (CB_LOGIN_ISSUER, CB_LOGIN_CLIENT_ID) is not set up")
        raise BusRuntimeError("the home runs over NATS, but the login (CB_LOGIN_ISSUER, CB_LOGIN_CLIENT_ID) "
                              "is not set up")
    try:
        settings = nats_settings_from_env(home, names.lobby.lower(), guests=names.guests)
    except ValueError as exc:
        refuse(f"the NATS settings are not usable ({exc})")
        raise BusRuntimeError("the home runs over NATS, but its NATS settings are not usable "
                              "(bus_info and the log say why)") from None
    if settings is None:
        refuse("CB_NATS_URL is not set")
        raise BusRuntimeError("the home runs over NATS, but CB_NATS_URL is not set")
    try:
        memory = int(env("CB_NATS_MEMORY") or DEFAULT_MEMORY)
    except ValueError:
        memory = DEFAULT_MEMORY
    # CB_MM_BRIDGE_BOT: the bridge's copies of the home's NATS posts are dropped on read (RT-6.36 step 4).
    # #163: with one shared host key, each session's name carries its own part. It is taken
    # only when the bus starts, once the client named itself and its roots came
    # (NatsPort.settle_session, server._settle_session, RT-6.2 step 9).
    port = NatsPort(settings, {home}, memory=memory, bridge_bot=env("CB_MM_BRIDGE_BOT"),
                    session_pending=login.shared_key(), names=names)
    lease.use_nats(home, port)  # the crown of the home is the NATS bus's (RT-6.38)
    return cast("BusClient", port)


def nats_port_of(client: object) -> NatsPort | None:
    """The NatsPort inside a client client_from_env built, None when no home runs over NATS."""
    from .nats_port import NatsPort

    inner = client.port if isinstance(client, Remembered) else client
    return inner if isinstance(inner, NatsPort) else None


async def start_nats(client: object) -> None:
    """Start the NATS bus of the client's NATS homes once the login is there (the
    server's lifespan calls it after login.start; it waits for
    the login's approval). Never raises: a failure is logged and kept in the port,
    whose sends then raise. Nothing for a client without a NATS home."""
    from . import hostsettings, login

    port = nats_port_of(client)
    if port is None or hostsettings.gate():  # RT-6.48 step 11
        return
    current = login.current()
    if current is None:
        port.fail("the login is not running")
        return
    try:
        await port.start(current)
    except Exception as exc:  # noqa: BLE001 — port.start logged it and keeps it
        log.debug("NATS bus not started: %s", type(exc).__name__)
        return
    _keep_state_key(client, port)


def _keep_state_key(client: object, port: NatsPort) -> None:
    """The bus has the session's NATS name: key the kept state by it and copy the files keyed
    by the bot id once (RT-6.2, plan B piece 2b), before the first read. Never raises: the
    state stays keyed by the bot id."""
    from . import session_file, watermark

    try:
        name, home = port.own_name(), port.home_name()
        if not name or not home:
            return
        # The copy comes before the key is latched (piece 14c-1): a hook that learns the
        # name appends its counters to a file that holds the bot id's already.
        copied = session_file.latch(name, home, getattr(client, "bot_id", "") or "")
        if copied:
            log.info("kept state copied to the NATS name: %s", ", ".join(copied))
        watermark.born(name, port._born_ms)  # after the copy: a predecessor's marks come first
    except Exception as exc:  # noqa: BLE001 — bookkeeping
        log.debug("state key not changed: %s", type(exc).__name__)


async def stop_nats(client: object) -> None:
    """Stop the NATS bus of the client's NATS homes, if there is one, and the thread reads over it."""
    threadread.stop()
    port = nats_port_of(client)
    if port is not None:
        await port.stop()


def event_source(client: ChatPort) -> EventSource:
    """The live events of the session's chat port (events.py), for a WebSocket inbox handed none:
    the NATS port's. Raises TypeError for a client that is no NATS port: no source for that chat."""
    from .nats_port import NatsEvents

    port = nats_port_of(client)
    if port is None:
        raise TypeError("event_source: no source for this chat")
    return NatsEvents(port)
