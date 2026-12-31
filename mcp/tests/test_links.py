"""RT-6.15: post ids as permalinks; links that are not what they show, written out."""

import json
import time
from functools import partial
from pathlib import Path

import pytest

from choirbus import asks, links, server, tasks

PL = "https://mm.example/agents/pl/"
POST_ID = "if61sbeu1b88xf6wjpimzuh8uy"
RLO, ZWSP, CYR_I = chr(0x202E), chr(0x200B), chr(0x456)   # kept out of the source


def send(text):
    return links.send(text, post_url=PL)


def read(text):
    return links.read(text, post_url=PL)


def test_post_ids_become_permalinks_and_read_back_bare():
    """RT-6.15 step 2/3: the one reference that surely belongs to the bus."""
    assert send(f"see {POST_ID}.") == f"see [Post]({PL}{POST_ID})."
    assert read(send(f"see {POST_ID}.")) == f"see {POST_ID}."
    assert links.send(POST_ID, post_url="") == POST_ID


@pytest.mark.parametrize(("text", "sent"), [
    (f"ask {POST_ID}", f"ask [Post]({PL}{POST_ID})"),       # a bus word at the start stays
    (f"RESULT {POST_ID}", f"RESULT [Post]({PL}{POST_ID})"),
    (f"WAITING for approval: merge · ask {POST_ID}",
     f'WAITING for approval: merge · [Input]({PL}{POST_ID} "ask")'),
    (f"see Thread {POST_ID}, reply {POST_ID}", f"see [Thread]({PL}{POST_ID}), [reply]({PL}{POST_ID})"),
    (f"x [{POST_ID}]({PL}{POST_ID})", f"x [Post]({PL}{POST_ID})"),
    (f"x [`{POST_ID}`]({PL}{POST_ID})", f"x [Post]({PL}{POST_ID})"),
    (f"x post [{POST_ID}]({PL}{POST_ID}).", f"x [post]({PL}{POST_ID})."),
    (f"x task {POST_ID}", f"x task [Post]({PL}{POST_ID})"),
    (f"x unmask {POST_ID}", f"x unmask [Post]({PL}{POST_ID})"),
    ("x post [docs](https://h.example/d)", "x post [docs](https://h.example/d)"),
    (f"x `ask {POST_ID}` and\n```\n{POST_ID}\n```", f"x `ask {POST_ID}` and\n```\n{POST_ID}\n```"),
])
def test_post_ids_get_a_short_label_and_read_back_as_ids(text, sent):
    """RT-6.15 step 2/3: a human reads `Post` or the word before the id, not 26
    characters; the id stays in the URL, and an agent reads it back."""
    assert send(text) == sent
    back = read(sent)
    assert "[Post]" not in back and f"{PL}{POST_ID}" not in back
    assert (POST_ID in back) == (POST_ID in text)
    assert read(send(f"x ask {POST_ID}")) == f"x ask {POST_ID}"
    assert read(send(f"x [{POST_ID}]({PL}{POST_ID})")) == f"x {POST_ID}"


def test_a_short_label_elsewhere_is_no_bus_link():
    """RT-6.15 step 3/4: `Post` on another host's URL stays as written; an
    image of a permalink is no reference."""
    other = f"[Post](https://h.example/pl/{POST_ID})"
    assert read(other) == other and send(other) == other
    assert read(f"[ask]({PL}{POST_ID})") == f"ask {POST_ID}"


def test_everything_else_stays_as_written():
    """RT-6.15 step 1: PRs, tickets, files, commits may belong to any repo or tracker
    on the bus; inconspicuous links stay as they come."""
    text = ("PR #57, ABC-123, README.md:3, ae94af5, agent-mac-mattermos-baa85c, "
            f"abcdefghijklmnopqrstuvwxyz, @{POST_ID}, <@{POST_ID}>, {PL}{POST_ID}, "
            "[PR #57](https://github.com/o/r/pull/57), [docs](https://gitlab.example/g/r), "
            "[github.com/o/r](https://www.github.com/o/r), [x](/agents/channels/y), "
            "[README.md](https://gitlab.example/g/r/-/blob/main/README.md), "
            "[gitlab.example](https://gitlab.example), [v0.31.1](https://h.example/tag/v0.31.1), "
            "[mail](mailto:a@b.example), https://de.wikipedia.org/wiki/Bär, "
            f"`see {POST_ID}`\n```\n{POST_ID} [x](https://evil.example)\n```")
    assert send(text) == text
    assert read(text) == text


