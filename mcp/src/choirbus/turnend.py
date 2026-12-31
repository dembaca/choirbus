"""What the end of a turn, a wake-up and a compaction decide, for a turn
plugin that asks the hook API instead of running the shell hooks (RT-6.20 in
docs/arc42/06-runtime-view.md; the OpenCode plugin, opencode/).

The rules and the texts are those of the Stop hook (hooks/stop-inbox-check.sh,
RT-6.2 steps 1–2), the listener (cli/choirbus-listen.sh, RT-6.2 step 4) and the
compaction hook (hooks/after-compact.sh, RT-6.7): the agent reads the same
words in every harness. Pure functions over what the hook API routes read
(hookapi.py); nothing here talks to Mattermost.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any

from . import a2a, config, files, statuspost, unread
from .model import Mark

# Drain rounds per turn before a counter wait_for_events cannot clear counts
# as stale (MAX_DRAIN in the Stop hook).
MAX_DRAIN = 3
# After an optional 👑, plain or in backticks (RT-6.14 step 2).
# The listen window after a turn (RT-6.2 step 3): the Stop hook's defaults and
# cap, so an agent stays reachable as long in every harness.
LISTEN_SEC = 5400
LISTEN_COORD_SEC = 7200
MAX_LISTEN_SEC = 7200
_MENTION = re.compile(r"@[a-z0-9_.-]+")
_BROADCAST = ("@channel", "@all", "@here")
COLLECT = "Collect them with wait_for_events(timeout_sec=1)"


def drain(pending: int, channels: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Unread messages wait: collect them before the turn ends (RT-6.2 step 1)."""
    rows = list(channels)[:5]
    fyi = sum(int(r.get("fyi") or 0) for r in rows)
    reason = f"You have {pending} unread message(s) on the bus"
    if fyi > 0:
        reason += f", {max(pending - fyi, 0)} needing action, the rest fyi"
    reason += (". Call wait_for_events (timeout_sec 1-3) to collect them, handle or "
               "acknowledge each one, then finish.")
    if rows:
        lines = [f"{r.get('id', '')}\t{r.get('type', '')}\tpending={r.get('pending', 0)}"
                 + (f"\tfyi={r['fyi']}" if int(r.get("fyi") or 0) > 0 else "") for r in rows]
        reason += "\n\nPending per channel:\n" + "\n".join(lines)
    reason += "\n\nIf wait_for_events returns nothing, the counter is stale — say so and finish."
    return {"action": "drain", "reason": reason,
            "banner": f"{a2a.symbol(Mark.INBOX)} Collecting {pending} unread bus message(s)", "pending": pending}


def needs_signoff(last_message: str, *, asked: bool, by_bus: bool, push: bool,
                  signed_off: bool | None = None) -> bool:
    """Something new changed on the bus since the agent's last IDLE/BYE and it
    was not asked for one in the last CB_IDLE_ASK_SEC (RT-6.2 step 2): it posted
    more than plain replies since, or an addressed event reached it after its
    last post (signed_off False, ownpost.signed_off). Once per
    turn, not for a turn the bus started where the bus wakes the agent, not for
    an agent that never posted there."""
    if asked or not last_message or (by_bus and push):
        return False
    if signed_off is None:
        signed_off = a2a.status_word(last_message) in ("IDLE", "BYE")
    return not signed_off


def listen_sec(*, coordinator: bool) -> int:
    """CB_LISTEN_SEC, or CB_LISTEN_COORD_SEC while the agent holds the 👑
    (RT-6.6); at most MAX_LISTEN_SEC, 0 turns the window off."""
    name, default = ("CB_LISTEN_COORD_SEC", LISTEN_COORD_SEC) if coordinator else ("CB_LISTEN_SEC", LISTEN_SEC)
    raw = config.env(name).strip()
    return min(int(raw) if raw.isdigit() else default, MAX_LISTEN_SEC)


