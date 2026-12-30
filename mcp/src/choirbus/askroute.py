"""Where an agent's ask goes (RT-6.25 in docs/arc42/06-runtime-view.md; ADR-005, as amended by #1867).

Two classes of ask. A *question* is content: approach A or B, what first, who
does X. An *approval* is an action with effect. ask_human takes the class the
agent declares (`kind`, default approval) and makes it an approval whenever
its decision, answers or need's questions name an action with effect (FLOOR,
the one list of them; all of need without a decision, `decided`): the floor
decides, never the agent, and unclear stays approval.

No mode since 0.134.0 (#1867): the home's organisation pattern decides. With a
coordinator, a question of an agent that does not hold its home's crown goes to
the home's 👑 first (`coordinator`); approvals, `only_human` questions and the
👑's own asks go to the human. Without one (pattern `ad-hoc`, RT-6.62, or no 👑
reachable) every ask goes to the human at once. Routing is not authority: the
👑's answer is from_agent, never from_trusted_human, so it approves nothing
(ADR-001). The old setting (`CB_ASK_ROUTE`, the signed mode record) is read no
more; older hosts still read the record themselves. A trusted human's `ask-mode …`
post still goes to no agent's model: the 👑's server answers it once that there is
no ask mode any more (observe).

A question to the 👑 that neither it nor a trusted human answered within
CB_ASK_ROUTE_WAIT_MIN minutes (default 15) is asked of the human by the asking
agent's server, once (tick, from the reminders' heartbeat and under their lock,
remind.tick). The post itself is the server's (fallback): it builds an ask card.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from . import a2a, askclass, asks, askwords, lease, owners, stats
from . import config
from .model import Mark, Post

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

QUESTION, APPROVAL = "question", "approval"
CROWN = a2a.symbol(Mark.CROWN)
NO_CROWN = f"no {CROWN} reachable in your home: asked the human at once"
KINDS = (QUESTION, APPROVAL)
WAIT_ENV = "CB_ASK_ROUTE_WAIT_MIN"
WAIT_MIN = 15
# The server's own event when it asked the human instead of the 👑 (step 6).
KIND = "ask_route"
# The server's own fyi when it posted a queued ask (RT-6.11 step 2).
POSTED = "ask_posted"

# --- the floor: actions with effect (step 1) -------------------------------------------
# The plural nouns "tags" and "pushes" name things, not actions, and do not lift; every
# other form does. One list, tested in test_ask_route.py and test_ask_words.py. A hit makes an ask an approval whatever
# the agent declared; a word that only looks like one leans to approval too.
# External writes: a forge or tracker changed, or a message sent outside the bus.
# "the open PRs" or "write tests for the PR" name none.
_FORGE_VERBS = (r"(?:(?:re)?open(?:s|ed|ing)?\s+(?:a|an|the|new|up|it)\b|creat\w*"
                r"|fil(?:e|ed|ing)\b|rais\w*|submit\w*|clos(?:e|es|ed|ing)\b|comment\w*"
                r"|post(?:s|ed|ing)?\b|edit\w*|updat\w*|label\w*)")
_FORGE = (r"(?:issues?|PRs?|pull[ -]requests?|merge[ -]requests?|MRs?|tickets?|jira|github"
          r"|gitlab)")
_SEND_VERBS = (r"(?:send\w*|sent|post(?:s|ed|ing)?|writ\w*|repl(?:y|ies|ied)|notif\w*"
               r"|e-?mail\w*|messag\w*)")
_OUTSIDE = (r"(?:slack|teams|e-?mails?|mails?|customers?|upstream|external\w*"
            r"|mailing[ -]lists?)")
# The German verbs (#1379), in the forms an agent asks with: the infinitive, the first and third person,
# the passive. Not the second person ("mergst du"), the person's own act, nor a participle that tells a
# state ("ist gemergt") or stands before its noun.
_GAP = r"(?:[^.?!\n]|\.(?=\d))"  # within a sentence; the dot of a version ends none
_END = r"(?=\s*(?:[.,;:!?)\n]|(?:und|and|oder)\b|$))"  # a split verb's second part ends its clause ("rolle … aus")
_TRUNK = r"(?:main|master|dev)"
_HASH = r"(?=[a-f]*\d)[0-9a-f]{4,40}"
# What is stopped; "stop here" and "when does the timer stop" name none.
_SERVICE = (r"(?:services?|bridges?|servers?|containers?|pods?|deployments?|stacks?|clusters?|databases?|daemons?"
            r"|process(?:es)?|instances?|workers?|runners?|brokers?|prox(?:y|ies)|consoles?)\b")
_SERVICE_DE = (r"\b\w*(?:dienste?s?|brücken?|datenbank(?:en)?|prozess(?:es?)?|instanz(?:en)?|konsolen?"
               r"|services?|bridges?|servers?|containers?|pods?|deployments?|stacks?|clusters?|daemons?|workers?|runners?|brokers?"
               r"|prox(?:y|ies|ys))\b")
# "Soll der Dienst nach einer Stunde stoppen?" asks what it does by itself, not for the act.
_ITSELF_DE = r"(?<!\bder )(?<!\bsoll die )(?<!\bsollte die )"
_MODIFIERS = (r"(?:(?:the|this|that|our|all|both)\s+)?(?:(?!(?:when|if|at|after|before|as|once|until|for|on|in|with|and|or|to|by"
              r"|from|here|now|\w+ing)\b)[\w./-]+\s+){0,2}?")


def _passive(participles: str) -> str:
    return (rf"|\b(?:wird|werden|werde|würden?)\b{_GAP}{{0,60}}\b(?:{participles})\b"
            rf"|\b(?:{participles})\b[^.?!,;:\n]{{0,40}}\b(?:wird|werden|würden?)\b")


FLOOR: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("merge", re.compile(r"\bmerg(?:e|es|ed|ing)\b", re.I)),
    ("deploy", re.compile(r"\b(?:deploy\w*|roll(?:s|ed|ing)?[ -]?out|ausroll\w*)\b", re.I)),
    ("release", re.compile(r"\b(?:releas(?:e|es|ed|ing)|tag(?:ged|ging)?|publish\w*"
                           r"|veröffentlich\w*)\b", re.I)),
    ("install", re.compile(r"\b(?:(?:un|re)?install\w*|installier\w*)\b", re.I)),
    ("delete", re.compile(r"\b(?:delet\w*|remov\w*|destroy\w*|wip(?:e|es|ed|ing)\b|purg\w*"
                          r"|lösch\w*|entfern\w*)|\brm\s+-", re.I)),
    ("push", re.compile(r"\bpush(?:ed|ing)?\b", re.I)),
    ("external write", re.compile(rf"\b{_FORGE_VERBS}[^.?!\n]{{0,40}}?\b{_FORGE}\b", re.I)),
    ("external write", re.compile(rf"\b{_SEND_VERBS}\b[^.?!\n]{{0,40}}?\b{_OUTSIDE}\b", re.I)),
    ("spending", re.compile(r"\b(?:spen[dt]\w*|pa(?:y|ys|ying|id|yment\w*)\b|purchas\w*"
                            r"|buy\w*|bought|subscri\w*|invoic\w*|bezahl\w*|kauf\w*)"
                            r"|[$€£]\s?\d|\d\s?(?:[€$£]|(?:EUR|USD|CHF)\b)", re.I)),
    # --- since #1379. Behind the older words: these name an action only where those name none.
    ("merge", re.compile(
        r"\b(?:merg(?:en|t)|squash(?:e[ns]|ing|t)?)\b" + _passive("gemerge?t")
        + rf"|\b(?:branch\w*|zweig\w*|PRs?|pull[ -]requests?|{_TRUNK})\b{_GAP}{{0,60}}\bzusammen(?:(?:zu)?führen|geführt)\b"
        rf"|\b(?:into|in|nach|auf)\s+`?{_TRUNK}`?\s+(?:übernehmen|übernommen|bringen|gebracht)\b"
        rf"|\b(?:land|bring)(?:s|ing)?\b{_GAP}{{0,60}}\b(?:into|to|on)\s+`?{_TRUNK}\b", re.I)),
    ("deploy", re.compile(
        r"\b(?:einspielen|einzuspielen|auszurollen"
        r"|(?<!in )(?<!of )sync(?:s|ed|ing|e|en|t)?|synchronisieren?|in betrieb (?:zu )?nehmen"
        r"|(?:terraform|tofu)\s+(?:apply|destroy)|kubectl\s+(?:apply|create|set|patch|scale|rollout|replace|edit|drain)"
        r"|helm\s+(?:upgrade|install|rollback))\b" + _passive("ausgerollt|eingespielt|synchronisiert|in betrieb genommen")
        + rf"|\brol(?:le|len|lt)\b{_GAP}{{0,60}}\baus\b{_END}|\bspiel(?:e|en|t)\b{_GAP}{{0,60}}\bein\b{_END}"
        rf"|\bterraform\b{_GAP}{{0,60}}\banwenden\b"
        rf"|\b(?:put|go|goes|going|bring|ship)\b{_GAP}{{0,40}}(?:\blive\b(?!\s+\w)|\blive (?:on|in|at|now|today|tonight)\b"
        r"|\bto (?:the )?production\b)", re.I)),
    ("release", re.compile(r"\b(?:tagg(?:en|e|t)|frei(?:zu)?geben)\b" + _passive("getaggt|freigegeben")
                           + rf"|\bgebe\b{_GAP}{{0,60}}\bfrei\b{_END}", re.I)),
    ("plugin", re.compile(r"\b(?:deinstallier\w*"
                          r"|(?:updat(?:e|ing)|upgrad(?:e|ing)|aktualisieren?)\b[^.?!\n]{0,20}\bplugins?"
                          r"(?![ -](?:docs?|documentation|doku\w*|pages?|readme|tests?|code|seiten?|texte?)\b))\b", re.I)),
    ("delete", re.compile(_passive("gelöscht|geleert|abgeräumt")[1:]
                          + rf"|\b(?:abräumen|abzuräumen)\b|\bleeren\b{_END}|\bräume\b{_GAP}{{0,60}}\bab\b{_END}"
                          r"|\b(?:drop(?:s|ping)?|truncat(?:e|ing))\b[^.?!\n]{0,30}"
                          r"\b(?:tables?|databases?|schemas?|volumes?|buckets?|branch(?:es)?|data)\b", re.I)),
    ("push", re.compile(r"\b(?:push(?:en|e|t)|hoch(?:zu)?schieben)\b" + _passive("gepusht|hochgeschoben"), re.I)),
    ("external write", re.compile(
        rf"\b{_FORGE}\b[^.?!\n]{{0,40}}?\b(?:an(?:zu)?legen|erstellen|eröffnen|öffnen|schließen|kommentieren"
        r"|aktualisieren|einreichen)\b"
        rf"|\b(?:erstelle|eröffne|öffne|schließe|kommentiere|aktualisiere|lege)\b[^.?!\n]{{0,40}}?\b{_FORGE}\b"
        # "in das Issue schreiben", but "die Tests für den PR schreiben" is work here
        rf"|\b(?:in|an|unter)\s+(?:\w+\s+)?{_FORGE}\b[^.?!\n]{{0,20}}?\bschreiben\b"
        rf"|\bschreibe\b[^.?!\n]{{0,40}}?\b(?:in|an|unter)\s+(?:\w+\s+)?{_FORGE}\b"
        r"|\b(?:slack|teams|e-?mails?|mails?|kund(?:e|en|in|innen)|upstream)\b[^.?!\n]{0,40}?"
        r"\b(?:(?:ver|zu)?schicken|(?:ver)?senden|schreiben|antworten)\b"
        r"|\badd(?:s|ed|ing)?\b[^.?!\n]{0,60}?\b(?:to|on) (?:[^\s.?!]+ ){0,4}?(?:issues?|PRs?|pull[ -]requests?|tickets?)\b", re.I)),
    ("spending", re.compile(r"\b(?:(?:nach)?bestellen?|buchen?|abonnieren?)\b", re.I)),
    # The verb, not the noun ("after a restart", "nach einem Neustart").
    ("restart", re.compile(r"(?<!\ba )(?<!\bthe )(?<!\bafter )(?<!\beach )(?<!\bevery )(?<!\bno )(?<!\bon )\brestart(?:ing)?\b"
                           r"|\b(?:be|is|are|gets?) restarted\b|\brestarts (?:the|it|all)\b|\bneu\s?(?:zu)?starten\b"
                           rf"|\bstarte\b{_GAP}{{0,60}}\bneu\b{_END}" + _passive("neu ?gestartet")
                           + r"|\bgo\b[^.?!\n]{0,20}\b(?:restart|neustart)\b", re.I)),
    # A revert is a new commit on the branch, a cherry-pick brings one into it, a rollback deploys the older version.
    ("push", re.compile(
        rf"\brevert(?:ing)?\s+{_MODIFIERS}(?:commits?\b(?!\s+messages?)|PRs?\b|pull[ -]requests?\b|#\d+|{_HASH}\b)"
        rf"|\b(?:commits?|PRs?|{_HASH})\b[^.?!\n]{{0,40}}?\b(?:zurück(?:zu)?nehmen|revertieren|reverten|rückgängig (?:zu )?machen)\b", re.I)),
    ("merge", re.compile(r"(?<!\bthe )(?<!\ba )(?<!\bthis )(?<!\bder )(?<!\bein )\bcherry[ -]?pick(?:ing|en?)?"
                         rf"(?=\s+`?(?:the|this|that|these|those|both|it|den|die|das|diesen?|#\d|PRs?\b|commits?\b|{_HASH})\b)"
                         r"|\bcherry[ -]?picken\b", re.I)),
    ("deploy", re.compile(
        r"\broll(?:ing)?\s+back\b(?!\s+(?:by itself|automatically|on (?:error|failure)|when|if)\b)|\brollback\s+(?:to|the|auf)\b"
        rf"|\broll\b{_GAP}{{0,40}}\bback\s+to\b|\bzurück(?:zu)?rollen\b|\brolle\b{_GAP}{{0,60}}\bzurück\b{_END}"
        + _passive("zurückgerollt"), re.I)),
    ("stop", re.compile(
        r"(?<!how to )(?<!when I )(?<!when we )(?<!when you )(?<!if I )(?<!if we )(?<!if you )"
        rf"\b(?:stop(?:ping)?|shut(?:ting)?\s+down|tak(?:e|ing)\s+down|kill(?:ing)?)\s+{_MODIFIERS}{_SERVICE}"
        rf"|\b(?:take|shut|bring)\s+{_MODIFIERS}{_SERVICE}\s+down\b"
        rf"|\b(?:docker(?:\s+compose)?|systemctl)\s+(?:stop|down|kill)\b"
        rf"|{_ITSELF_DE}{_SERVICE_DE}[^.?!\n]{{0,40}}?\b(?:stoppen|an(?:zu)?halten|(?:he)?runter(?:zu)?fahren|ab(?:zu)?schalten)\b"
        rf"|{_SERVICE_DE}[^.?!\n]{{0,40}}?\b(?:gestoppt|angehalten|(?:he)?runtergefahren|abgeschaltet)\s+w(?:ird|erden)\b"
        rf"|\bstoppe\b[^.?!\n]{{0,40}}?{_SERVICE_DE}", re.I)),
    # "file <a long description> as an issue": the words stand far apart
    ("external write", re.compile(r"(?<!\bthe )(?<!\ba )(?<!\bthis )\bfile\s[^.?!\n]{0,200}?\bas\s+(?:an?\s+)?(?:\w+\s+)?"
                                  rf"{_FORGE}\b", re.I)),
)


def named(*texts: str) -> askclass.Named:
    """Every action with effect the texts name (FLOOR), each with the word that does: those a word asks
    for before those it only holds the name of (askwords), each in the list's order."""
    hits = [h for name, rx in FLOOR if (h := askwords.find(name, rx, *texts))]
    return tuple(sorted(hits, key=lambda h: not h.asked))