@pytest.mark.parametrize("link,shown", [
    ("[https://github.com/o/r/pull/1](https://evil.example/x)",
     "https://github.com/o/r/pull/1 (https://evil.example/x)"),
    ("[github.com/o/r](https://evil.example/o/r)", "github.com/o/r (https://evil.example/o/r)"),
    ("[github.com](https://evil.example)", "github.com (https://evil.example)"),
    ("[README.md](https://evil.example/x)", "README.md (https://evil.example/x)"),
    ("[PR #57](https://github.com@evil.example/pull/57)",
     "PR #57 (https://github.com@evil.example/pull/57)"),
    (f"[PR #57](https://g{CYR_I}thub.com/o/r)", "PR #57 (https://xn--gthub-n2e.com/o/r)"),
    (f"[PR #57](https://github.com/o/r/{RLO}x)", "PR #57 (https://github.com/o/r/%E2%80%AEx)"),
    (f"[PR {RLO}#57](https://github.com/o/r)", "PR #57 (https://github.com/o/r)"),
    ("[run](javascript:alert(1)", "run (javascript:alert(1)"),
    ("[run](file:///etc/hosts)", "run (file:///etc/hosts)"),
    (f"[{POST_ID}](https://evil.example/pl/{POST_ID})",
     f"{POST_ID} (https://evil.example/pl/{POST_ID})"),
    ("![x](https://evil.example/x.png?d=1)", "![x](https://evil.example/x.png?d=1)"),
    (f"![x](https://g{CYR_I}thub.com/a.png)", "x (https://xn--gthub-n2e.com/a.png)"),
])
def test_odd_links_are_written_out(link, shown):
    """RT-6.15 step 4: a link that is not what it shows reads as label plus the
    full ASCII URL, for the human (send) and for the agent (read)."""
    assert send(link) == shown
    assert read(link) == shown


def test_odd_bare_urls_show_their_real_host():
    assert send(f"https://g{CYR_I}thub.com/o/r and <https://git{ZWSP}hub.com/x>") == \
        "https://xn--gthub-n2e.com/o/r and <https://github.com/x>"


@pytest.mark.parametrize("link", [
    "[RT-6.6](https://github.com/o/r/blob/main/docs/arc42/06-runtime-view.md#66-coordinator-crown)",
    "[0.65.6](https://github.com/o/r/releases/tag/latest)",
    "[v1.2](https://h.example/changes)",
    "[README.md](https://gitlab.example/g/r/-/blob/main/README.md)",
])
def test_dotted_labels_without_a_top_level_domain_stay_links(link):
    """RT-6.15 step 4: a dotted label names a host only when its last part
    starts with a letter (a top-level domain) or it is an IPv4 address; a
    scenario id or a version is none. `README.md` stays where the link ends in it."""
    assert send(link) == link
    assert read(link) == link


@pytest.mark.parametrize("link,shown", [
    ("[example.com](https://evil.test/)", "example.com (https://evil.test/)"),
    ("[1.2.3.4](https://evil.test/)", "1.2.3.4 (https://evil.test/)"),
    ("[xn--p1ai.xn--p1ai](https://evil.test/)", "xn--p1ai.xn--p1ai (https://evil.test/)"),
])
def test_host_and_address_labels_elsewhere_are_still_written_out(link, shown):
    """RT-6.15 step 4: a host name or an IPv4 address as label, the link going
    elsewhere: written out as before."""
    assert send(link) == shown
    assert read(link) == shown


EVIL = "github.com (https://evil)"