def listens(last_message: str, *, project: bool, back: bool = False) -> bool:
    """The listen gates (RT-6.2 step 3): a project channel, the agent has
    posted in the work channel, and its latest post there is no BYE, or one
    the session is back from (hookapi._back)."""
    return project and bool(last_message) and (back or a2a.status_word(last_message) != "BYE")


def listen_window(last_message: str, last_at_ms: int, *, project: bool, coordinator: bool,
                  since: int, now: float | None = None, back: bool = False) -> tuple[int, int]:
    """The listen window after a turn as (start, end) in epoch s, (0, 0) for
    none: the running one (started at `since`) goes on unless the agent posted
    since it started, else a new one starts now — as the Stop hook keeps it."""
    sec = listen_sec(coordinator=coordinator)
    if sec <= 0 or not listens(last_message, project=project, back=back):
        return 0, 0
    now = time.time() if now is None else now
    start = since if 0 < since and last_at_ms // 1000 <= since else int(now)
    return (start, start + sec) if start + sec > now else (0, 0)


def no_wake() -> dict[str, Any]:
    return {"wake": False, "reason": "", "count": 0, "text": ""}


def _waiting(row: Mapping[str, Any]) -> str:
    """The post that waits, and its thread where that is another id: an answer given earlier in the thread does not
    count for it (#1860). An agent's direct message has no thread (`to`, unanswered.due)."""
    root = str(row.get("root_id", ""))
    post = str(row.get("post_id") or root)
    channel = "DM" if row.get("channel") == "DM" else f"~{row.get('channel', '')}"
    said = f"{channel} post {post} by {row.get('author', '')}"
    if row.get("to"):
        return f"{said}, no thread: post_message(to={row['to']})"
    return said + (f", thread {root}" if root != post else "")


