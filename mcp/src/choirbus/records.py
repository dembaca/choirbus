"""A home's signed records over HTTP, from the bridge (`CB_RECORDS_URL`, plan B gate 6): the ask
mode (RT-6.25 step 8), the mandate (RT-6.26 step 8), the crown (RT-6.26 step 10, RT-6.38) and the
debug setting (RT-6.31 step 2). Each is `GET <records root>/<kind>/<channel id>` answering
`{"record": "<JWS>"}`, unverified here (attest checks the signature).

They were methods of the Mattermost adapter (`client.py`, which went with the bot in 0.118.0,
ADR-032); the readers themselves are unchanged: no Authorization header (a bot's token never goes
there), 5 s, at most MODE_RECORD_MAX bytes, None on the 404 that means "none", every other failure
raises. Only the bridge signs them: without CB_RECORDS_URL nothing is read and no request goes
anywhere.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx

from . import release
from .ids import mm_id
from .model import CrownNotKnown, NoDebugEndpoint, NoMandateEndpoint

MODE_RECORD_MAX = 8192  # a record is a JWS of a few hundred bytes; more is not one
NO_MANDATE_ERROR = "no mandate set"  # the bridge's own 404 body: no mandate is set
NO_DEBUG_ERROR = "no debug set"


def root() -> str:
    """The bridge's `…/register/v1`, parsed as the release notice parses CB_RECORDS_URL
    (release.records_url). A setting that is not set reads nothing; one that is set but refused
    there (http to a host that is not loopback, credentials, a query) reads nothing either, as the
    release notice does: ValueError, and no request goes anywhere."""
    if not release.records_configured():
        raise ValueError(f"{release.RECORDS_ENV} is not set: a home's records are read from the bridge only")
    url = release.records_url()
    if url is None:
        raise ValueError(f"{release.RECORDS_ENV} is not an https address (http only on "
                         "loopback), or carries credentials, a query or a fragment: no record is read")
    return url.removesuffix("/release")


def modes_url(channel_id: str) -> str:
    """Where a home's ask mode is published: `…/modes/<id>`."""
    return f"{root()}/modes/{mm_id(channel_id, 'channel')}"


def mandates_url(channel_id: str) -> str:
    """Where a home's mandate is published: `…/mandates/<id>`."""
    return f"{root()}/mandates/{mm_id(channel_id, 'channel')}"


def crowns_url(channel_id: str) -> str:
    """Where the bridge publishes a bridged home's crown record: `…/crowns/<id>`."""
    return f"{root()}/crowns/{mm_id(channel_id, 'channel')}"


def debug_url(channel_id: str) -> str:
    """Where a home's debug setting is published: `…/debug/<id>`."""
    return f"{root()}/debug/{mm_id(channel_id, 'channel')}"


def _json_object(body: bytes) -> object:
    try:
        return json.loads(body[:MODE_RECORD_MAX].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def _error_of(body: bytes) -> str:
    data = _json_object(body)
    return str(data.get("error", "")) if isinstance(data, dict) else ""


Http = Callable[[], httpx.AsyncClient]


async def _get(http: Http, url: str, *, name: str, none_error: str = "",
               missing: type[ValueError] = NoMandateEndpoint, exact: bool = False) -> str | None:
    """GET one signed record from `url`. A 404 is "none" for the ask mode (no `none_error`); for the
    others only the bridge's own body (`none_error`; `exact`: that object and nothing else) is, any
    other 404 raises `missing` (a bridge without the endpoint, or a proxy in front of it), so that a
    rollout never reads it as `off`."""
    out = bytearray()
    async with http().stream("GET", url, timeout=5.0, headers={"Accept": "application/json"}) as resp:
        if resp.status_code == 404:
            body = bytearray()
            if none_error:  # read at most MODE_RECORD_MAX, as a record
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > MODE_RECORD_MAX:
                        raise missing(f"bridge has no {name} endpoint: its 404 is too long")
            if none_error and (_error_of(bytes(body)) != none_error
                               or (exact and _json_object(bytes(body)) != {"error": none_error})):
                raise missing(f"bridge has no {name} endpoint")
            return None
        resp.raise_for_status()
        async for chunk in resp.aiter_bytes():
            out += chunk
            if len(out) > MODE_RECORD_MAX:
                raise ValueError(f"{name} over {MODE_RECORD_MAX} bytes")
    data = json.loads(out.decode("utf-8"))
    record = data.get("record") if isinstance(data, dict) else None
    if not isinstance(record, str) or not record:
        raise ValueError("the bridge's answer holds no record")
    return record


async def ask_mode_record(http: Http, channel_id: str) -> str | None:
    """The signed ask-mode record of a home: `GET …/modes/<id>`, None on 404."""
    return await _get(http, modes_url(channel_id), name="ask mode record")


async def mandate_record(http: Http, channel_id: str) -> str | None:
    """The signed mandate record of a home: `GET …/mandates/<id>`; only a 404 with the bridge's own
    body `{"error":"no mandate set"}` means none, any other 404 raises NoMandateEndpoint."""
    return await _get(http, mandates_url(channel_id), name="mandate", none_error=NO_MANDATE_ERROR)


async def crown_record(http: Http, channel_id: str) -> str | None:
    """The bridge's signed crown record of a home: `GET …/crowns/<id>`, None on a 404 (not bridged);
    a 503 (`not known yet`) raises CrownNotKnown."""
    try:
        return await _get(http, crowns_url(channel_id), name="crown record")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 503:  # the bridge has not read the crown claims yet
            raise CrownNotKnown("the bridge does not know the crown yet") from exc
        raise


async def debug_record(http: Http, channel_id: str) -> str | None:
    """The signed debug record of a home: `GET …/debug/<id>`; only a 404 whose body is exactly
    `{"error":"no debug set"}` means off, any other 404 raises NoDebugEndpoint."""
    return await _get(http, debug_url(channel_id), name="debug", none_error=NO_DEBUG_ERROR,
                      missing=NoDebugEndpoint, exact=True)


class Reader:
    """The four readers with an HTTP client of their own, made at the first read and closed with
    the session (`close`): what the port holds (NatsPort.ask_mode_record and the others)."""

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=30.0)
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def ask_mode_record(self, channel_id: str) -> str | None:
        return await ask_mode_record(self._http, channel_id)

    async def mandate_record(self, channel_id: str) -> str | None:
        return await mandate_record(self._http, channel_id)

    async def crown_record(self, channel_id: str) -> str | None:
        return await crown_record(self._http, channel_id)

    async def debug_record(self, channel_id: str) -> str | None:
        return await debug_record(self._http, channel_id)