def floor(*texts: str) -> str | None:
    """The first action with effect the texts name (`named`), None for none."""
    return next((h.name for h in named(*texts)), None)


def delete_asked(*texts: str) -> str:
    """The words with which the texts ask for a delete, '' for none (#1379)."""
    return next((said for name, rx in FLOOR if name == "delete" and (said := askwords.phrase(name, rx, *texts))), "")


# A question of nothing but these asks for a go to what stands beside it ("Go ahead as described?").
_GO_WORDS = frozenset(
    "go ahead ok okay yes as described proposed recommended above below so wie vorgeschlagen beschrieben empfohlen oben"
    " unten machen wir es das ist in ordnung einverstanden all right fine with you shall should can may i we do it this"
    " that proceed continue start please now ja weiter weitermachen loslegen starten soll sollen ich darf kann bitte"
    " jetzt für dich passt".split())


def bare_go(*texts: str) -> bool:
    """Whether the texts ask for a go and say not for what (#1379)."""
    return all(w in _GO_WORDS for w in re.findall(r"\w+", " ".join(texts).lower()))


def decided(need: str, decision: str, answers: list[str],
            asked: str = "", described: tuple[str, ...] = ()) -> tuple[str, ...]:
    """What the floor reads (step 1, RT-6.11): what a human's answer picks and
    reacts to. The decision, the answers and `asked`, the need's questions
    (server._asked: its sentences ending in ?, without code, quotes and URLs);
    all of need without a decision, when it is the question itself. Its other
    sentences beside a decision are the situation, like context: they may tell
    what is merged, released or installed. Behind a bare go-ahead (`bare_go`: "Go ahead
    as described?"), also one beside a need that asks nothing, what is described is what the answer releases: the need's other
    sentences and `described`, the context and the recommendation, count too (#1379)."""
    picks = " ".join(answers)
    texts = (decision, asked, picks) if decision.strip() else (need, picks)
    question = asked if decision.strip() else asked or need
    return (*texts, need, *described) if bare_go(decision, question) else texts