@pytest.mark.parametrize("link,shown", [
    ("[github.com]( https://evil 'title')", EVIL),
    ('[github.com](https://evil   "title"  )', EVIL),
    ("[github.com](https://evil (title))", EVIL),
    ("[github.com](<https://evil/x y>)", "github.com (https://evil/x%20y)"),
    ("[github.com](<https://evil> 'title')", EVIL),
    ("[**github.com**](https://evil)", "**github.com** (https://evil)"),
    ("[*github.com*](https://evil)", "*github.com* (https://evil)"),
    ("[_github.com_](https://evil)", "_github.com_ (https://evil)"),
    ("[~~github.com~~](https://evil)", "~~github.com~~ (https://evil)"),
    ("[**`github.com`**](https://evil)", "**`github.com`** (https://evil)"),
    ("[github.com][1]\n\n[1]: https://evil", f"{EVIL}\n\n[1]: https://evil"),
    ("[github.com][1]\n[1]: https://evil 'title'", f"{EVIL}\n[1]: https://evil 'title'"),
    ("[github.com][]\n[GitHub.com]: <https://evil>", f"{EVIL}\n[GitHub.com]: <https://evil>"),
    ("[github.com]\n[github.com]: https://evil", f"{EVIL}\n[github.com]: https://evil"),
    ("[github.com][Ref  A]\n[ref a]: https://evil", f"{EVIL}\n[ref a]: https://evil"),
])
def test_odd_link_spellings_are_written_out(link, shown):
    """RT-6.15 step 4, #626: titles of all three forms, an angle-bracket
    destination, emphasis in the label and reference links are rewritten like
    an odd inline link, on the bot path, the NATS path (no post_url) and read."""
    assert send(link) == shown
    assert links.send(link, post_url="") == shown
    assert read(link) == shown


@pytest.mark.parametrize("link", [
    "[github.com]( https://github.com/x 'title')",
    '[github.com](https://github.com/x "title")',
    "[github.com](https://github.com/x (title))",
    "[docs](https://evil 'title')",
    "[github.com](<https://github.com/x y>)",
    "[docs](<https://evil/x y>)",
    "[**github.com**](https://github.com/x)",
    "[~~github.com~~](https://www.github.com/x)",
    "[**docs**](https://evil)",
    "[_README.md_](https://github.com/o/r/blob/main/README.md)",
    "[github.com][1]\n[1]: https://github.com/x",
    "[github.com]\n[github.com]: https://github.com/x",
    "[docs][1]\n[1]: https://evil",
    "[github.com][2]\n[1]: https://evil",
    "[github.com] and [x](https://github.com/o) without a definition",
    "`[github.com][1]`\n[1]: https://evil",
    "```\n[github.com][1]\n[1]: https://evil\n```",
    "[github.com][1]\n```\n[1]: https://evil\n```",
    "`[github.com](https://evil 'title')` and `[**github.com**](https://evil)`",
])
def test_inconspicuous_link_spellings_stay_as_written(link):
    """RT-6.15 step 4, #626: the same spellings stay when the link is not odd,
    the label names no host, the reference is undefined or the text is code."""
    assert send(link) == link
    assert links.send(link, post_url="") == link
    assert read(link) == link


def test_a_reference_definition_with_a_foreign_host_is_shown_ascii():
    """RT-6.15 step 4, #626: the definition line stays, its host shown as it goes."""
    assert send(f"[x][1]\n[1]: https://g{CYR_I}thub.com/a") == \
        "x (https://xn--gthub-n2e.com/a)\n[1]: https://xn--gthub-n2e.com/a"


def test_inline_code_in_a_label_does_not_hide_the_link():
    """RT-6.15: a label in backticks is still checked."""
    assert send("[`github.com/o/r`](https://evil.example)") == \
        "`github.com/o/r` (https://evil.example)"


def test_task_rows_read_linked_prs():
    """RT-6.15 + RT-6.14: a PR the agent links is still the task's PR."""
    assert tasks.a2a.pr("RESULT [MR !12](https://gl.example/g/r/-/merge_requests/12)") == 12


TABLE = "| a | b |\n|---|---|\n| 1 | 2 |"


