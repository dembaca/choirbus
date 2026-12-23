"""Whether a permission prompt may be answered from the console now, and what came of an answer
(#1380, RT-6.13; ADR-015's route table): read from one session's fleet and prompt book."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from . import answers, verdicts
from .fleet import Fleet
from .prompts import PromptBook


def agent_refusal(fleet: Fleet, agent: str) -> str:
    """"" when `agent` takes a signed verdict now, else why not."""
    if fleet.state_of(agent) == "offline":
        return "agent_gone"
    if not answers.release_verdicts(fleet.release_of(agent)):
        return "agent_release"
    return ""


def offers(fleet: Fleet, token: str, agent: str) -> bool:
    """A button may be there for `agent`'s prompts: a home to send to, and an agent that takes it."""
    return bool(fleet.verdict_home(agent, token)) and not agent_refusal(fleet, agent)


def _names(req: verdicts.Request, salts: frozenset[str]) -> bool:
    """A no's ``prompt_ref`` names one of the prompts held under its id; an allow has none."""
    if not req.prompt_ref or not salts:
        return True
    return req.prompt_ref in {verdicts.prompt_ref(s) for s in salts}


def _listed_open(book: PromptBook, token: str, req: verdicts.Request, now: float) -> bool:
    listed = book.of(token, now).get(req.agent, {}).get("prompts", [])
    return any(p["id"] == req.request and p["state"] == "open" for p in listed)


def _prompt_refusal(book: PromptBook, token: str, req: verdicts.Request, now: float) -> str:
    """"" when the prompt `req` names is open, whole and offered for a signed answer."""
    text = book.joined(token, req.agent, req.request, now)
    if text is None:
        return "not_offered" if _listed_open(book, token, req, now) else "unknown"
    if text.state == "closed" or not _names(req, text.salts):
        return "unknown"
    return "" if text.signable else "not_offered"


def check(fleet: Fleet, book: PromptBook, token: str, req: verdicts.Request
          ) -> tuple[str, verdicts.Request | None]:
    """Whether the login with the anchor `token` may send `req` now: ("ok", the request with its
    agent's attested home), or a refusal: `unknown` (no open prompt with this id of an agent of
    this person, or a no that names another prompt), `not_offered` (the text is not whole, the
    call is `{}`, or the host offers no signed answer), `agent_gone`, `agent_release` or
    `unavailable` (no home attested: where to send cannot be told)."""
    if not token or req.agent not in fleet.own(token):
        return "unknown", None
    home = fleet.verdict_home(req.agent, token)
    why = (_prompt_refusal(book, token, req, fleet.server_now) or agent_refusal(fleet, req.agent)
           or ("" if home else "unavailable"))
    return (why, None) if why else ("ok", replace(req, home=home))


def watch(fleet: Fleet, book: PromptBook, token: str, req: verdicts.Request
          ) -> Callable[[], tuple[str, str | None] | None]:
    """Made before the publish: what the prompt's messages say of the verdict since, asked at each
    delivery: (`confirmed`, the outcome), (`rejected`, None) for a refused signature, or None."""
    before = book.newest

    def said() -> tuple[str, str | None] | None:
        now = fleet.server_now
        text = book.joined(token, req.agent, req.request, now)
        if text is not None and text.state == "closed":
            return "confirmed", text.outcome
        if req.behavior == "allow" and book.refused_since(token, req.agent, req.request, before, now):
            return "rejected", None
        return None

    return said