def classify(declared: str, *texts: str) -> tuple[str, str | None]:
    """The ask's class and, when the server overrode a declared question, the
    action that did (step 1). A kind other than the two is an approval."""
    kind = (declared or APPROVAL).strip().lower()
    if kind not in KINDS:
        return APPROVAL, None
    if kind == QUESTION and (named := floor(*texts)):
        return APPROVAL, named
    return kind, None

# --- whom a question goes to (step 2) ----------------------------------------------------


def wait_sec() -> int:
    """How long a question waits for the 👑 before the human is asked
    (CB_ASK_ROUTE_WAIT_MIN, default 15 min, at least 1)."""
    raw = config.env(WAIT_ENV).strip()
    return (max(1, int(raw)) if raw.isdigit() else WAIT_MIN) * 60


# RT-6.62 step 6: the route note while the home has no coordinator.
NO_COORDINATOR = "this home has no coordinator (pattern ad-hoc, RT-6.62): asked the human at once"


# --- an `ask-mode …` post (step 8, #1867) -------------------------------------------------

_COMMAND = re.compile(r"`?ask-mode\s+(direct|coordinator)`?[.!]?", re.I)
# The 👑's one answer in the thread of a trusted human's `ask-mode …` post (#1867).
GONE = (f"There is no ask mode any more (since 0.134.0): with a coordinator the agents here ask "
        f"the {CROWN} their questions first, without one the person. Approvals always go to a "
        "person, never to an agent. This post changes nothing.")