@pytest.mark.parametrize("text,want", [
    (f"Stand:\n{TABLE}", f"Stand:\n\n{TABLE}"),
    (f"Stand:\n\n{TABLE}", f"Stand:\n\n{TABLE}"),
    (TABLE, TABLE),
    (f"```\nx\n{TABLE}\n```", f"```\nx\n{TABLE}\n```"),
    ("a | b\nno table | here", "a | b\nno table | here"),
    (f"one:\n{TABLE}\ntwo:\n{TABLE}", f"one:\n\n{TABLE}\ntwo:\n\n{TABLE}"),
])
def test_a_table_after_text_gets_a_blank_line(text, want):
    # RT-6.15: Mattermost renders a table only after a blank line.
    assert send(text) == want


def test_an_ask_shows_its_headline_and_reads_back_as_ask():
    """RT-6.15 step 2/3, RT-6.11 step 1: `ask <id>` shows the ask's headline
    (one line, cut at 60, brackets escaped so the link holds), `Input` when it
    is unknown; the link title `ask` marks it, so any reader, knowing the
    headline or not, takes it back as `ask <id>`."""
    head = "Merge [PR #61] now?\n" + "x" * 80
    sent = links.send(f"🙋 ask {POST_ID}", post_url=PL, ask_title=lambda pid: head)
    label = "Merge \\[PR #61\\] now? " + "x" * 39 + "…"
    assert sent == f'🙋 [{label}]({PL}{POST_ID} "ask")'
    assert len(links.headline(head)) == links.HEADLINE
    assert read(sent) == f"🙋 ask {POST_ID}"
    assert send(sent) == sent  # a second pass leaves the link alone
    assert send(f"open: ask {POST_ID}") == f'open: [Input]({PL}{POST_ID} "ask")'
    assert read(f"open: [Input]({PL}{POST_ID})") == f"open: [Input]({PL}{POST_ID})"
    # Another host's link titled `ask` is no ask of this bus.
    other = f'[Merge](https://h.example/pl/{POST_ID} "ask")'
    assert read(other) == other






def test_an_id_alone_in_a_code_span_is_linked_like_a_bare_one():
    """RT-6.15 step 2/3: `` `<id>` `` is linked as the bare id is, the word
    before it folded (any case), `Ask` as the ask's headline; other code stays
    as written; reading gives the bare id back (without the backticks)."""
    tick = f"`{POST_ID}`"
    assert send(f"see {tick}") == f"see [Post]({PL}{POST_ID})"
    assert send(tick) == f"[Post]({PL}{POST_ID})"
    assert send(f"x THREAD {tick}") == f"x [THREAD]({PL}{POST_ID})"
    assert send(f"Ask {tick} first") == f"Ask [Post]({PL}{POST_ID}) first"  # the bus word
    sent = links.send(f"open: waits on dembacas Ask {tick}", post_url=PL,
                      ask_title=lambda pid: "Merge PR #136?" if pid == POST_ID else "")
    assert sent == f'open: waits on dembacas [Merge PR #136?]({PL}{POST_ID} "ask")'
    assert send(f"open: ask {tick}") == f'open: [Input]({PL}{POST_ID} "ask")'
    assert read(sent) == f"open: waits on dembacas ask {POST_ID}"
    assert read(send(f"see {tick}")) == f"see {POST_ID}"
    assert read(f"see {tick}") == f"see {tick}"  # what an agent reads stays
    for code in (f"`x {POST_ID}`", f"`ask {POST_ID}`", f"``{POST_ID}``",
                 f"```\nask {tick}\n```", f"`{POST_ID}x`", "`ask`"):
        assert send(code) == code
    other = "a1" * 13
    assert links.asks_in(f"x ask {POST_ID}, Ask `{other}`, ask {POST_ID}, `{'c3' * 13}`",
                         post_url=PL) == [POST_ID, other]










