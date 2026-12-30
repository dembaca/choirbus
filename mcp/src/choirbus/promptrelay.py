"""A Claude Code permission prompt relayed over NATS and its verdict, from the person's direct message or
the console (RT-6.13 steps 7, 10 and 11). The server hands over what it needs (`hand_over`); this module
does not import it."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import Any

from . import (a2a, approvals, asks, background, channel, compose, config, handover, natsbus, permission, persondm, promptoffer,
               promptorigin, requests, signedobj, stats, trust)
from .compose import BusClient
from .model import Mark
from .natsbus import NatsBusError
from .nats_port import NatsPortError
from .port import ChatPort

log = logging.getLogger("choirbus.server")  # the logger these lines had in server.py

_get_client: Callable[[], BusClient]  # the four the server hands over, set once at its import
_pusher: channel.Pusher
_done_typing: Callable[[], None]
_in_background: Callable[[Coroutine[Any, Any, None]], object]


def hand_over(get_client: Callable[[], BusClient], pusher: channel.Pusher, done_typing: Callable[[], None],
              in_background: Callable[[Coroutine[Any, Any, None]], object]) -> None:
    """The server's client, the pusher a verdict goes out through, what ends the typing indicator and
    what runs the closing lines without holding up an answer."""
    global _get_client, _pusher, _done_typing, _in_background
    _get_client, _pusher, _done_typing, _in_background = get_client, pusher, done_typing, in_background


_relay = permission.Relay()


async def _permission_request(params: dict[str, Any]) -> None:
    """Claude Code opened a permission prompt: relay it over NATS, where the bridge DMs it to the
    responsible human (RT-6.13 step 7)."""
    rid = str(params.get("request_id", ""))
    tool = str(params.get("tool_name", ""))
    permission.note("request received", rid, tool)  # RT-6.13 step 6: the relay log
    promptorigin.relayed(tool)  # step 5: whose it is, the hook says
    _relay.drop(rid)
    try:
        client = _get_client()
        port = compose.nats_port_of(client)
        if port is not None and port.piece10():
            await _permission_over_nats(port, params, rid, tool)
            return
        # No NATS side to relay it (or the bridge's piece 10 is off): the terminal stays, never
        # Mattermost (RT-6.13 step 7, ADR-032: no session has a bot to DM with).
        log.info("permission prompt %s stays in the terminal: no relay over NATS", rid)
        permission.note("not relayed", rid, tool, "no relay over NATS")
    except Exception as exc:  # noqa: BLE001 — the terminal dialog is still open
        # only the bus's own words: another error's text could quote the call
        log.warning("permission prompt %s not relayed: %s", rid,
                    exc if isinstance(exc, (NatsBusError, NatsPortError)) else type(exc).__name__)
        permission.note("posting failed", rid, tool, type(exc).__name__)


async def _permission_over_nats(port: Any, params: dict[str, Any], rid: str, tool: str) -> None:
    """Plan B piece 10 (RT-6.13 step 7): the bridge DMs the prompt to the responsible human,
    the session makes no Mattermost call. Without a bridge whose fresh signal names piece 10,
    or without the responsible human among the attested trusted ones, nothing goes out: the
    terminal stays, never a fallback to Mattermost. A failed request raises to the caller."""
    if not port.permission_bridge():
        log.warning("permission prompt %s stays in the terminal: no fresh signal of the bridge relays "
                    "prompts (plan B piece 10)", rid)
        permission.note("not relayed", rid, tool, "no bridge for piece 10")
        return
    target = port.permission_target(config.env("CB_RESPONSIBLE_HUMAN"))
    if target is None:
        log.info("permission prompt %s stays in the terminal: the responsible human is not attested", rid)
        permission.note("not relayed", rid, tool, "responsible human not attested")
        return
    anchor, name = target
    credential = await permission.credential_prompt(params)
    offer = await _console_offer(port, params, anchor)
    pinned = trust.pinned()
    if offer is not None and pinned:
        offer = offer.as_pinned()
    # with the offer the bridge writes the line on how to answer
    text = permission.prompt(params, pinned=pinned, credential=credential, how=offer is None)
    if offer is not None:  # what stays of it beside this text: only that is offered, and kept
        _, offer = promptoffer.request(port.permission_body(rid, anchor, name, text), offer)
    stats.record("post", chars=len(text), w="other")
    # #1397: kept with the prompt, so a pin that goes away never makes an unsigned yes to it count
    pending = _relay.add(rid, tool, to=anchor, name=name, offer=offer, since=port.permission_now(),
                         pinned=pinned or (offer is not None and offer.allow != promptoffer.PLAIN))
    await _ask_bridge(port, rid, pending, text)
    permission.note("dm posted", rid, tool, "over the bridge")


async def _console_offer(port: Any, params: dict[str, Any], anchor: str) -> promptoffer.Offer | None:
    """What the prompt offers the console (RT-6.13 step 11), None for today's request: without a bridge
    that names piece 14, also when it went while the offer was made, or when the offer has no keys to send."""
    if not port.permission_console():
        return None
    offer = await promptoffer.offer(params, port.permission_asked(anchor))
    return offer if offer.keys() and port.permission_console() else None


async def _ask_bridge(port: Any, rid: str, pending: permission.Pending, text: str) -> None:
    """The request for a prompt that is registered already, since an answer may come before the
    bridge's (RT-6.13 step 11). The prompt is taken back only when the bridge surely has none: after a
    lost answer the DM may stand there; after its `late` it posted nothing. Answers held for its post
    are judged then (RT-6.13 step 7). A closing line that went out meanwhile, and that the bridge may
    have refused for want of the prompt, goes out once more before them, unless a new prompt has the id
    by now: a held answer's own line (no open prompt, say) must not be the one that closes the DM's prompt.
    It runs in the prompt's own task (channel.py), so its wait of up to PROMPT_SEC holds up no other
    prompt, no turn end and no next prompt of the person."""
    failed = await _prompt_request(port, rid, pending, text)
    gone = failed is not None and _bridge_has_none(pending, failed)
    if gone:
        _relay.take(rid, pending)
    if not gone and pending.again is not None and rid not in _relay:
        await _permission_line(port, rid, pending.again[0], outcome=pending.again[1])
    await _judge_held(pending.to)
    if pending.doubt:  # left in doubt while the request was out
        await _tell_doubt(port, rid, pending)
    if failed is not None:
        raise failed


async def _judge_held(anchor: str) -> None:
    """The answers of the person held while the request for a prompt to them was out (`Relay.hold`), in
    the order they came, by the same rules as any other, with the server's time each came at. None waits:
    one whose post hangs on another request to the person that is still out is held again (#1743)."""
    for message, at in _relay.take_held(anchor):
        try:
            await _permission_answer(anchor, message, at, wait=False)
        except Exception as exc:  # noqa: BLE001 — one answer, never the prompt's request
            log.info("a held answer to a permission prompt failed: %s", type(exc).__name__)


async def _prompt_request(port: Any, rid: str, pending: permission.Pending, text: str) -> Exception | None:
    """The request itself, over when this returns: what failed, None with the prompt's post known."""
    times: dict[str, int] = {}
    try:
        pending.post_id = await port.permission_prompt(rid, pending.to, pending.name, text, pending.offer,
                                                       written=pending.went_out, times=times)
        pending.named = port.permission_now()  # RT-6.13 step 7: no message of its own before this is an answer
        pending.mm_at = times.get("mm_at", 0)  # and no yes written before the post, on Mattermost's clock
        _relay.named(rid, pending)  # RT-6.67 step 9: closed before its post was known: known as closed now
    except Exception as exc:  # noqa: BLE001 — the caller raises it again
        return exc
    finally:
        pending.pinned = pending.pinned or trust.pinned()
        pending.asked.set()
    return None


def _bridge_has_none(pending: permission.Pending, failed: Exception) -> bool:
    """Whether a failed request surely left no prompt at the bridge: it was never written to the bus, the
    NATS server refused it, or the bridge itself did."""
    if isinstance(failed, requests.RequestError):
        return failed.refused or not pending.out
    return isinstance(failed, natsbus.PublishRefused) or not pending.out


async def _permission_line(port: Any, rid: str, text: str, *, close: bool = True, outcome: str = "") -> bool:
    """A line under a prompt the bridge DMed, which closes it there unless `close` is false
    (RT-6.13 steps 7 and 10), with what became of the prompt for the console (step 11): whether it was
    posted; a failure is logged, never raised."""
    stats.record("post", chars=len(text), w="other")  # RT-6.9: the server's own post
    try:
        await port.permission_note(rid, text, close=close, **({"outcome": outcome} if outcome else {}))
    except Exception as exc:  # noqa: BLE001 — a note, never the verdict
        log.info("permission prompt %s: no line under it: %s", rid, type(exc).__name__)
        return False
    return True


async def _closing_line(port: Any, rid: str, pending: permission.Pending, text: str, outcome: str) -> None:
    """The line that closes a prompt just taken out of the open ones. The bridge knows a prompt by its id,
    so none goes out when a new one has the id by now: it would close that. While the request for the
    prompt is out the bridge may not have it yet: `_ask_bridge` sends the line again then."""
    if rid in _relay:
        return
    if not pending.asked.is_set():
        pending.again = (text, outcome)
    if await _permission_line(port, rid, text, outcome=outcome):
        pending.again = None


async def _tell_doubt(port: Any, rid: str, pending: permission.Pending) -> None:
    """Tells the bridge, once per prompt, that an open one may already be answered at the terminal, for the
    console's card (RT-6.13 step 5, #1696). Only to a bridge that names piece 14, and only once the request
    for the prompt is over. A hint: the prompt stays open whatever the bridge says, and nothing takes it back."""
    if pending.doubt_sent or not pending.asked.is_set() or _relay.get(rid) is not pending:
        return
    if not port.permission_console():
        return
    pending.doubt_sent = True
    try:
        await port.permission_doubt(rid)
    except Exception as exc:  # noqa: BLE001 — an older bridge refuses the op
        log.info("permission prompt %s: the bridge took no word that it may be answered: %s", rid,
                 type(exc).__name__)


async def _tell_doubts(client: ChatPort) -> None:
    if (port := compose.nats_port_of(client)) is not None:
        for rid, pending in _relay.doubted().items():
            await _tell_doubt(port, rid, pending)


def _doubts_in_background(client: ChatPort) -> None:
    """The hook that left a prompt in doubt does not wait for the bridge."""
    if _relay.doubted():
        _in_background(_tell_doubts(client))


async def _tell_unsigned_yes(port: Any, rid: str, pending: permission.Pending) -> None:
    """The line that a yes does not count here, once per prompt (RT-6.13 step 10). `told` is set before
    the request, so two answers close together send one; a line that failed clears it, so a later yes
    tries again."""
    if pending.told:
        return
    pending.told = True
    signed = pending.offer is not None and pending.offer.allow == promptoffer.SIGNED
    pending.told = await _permission_line(
        port, rid, permission.unsigned_yes(rid, pinned=trust.pinned(), signed=signed), close=False)


UNSIGNED_VERDICT = "an unsigned verdict approves nothing on a host that pins keys (RT-6.52)"
OLDER_VERDICT = "older than the prompt"
UNTIMED_PROMPT = "the prompt's time is not known"
UNPOSTED_PROMPT = "the prompt's post is not known"
UNTIMED_ANSWER = "the answer's Mattermost time is not known"
EDITED_ANSWER = "the answer's post was edited"
# RT-6.13 step 7: the line for a yes of the person asked that did not count for one of these reasons
_YES_LINES = {OLDER_VERDICT: permission.older_yes, UNTIMED_PROMPT: permission.untimed_yes,
              UNPOSTED_PROMPT: permission.unposted_yes, UNTIMED_ANSWER: permission.unwritten_yes,
              EDITED_ANSWER: permission.edited_yes}


async def _tell_refused_yes(port: Any, rid: str, pending: permission.Pending, refused: str) -> None:
    """Says once per prompt and reason why a yes did not count; the prompt stays open (RT-6.13 steps 7
    and 10). A line that failed is forgotten, so a later yes tries again. Nothing is said about a prompt
    whose request is still out: the bridge may not have it."""
    if refused == UNSIGNED_VERDICT:
        await _tell_unsigned_yes(port, rid, pending)
    elif refused in _YES_LINES and refused not in pending.said and pending.asked.is_set():
        pending.said.add(refused)
        if not await _permission_line(port, rid, _YES_LINES[refused](rid), close=False):
            pending.said.discard(refused)


async def _tell_unposted(port: Any, anchor: str) -> None:
    """A yes or no reaction on a post that is no open prompt's, while prompts to this person are open whose
    post the host never learned (the bridge's answer came after PROMPT_SEC, or never): it may have been on
    one of them, so each says once that a reaction there does not count (RT-6.13 step 7, #1743)."""
    for rid, pending in _relay.unposted(anchor):
        if UNPOSTED_PROMPT in pending.said:
            continue
        pending.said.add(UNPOSTED_PROMPT)
        if not await _permission_line(port, rid, permission.unposted_answer(rid), close=False):
            pending.said.discard(UNPOSTED_PROMPT)


def _meant(emoji: str | None) -> str | None:
    """What a reaction says of a prompt; None for another emoji, a remark."""
    return {"yes": "allow", "no": "deny"}.get(asks.answer_of(emoji or "") or "")


async def _post_known(anchor: str, message: natsbus.PersonMessage, *, wait: bool = True) -> bool:
    """Waits for the bridge's word which prompt a post is, when an answer to a prompt hangs on that post
    and the request for one to this very person is out (RT-6.13 step 11). A `yes <id>` as a message of
    its own waits the same way for the request of the prompt with that id. It does not count then, being
    older than the bridge's answer (step 7); it waits so that the line about it lands under the prompt's
    post. The home's other messages come behind it, so a remark, a no as a message of its own and anyone
    else's wait for nothing, and the wait lasts SETTLE_SEC at most: False then, while the request (up to
    PROMPT_SEC) is still out (#1743). Without `wait` (a held answer judged again) it waits not at all."""
    within = permission.SETTLE_SEC if wait else 0.0
    if message.kind == "reaction":
        return not _meant(message.emoji) or await _relay.settled(message.mm, anchor, within=within)
    named = permission.parse(message.text)
    if named is None:
        return True
    if message.mm_root is not None:
        return await _relay.settled(message.mm_root, anchor, named[1], within=within)
    if named[0] == "allow":
        return await _relay.settled("", anchor, named[1], within=within)
    return True


async def claims(anchor: str, message: natsbus.PersonMessage) -> bool:
    """Whether a person's reply in a thread of the DM lane is the relay's (RT-6.67 step 9): its root is the post
    of a prompt of this relay, open or closed in this process. It waits for nothing (a remark under a post is
    behind no request, RT-6.13 step 7): a reply that overtakes the bridge's word on its prompt is the agent's
    `dm`, which approves nothing. The bridge decides first, by the root post itself; this is the host's second
    line."""
    return _relay.knows(message.mm_root or "")


def _verdict_of(message: natsbus.PersonMessage) -> tuple[str, str] | None:
    """What a person's direct message says of a prompt, (behavior, request id): a reaction on an
    open prompt's post, or `yes <id>` / `no <id>`. None for anything else."""
    if message.kind == "reaction":
        rid = _relay.for_post(message.mm)
        if rid is None:
            permission.note("unknown id", "", reason="a reaction on a post that is no open prompt")
            return None
        behavior = _meant(message.emoji)
        return (behavior, rid) if behavior else None  # another emoji on a prompt: a remark
    if message.kind != "post":
        return None  # an unreaction withdraws nothing: the first answer went to Claude Code
    parsed = permission.parse(message.text)
    if parsed is None:
        permission.note("not a verdict", "", reason="a direct message that is no yes or no with an id")
    return parsed


def _verdict_refused(port: Any, anchor: str, answer: tuple[natsbus.PersonMessage, float], behavior: str,
                     pending: permission.Pending) -> str:
    """Why this verdict on an open prompt does not count, "" when it does (RT-6.13 steps 7 and 10);
    `answer` is the message and the server's time of it. Only a deny goes without `permission_approves`:
    a refusal needs no signature (ADR-022 point 2). A prompt that went out while the host pinned takes no
    unsigned yes after the pin is gone either (#1397)."""
    message, at = answer
    if anchor != pending.to:
        return "not the responsible human"
    if _elsewhere(message, behavior, pending):
        # a yes under some post while the prompt's is not known: the person is told (#1743)
        return UNPOSTED_PROMPT if not pending.post_id and pending.asked.is_set() else "not under the prompt"
    if not port.permission_refuses(anchor):
        return "not a trusted approver"
    if not_for_it := _not_for_this_prompt(answer, behavior, pending):
        return not_for_it
    if behavior == "deny":
        return ""
    return "" if _unsigned_yes_counts(port, anchor, pending) else UNSIGNED_VERDICT


def _not_for_this_prompt(answer: tuple[natsbus.PersonMessage, float], behavior: str,
                         pending: permission.Pending) -> str:
    """Why an answer (the message and the server's time of it) is none to this prompt, "" when it may be
    (RT-6.13 step 7). A verdict counts only for a prompt that was asked before it: Claude Code's ids come
    again, so the id alone says not which prompt was meant. A yes in a post must first pass Mattermost's times
    (`_not_written_after`); the times here are both the NATS server's, never compared with Mattermost's. The prompt's
    is the one of its add; for a yes as a message of its own, which names the id alone, the one of the
    bridge's answer that names the post, since the person saw no DM before. Where that time is not known,
    or the post is not, a yes does not count; a no still denies."""
    message, at = answer
    if behavior == "allow" and (not_after := _not_written_after(message, pending)):
        return not_after
    asked = pending.since
    if behavior == "allow" and message.kind == "post" and message.mm_root is None:
        if not pending.post_id:
            return UNPOSTED_PROMPT
        asked = pending.named
    return _not_after_asked(at, asked, behavior)


def _not_after_asked(at: float, asked: float, behavior: str) -> str:
    """Why a verdict at the NATS server's time `at` is none to a prompt asked at `asked`, "" when it may be
    (RT-6.13 step 7): it must be newer; with no time of the prompt (0.0) a yes does not count, a no denies."""
    if asked and not at > asked:
        return OLDER_VERDICT
    return "" if asked or behavior == "deny" else UNTIMED_PROMPT


def _not_written_after(message: natsbus.PersonMessage, pending: permission.Pending) -> str:
    """Why a yes in a post is none to this prompt by Mattermost's times, "" when it may be (RT-6.13 step 7): a
    post the bridge read after it was edited (Cb-Edited) approves nothing; with the prompt post's time
    (Cb-Prompt-Written) the yes must carry its own (Cb-Written) and be written after it, Mattermost's clock against
    Mattermost's alone. Without the prompt's time the bridge is older: the NATS times alone, as
    `_not_for_this_prompt` judges them besides. A reaction hangs on the prompt's post itself (`_elsewhere`)."""
    if message.kind != "post":
        return ""
    if message.edit_at:
        return EDITED_ANSWER
    if not pending.mm_at:
        return ""
    if not message.mm_at:
        return UNTIMED_ANSWER
    return "" if message.mm_at > pending.mm_at else OLDER_VERDICT


def _elsewhere(message: natsbus.PersonMessage, behavior: str, pending: permission.Pending) -> bool:
    """Whether an answer hangs on another post than the prompt's. A reply counts in the prompt's own
    thread only. A top-level `yes <id>` or `no <id>` names the id alone: one bridge serves the home, and
    it carries such a post only from the DM of that very prompt (RT-6.13 step 7); whether it is newer than
    the prompt, and for a yes than the bridge's word on its post, `_not_for_this_prompt` says. When the
    bridge's answer was lost nobody knows the prompt's post: a reply that denies counts by its id then,
    one that allows does not."""
    under = message.mm if message.kind == "reaction" else message.mm_root
    if under is None or (behavior == "deny" and not pending.post_id):
        return False
    return under != pending.post_id


def _unsigned_yes_counts(port: Any, anchor: str, pending: permission.Pending) -> bool:
    """Whether the host pins no key now and pinned none when the prompt went out (#1397)."""
    return not pending.pinned and bool(port.permission_approves(anchor))


async def _no_open_prompt(port: Any, rid: str, anchor: str, answer: tuple[natsbus.PersonMessage, float]) -> None:
    """Tells the person that no prompt `rid` is open (RT-6.13 step 7): as a line under the prompt the bridge
    knows by that id, else, for a message the person wrote (RT-6.67 step 9: "yes merge", "no sorry" are a
    verdict by their form, and never the agent's `dm`), as a reply to it in their DM, which adds how to reach
    the agent. The port sends that one at most once per person in ten minutes and logs where it cannot."""
    line = f"No open permission prompt `{rid}`: it was answered or closed, or is more than 24 h old."
    if await _permission_line(port, rid, line, outcome=permission.LAPSED if rid in _relay.lapsed else ""):
        return
    message, at = answer
    tell = getattr(port, "tell_in_dm", None)
    if message.kind == "post" and tell is not None:
        await tell(anchor, message, at, f"{line} {persondm.WHOLE_SENTENCE}")


async def _no_verdict(port: Any, anchor: str, message: natsbus.PersonMessage) -> None:
    """A person's message that is no verdict: only a reaction that means one is told about."""
    # a reaction on a closed prompt's post is surely not on one whose post is not known
    if message.kind == "reaction" and _meant(message.emoji) and not _relay.knows(message.mm):
        await _tell_unposted(port, anchor)


async def _not_counted(port: Any, rid: str, pending: permission.Pending, behavior: str, refused: str) -> None:
    """A verdict that does not count: the log says why."""
    permission.note("verdict refused", rid, pending.tool, refused)
    if behavior == "allow":  # where the right person's yes did not count: say why, the prompt stays open
        await _tell_refused_yes(port, rid, pending, refused)


async def _permission_answer(anchor: str, message: natsbus.PersonMessage, at: float, *, wait: bool = True) -> None:
    """A person's direct message the bridge carried (plan B piece 10, RT-6.13 step 7), with the bus
    server's time of it: a verdict only from the very person the prompt went to, one of this session's
    attested trusted anchors who approves (RT-6.42 step 9), within the prompt's 24 h and newer than
    the prompt; on a host that pins keys a refusal alone (step 10). Anything else approves nothing and
    reaches no agent. Never a Mattermost call. Without `wait` (a held answer) it waits for no post again."""
    port = compose.nats_port_of(_get_client())
    if port is None:
        return
    if not await _post_known(anchor, message, wait=wait) and _relay.hold(anchor, (message, at)):
        permission.note("answer held", "", reason="the bridge's word on a prompt's post is still out")
        return  # judged when that request is over (_judge_held)
    verdict = _verdict_of(message)
    if verdict is None:
        await _no_verdict(port, anchor, message)
        return
    behavior, rid = verdict
    pending = _relay.get(rid)
    if pending is None or not pending.to:
        permission.note("unknown id", rid, reason=f"{behavior} for an id that is not open")
        await _no_open_prompt(port, rid, anchor, (message, at))
        return
    refused = _verdict_refused(port, anchor, (message, at), behavior, pending)
    if refused:
        await _not_counted(port, rid, pending, behavior, refused)
        return
    await _permission_sent(port, rid, pending, behavior)


async def _permission_sent(port: Any, rid: str, pending: permission.Pending, behavior: str, via: str = "") -> None:
    """A verdict that counts: this very prompt leaves the open ones, and only if it still was there
    the verdict goes to Claude Code, then the line under the prompt to the bridge. The callers judged
    it before; nothing may be awaited between the two first steps."""
    if not _relay.take(rid, pending):
        permission.note("verdict refused", rid, pending.tool, CLOSED_MEANWHILE)
        return
    handover.told()  # taken: this answer is not tried again, whatever fails from here
    await _pusher.verdict(rid, behavior)
    who = pending.name or "?"
    permission.note("verdict sent", rid, pending.tool,
                    f"{behavior} by {who}{via}" + ("" if _pusher.connection is not None else ", no connection"))
    word = f"{a2a.symbol(Mark.ALLOWED)} allowed" if behavior == "allow" else f"{a2a.symbol(Mark.DENIED)} denied"
    await _closing_line(port, rid, pending, f"{word} by {who} · `{rid}` sent to Claude Code; it applies unless "
                                            "the terminal answered first.", permission.OUTCOMES[behavior])
    _done_typing()


# --- a permission prompt answered in the console (RT-6.13 step 11, ADR-022's amendment of 2026-12-23) ----

CLOSED_MEANWHILE = "the prompt closed meanwhile"
NOT_THE_OWNER = "not the agent's owner"
NOT_OFFERED = "the prompt was not offered to the console"
VERDICTS_MAX = 16  # signed answers judged at once, waiting ones included; past it one is dropped
_verdict_tasks: dict[str, set[asyncio.Task[None]]] = {"allow": set(), "deny": set()}


def _permission_verdict(anchor: str, verdict: natsbus.ConsoleVerdict) -> None:
    """A person's answer from the console to a prompt of this agent, by its form alone. It comes from the
    consumer that brings the home's people, so it is judged in a task of its own. Only an answer of the
    person asked takes a place, so nobody else can crowd theirs out; a no never needs one."""
    if _prompt_answered(anchor, verdict) is None:
        return
    tasks = _verdict_tasks[verdict.behavior]
    if verdict.behavior == "allow" and len(tasks) >= VERDICTS_MAX:
        log.warning("permission prompt %s: too many signed answers at once, one is dropped", verdict.request)
        return
    task = asyncio.get_running_loop().create_task(_judge_verdict(anchor, verdict))
    tasks.add(task)
    task.add_done_callback(tasks.discard)


def _prompt_answered(anchor: str, verdict: natsbus.ConsoleVerdict) -> permission.Pending | None:
    """The open prompt an answer from the console is for: one that was offered there, so only with a bridge
    that names piece 14, and that went to this very person. None, and a line in the relay log, for any other."""
    rid = verdict.request
    pending = _relay.get(rid)
    if pending is None:
        permission.note("unknown id", rid, reason=f"{verdict.behavior} in the console for an id that is not open")
    elif anchor != pending.to:
        permission.note("verdict refused", rid, pending.tool, NOT_THE_OWNER)
    elif pending.offer is None:
        permission.note("verdict refused", rid, pending.tool, NOT_OFFERED)
    else:
        return pending
    return None


async def _judge_verdict(anchor: str, verdict: natsbus.ConsoleVerdict) -> None:
    try:
        await _console_verdict(anchor, verdict)
    except Exception as exc:  # noqa: BLE001 — no answer then, the terminal has it
        log.warning("permission prompt %s: the console's answer failed: %s", verdict.request, type(exc).__name__)


async def _console_verdict(anchor: str, verdict: natsbus.ConsoleVerdict) -> None:
    """Counts only from the agent's attested owner, for the open prompt of this id that went to them.
    From anyone else, and for a prompt that is not open, nothing goes out."""
    pending, port = _prompt_answered(anchor, verdict), compose.nats_port_of(_get_client())
    if port is None or pending is None:
        return
    if not port.permission_owner(anchor, pending.to):
        permission.note("verdict refused", verdict.request, pending.tool, NOT_THE_OWNER)
    elif verdict.behavior == "deny":
        await _console_deny(port, pending, verdict)
    else:
        await _console_allow(port, pending, anchor, verdict)


async def _console_deny(port: Any, pending: permission.Pending, verdict: natsbus.ConsoleVerdict) -> None:
    """A no needs no signature. It may be older than the prompt, since Claude Code's ids come again: one
    that names another prompt is ignored, one that names none counts."""
    own = pending.offer.prompt_ref if pending.offer is not None else ""
    if verdict.prompt_ref and verdict.prompt_ref != own:
        permission.note("verdict refused", verdict.request, pending.tool, "a no to another prompt")
        return
    await _permission_sent(port, verdict.request, pending, "deny", IN_CONSOLE)


IN_CONSOLE = ", in the console"


async def _console_allow(port: Any, pending: permission.Pending, anchor: str, verdict: natsbus.ConsoleVerdict) -> None:
    """A yes counts by its signature alone, on every host and at every level of "Signed approvals". One
    is checked at a time, so a second one finds the prompt closed and spends no nonce. The line about a
    refused one waits for the bridge, so it goes out when the next may be checked already."""
    rid = verdict.request
    async with pending.checking:
        refused = await _yes_refused(port, pending, anchor, verdict)
        if not refused:
            await _permission_sent(port, rid, pending, "allow", IN_CONSOLE)
            return
    permission.note("verdict refused", rid, pending.tool, refused)
    if refused != NOT_THE_OWNER and _relay.get(rid) is pending:
        await _permission_line(port, rid, f"A signed yes from the console was refused; `{rid}` is still open. "
                                          "Answer at the terminal, or sign once more.",
                               close=False, outcome=permission.REFUSED)


async def _yes_refused(port: Any, pending: permission.Pending, anchor: str, verdict: natsbus.ConsoleVerdict) -> str:
    """Why a signed yes does not count, "" when it does; its nonce is spent then. The check runs in a
    thread of its own (it reads files and waits for a lock); no answer in time, or any error, refuses.
    Nothing is awaited after it, so what it says last holds when the caller takes the prompt."""
    if _relay.get(verdict.request) is not pending:
        return CLOSED_MEANWHILE

    def check() -> approvals.VerifiedVerdict:
        done: approvals.VerifiedVerdict = port.permission_verify(
            verdict.proof, verdict.request, pending.to, pending.offer, anchor)
        return done

    try:
        got = await permission.in_thread(check, permission.VERDICT_SEC, permission.verdict_checks)
        if got.request == verdict.request:
            return _changed_meanwhile(port, pending, anchor, got)
        why = "another prompt's"
    except signedobj.SignedObjectError as exc:
        why = exc.rule
    except permission.NoAnswer:
        why = "no answer"
    except Exception as exc:  # noqa: BLE001 — closed on any fault; its text could quote the call
        why = type(exc).__name__
    return f"the signature: {why}"


def _changed_meanwhile(port: Any, pending: permission.Pending, anchor: str, got: approvals.VerifiedVerdict) -> str:
    """What no longer holds of a yes that passed, "" when all does: the check may have taken seconds, in
    which the owner or the pins can change."""
    if port.permission_asked(pending.to).owner != anchor:
        return NOT_THE_OWNER
    if not port.permission_still_pinned(got):
        return "the signature: its key is no longer pinned"
    return "" if port.permission_owner(anchor, pending.to) else NOT_THE_OWNER


async def permissions_obsolete(client: ChatPort) -> None:
    """The turn ended (RT-6.13 step 5; hookapi.presence, idle or listening): the terminal answered
    every prompt of the main conversation. A background subagent may wait on at its own, so all
    close only when the turn's report names none; without a report in doubt. The bridge writes the
    line under each (RT-6.13 step 7) and a late `yes <id>` gets the unknown-id reply."""
    ended = _relay.take_all() if background.subagents() == 0 else _relay.take_left()
    _doubts_in_background(client)
    await _close_answered(client, ended, "closed at turn end")


def permissions_left(client: ChatPort, prompt_at: float) -> None:
    """The person sent a new prompt (RT-6.13 step 5, #1680; hookapi.presence, working): the prompts the
    turn before left open are over, also when it was interrupted and no Stop hook ran. They are closed at
    once; the lines under them go out in the background, since the person's prompt waits for this answer."""
    if left := _relay.take_left(prompt_at):
        _in_background(_close_answered(client, left, "closed at next prompt"))
    _doubts_in_background(client)


async def _close_answered(client: ChatPort, taken: dict[str, permission.Pending], step: str) -> None:
    """The log's and the DM's line for prompts just taken out of the open ones. Allows nothing."""
    for rid, pending in taken.items():
        reason, line, outcome = "answered in the terminal", "Answered in the terminal", permission.TERMINAL
        if pending.crowded_out:
            reason, line = "too many that may wait", "Closed here, more recent ones are open. If it still waits, answer in the terminal"
            outcome = permission.LAPSED  # nobody has answered it that this host knows of
        elif step == "closed at next prompt":  # perhaps after an interrupted turn: nobody answered
            reason, line = "the person sent the next prompt", "Closed with your next prompt"
            outcome = permission.LAPSED
        permission.note(step, rid, pending.tool, reason)
        if (port := compose.nats_port_of(client)) is not None:
            await _closing_line(port, rid, pending, f"{a2a.symbol(Mark.DESKTOP)} {line} · "
                                                    f"`{rid}`: this prompt is closed.", outcome)