def command(message: str) -> str | None:
    """The mode a post's first line names: `ask-mode coordinator` or `ask-mode direct`,
    any case, in backticks too; None for anything else."""
    first = (message or "").strip().split("\n", 1)[0].strip()
    m = _COMMAND.fullmatch(first)
    return m[1].lower() if m else None


async def _by_trusted_human(client: ChatPort, post: Post, home: str) -> bool:
    """A top-level post in the home by a trusted human (by the account, as for
    from_trusted_human, RT-6.8), never a webhook's or an agent's."""
    if (post.channel_id != home or post.root_id or post.type or post.from_webhook
            or post.delete_at or not post.user_id):
        return False
    if post.user_id not in await client.trusted_humans():
        return False
    return post.user_id not in await client.agents({post.user_id})


async def observe(client: ChatPort, post: Post, uid: str) -> bool:
    """A post the inbox sees, live or in its backfill: True when it is a trusted
    human's `ask-mode …` post in the home, which goes to no agent's model; the 👑's
    server answers it once in its thread (GONE) and nothing is kept or switched.
    Anyone else's is a post like any other, and so is every one while `ad-hoc` counts
    (no 👑 to answer it: it reaches the agents as a person's post). Fails open: False
    on any error."""
    if command(post.message) is None:
        return False
    try:
        if await no_crown() or not await _by_trusted_human(client, post, await lease.home_id(client)):
            return False
        if lease.crown_held(uid):  # the crown of this home only (ADR-002, #258)
            posts = (await client.thread(post.id)).posts
            if not any(p.kind == a2a.ASK_MODE for p in posts):  # another holder, a restart
                text = lease.with_crown(GONE, uid, here=await lease.crown_here(client, uid, root_id=post.id))
                stats.record("post", chars=len(text), w="other")  # RT-6.9: the server's own
                await client.post(text, root_id=post.id, props=a2a.props(kind=a2a.ASK_MODE))
        return True
    except Exception as exc:  # noqa: BLE001 — fail open
        log.info("ask mode post %s not read: %s", post.id or None, exc)
        return False


