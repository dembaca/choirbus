"""A checked remark's publish on the person's own connection (RT-6.43 step 14, ADR-031 point 7).
``sent`` is what it is for an answer: NATS refused nothing by the flush. There is no ack: the
login service makes the streams with ``no_ack``, since an ack goes to a reply subject the sender
chooses."""
from __future__ import annotations

from choirbus.natsbus import NO_OWNER, REMARK_TOKEN

from . import notices, remarks
from .nats_read import View


async def send(view: View, req: remarks.Request, name: str) -> str:
    """Publish the operator's remark (checked by remarks.check) on
    ``<bus>.note.<home>.<anchor>``, the anchor from the login's own record: ``sent``,
    ``refused`` or ``unavailable`` as an answer (PersonReader.answer). A refused one goes out
    once more after an early renewal, as an answer does."""
    reader = view.reader
    if reader is None:
        return "unavailable"
    anchor = reader.anchor or ""
    if anchor == NO_OWNER or not notices.TOKEN_RE.fullmatch(anchor):
        return "unavailable"
    subject = f"{reader.settings.bus_subject}.{REMARK_TOKEN}.{req.home}.{anchor}"
    body = remarks.body(req, name)
    since = reader.early.standing
    out = await reader._send(subject, lambda: body, "the remark")
    if out == "refused" and await reader.early.renew_for(req.home, since):
        out = await reader._send(subject, lambda: body, "the remark")
    return out