def answer(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Posts that reached the agent over the bus have no answer by it in their
    thread (RT-6.2 step 2, unanswered.py): answer there, not in the terminal.
    The Stop hook says the same."""
    items = list(rows)
    where = "; ".join(map(_waiting, items))
    reason = (f"A post that reached you over the bus has no answer in its thread: {where}. Answer it there "
              "with reply_in_thread (root_id: the thread's id, else the post's); the bus does not see your "
              "terminal. If it needs no answer, just finish: this check will not block you again for it.")
    # posts: what the caller marks reminded once it really blocks (POST /v1/reminded).
    return {"action": "answer", "reason": reason,
            "banner": f"{a2a.symbol(Mark.ANSWER)} Answering on the bus: {len(items)} post(s) "
                      "without a reply in their thread",
            "posts": [str(r.get("post_id", "")) for r in items]}


def combine(first: Mapping[str, Any], then: Mapping[str, Any]) -> dict[str, Any]:
    """One block for two checks (RT-6.2 step 2): the answer first, then the
    sign-off; the second's action, so the caller counts its sign-off asked."""
    return {"action": then["action"], "reason": f"{first['reason']}\n\nThen: {then['reason']}",
            "banner": f"{first['banner']}\n{then['banner']}", "posts": first["posts"]}


def signoff(card: str = "") -> dict[str, Any]:
    """Ask for an IDLE or BYE sign-off: the Stop hook's words, a few lines, the
    same in every harness (RT-6.2 step 2). The interval and the cases that need
    none are decided before (ownpost.signed_off), not here. card: the reminder to
    announce a task (RT-6.14 step 1), added after the sign-off; `card` marks it given."""
    reason = ("Status due on the bus, before you finish: reply in your HELLO thread, no prose, with a "
              "headline `IDLE · <gist>` and a line each for `**done:**`, `**open:**`, `**next:**` "
              "(links, post ids in full) and the next step, so that you could pick up from it alone "
              "if your conversation is compacted. "
              "`BYE` when the task is done; if you coordinate and will be gone for long, hand over first. "
              "Asked because something new came or went on the bus since your last IDLE; not again soon. "
              "Then end the turn with one sentence in your terminal saying what you posted.")
    out: dict[str, Any] = {"action": "signoff", "reason": reason,
                           "banner": f"{a2a.symbol(Mark.SIGNOFF)} Signing off on the bus before going idle"}
    if card:
        out["reason"] += f"\n\nAlso: {card}"
        out["card"] = True
    return out


def named(post: Mapping[str, Any], username: str) -> bool:
    """A mention of the agent, @channel/@all/@here, or a post for all agents."""
    if post.get("to") == "all":
        return True
    # RT-6.2 step 4: a bridge's copy is read as it stands: a name behind its zero-width mark wakes nobody
    text = str(post.get("message") or "")
    words = {w.rstrip(".") for w in _MENTION.findall((text if post.get("copy") else a2a.visible(text)).lower())}
    return bool(words & {"@" + username.lower(), *_BROADCAST})


def _coordinator_of(coordinator: bool, plain: Callable[[Mapping[str, Any]], bool] | None
                    ) -> Callable[[Mapping[str, Any]], bool]:
    """Whether a post counts as the coordinator's (RT-6.6 step 5): `plain`'s answer per post
    (RT-6.53 step 6, #1057), else the one flag."""
    # RT-6.2 step 4: a bridge's copy is nobody's to route
    decides = plain if plain is not None else (lambda _post: coordinator)
    return lambda post: not post.get("copy") and decides(post)


def _called(p: Mapping[str, Any], username: str, coord: bool) -> bool:
    """The post names the agent, or (RT-6.6 step 15) is a new agent's fyi HELLO with an open task,
    which wakes the holder as the push does."""
    message = str(p.get("message") or "")
    # As the push reads it: a marked name alone calls nobody; a broadcast or a post for all does.
    marked = unread.marked_name_alone(message, "", username) and not (p.get("to") == "all" or unread.everyone(message))
    return (not marked and named(p, username)) or (coord and bool(p.get("joined_open")))


def _wakes_thread(p: Mapping[str, Any], mine: bool, plain: bool) -> bool:
    """A reply in a thread of the agent's wakes it, `mine` where it started the thread: an fyi post
    only its starter (RT-6.14), an agent's post for the agents it names nobody, but a BLOCKED, NO or
    CANCEL one the starter, and an ANSWER without the fyi intent the starter and the coordinator
    (step 8; `plain`: the post is this agent's as one that names nobody)."""
    if p.get("names_others"):
        return mine and bool(p.get("starter_too"))
    if p.get("answers_person"):
        return mine or plain
    return mine or not p.get("fyi")


def _passed_over(p: Mapping[str, Any], me: str, since_ms: int) -> bool:
    """The agent's own, a system post, a quiet one (another agent's context line, RT-6.6 step 9), an old one."""
    return bool(p.get("user_id") == me or p.get("type") or p.get("quiet")
                or int(p.get("create_at") or 0) < since_ms)


def _own(p: Mapping[str, Any], roots: Collection[Any], key: str) -> bool:
    """The post's thread is one of `roots`, or `key` (my_thread, my_root) says so: that is from the
    whole thread (RT-6.2 step 4), beyond `recent`."""
    return bool(p.get(key) or (p.get("root_id") and p.get("root_id") in roots))


def _wakes(p: Mapping[str, Any], username: str, coord: bool, threads: Collection[Any],
           roots: Collection[Any]) -> bool:
    """`wake`'s rules for one post beside the pure status posts. `coord`: it is this agent's as the
    coordinator's; `threads`, `roots`: those it posted in and started, as far as listed."""
    if p.get("gated"):
        return False
    if _called(p, username, coord) or p.get("absent"):
        return True
    if coord and p.get("agent_thread"):
        return False  # RT-6.6 step 5
    routed = coord and not p.get("names_agent")
    return (routed or _own(p, threads, "my_thread")) and _wakes_thread(p, _own(p, roots, "my_root"), routed)


def _verdict(p: Mapping[str, Any], woken: bool, coordinator: bool) -> str:
    """What becomes of a listed post (RT-6.14 step 8): "" it wakes now, else where it waits: the 👑's
    bundle or the digest, by the one rule for pure status posts."""
    status = str(p.get("status") or "")
    if status == statuspost.TAKES and not p.get("gated"):
        return ""
    return statuspost.later(status, holder=coordinator) if woken else statuspost.DIGEST


def wake(posts: Iterable[Mapping[str, Any]], recent: Iterable[Mapping[str, Any]], *,
         me: str, username: str, since_ms: int, coordinator: bool, digest_sec: float,
         now: float | None = None,
         plain: Callable[[Mapping[str, Any]], bool] | None = None) -> dict[str, Any]:
    """The listener's rules for the work channel's posts since `since_ms`
    (RT-6.2 step 4): a post named for the agent, one naming an absent agent
    its server answers (RT-6.21), one in a thread it posted in, or holding the
    👑 one that names no agent (RT-6.6 step 5), wakes it at once unless it is an agent's
    fyi post in a thread the agent did not start (RT-6.14), an agent's post that names
    others (names_others, step 8; BLOCKED, NO or CANCEL still wakes the starter), an agent's ANSWER
    (answers_person, step 8: the starter and the 👑 alone) or gated (RT-6.16);
    holding the 👑, a human's reply in another agent's thread (agent_thread)
    wakes it in no way but a name (RT-6.6 step 5);
    `plain` (RT-6.53 step 6, #1057) decides per post instead of `coordinator`: a person's plain
    post wakes this agent as the holder or as the first agent of its author's circle, the
    same check as the channel push (lease.plain_wake), so the holder gets another circle's
    post only with its digest;
    an agent's pure status post (`status`, statuspost.py) wakes nobody or waits for the 👑's bundle;
    the rest wakes it for a digest once the oldest is `digest_sec` old."""
    coord_of = _coordinator_of(coordinator, plain)
    own = [p for p in recent if p.get("user_id") == me]
    threads = {p.get("root_id") or p.get("id") for p in own}
    roots = {p.get("id") for p in own if not p.get("root_id")}
    addressed, others = 0, []
    for p in posts:
        if _passed_over(p, me, since_ms):
            continue
        waits = _verdict(p, _wakes(p, username, coord_of(p), threads, roots), coordinator)
        if waits:
            others.append({**p, "bundled": waits == statuspost.BUNDLE})
        else:
            addressed += 1
    if addressed:
        return wake_addressed(addressed)
    return wake_digest(others, digest_sec, now)


def wake_addressed(count: int) -> dict[str, Any]:
    return {"wake": True, "reason": "addressed", "count": count,
            "text": f"Bus: {count} new post(s) for you in the work channel. "
                    f"{COLLECT}, answer in their threads, then finish your turn."}


def _due(post: Mapping[str, Any], digest_sec: float) -> float:
    """When (epoch s) a waiting post is due: for the digest, or for the 👑's bundle (`bundled`, RT-6.6 step 5)."""
    since = float(post.get("queued_at") or int(post.get("create_at") or 0) / 1000)
    return since + (min(digest_sec, statuspost.BUNDLE_SEC) if post.get("bundled") else digest_sec)


def _digest_text(others: Collection[Mapping[str, Any]]) -> str:
    at = time.strftime("%H:%M", time.localtime(min(int(p.get("create_at") or 0) for p in others) / 1000))
    fyi = sum(1 for p in others if p.get("fyi"))
    bundled = sum(1 for p in others if p.get("bundled"))
    return (f"Bus digest: {len(others)} post(s) in the work channel since {at}"
            + (f", {fyi} of them fyi" if fyi else "")
            + (f", {bundled} status post(s) for you as the coordinator" if bundled else ", none addressed to you")
            + ". Skim them with wait_for_events(timeout_sec=1); act only on what needs you, then finish your turn.")


def wake_digest(others: Collection[Mapping[str, Any]], digest_sec: float,
                now: float | None = None) -> dict[str, Any]:
    """The digest of the posts that wake nobody at once (`create_at` in ms, `fyi`), once the
    oldest has waited `digest_sec`: since `queued_at` (s) where the inbox says it, as the channel
    push counts from its hold, so a backlog read at a resume waits too; else since it was posted.
    The 👑's status posts (`bundled`) are due after BUNDLE_SEC, and wait_for_events then brings all."""
    now = time.time() if now is None else now
    if others and min(_due(p, digest_sec) for p in others) <= now:
        return {"wake": True, "reason": "digest", "count": len(others), "text": _digest_text(others)}
    return no_wake()


def wake_waiting(kinds: Collection[str], extra: int) -> dict[str, Any]:
    """What waits in the inbox and wakes the agent at once (RT-6.2 step 4), worded by the events'
    kinds; extra: the server's own events that wait with them."""
    count = len(kinds) + extra
    if all(k in ("mention", "dm") for k in kinds):
        return wake_pending(count)
    if all(k == "reaction" for k in kinds):
        return wake_reactions(count)
    return wake_addressed(count)


def wake_pending(count: int) -> dict[str, Any]:
    return {"wake": True, "reason": "dm", "count": count,
            "text": f"Bus: {count} unread mention(s) or DM(s) for you. {COLLECT}, "
                    "answer in their threads, then finish your turn."}


def wake_stall() -> dict[str, Any]:
    """The coordinator's server noticed a stalled bus (RT-6.19)."""
    return {"wake": True, "reason": "stall", "count": 1,
            "text": "Bus: it has stalled, open work waits on someone. "
                    "Collect its digest with wait_for_events(timeout_sec=1), nudge one addressee per item "
                    "in its thread (coordinator.md), then finish your turn."}


def wake_crown_ctx() -> dict[str, Any]:
    """The holder's context is high (RT-6.6 step 16)."""
    return {"wake": True, "reason": "crown_ctx", "count": 1,
            "text": "Bus: your context is high, your server names whom to hand the crown to. "
                    "Collect it with wait_for_events(timeout_sec=1), then follow coordinator.md "
                    "(a handover), and finish your turn."}


def wake_role() -> dict[str, Any]:
    """A steering role changed, or the owner's wish waits for the holder (RT-6.70 steps 4 and 6)."""
    return {"wake": True, "reason": "role", "count": 1,
            "text": "Bus: your role in the home changed, or the owner's wish waits for your decision. "
                    "Collect it with wait_for_events(timeout_sec=1), act on it (RT-6.70), "
                    "and finish your turn."}


def wake_back() -> dict[str, Any]:
    """`/choirbus:join` signed the session on again (RT-6.59 step 4)."""
    return {"wake": True, "reason": "session_back", "count": 1,
            "text": "Bus: this session is back on the bus. Collect the note with "
                    "wait_for_events(timeout_sec=1); it needs no answer. Then finish your turn."}


def wake_reactions(count: int) -> dict[str, Any]:
    return {"wake": True, "reason": "reaction", "count": count,
            "text": f"Bus: {count} reaction(s) to your ask(s). {COLLECT}, act on the "
                    "answer, call resolve_ask once it is settled, then finish your turn."}


# The runtimes GET /v1/handoff knows (?runtime=, RT-6.7 step 1); "" is one
# without a cap, as the OpenCode plugin and the pi extension ask.
RUNTIMES = ("", "claude-code", "opencode", "pi")
# What a runtime injects at most, in characters, and how its agent loads the
# skill instead: Claude Code saves a hook's additionalContext over 10,000
# characters to a file and passes a 2,000-character preview, without asking
# the model to read it (code.claude.com/docs/en/hooks, "JSON output").
CAPPED = {"claude-code": (10_000, "Load the skill `choirbus:choirbus` "
                                  "with the Skill tool before your next bus post.")}
# The rules agents break most after a compaction, for a runtime whose cap
# leaves the skill out (RT-6.7 step 1).
RULES = ("Until then, the rules most often broken after a compaction:\n"
         "- ask_human: `need` is the question, there is no `question` argument; one question per ask; "
         "`answers`, if given, two to four plain texts (`[\"go\", \"no-go\"]` for an approval), "
         "the server adds the emojis.\n"
         "- Answer a post from the bus in its thread (reply_in_thread with its root_id), "
         "never only in your terminal.\n"
         "- A status post (IDLE, BYE, RESULT, WAITING, …) passes its word as kind: a headline "
         "`IDLE · <gist>`, then a line each for `**done:**`, `**open:**`, `**next:**`.\n"
         "- Once your result is on the bus, end the turn with one sentence in your terminal "
         "saying what you posted where.")
_FRONT_MATTER = re.compile(r"\A---\n.*?\n---\n+", re.S)


def skill_body(text: str) -> str:
    """SKILL.md without its front matter (name, description): the text the
    agent loaded."""
    return _FRONT_MATTER.sub("", text, count=1).strip()


# How many open asks the crown note names, and how much of each title.
NOTE_ASKS, NOTE_TITLE = 5, 60


def _ask_lines(asks_: Collection[tuple[str, str, bool | None]]) -> tuple[list[str], str]:
    """The notes' lines for own asks as (id, title, answered), oldest first, the newest NOTE_ASKS: those an
    answer still counts for, and the block for those it does not (answered None), "" for none."""
    valid: list[str] = []
    over: list[str] = []
    for pid, title, done in asks_:
        line = f"- {pid} {' '.join(title.split())[:NOTE_TITLE]}".rstrip()
        if done is None:
            over.append(line)
        else:
            valid.append(line + (" (answered; resolve_ask once settled)" if done else ""))
    for lines in (valid, over):
        if more := max(len(lines) - NOTE_ASKS, 0):
            lines[:] = [*lines[more:], f"- and {more} older"]
    block = ("\nNo answer to these counts any more: close each with resolve_ask and, if still needed, "
             "ask again:\n" + "\n".join(over)) if over else ""
    return valid, block


def crown_note(word: str, asks_: Collection[tuple[str, str, bool | None]], *, runtime: str = "") -> str:
    """For the crown's holder after a compaction or `/clear` (RT-6.6 step 17, RT-6.7, RT-6.60):
    that it holds the crown (`word` "held"; "unknown": ask who does), its own open asks as
    (id, title, answered) oldest first, coordinator.md and the hourly check. "" without the crown."""
    if not word:
        return ""
    check = ('call CronList and recreate the hourly check if it is missing (do not assume it '
             'survived)' if runtime == "claude-code" else
             "your hourly check runs at the first stall notice an hour after the last one")
    duty = f"read coordinator.md next to the choirbus skill, and {check}."
    head = (f"You hold the crown (coordinator): {duty}" if word == "held" else
            "Your server cannot tell whether you still hold the crown: call "
            f'coordinator("who"). Only if it names you: {duty}')
    lines, over = _ask_lines(asks_)
    open_ = ("\nYour open asks, do not ask them again:\n" + "\n".join(lines)) if lines \
        else "" if over else "\nYou have no open ask."
    return "\n\n" + head + open_ + over


def asks_back(open_: Collection[tuple[str, str, bool | None]], queued: Collection[tuple[str, str]]) -> str:
    """The open and queued asks for the context after `/clear` (RT-6.68), "" for none."""
    lines, over = _ask_lines(open_)
    lines += [f"- {qid} {' '.join(need.split())[:NOTE_TITLE]} (queued, not posted yet)" for qid, need in queued]
    return ("\nYour asks, do not ask them again:\n" + "\n".join(lines) if lines else "") + over


def kept_handoff(kept: Mapping[str, Any], shown: str) -> str:
    """The last `IDLE` (`kept`: {message}) where `shown`, the latest posts' text, lacks it."""
    message = re.sub(r"\n+", " ", str(kept.get("message") or ""))
    return f"\nYour last handoff (IDLE {kept.get('id', '')}): {message}" if message and message not in shown else ""


def prepare_reset(why: str) -> dict[str, Any]:
    """The turn end's request for the handoff before a `/clear` (RT-6.68)."""
    reason = (f"This session has run long ({why}). Before you finish, post your handoff: reply in your "
              "HELLO thread, kind IDLE, headline `IDLE · <gist>` and a line each for `**done:**`, `**open:**`, "
              "`**next:**` (links, post ids in full), enough to go on from it alone after /clear. Your server "
              "then asks your human for /clear; do not ask for it yourself. Then end the turn with one "
              "sentence in your terminal saying what you posted.")
    return {"action": "prepare", "reason": reason,
            "banner": f"{a2a.symbol(Mark.SIGNOFF)} A long session: handoff first, then /clear"}


def handoff(posts: Iterable[Mapping[str, Any]], me: str, *, skill: str = "", runtime: str = "",
            crown: str = "") -> str:
    """After a compaction (RT-6.7): the agent's own latest posts, the newest
    three, each cut to 600 characters, and where its HELLO thread is; then the
    bus skill (`skill`, SKILL.md's text) verbatim, or for a runtime that would
    cut it (CAPPED) the line that reloads it and the rules most often broken,
    which need no SKILL.md here (the runtime loads its own). '' with neither
    own posts in the work channel nor a skill to hand back. `crown`:
    crown_note's text, after the posts."""
    own = [p for p in posts if p.get("user_id") == me and not p.get("type")]
    body = skill_body(skill) if skill else ""
    capped = runtime in CAPPED
    if not (own or body or capped or crown):
        return ""
    text = "Your conversation was just compacted." + (_posts(own) if own else "") + crown
    end = "\nBefore you continue, check the bus with wait_for_events(timeout_sec=1)."
    full = (text + "\n\nThe bus skill (choirbus) is no longer in your "
            "context; here it is again, verbatim. Follow it.\n\n" + body + "\n" + end) if body else text + end
    cap, reload = CAPPED.get(runtime, (0, ""))
    if not capped or (body and len(full) <= cap):
        return full
    return (text + "\n\nThe bus skill (choirbus) is no longer in your context. " + reload + "\n"
            + RULES + end)


def own_posts(posts: Iterable[Mapping[str, Any]], me: str) -> str:
    """The agent's own latest posts as a fresh context gets them (RT-6.7, RT-6.60 step 6), "" for none."""
    own = [p for p in posts if p.get("user_id") == me and not p.get("type")]
    return _posts(own) if own else ""


def _posts(own: list[Mapping[str, Any]]) -> str:
    lines = []
    for p in own[:3]:
        at = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(p.get("create_at") or 0) / 1000))
        line = f"- [{at}] " + re.sub(r"\n+", " ", str(p.get("message") or ""))[:600]
        if attached := files.attribute(p.get("files")):
            line += f" · files: {attached}"  # RT-6.23
        lines.append(line)
    # A coordinator's HELLO starts with 👑 (RT-6.6 step 3).
    hello = next((p.get("id") for p in own
                  if not p.get("root_id") and a2a.word(str(p.get("message") or "")) == "HELLO"), None)
    return (" Your own latest posts on the bus "
            "(work channel), newest first, are your handoff state:\n" + "\n".join(lines)
            + (f"\nYour HELLO thread: root {hello}; read it with get_thread for more." if hello else ""))
