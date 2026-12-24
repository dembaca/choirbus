"""The line that ends the context of a host's ask for a held foreign request (ADR-045, #1495): what marks it,
and the context without it. Apart from `foreignrequests` so that natsbus and the ask's post can drop the line
without importing the record's judgement. The line holds the record in force (up to about 11,000 characters):
it goes only into the full card (ASKCARDS) the console reads, never into the post, its CARD line, the ask
record or what other agents read."""

from __future__ import annotations

MARK_PREFIX = "foreign_request: "  # the card's last `context` line, before the mark's JSON


def shown_context(context: str) -> str:
    """The context without the mark's line: what a post, the ask record and a page show as text."""
    head, _, last = context.rpartition("\n")
    if last.startswith(MARK_PREFIX):
        return head.rstrip()
    return "" if context.startswith(MARK_PREFIX) else context
