"""A checked remark's publish on the person's own connection (RT-6.43 step 14, ADR-031 point 7):
``sent`` only once the stream acknowledged it. An answer has no ack (nats_read._publish); a remark
asks for one, on a subject below the login's own deliver prefix, the only ones it may subscribe."""
from __future__ import annotations

import contextlib
import json
import logging
import os
from typing import Any

from choirbus.natsbus import NO_OWNER, connect_reason

from . import notices, remarks
from .nats_read import PERSON, PersonReader, View

ACK_WAIT_SEC = 5.0         # how long a remark waits for the stream's ack
log = logging.getLogger("console")


async def send(view: View, req: remarks.Request, name: str) -> str:
    """Publish the operator's remark (checked by remarks.check) on
    ``<bus>.remark.<home>.<anchor>``, the anchor from the login's own record: ``sent`` with the
    stream's ack, else ``refused`` or ``unavailable`` as an answer, a missing ack among the
    latter. A refused one goes out once more after an early renewal, as an answer does."""
    reader = view.reader
    if reader is None:
        return "unavailable"
    anchor = reader.anchor or ""
    if anchor == NO_OWNER or not notices.TOKEN_RE.fullmatch(anchor):
        return "unavailable"
    subject = f"{reader.settings.bus_subject}.remark.{req.home}.{anchor}"
    body = remarks.body(req, name)
    since = reader.early.standing
    out = await _stored(reader, subject, body)
    if out == "refused" and await reader.early.renew_for(req.home, since):
        out = await _stored(reader, subject, body)
    return out


async def _stored(reader: PersonReader, subject: str, body: bytes) -> str:
    """One publish with the stream's ack, one send at a time per login."""
    async with reader._answering:
        nc = reader._nc
        if nc is None or nc.is_closed:
            return "unavailable"
        who = f"login {reader.login[:10]}…"
        reply = f"deliver.{PERSON}.{reader.login}.ack.{os.urandom(8).hex()}"
        try:
            sub = await nc.subscribe(reply)
        except Exception as exc:  # noqa: BLE001 - the connection went: nothing was sent
            log.warning("console: %s: the remark was not sent (%s)", who, connect_reason(exc))
            return "unavailable"
        try:
            out = await reader._publish(nc, subject, lambda: body, who, "the remark", reply)
            if out == "refused":
                return out
            # the ack is the word on it, also where the flush's own reading was unclear
            return "sent" if await _acked(sub, who) else "unavailable"
        finally:
            with contextlib.suppress(Exception):
                await sub.unsubscribe()


async def _acked(sub: Any, who: str) -> bool:
    """Whether the stream's ack (``{"stream":…,"seq":…}``) came within ACK_WAIT_SEC."""
    try:
        doc = json.loads((await sub.next_msg(timeout=ACK_WAIT_SEC)).data)
    except Exception as exc:  # noqa: BLE001 - no ack: the caller says it may not have been sent
        log.warning("console: %s: no ack for the remark (%s)", who, connect_reason(exc))
        return False
    return isinstance(doc, dict) and "error" not in doc and type(doc.get("seq")) is int