def test_ask_titles_outlive_resolve_capped_at_the_newest():
    """RT-6.15 step 2: headlines stay after resolve_ask, the newest asks.TITLES."""
    bot = "b" * 26
    ids = [f"{i:02d}" + "a" * 24 for i in range(asks.TITLES + 2)]
    for pid in ids:
        asks.add(bot, pid, "dembaca", pid, title=f"q {pid[:2]}")
        asks.resolve(bot, pid)
    got = asks.titles(bot)
    assert list(got) == ids[2:] and got[ids[-1]] == f"q {ids[-1][:2]}"
    assert asks.open_asks(bot) == []


def test_the_card_of_an_open_ask_is_kept_past_the_newest():
    """RT-6.11: however many newer asks there are, open or resolved, the card of an open one is kept;
    once it is resolved it is cut like the others."""
    bot = "c" * 26
    card = {"context": "why", "decision": "what"}
    first, second = "f" * 26, "g" * 26
    asks.add(bot, first, "dembaca", first, card=card, typed={"class": "approach"})
    asks.add(bot, second, "alice", second, card=card)
    later = [f"{i:02d}" + "a" * 24 for i in range(asks.TITLES + 2)]
    for i, pid in enumerate(later):
        asks.add(bot, pid, "bob", pid, card=card)
        if i % 2:
            asks.resolve(bot, pid)
    for pid in (first, second, later[0]):  # later[0]: older than the newest, and still open
        assert asks.card(bot, pid)["context"] == "why"
    assert asks.typed_class(bot, first) == "approach"
    assert asks.card(bot, later[1])["context"] == ""  # resolved, older than the newest
    asks.resolve(bot, first)
    assert asks.card(bot, first)["context"] == "" and asks.card(bot, second)["context"] == "why"

def _past_the_newest(**fields):
    """An open ask with `fields`, then more than asks.TITLES newer ones with them, every second one resolved:
    the bot, the open ask and the newer ids."""
    bot, first = "d" * 26, "f" * 26
    later = [f"{i:02d}" + "a" * 24 for i in range(asks.TITLES + 2)]
    for i, pid in enumerate([first, *later]):
        asks.add(bot, pid, "bob", pid, **fields)
        if i and not i % 2:
            asks.resolve(bot, pid)
    return bot, first, later


def _kept_of(read, bot: str, first: str, later: list[str]) -> None:
    """`read(bot)` holds the open asks' entries, however old, and no resolved one older than the newest."""
    got = read(bot)
    assert first in got and later[0] in got and later[-1] in got
    assert later[1] not in got  # resolved, older than the newest
    assert list(got) == [p for p in [first, *later] if p in got]  # order kept
    asks.resolve(bot, first)
    assert first not in read(bot)


def test_the_title_of_an_open_ask_is_kept_past_the_newest():
    """RT-6.11, RT-6.15 step 2."""
    _kept_of(asks.titles, *_past_the_newest(title="head"))


def test_the_answers_of_an_open_ask_are_kept_past_the_newest():
    """RT-6.11."""
    bot, first, later = _past_the_newest(answers=["A", "B"])
    _kept_of(lambda b: {p: v for p in [first, *later] if (v := asks.answers_of(b, p))}, bot, first, later)


def test_the_kind_of_an_open_ask_is_kept_past_the_newest():
    """RT-6.11, RT-6.43."""
    _kept_of(asks.kinds, *_past_the_newest(kind="question"))


def test_the_question_of_an_open_ask_is_kept_past_the_newest():
    """RT-6.11, RT-6.25."""
    _kept_of(asks.questions, *_past_the_newest(question="alice"))


def test_the_chosen_answer_of_an_open_ask_is_kept_past_the_newest():
    """RT-6.11, RT-6.43."""
    bot, first = "d" * 26, "f" * 26
    later = [f"{i:02d}" + "a" * 24 for i in range(asks.TITLES + 2)]
    for i, pid in enumerate([first, *later]):
        asks.add(bot, pid, "bob", pid)
        assert asks.answered(bot, pid, chosen="B")
        if i and not i % 2:
            asks.resolve(bot, pid)
    _kept_of(asks.chosen_answers, bot, first, later)


