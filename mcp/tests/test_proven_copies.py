"""ADR-046 (RT-6.42 step 11, #1689): the bridge proves its copies in the history answer. Beside the bots'
records a host takes a Mattermost post for the copy of a NATS post where the bridge named it so from its own
id map (`copies`), with the sender and the time the host itself holds for that post; the bridge's note lines
(`notes`) are never copies. The prop `<prefix>nats_id` and the text prove nothing.

Against a fake bridge on a real nats-server (the rig of test_natsbus.py, CB_TEST_NATS=1).
"""

from typing import Any

import pytest
from fakes import WORK
from test_natsbus import Rig
from bridge_rig import ALICE, HOME, Bridge, _account, _now, _post, _result, _setup

from choirbus import nats_port
from choirbus.model import Post
from choirbus.nats_port import BridgeWord, NatsPort, stream_ms
from choirbus.natsbus import OpenAsk

COPY = "k" * 26  # a post that carries the prop
OTHER = "m" * 26  # another post
REPLY = "p" * 26  # a person's reply
SHARED_BOT = "b" * 26  # the bridge's shared bot: no agent's bot record names it
SWEPT_BOT = "s" * 26  # an agent's bot whose record is gone
FOREIGN_BOT = "o" * 26  # a bot that is not the bridge's


def _ns(ms: int) -> int:
    """A stream timestamp in nanoseconds that a host holds as `ms` milliseconds."""
    ns = ms * 10 ** 6 + 500_000
    assert stream_ms(ns) == ms
    return ns


def _said(of: str, sender: str, at: int | None) -> dict[str, Any]:
    return {"of": of, "sender": sender} | ({} if at is None else {"at": at})


def _with(rows: list[dict[str, Any]], *, copies: Any = None, notes: Any = None) -> dict[str, Any]:
    """A history answer's result; `copies` None: a bridge that sends no such key."""
    out = _result(rows)
    if copies is not None:
        out["copies"] = copies
    if notes is not None:
        out["notes"] = notes
    return out


def _rows(port: NatsPort, of: str, bot: str, *, copy: str = COPY) -> list[dict[str, Any]]:
    """A bot's post that carries the prop naming `of`, with a person's 👍 on it, and a person's reply to it."""
    base, alice = _now() * 1000, _account("alice-anchor", ALICE, name="alice")
    row = _post(copy, message="the text", bot=True, create_at=base - 3000,
                props={f"{port._s.props_prefix}nats_id": of},
                reactions=[{"user_id": ALICE, "emoji_name": "+1", "create_at": base - 2500,
                            "anchor": "alice-anchor", "account": alice}])
    row["user_id"] = bot
    return [row, _post(REPLY, message="a person's reply", anchor="alice-anchor", account=alice,
                       create_at=base - 1000, root=copy)]


async def _read(rig: Rig, port: NatsPort, result: dict[str, Any]) -> dict[str, Post]:
    async with Bridge(rig, lambda _p: result):
        return {p.id: p for p in await port.channel_posts(WORK)}


def _is_copy(by_id: dict[str, Post], of: str, copy: str = COPY) -> bool:
    """Whether the read took `copy` for the copy of `of`: dropped for its NATS post, the person's reply in
    that post's thread, the person's reaction counted for it. All three or none."""
    took = (copy not in by_id, by_id[REPLY].root_id == of,
            of in by_id and [r.emoji_name for r in by_id[of].reactions] == ["+1"])
    assert len(set(took)) == 1, took
    return took[0]


def _hold(port: NatsPort, seq: int, sender: str, create_at: int) -> str:
    """A post n1:home:<seq> of `sender` in the session's memory, as a NATS post it received."""
    post = Post(id=f"n1:home:{seq}", channel_id=WORK, root_id="", user_id=sender, create_at=create_at,
                message="an agent's post")
    port._posts.setdefault(HOME, type(port._posts.get(HOME, {}))())[seq] = post  # type: ignore[index]
    port._where[seq] = HOME
    return post.id