async def no_crown() -> bool:
    """Whether the home's pattern `ad-hoc` counts here (pattern.no_crown): then no 👑 to ask."""
    from . import pattern  # here: pattern imports follow, which imports lease

    return await asyncio.to_thread(pattern.no_crown)


async def _peer_holder(client: ChatPort, holder: str) -> bool:
    """The 👑 is a peer of this session (ADR-001, owners.peer). A bot that is
    not found, not readable or not bound is none."""
    try:
        bot = (await client.bots_named({holder})).get(holder.lower())
        return bot is not None and await owners.peer(client, bot.id)
    except Exception as exc:  # noqa: BLE001 — unsure: no peer
        log.info("ask route: %s not shown to be a peer: %s", holder, exc)
        return False


async def coordinator(client: ChatPort, username: str) -> tuple[str, str]:
    """The home's 👑 to ask a question (RT-6.25 step 3), as coordinator("who") finds
    it, and why not: a live 👑 among the agents of the home that is a peer of
    this session. ('', note) for none, for a home without a coordinator (pattern
    `ad-hoc`, RT-6.62 step 6), for the asking agent itself, for a 👑
    that is no peer (foreign, unbound, not readable, owner split off: a
    question never goes to one) or when the roster cannot be read (step 5:
    the human)."""
    if await no_crown():
        return "", NO_COORDINATOR
    try:
        holder = await lease.coordinator_of(client, await client.work_channel_id())
    except Exception as exc:  # noqa: BLE001 — unsure: the human
        log.info("ask route: no roster: %s", exc)
        return "", NO_CROWN
    if not holder or holder.lower() == username.lower():
        return "", NO_CROWN
    if not await _peer_holder(client, holder):
        log.info("ask route: the home's crown holder %s is no peer: the human", holder)
        return "", f"the home's {CROWN} {holder} is not a peer of this session: asked the human at once"
    return holder, ""