def test_an_old_open_question_is_no_approval():
    """RT-6.11, RT-6.25: an open question older than the newest asks keeps its kind, so it is not counted as an ask
    for an approval."""
    bot, first, _ = _past_the_newest(kind="question")
    assert not asks.approval_open(bot, first) and not asks.approval_or_gone(bot, first)


def test_the_record_of_an_old_open_ask_carries_its_card_unchanged():
    """RT-6.43 step 5: what `records` sends for an open ask is the same after more than the newest asks."""
    bot, first = "d" * 26, "f" * 26
    asks.add(bot, first, "bob", first, title="head", kind="question", answers=["A", "B"],
             card={"context": "why", "recommendation": "A", "decision": "what", "where": "here"},
             typed={"class": "approach"})

    def record():
        return next(r for r in asks.records(bot) if r[0] == first)

    before = record()
    assert before[3] == "head" and before[6]["context"] == "why" and before[6]["answers"] == ["A", "B"]
    for i in range(asks.TITLES + 2):
        asks.add(bot, f"{i:02d}" + "a" * 24, "bob", title="newer", card={"context": "other"})
    assert record() == before



# The vectors the MCP server and the bridge share (#627, `tests/vectors/links.json`): `out` is
# what `links.send(in, post_url="")` gives; the bridge's linkguard package holds to the same.
LINK_VECTORS = json.loads((Path(__file__).parents[2] / "tests" / "vectors" / "links.json").read_text())


@pytest.mark.parametrize("case", LINK_VECTORS, ids=[c["why"] for c in LINK_VECTORS])
def test_the_shared_link_vectors_hold_for_the_mcp_guard(case):
    """RT-6.15 step 4, #627: the same texts the bridge's link guard is tested with
    (the NATS path: no post URL); a change to either side that moves one fails both."""
    assert links.send(case["in"], post_url="") == case["out"]


HOSTILE = ["[a](", "[x](<", "`", "```", "[a][", "<http", "[", "](<", "](", "![", "[\\", "[\\]", "[\\](",
           "[a](b \"", "[a](b '", "[a](b (", "[a](b ", "[a]: ", "[a]:<", "[a]: b \"", "[a]\n[a]: b\n[a][",
           "http://", "www.", "<", "[a]", "[a][b", "``` ", "`a ", "`\n", "[a](<b>", "\n```\n[a](", "ask ",
           "[\\\\](<a> \"t\")", "[\\](<a>)"]


def _best_of_three(run):
    """The shortest of three passes and what the last one returned: a pause of the runner
    is no slowness of the code."""
    times = []
    for _ in range(3):
        start = time.perf_counter()
        out = run()
        times.append(time.perf_counter() - start)
    return min(times), out


@pytest.mark.parametrize("k", [1, 1066])
@pytest.mark.parametrize("definition", ["[r{0}]: https://a.example/{0}", "[r0]: https://h{0}.a.example/"],
                         ids=["labels", "urls of one label"])