@pytest.mark.parametrize("case", ["no copies", "empty copies", "another post named"])
async def test_a_foreign_bot_with_a_forged_nats_id_is_never_a_copy(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """RT-6.42 step 11: a bot's post that carries the prop of a post the memory holds is no copy without
    the bridge's word on exactly this post: from a bridge that sends no `copies`, one that names none, and
    one that names another post the copy of that sequence."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        mine = await port.post("an agent's post", channel_id=WORK)
        word = _said(mine.id, rig.names["alice"], _ns(mine.create_at))
        copies = {"no copies": None, "empty copies": {}, "another post named": {OTHER: word}}[case]
        by_id = await _read(rig, port, _with(_rows(port, mine.id, FOREIGN_BOT), copies=copies))
        assert not _is_copy(by_id, mine.id)
        assert by_id[COPY].user_id == FOREIGN_BOT and by_id[REPLY].root_id == COPY
    finally:
        await port.stop()


async def test_a_word_that_names_another_sender_than_the_memory_holds_is_no_copy(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-046: the bridge's word counts only with the sender the host holds for that sequence."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        mine = await port.post("an agent's post", channel_id=WORK)
        word = _said(mine.id, rig.names["bob"], _ns(mine.create_at))
        assert not _is_copy(await _read(rig, port, _with(_rows(port, mine.id, SHARED_BOT), copies={COPY: word})),
                            mine.id)
    finally:
        await port.stop()


async def test_a_word_of_another_channel_or_a_malformed_one_is_dropped_alone(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-046: each entry is read strictly, and one that does not hold is dropped without losing the page."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        mine = await port.post("an agent's post", channel_id=WORK)
        name, at = rig.names["alice"], _ns(mine.create_at)
        good = _said(mine.id, name, at)
        for bad in ({COPY: _said(mine.id.replace("home", "guest"), name, at)}, {COPY: "n1:home:1"},
                    {COPY: good | {"sender": 5}}, {COPY: good | {"sender": "no name"}},
                    {COPY: good | {"at": True}}, {COPY: good | {"at": 1.5}}, {COPY: good | {"at": -1}},
                    {COPY: good | {"at": 2 ** 63}}, {COPY: good | {"at": 10 ** 400}},
                    {COPY: good | {"of": 7}}, {COPY: {}}, {"no post id": good}, [COPY], "x"):
            by_id = await _read(rig, port, _with(_rows(port, mine.id, SHARED_BOT), copies=bad))
            assert not _is_copy(by_id, mine.id), bad
            assert port._bridge_words == {}, bad
        for bad in ({COPY: "n1:guest:1"}, {COPY: 7}, {COPY: {"of": mine.id}}, {"no post id": mine.id}, [COPY], "x"):
            await _read(rig, port, _with(_rows(port, mine.id, SHARED_BOT), copies={}, notes=bad))
            assert port._bridge_words == {}, bad
        # one entry that does not hold loses neither the page nor the entry beside it
        by_id = await _read(rig, port, _with(_rows(port, mine.id, SHARED_BOT),
                                             copies={OTHER: "x", "no post id": good, COPY: good}))
        assert _is_copy(by_id, mine.id) and list(port._bridge_words) == [COPY]
    finally:
        await port.stop()


async def test_a_copy_under_the_bridges_shared_bot_is_the_posts_copy(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1689, RT-6.42 step 11: the copy of the session's own post under the bridge's shared bot, which no
    bot record names. On the bridge's word a person's reply stays in the post's thread and a person's
    reaction counts for it; the same answer without the word leaves the post no copy."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        mine = await port.post("an agent's post", channel_id=WORK)
        rows = _rows(port, mine.id, SHARED_BOT)
        assert not _is_copy(await _read(rig, port, _with(rows, copies={})), mine.id)
        word = _said(mine.id, rig.names["alice"], _ns(mine.create_at))
        assert _is_copy(await _read(rig, port, _with(rows, copies={COPY: word})), mine.id)
    finally:
        await port.stop()


async def test_a_copy_under_a_swept_agents_bot_is_the_posts_copy(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1689: another agent's post the memory holds, copied under a bot no record names any more."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        at = _now() * 1000 - 9000
        of = _hold(port, 5, rig.names["bob"], at)
        rows = _rows(port, of, SWEPT_BOT)
        assert not _is_copy(await _read(rig, port, _with(rows, copies={})), of)
        word = _said(of, rig.names["bob"], _ns(at))
        assert _is_copy(await _read(rig, port, _with(rows, copies={COPY: word})), of)
    finally:
        await port.stop()


async def test_after_a_restart_a_copy_of_the_open_ask_under_the_shared_bot_keeps_its_thread(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 7, ADR-046: the memory lost the ask (a restart). The bridge's word counts for an open ask
    of this session alone, by the session's own name and the second the asks hold: a person's reply to the
    copy stays in the ask's thread. Another sender, and a sequence that is no open ask, prove nothing."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        asked = _now() - 60
        port.ask_source = lambda: [OpenAsk(mm="n1:home:7", kind="approval", human="alice", title="t",
                                           asked=asked)]
        me, at = rig.names["alice"], _ns(asked * 1000 + 321)
        for word, of, kept in ((_said("n1:home:7", me, at), "n1:home:7", True),
                               (_said("n1:home:7", rig.names["bob"], at), "n1:home:7", False),
                               (_said("n1:home:8", me, at), "n1:home:8", False)):
            port._bridge_words.clear()
            port._person_replies.clear()
            by_id = await _read(rig, port, _with(_rows(port, of, SHARED_BOT), copies={COPY: word}))
            assert (by_id[REPLY].root_id == of) is kept, word
            assert (by_id[REPLY].root_id == COPY) is not kept, word
            assert COPY in by_id  # the copy of a post the session does not hold stays to read (RT-6.36 step 4)
    finally:
        await port.stop()


async def test_a_note_line_with_the_asks_nats_id_is_no_copy(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-046: a note line of the bridge carries the ask's `nats_id` under the bridge's bot. It is no copy:
    a reply to it and a reaction on it do not pass onto the ask, also beside the ask's real copy."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        mine = await port.post("an ask", channel_id=WORK)
        word = _said(mine.id, rig.names["alice"], _ns(mine.create_at))
        note = _rows(port, mine.id, SHARED_BOT, copy=OTHER)
        real = _rows(port, mine.id, SHARED_BOT)[0] | {"metadata": {"reactions": []}}
        by_id = await _read(rig, port, _with([real, *note], copies={COPY: word}, notes={OTHER: mine.id}))
        assert COPY not in by_id and OTHER in by_id  # the copy is the post's, the note stays a post of its own
        assert by_id[REPLY].root_id == OTHER and by_id[mine.id].reactions == ()
        assert port.bridge_word(OTHER) == BridgeWord(mine.id, HOME, int(mine.id.rsplit(":", 1)[1]), note=True)
        # a word that names the note a copy as well: the newest word on a post stands, never both
        by_id = await _read(rig, port, _with([real, *note], copies={COPY: word, OTHER: word},
                                             notes={OTHER: mine.id}))
        assert by_id[REPLY].root_id == OTHER and by_id[mine.id].reactions == ()
    finally:
        await port.stop()


@pytest.mark.parametrize("at", ["an older time", "no time", "zero"])
async def test_a_reused_sequence_takes_nothing_from_the_older_copy(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, at: str) -> None:
    """ADR-046: after a reset stream a sequence is used again, and the id map may still name the old copy for
    it, even one of the same sender. The word counts only with the time the host holds for its post, so the
    old 👍 does not count for the new ask; a word without a time proves nothing."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        mine = await port.post("the new ask", channel_id=WORK)
        when = {"an older time": _ns(mine.create_at - 86_400_000), "no time": None, "zero": 0}[at]
        word = _said(mine.id, rig.names["alice"], when)
        assert not _is_copy(await _read(rig, port, _with(_rows(port, mine.id, SHARED_BOT), copies={COPY: word})),
                            mine.id)
    finally:
        await port.stop()


async def test_a_reused_sequence_of_an_open_ask_takes_nothing_from_the_older_copy(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-046: the same for an open ask the memory lost: the word's time must be the ask's second; one
    without a sender or a time proves nothing."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        asked, me = _now() - 60, rig.names["alice"]
        port.ask_source = lambda: [OpenAsk(mm="n1:home:7", kind="approval", human="alice", title="t",
                                           asked=asked)]
        for word in (_said("n1:home:7", me, _ns((asked - 1) * 1000 + 999)), _said("n1:home:7", me, None),
                     _said("n1:home:7", "", _ns(asked * 1000))):
            port._bridge_words.clear()
            by_id = await _read(rig, port, _with(_rows(port, "n1:home:7", SHARED_BOT), copies={COPY: word}))
            assert by_id[REPLY].root_id == COPY and COPY in by_id, word
    finally:
        await port.stop()


OWN_BOT = "w" * 26  # the session's own bot, which the bridge's record names


def _own_bot(port: NatsPort, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    async def record(user_id: str, _home: str, senders: Any) -> bool:
        return user_id == OWN_BOT and name in senders
    monkeypatch.setattr(port, "_agent_bot", record)


@pytest.mark.parametrize("word", ["an older time", "the post's time", "none"])
async def test_a_number_used_again_is_another_post_under_the_agents_own_bot_too(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, word: str) -> None:
    """ADR-046: a copy under the agent's own bot, which the bot's record proves. Where the bridge names a time
    for it that is not the post's, it is the copy of another post of that number: the 👍 on it does not count for
    the new ask. A copy of the post's own time counts, and so does one the bridge says nothing of."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        me = rig.names["alice"]
        _own_bot(port, monkeypatch, me)
        mine = await port.post("the new ask", channel_id=WORK)
        at = {"an older time": mine.create_at - 86_400_000, "the post's time": mine.create_at}.get(word)
        copies = {} if at is None else {COPY: _said(mine.id, me, _ns(at))}
        got = _is_copy(await _read(rig, port, _with(_rows(port, mine.id, OWN_BOT), copies=copies)), mine.id)
        assert got == (word != "an older time")
    finally:
        await port.stop()


@pytest.mark.parametrize("word", ["an older time", "the ask's time"])
async def test_a_number_used_again_is_another_post_for_an_open_ask_under_the_agents_own_bot(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, word: str) -> None:
    """ADR-046: the same for an open ask the memory lost, by the ask's second."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        asked, me = _now() - 60, rig.names["alice"]
        _own_bot(port, monkeypatch, me)
        port.ask_source = lambda: [OpenAsk(mm="n1:home:7", kind="approval", human="alice", title="t",
                                           asked=asked)]
        at = asked * 1000 - (1 if word == "an older time" else 0)
        by_id = await _read(rig, port, _with(_rows(port, "n1:home:7", OWN_BOT),
                                             copies={COPY: _said("n1:home:7", me, _ns(at))}))
        assert by_id[REPLY].root_id == (COPY if word == "an older time" else "n1:home:7")
    finally:
        await port.stop()


DAY_MS = 86_400_000


def _card(port: NatsPort, of: str, made: int) -> Post:
    """A post under the agent's own bot that names `of`, as it comes live from the chat, made at `made`."""
    return Post(id=COPY, channel_id=WORK, user_id=OWN_BOT, create_at=made, message="the text",
                props={f"{port._s.props_prefix}nats_id": of})


@pytest.mark.parametrize("made, copy", [(-DAY_MS, False), (0, False), (2000, True), (3 * DAY_MS, True)],
                         ids=["a day before", "no time", "right after", "days after"])
async def test_a_copy_is_never_older_than_its_original_as_it_comes_live(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, made: int, copy: bool) -> None:
    """ADR-046: a card under the agent's own bot, the number given anew. The card was made before the new ask, so
    it is no copy of it, whatever names its bot; one made after it, however late, is."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        _own_bot(port, monkeypatch, rig.names["alice"])
        mine = await port.post("the new ask", channel_id=WORK)
        card = _card(port, mine.id, mine.create_at + made if made else 0)
        assert await port.mirrored(card) is copy
    finally:
        await port.stop()


@pytest.mark.parametrize("word", [False, True], ids=["by the bot's record", "by the bridge's word too"])
async def test_a_copy_is_never_older_than_its_original_in_the_history(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, word: bool) -> None:
    """ADR-046: the same card in the bridge's history, with a trusted human's 👍 set after the new ask: the 👍
    stays the card's and the person's reply its thread's, by either proof."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        me = rig.names["alice"]
        _own_bot(port, monkeypatch, me)
        mine = await port.post("the new ask", channel_id=WORK)
        rows = _rows(port, mine.id, OWN_BOT)
        rows[0]["create_at"] = rows[0]["update_at"] = mine.create_at - DAY_MS
        copies = {COPY: _said(mine.id, me, _ns(mine.create_at))} if word else {}
        assert not _is_copy(await _read(rig, port, _with(rows, copies=copies)), mine.id)
        rows[0]["create_at"] = 0
        assert not _is_copy(await _read(rig, port, _with(rows, copies=copies)), mine.id)
    finally:
        await port.stop()


async def test_a_copy_made_long_after_its_original_is_its_copy(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-046: the bridge was away for days and copies the post then; the copy counts."""
    port, _inner = await _setup(rig, monkeypatch)
    try:
        me = rig.names["alice"]
        _own_bot(port, monkeypatch, me)
        of = _hold(port, 5, me, _now() * 1000 - 3 * DAY_MS)
        assert _is_copy(await _read(rig, port, _with(_rows(port, of, OWN_BOT), copies={})), of)
    finally:
        await port.stop()


async def test_the_ports_memory_of_the_bridges_words_is_bounded_and_forgets_only_by_its_bound(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-046: a later answer that does not name a post takes no earlier word back; only the bound lets the
    oldest go."""
    port, _inner = await _setup(rig, monkeypatch)
    monkeypatch.setattr(nats_port, "COPY_WORDS_MAX", 3)
    try:
        mine = await port.post("an agent's post", channel_id=WORK)
        word = _said(mine.id, rig.names["alice"], _ns(mine.create_at))
        rows = _rows(port, mine.id, SHARED_BOT)
        assert _is_copy(await _read(rig, port, _with(rows, copies={COPY: word})), mine.id)
        assert _is_copy(await _read(rig, port, _with(rows, copies={})), mine.id)  # nothing taken back
        assert _is_copy(await _read(rig, port, _with(rows)), mine.id)  # nor by an answer without the key
        ids = [c * 26 for c in "abc"]
        await _read(rig, port, _with(rows, copies={ids[0]: word, ids[1]: word}, notes={ids[2]: mine.id}))
        assert list(port._bridge_words) == ids  # the oldest went first
        assert port.bridge_word(COPY) is None and not port._said_copy(HOME, 1, COPY)
        await _read(rig, port, _with(rows, copies={ids[0]: word}))  # named again: the newest
        await _read(rig, port, _with(rows, copies={COPY: word}))
        assert list(port._bridge_words) == [ids[2], ids[0], COPY]
    finally:
        await port.stop()


def test_a_stream_timestamp_reads_as_the_milliseconds_the_host_holds() -> None:
    """ADR-046: `at` is the stream's timestamp in nanoseconds; the host turns it into its own `create_at`
    the way it turned the delivery's timestamp, so the two never differ by a rounding."""
    from choirbus.natsbus import parse_ack

    for ns in (1_700_000_000_123_456_789, 1_700_000_000_123_000_000, 1_766_000_000_999_999_999, 1_000_000):
        ack = parse_ack(f"$JS.ACK.BUS.c.1.5.5.{ns}.0")
        assert ack is not None and stream_ms(ns) == int(ack.time * 1000)