# --- no answer in time (step 6) --------------------------------------------------------

# Set by server.py: ask the human instead (the ask card is the server's), close
# the question, tell the agent; returns the new ask's id.
fallback: Callable[[ChatPort, str, str, str], Awaitable[str]] | None = None


class _NotRead(LookupError):
    """The question's thread was read without the question: not read, never settled (`_answered`)."""


async def _answered(client: ChatPort, uid: str, pid: str, coord: str) -> bool:
    """A reply in the question's thread after it by the 👑 or a trusted human (never a system reply, such as
    "No coordinator in this home", RT-6.62), or a yes/no reaction by either; or the question deleted. A read
    without the question raises (`_NotRead`): `tick` tries it again, neither settled nor passed on. The 👑 counts only
    while it is a peer of this session (ADR-001): a crown that moved to a
    foreign agent since the question closes nothing."""
    posts = (await client.thread(pid)).posts
    ask = next((p for p in posts if p.id == pid), None)
    if ask is None:  # not read (a failed read through the bridge, Thread.has_root): settles nothing
        raise _NotRead(f"the question {pid} is not among its thread's posts")
    if ask.delete_at:
        return True
    reactions = await client.reactions(pid)
    trusted = await client.trusted_humans()
    names = await client.usernames(({p.user_id for p in posts} | {r.user_id for r in reactions})
                                   - {"", uid})

    crown = bool(coord) and await _peer_holder(client, coord)

    def by(user: str) -> bool:
        return user in trusted or (crown and names.get(user, "").lower() == coord.lower())

    if any(asks.is_answer(r.emoji_name) and by(r.user_id) for r in reactions):
        return True
    return any(_reply_by(p, ask, by) for p in posts)


def _reply_by(p: Post, ask: Post, by: Callable[[str], bool]) -> bool:
    """`_answered`'s reply: a post after the question in its thread, not deleted, no system reply, by whom `by`
    counts."""
    return p.id != ask.id and p.create_at > ask.create_at and not p.delete_at and not a2a.system(p) and by(p.user_id)


async def tick(client: ChatPort, uid: str, now: float | None = None) -> float | None:
    """The questions to the 👑 whose wait is over: settled ones are marked,
    the others asked of the human (fallback). Seconds until the next is due,
    None for none. Never raises: a failed one is tried at the next tick."""
    now = now or time.time()
    wait, nxt = wait_sec(), None
    questions = asks.questions_open(uid)
    for pid, at, coord, human in questions:
        due = at + wait
        if due > now:
            nxt = due - now if nxt is None else min(nxt, due - now)
            continue
        try:
            if await _answered(client, uid, pid, coord):
                asks.question_settled(uid, pid)
                continue
            if fallback is None or asks.open_to(uid, human):
                continue  # one ask at a time: after the open one is settled
            await fallback(client, pid, human, coord)
        except Exception as exc:  # noqa: BLE001 — the next tick tries again
            log.info("question %s not passed on: %s", pid, exc)
    return nxt