def test_send_stays_fast_with_many_badges_and_definitions(definition, k):
    """RT-6.15 step 4, #1562: the definitions are read once, however many badges name
    them."""
    badge = "[![a.example][i]][r0] "
    text = "".join(definition.format(i) + "\n" for i in range(k)) + "\n" + badge * (65536 // len(badge))
    for guard in (links.send, links.read):
        took, _ = _best_of_three(partial(guard, text[:65536], post_url=""))
        assert took < 1, guard.__name__


@pytest.mark.parametrize("pattern", HOSTILE)
def test_send_stays_fast_on_long_hostile_input(pattern):
    """RT-6.15 step 4, #627: the guard reads every agent text, and a bus message may be
    64 KiB; a text built to make a pattern backtrack from every `[` or backtick takes
    linear time, as the bridge's guard does (`TestStaysFastOnLongHostileInput`)."""
    text = (pattern * (65536 // len(pattern) + 1))[:65536]
    for guard in (links.send, links.read):
        took, _ = _best_of_three(partial(guard, text, post_url=""))
        assert took < 1, (guard.__name__, pattern)
    assert links.send("x\n|\n" + " " * 65000 + "x", post_url="")  # a table rule that never ends
    short = pattern * (40 // len(pattern) + 1)
    assert links.send(short, post_url="") == short  # none of these is an odd link


def test_reference_usages_cannot_amplify_the_output():
    """RT-6.15 step 4, #627: a 30 000-character definition used by thousands of `[github.com]`
    gains at most REF_GROWTH_MAX characters, then the usages say `(link removed)`."""
    url = "https://evil.example/" + "x" * 30000
    text = "[github.com] " * 2500 + "\n\n[github.com]: " + url
    took, out = _best_of_three(lambda: links.send(text, post_url=""))
    assert took < 1
    assert len(out) <= len(text) + links.REF_GROWTH_MAX + 15 * 2500
    assert out.count(url) == 1  # only the definition line: one written out would pass the bound
    assert out.count("github.com (link removed)") == 2500
    mid = "https://evil.example/" + "x" * 6000
    out = links.send("[github.com] " * 2500 + "\n\n[github.com]: " + mid, post_url="")
    assert out.startswith(f"github.com ({mid}) github.com ({mid}) github.com (link removed) ")
    assert out.count(mid) == 3  # two usages and the definition line


SLOW_ONCE = {
    "tildes": "~" * 65535 + "`",
    "tildes-in-an-item": "- " + "~" * 65533 + "`",
    "indented-blocks": "- a\n" + "\n      b\n\n  c\n" * 5000,
    "indented-fences": "- a\n" + "      ```\n" * 6000,
    "item-fences": "- a\n" + "  ```\n  ```\n" * 5000,
    "parentheses": "[a](" + "(" * 65531,
    "titles": "[a](x \"" * 8192,
    "nested-links": "[a](x" * 10922 + ")" * 10922,
    "nested-host-links": "[github.com](https://github.com/" * 1985 + ")" * 1985,
    "nested-images": "![a](x[" * 8192 + ")" * 8192,
    "blank-lines-after-links": "[a](" * 8000 + "\n" * 32000,
    "blank-lines-after-images": "![a](" * 8000 + "\n" * 24000,
    "spaces-after-links": "[a](" * 8000 + " " * 32000,
    "quote-lines-after-links": "[a](x" * 6000 + "\n>" * 16000,
    "title-after-links": "[a](" * 8000 + ' "' + "x" * 32000,
    "shared-title-end": "[a](x (" * 4000 + ")" + " " * 30000,
    "backslashes": "[a](b)" + "\\" * 60000,
    "nested-spaced-links": "[a](x " * 9000 + ")" * 9000,
    "gaps-after-labels": "[a]" + " \n> " * 16000 + "[r]\n\n[r]: https://a.example/",
    "open-emphasis": "*a " + "`b` " * 16000,
    "ats": "@" * 65536,
    "ats-and-a-name": "@" * 65529 + "channel",
}


@pytest.mark.parametrize("text", SLOW_ONCE.values(), ids=SLOW_ONCE.keys())
def test_texts_that_once_took_seconds_are_guarded_at_once(text):
    """RT-6.15 step 4, #1562: shapes that are no short pattern repeated (a long run
    before a backtick, one list item with very many fences or indented blocks, a long
    run of @), at the size of a bus message."""
    def guard():
        server._unbroadcast(links.send(text, post_url=""))
        server._mentions(text, server._AT_NAME)

    took, _ = _best_of_three(guard)
    assert took < 1


def test_a_destination_is_judged_once_however_many_usage_texts_stand_over_it(monkeypatch):
    """RT-6.15 step 4: one long definition and many distinct usage texts: the destination is
    judged once per reference pass, each usage checks its label only."""
    judged = []

    class Counted(links._Dest):
        def __init__(self, url):
            judged.append(url)
            super().__init__(url)

    monkeypatch.setattr(links, "_Dest", Counted)
    url = "https://example.com/" + "x" * 32000
    text = "".join(f"[t{i}][r] " for i in range(3000)) + "\n\n[r]: " + url
    assert links.send(text, post_url="") == text
    assert judged == [url]
