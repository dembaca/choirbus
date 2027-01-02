"""RT-6.9 overhead counters in the MCP server: counting, summary, the STATS part on NATS."""

import inspect
import json
import os
import subprocess
import sys
import time

import pytest

from choirbus import identity, overhead, server, stats

UID = "u" * 26


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.delenv("CB_MM_STATS_CHANNEL", raising=False)
    monkeypatch.setattr(stats, "_uid", UID)  # the counters' key: the session's name (identity.settle sets it)
    monkeypatch.setattr(stats, "_unpublished", [])
    monkeypatch.setattr(stats, "final_nats", None)
    monkeypatch.setattr(stats, "_final", None)
    monkeypatch.setattr(stats, "nats_publish", None)
    return tmp_path


def test_default_channel_and_off(monkeypatch, state):
    assert stats.channel() == "agents-stats"
    monkeypatch.setenv("CB_MM_STATS_CHANNEL", "off")
    stats.record("turn")
    assert stats.channel() == "" and stats.summary("0.21.0") is None


def test_tool_results_and_posts_are_counted():
    text = server._out("list_recent", [{"id": "p1", "message": "hi"}])
    stats.record("post", chars=42)
    stats.record("wake", reason="digest")
    s = stats.summary("0.21.0", overhead.Fixed(2000, 3000, 22000))
    assert s["tools"] == {"list_recent": [1, len(text)]}
    assert s["posts"] == [1, 42] and s["wakes"] == {"digest": 1}
    assert "message" not in json.dumps(s)  # counts only, no content


# The bound for the per-turn text, measured at 0.99.0 in the worst
# configuration a session can have: the channel push with trusted humans plus a
# NATS home (13,250 characters: 3,431 instructions and 9,819 tool docs).
# Without them the text is 12,434. It is a ratchet on the measured text, not an
# outside limit: an addition raises it consciously, with its reason here.
# 0.103.0: 13,281 before, 13,302 after the CB_ rename (#169): the new names in
# the instructions (+6) and the tool docs (+15) are longer by their prefix.
# #207: + 62 for the instructions' line that a trusted human's reply in an
# agent's thread is that agent's, not the crown's (RT-6.6 step 5).
# RT-6.34: + 100 for the instructions' line that a 'Bus warning' about a copied login key is the
# human's and no task (13,478 measured with push, trusted humans and a NATS home).
# + 100 (#474's outbox): the attach tool's description teaches the plain-name-in-the-outbox
# flow (13,534 measured with push, trusted humans and a NATS home).
# + 50 (#539, ADR-007 amendment 2 point 3): the coordinator tool's `to` argument and its rule
# (13,627 measured with push, trusted humans and a NATS home).
# + 50 (RT-6.48, the host's side of the served settings): bus_info's docstring names its
# `settings` field (13,677 measured with #539's line beside it).
# + 50 (#511, RT-6.34 step 9): bus_info's doc names its `login` field and that its link and code
# are never posted (13,722 measured with push, trusted humans and a NATS home, with RT-6.48's line).
# #542: stats_report is removed (the owner's answer of 2026-12-04, the console's stats page
# replaces it): its name, docstring and argument leave the tool docs; the bound stays.
# + 50 (RT-6.50 step 8): bus_info's docstring names its `closed_homes` field and that its why is
# data (13,795 measured with push, trusted humans and a NATS home).
# + 100 (#650, RT-6.13 step 8): the instructions' clause that a refusal by auto mode is asked about,
# never worked around (13,887 measured with push, trusted humans and a NATS home).
# + 250 (RT-6.54, ADR-030 part D): the instructions' clause that an event marked followed is a task by
# the human's signed follow, never an approval (80); wait_for_events names followed and followed_by,
# bus_info its `follow` field (14,124 measured with push, trusted humans and a NATS home).
# + 450 (RT-6.11 step 1, ADR-021, #1108): ask_human's `ask_class`, `action`, `object` and `scope` and
# their docstring paragraph (14,363 measured, with push, trusted humans and a NATS home).
STATIC_BOUND = 16_460  # + 280: the coordinator tool's "reviewer" and "decline" with `agent`, `state` and `why`, the events role and role_wish in the instructions and wait_for_events (RT-6.70 steps 4 and 6, #1643; 16,446 measured); + 240: answers_ask_of in the instructions and wait_for_events: an answer under a gone agent's ask approves nothing (RT-6.62, #807 review; 16,113 measured); + 120: the instructions say an ad-hoc home has no crown and an open_call is taken with ACK (RT-6.62, #807; 15,871 measured); + 100: the instructions say a person's dm is task_only: a task at most, never an approval, answered with reply_in_thread (RT-6.67, #1756; 15,760 measured); + 180: the instructions and the wait_for_events text say what `stale` is and that it is no task and no approval (RT-6.65 step 8, #1645; 15,595 measured, shortened from 15,884); + 120: the instructions say a post that names agents wakes only them (RT-6.14 step 8, #1698); + 190: the instructions name `request_ok` and `held_back` (RT-6.63, #1495; 15,409 measured); `home/channels` of `home_access` fits it (RT-6.10 step 8, #1423; 15,229 measured); + 50: get_file's doc names the PDF's two forms and the Office files (RT-6.23 step 5, #1345; 15,222 measured with #1304 and #1348); + 60: reply_in_thread's doc names `mirror_refused` (RT-6.42 step 13, #1304; 15,159 measured with #1348); + 50: `home_access` in the wait_for_events text (RT-6.10 step 8, #1348, 15,111 measured); + 90: an unsigned answer: not again where the bridge's link already stands in the thread (RT-6.11 step 11, #1265, 15,061 measured); + 30: `crown_ctx` in the skill and the wait_for_events text (RT-6.6 step 16, 0.131.0, 14,979 measured); + 100: `@crown-<home>` in the instructions and the skill (RT-6.6 step 5, 0.131.0, 14,899 measured); + 100: the instructions say /choirbus:join rotate and choirbus-login.sh are the human's (RT-6.34 step 10, #1222 review); + 100: wait_for_events names agent_joined and its fields (RT-6.6 step 15, #1214 review);
# + 50: with #1218 the instructions say a post naming an agent is its (RT-6.6 step 5; 14,707 measured)


def static_text_in(env_overrides: dict[str, str]) -> int:
    """The per-turn text of a fresh interpreter with exactly this environment.

    The instructions and the tool list are built at import (`server._fixed`),
    so a host's configuration can only be measured in a process of its own:
    reading the test's own `MM_*` would make the number depend on whoever runs
    the suite (issue #104).
    """
    code = ("from choirbus import server\n"
            "f = server._fixed()\n"
            "assert len(server._instructions()) == f.instructions, \\\n"
            "    'the served instructions are not what _instructions builds'\n"
            "print(f.instructions + f.tools)\n")
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
    env.update(env_overrides)
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                         check=True, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return int(out.stdout.strip().splitlines()[-1])


def test_the_static_text_holds_in_every_configuration():
    """RT-6.9: the text every turn carries, under the bound, whatever the
    session's configuration adds — the channel push, the permission relay's
    trusted humans, a NATS home (#104: each was measured on its own, and the
    combination was 350 over the old 12,900)."""
    # CB_CHANNEL_PUSH=0 without push: unset, channel.enabled() reads the parent
    # command line, and a suite started from a channel session would measure
    # push where it means base (#104 review).
    configs = {
        "base": {"CB_CHANNEL_PUSH": "0"},
        "channel push": {"CB_CHANNEL_PUSH": "1"},
        "push, trusted humans": {"CB_CHANNEL_PUSH": "1", "CB_TRUSTED_HUMANS": "alice,bob"},
        "a NATS home": {"CB_CHANNEL_PUSH": "0", "CB_NATS_URL": "wss://bus.example.org"},
        # the instructions grow by CB_NATS_URL since #1326: the largest text is the one with it
        "push, trusted humans, a NATS home": {
            "CB_CHANNEL_PUSH": "1", "CB_TRUSTED_HUMANS": "alice,bob", "CB_NATS_URL": "wss://bus.example.org"},
    }
    measured = {label: static_text_in(env) for label, env in configs.items()}
    for label, static in measured.items():
        assert static < STATIC_BOUND, f"{label}: {static} >= {STATIC_BOUND}"
    # The combination is the one the bound is set by: it must be there, be the
    # largest, and keep its place. Removing it from the list above is a KeyError
    # here, not a quietly smaller maximum.
    worst = measured["push, trusted humans, a NATS home"]
    assert worst == max(measured.values()), measured
    assert worst >= 12_900, measured  # − 100: no bot registers (#831, B2b-4); − 160: bus_info's text lists what it returns (#900)


def test_static_is_per_turn_text_and_the_skill_its_own_field():
    """RT-6.9 step 2: `static` is what every turn carries, the instructions
    and the tool docs; the skill is in the context only once loaded, so it
    is a field of its own (`skill`), and `tok.skill` says whether it was."""
    stats.record("turn")
    f = server._fixed()
    s = stats.summary("0.53.0", f)
    # `_fixed` counts the served instructions (`mcp.instructions`) and the tool
    # docs; that they are what `_instructions()` builds is asserted in a fresh
    # interpreter by test_the_static_text_holds_in_every_configuration, since a
    # running suite may have changed MM_* since this module was imported (#104).
    assert s["static"] == f.instructions + f.tools
    # + get_file (RT-6.23), channel names (RT-6.22); + ask_human's kind, advice, ask_mode (RT-6.25)
    # + coordinator's scope (RT-6.14 step 9); + mandated on events, the instructions (RT-6.26)
    # + ask_human's alternatives and `choice` on reactions (RT-6.11)
    # + answers as a list of texts and `chosen` on reactions (RT-6.11, 0.71.15)
    # + the hint on wait_for_events and the instructions' line on asks (RT-6.11, 0.71.30), only_human (RT-6.25, 0.71.32), props (RT-6.16, 0.71.34), no `question` argument (RT-6.11, 0.73.0), the prefix in the instructions (RT-6.16, 0.74.0), which fields the floor reads (RT-6.25 step 1, 0.86.1), for_crown on events and in the instructions (RT-6.6 step 5, 0.88.0), answer in the thread in the instructions (RT-6.2 step 2, 0.89.0), the attach tool, `files` on post_message and reply_in_thread and their line in the instructions (RT-6.33, 0.90.0), one terminal sentence once the result is on the bus (RT-6.2 step 2, 0.94.0), the host's login-approval ask is not the agent's (RT-6.34)
    # + attach's doc (RT-6.33): served on every turn since 0.90.0 but counted
    # only from the #98 fix, which also made the count independent of the
    # interpreter.
    assert s["skill"] == f.skill > 11_000 and s["static"] < STATIC_BOUND


def test_the_tool_text_is_the_same_on_every_python():
    """RT-6.9: an agent is served each tool's `__doc__`, and STATS counts the
    same text. The compiler dedents docstrings only from Python 3.13 on, so
    registration runs `inspect.cleandoc` (server.tool): without it 3.11 and 3.12
    carry ~500 characters more than the budget in the test above assumes, and
    the same session's overhead would depend on the interpreter (#98)."""
    for fn in server._tools():
        doc = fn.__doc__ or ""
        assert doc, f"{fn.__name__} has no docstring"
        assert doc == inspect.cleandoc(doc), f"{fn.__name__} keeps its source indentation"


def test_rt_6_9_end_says_where_the_last_part_went_and_posts_nothing(monkeypatch, state, caplog):
    """RT-6.9 step 2 (#542): the exit handler's end() posts nothing: the last part went on NATS
    or is lost, which it logs; the counter file and its lock go either way."""
    import logging
    stats.record("turn")
    monkeypatch.setattr(stats, "final_nats", "published")
    assert stats.end(stats.final("0.110.0")) == "last part on NATS"
    assert not (state / "choirbus" / f"stats-{UID}.jsonl").exists()  # does not pile up
    for answer in (None, "kept"):
        stats.record("turn")
        monkeypatch.setattr(stats, "final_nats", answer)
        with caplog.at_level(logging.INFO):
            assert stats.end(stats.final("0.110.0")) == f"last part not on NATS ({answer or 'not tried'}): lost"
        assert "the last part is lost" in caplog.text
        assert not stats._path().exists()
    assert stats.end(None) == "nothing counted"
    monkeypatch.setenv("CB_MM_STATS_CHANNEL", "off")
    assert stats.end(None) == "off"


def test_rt_6_9_with_a_bot_the_exit_posts_no_stats_line(monkeypatch, state):
    """RT-6.9 step 2 (#542): the exit handler of a session with a Mattermost bot posts no STATS
    line to any channel (it posted the last part to the stats channel before)."""
    from fakes import FakeChat

    from choirbus import ownpost
    chat = FakeChat(channel="agents-stats")
    chat.shutdown_sync = lambda: "no session"  # type: ignore[attr-defined]
    monkeypatch.setattr(ownpost, "bye_sync", lambda client, uid: "no announcement")
    for name, value in (("_client", chat), ("_exit_handled", False), ("_loop", None),
                        ("_hook_api", None), ("_confirmed", None)):
        monkeypatch.setattr(server, name, value)
    for answer in (None, "published"):
        monkeypatch.setattr(server, "_exit_handled", False)
        monkeypatch.setattr(stats, "final_nats", answer)
        stats.record("turn")
        server._cleanup_on_exit()
        assert not stats._path().exists()
    assert not [s for s in chat.sent_sync if s["message"].startswith("STATS ")]


def _write_events(*events):
    f = stats._path()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("".join(json.dumps(e) + "\n" for e in events))


def test_turns_run_from_the_prompt_to_the_stop_that_lets_go():
    """RT-6.9: a start with no end after it (interrupted) gets no duration; the
    bus's turns are told apart by the hook; forced rounds do not end a turn."""
    _write_events(
        {"k": "turn", "t": 1000, "by": "human"}, {"k": "block", "t": 1100, "kind": "drain"},
        {"k": "turn_end", "t": 1300},                       # one turn, 300 s, rounds inside
        {"k": "turn", "t": 2000, "by": "bus"}, {"k": "turn_end", "t": 2060},
        {"k": "turn", "t": 3000, "by": "human"},            # interrupted: no end
        {"k": "turn", "t": 4000, "by": "human"}, {"k": "turn_end", "t": 4010},
        {"k": "turn_end", "t": 5000},                       # an end without a start
    )
    s = stats.summary("0.36.0")
    assert s["turns"] == 4 and s["turns_timed"] == 3
    assert (s["turn_sec"], s["turn_max_sec"]) == (370, 300)
    assert (s["bus_turns"], s["bus_turns_timed"], s["bus_turn_sec"], s["bus_turn_max_sec"]) == (1, 1, 60, 60)


def test_a_runtime_without_turn_hooks_sends_no_turn_data():
    """RT-6.9: absent, never zero, so a harness cannot look idle by lacking hooks."""
    stats.record("post", chars=3)
    s = stats.summary("0.36.0")
    assert "turn_sec" not in s and "turns_timed" not in s
    assert s["asks"] == 0 and s["asks_open"] == 0 and s["ask_wait_sec"] == 0


def test_asks_are_counted_with_their_waits_and_what_stays_open():
    """RT-6.9: asks posted, answered (first answer only), wait sum and max, and
    the asks still open at the end with their ages."""
    now = int(time.time())
    _write_events(
        {"k": "ask", "t": now - 5000, "id": "q1"}, {"k": "ask", "t": now - 4000, "id": "q2"},
        {"k": "ask", "t": now - 900, "id": "q3"},
        {"k": "answer", "t": now - 4500, "id": "q1", "wait": 500},
        {"k": "answer", "t": now - 4400, "id": "q1", "wait": 600},   # a second one: not counted
        {"k": "answer", "t": now - 3000, "id": "q2", "wait": 1000},
    )
    s = stats.summary("0.36.0")
    assert (s["asks"], s["asks_answered"], s["ask_wait_sec"], s["ask_wait_max_sec"]) == (3, 2, 1500, 1000)
    assert s["asks_open"] == 1 and s["ask_open_sec"] == s["ask_open_max_sec"]
    assert 895 <= s["ask_open_max_sec"] <= 905
    assert "q1" not in json.dumps(s)  # counts and seconds only


def test_the_answered_asks_fall_into_wait_buckets_each_once():
    """RT-6.9 step 1: `ask_waits` counts the answered asks per wait bucket (under 1 min, 1-5 min,
    5-15 min, 15-60 min, 1-4 h, over 4 h; the lower edge belongs to the higher bucket); an ask
    answered twice counts once, an ask without an answer is in none."""
    now = int(time.time())
    waits = {"a": 0, "b": 59, "c": 60, "d": 299, "e": 300, "f": 899, "g": 900, "h": 3599, "i": 3600,
             "j": 14399, "k": 14400, "l": 99999}
    _write_events(
        *({"k": "ask", "t": now - 200000, "id": q} for q in [*waits, "open"]),
        *({"k": "answer", "t": now - 100000, "id": q, "wait": w} for q, w in waits.items()),
        {"k": "answer", "t": now - 90000, "id": "a", "wait": 99999},   # a second answer: not counted
    )
    s = stats.summary("0.120.0")
    assert s["ask_waits"] == [2, 2, 2, 2, 2, 2] and sum(s["ask_waits"]) == s["asks_answered"] == 12
    assert s["asks_open"] == 1


def test_the_wait_buckets_are_a_line_key_of_six_numbers():
    base = {"v": "0.120.0", "sid": "3f9a1c2b7d4e", "rt": "claude-code", "kind": "session"}
    ok = json.dumps(base | {"ask_waits": [1, 0, 2, 0, 0, 3]}).encode()
    assert stats.decode_line(ok)["ask_waits"] == [1, 0, 2, 0, 0, 3]
    for bad in ([1, 2], [1] * 7, [1, 0, 0, 0, 0, -1], [1, 0, 0, 0, 0, 1.5], [True] * 6, 5, {"a": 1}):
        with pytest.raises(stats.LineError):
            stats.decode_line(json.dumps(base | {"ask_waits": bad}).encode())


def test_the_asks_summary_adds_the_wait_buckets_of_the_lines_that_carry_them():
    """RT-6.43 step 8: lines before the buckets give None (n/a), never zeros; a mix sums only
    those that carry them and says how many answered asks those hold (`waits_of`)."""
    old = {"min": 60, "asks": 3, "asks_answered": 2, "ask_wait_sec": 10, "ask_wait_max_sec": 9,
           "asks_open": 1, "ask_open_sec": 5, "ask_open_max_sec": 5}
    new = old | {"ask_waits": [1, 0, 1, 0, 0, 0]}
    assert stats.asks_summary([old])["waits"] is None
    mixed = stats.asks_summary([old, new, new])
    assert mixed["waits"] == [2, 0, 2, 0, 0, 0] and mixed["waits_of"] == 4 and mixed["answered"] == 6


@pytest.mark.parametrize("client,label", [
    ("claude-code", "claude-code"), ("Claude-Code", "claude-code"), ("cursor-vscode", "cursor"),
    ("opencode", "opencode"), ("codex-mcp-client", "codex"), ("codex", "codex"),
    ("pi", "pi"), ("pi-coding-agent", "pi"), ("pixel", "pixel"),
    ("  Some Client  ", "some client"), ("x" * 50, "x" * 32),
])
def test_the_harness_is_named_after_the_mcp_client(client, label, monkeypatch):
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CB_VIBE_PID", raising=False)
    assert stats.harness(client) == label


def test_without_a_client_name_the_environment_decides(monkeypatch):
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CB_VIBE_PID", raising=False)
    assert stats.harness("") == "other"
    monkeypatch.setenv("CLAUDECODE", "1")
    assert stats.harness("") == "claude-code"


def test_a_vibe_process_names_the_harness_vibe(monkeypatch):
    """#1906: Vibe's MCP client introduces itself as "mcp" or, from 3.2.10,
    "mistral-vibe". "mistral-vibe" answers vibe by its name alone (no other
    client uses it); "mcp" or no name only when the process this server serves
    names it (CB_VIBE_PID, #532), before the environment decides. A client
    that gives its own name keeps it."""
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CB_VIBE_PID", raising=False)
    assert stats.harness("mcp") == "mcp"
    assert stats.harness("mistral-vibe") == "vibe"
    assert stats.harness("Mistral-Vibe") == "vibe"
    assert stats.harness("") == "other"
    monkeypatch.setenv("CB_VIBE_PID", "4242")
    assert stats.harness("mcp") == "vibe"
    assert stats.harness("mistral-vibe") == "vibe"
    assert stats.harness("") == "vibe"
    assert stats.harness("pixel") == "pixel"
    assert stats.harness("  Some Client  ") == "some client"
    monkeypatch.setenv("CLAUDECODE", "1")
    assert stats.harness("") == "vibe"


@pytest.mark.asyncio
async def test_the_initialize_handshake_names_the_harness(monkeypatch):
    """RT-6.9: the middleware reads clientInfo.name; the summary says `rt`."""
    from types import SimpleNamespace
    monkeypatch.setattr(stats, "_client_name", "")
    monkeypatch.setattr(server, "_client_named", False)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    seen = []

    async def next_(ctx):
        seen.append(ctx.method)
        return {}

    await server._note_client(SimpleNamespace(method="tools/list", params={}), next_)
    await server._note_client(SimpleNamespace(
        method="initialize", params={"clientInfo": {"name": "cursor-vscode", "version": "1"}}), next_)
    assert seen == ["tools/list", "initialize"]
    stats.record("turn")
    assert stats.summary("0.36.0")["rt"] == "cursor"
    assert server._note_client in server.mcp._lowlevel_server.middleware


# --- RT-6.9 step 2: a day's parts; step 1: saved waiting, the crown ----------

def _events():
    return [json.loads(line) for line in stats._path().read_text().splitlines()]


def _append(*events):
    with stats._path().open("a") as fh:
        fh.write("".join(json.dumps(e) + "\n" for e in events))


def test_a_day_part_carries_what_is_still_open():
    """RT-6.9 step 2: a part counts what ended in it; a turn still running and
    an ask still open go into the next part with its record and count there,
    once, with their full durations."""
    now = int(time.time())
    day = now - stats.PART_SEC - 100
    _write_events(
        {"k": "turn", "t": day, "by": "human"}, {"k": "turn_end", "t": day + 60},
        {"k": "ask", "t": day + 100, "id": "q1"},
        {"k": "turn", "t": day + 200, "by": "human"}, {"k": "turn_end", "t": day + 260},
        {"k": "turn", "t": now - 50, "by": "human"},           # still running at the cut
        {"k": "transcript", "t": day, "path": "/nowhere/t.jsonl"},
    )
    assert stats.due(now) < 0
    one = stats.cut("0.91.0", now=now)
    assert (one["part"], "final" in one, len(one["sid"])) == (1, False, 12)
    int(one["sid"], 16)                                         # random hex, no id of the bus
    assert (one["turns"], one["turns_timed"], one["turn_sec"]) == (2, 2, 120)
    assert (one["asks"], one["asks_open"], one["min"]) == (0, 0, round((stats.PART_SEC + 100) / 60))
    kept = _events()
    assert kept[0] == {"k": "part", "t": now, "sid": one["sid"], "n": 2, "hooks": 1}
    assert {"k": "ask", "t": day + 100, "id": "q1", "busy": 1} in kept   # a human turn came after it
    assert {"k": "turn", "t": now - 50, "by": "human"} in kept
    assert {"k": "transcript", "t": day, "path": "/nowhere/t.jsonl"} in kept
    assert stats.due(now) == stats.PART_SEC
    stats.record("turn_end")
    stats.record("answer", id="q1", wait=stats.PART_SEC, at=now + 5)
    two = stats.summary("0.91.0")
    assert (two["sid"], two["part"], two["final"]) == (one["sid"], 2, True)
    assert (two["turns"], two["turns_timed"]) == (1, 1) and 50 <= two["turn_sec"] <= 60
    assert (two["asks"], two["asks_answered"], two["ask_wait_sec"]) == (1, 1, stats.PART_SEC)
    assert two["asks_idle"] == 0                                # the human was back before the cut


def test_saved_waiting_counts_answers_while_the_terminal_was_idle():
    """RT-6.9 step 1: an ask answered on the bus with no human prompt since the
    ask saved the time until the human's next prompt; an answer no prompt
    followed by the end is open, a lower bound; a prompt between ask and
    answer means the human was at the terminal: nothing saved."""
    now = int(time.time())
    _write_events(
        {"k": "turn", "t": now - 9000, "by": "human"},
        {"k": "ask", "t": now - 8900, "id": "q1"},
        {"k": "turn", "t": now - 8000, "by": "bus"},            # the answer's push: not the human
        {"k": "answer", "t": now - 7990, "id": "q1", "wait": 900, "at": now - 8000},
        {"k": "turn", "t": now - 7400, "by": "human"},          # back after 600 s
        {"k": "ask", "t": now - 7000, "id": "q2"},
        {"k": "turn", "t": now - 6500, "by": "human"},          # at the terminal meanwhile
        {"k": "answer", "t": now - 6000, "id": "q2", "wait": 1000, "at": now - 6000},
        {"k": "ask", "t": now - 5000, "id": "q3"},
        {"k": "answer", "t": now - 1000, "id": "q3", "wait": 4000},   # no `at`: when counted
    )
    s = stats.summary("0.91.0")
    assert (s["asks_answered"], s["asks_idle"]) == (3, 2)
    assert (s["saved_n"], s["saved_sec"], s["saved_max_sec"]) == (1, 600, 600)
    assert s["saved_open_n"] == 1 and 995 <= s["saved_open_sec"] <= 1005
    assert "q1" not in json.dumps(s)


def test_an_answer_waiting_for_the_human_counts_in_the_part_they_come_back():
    """RT-6.9 step 2: an idle answer no human prompt followed by the cut is
    carried, not counted open, and saves its time in the part the human is back."""
    now = int(time.time())
    day = now - stats.PART_SEC - 100
    _write_events({"k": "turn", "t": day, "by": "human"}, {"k": "turn_end", "t": day + 10},
                  {"k": "ask", "t": day + 20, "id": "q1"},
                  {"k": "answer", "t": now - 300, "id": "q1", "wait": 1000, "at": now - 300})
    one = stats.cut("0.91.0", now=now)
    assert (one["asks_answered"], one["asks_idle"], one["saved_n"], one["saved_open_n"]) == (1, 1, 0, 0)
    assert {"k": "saving", "t": now - 300, "at": now - 300} in _events()
    _append({"k": "turn", "t": now + 900, "by": "human"})
    two = stats.summary("0.91.0")
    assert (two["asks_answered"], two["asks_idle"], two["saved_n"], two["saved_sec"]) == (0, 0, 1, 1200)
    assert two["saved_open_n"] == 0


def test_an_ask_posted_while_the_terminal_was_busy_saves_nothing():
    """RT-6.9 step 1: the human was at the terminal when the ask was posted (`busy`), so the answer
    saved nothing — an answered idle ask would count a wait nobody waited (the `_not_idle` rule)."""
    now = int(time.time())
    _write_events(
        {"k": "ask", "t": now - 900, "id": "q1", "busy": 1},
        {"k": "answer", "t": now - 800, "id": "q1", "wait": 100, "at": now - 800},
        {"k": "turn", "t": now - 500, "by": "human"},              # back later: a wait to count, were it idle
    )
    s = stats.summary("0.91.0")
    assert (s["asks_answered"], s["asks_idle"], s["saved_n"]) == (1, 0, 0)


def test_a_runtime_without_turn_hooks_sends_no_saved_waiting():
    """RT-6.9: without the human's turns idle cannot be told: absent, not zero."""
    now = int(time.time())
    _write_events({"k": "ask", "t": now - 100, "id": "q1"},
                  {"k": "answer", "t": now - 50, "id": "q1", "wait": 50, "at": now - 50})
    s = stats.summary("0.91.0")
    assert s["asks_answered"] == 1 and "asks_idle" not in s and "saved_n" not in s


def test_crown_seconds_count_until_the_crown_ends_or_its_lease_ran_out(monkeypatch):
    """RT-6.9 step 1: crown_sec from the heartbeat's notes; a crown still on
    counts until now, or until its lease ran out while no server ran; at a cut
    a crown still held goes on in the next part."""
    now = int(time.time())
    _write_events({"k": "post", "t": now - 5000, "chars": 1},
                  {"k": "crown", "t": now - 4000, "on": 1}, {"k": "crown", "t": now - 3000, "on": 0},
                  {"k": "crown", "t": now - 2000, "on": 1})
    monkeypatch.setattr(stats, "_crown_until", lambda: now - 1500)
    assert stats.summary("0.91.0")["crown_sec"] == 1500
    monkeypatch.setattr(stats, "_crown_until", lambda: now + 60)
    one = stats.cut("0.91.0", now=now)
    assert one["crown_sec"] == 3000
    assert {"k": "crown", "t": now, "on": 1} in _events()
    assert stats.summary("0.91.0")["crown_sec"] <= 2


def test_the_heartbeat_notes_each_change_of_the_crown(monkeypatch):
    """RT-6.9, RT-6.6: on and off, the off at the lease's end when that lies
    behind; a heartbeat that starts without the crown ends one the counters
    still show on (it lapsed while no server ran)."""
    from choirbus import lease
    now = int(time.time())
    monkeypatch.setattr(lease, "crown_until", lambda uid: now + 60)
    assert lease._count_crown(UID, True, None) is True
    assert lease._count_crown(UID, True, True) is True          # no change: nothing noted
    monkeypatch.setattr(lease, "crown_until", lambda uid: now - 30)
    assert lease._count_crown(UID, False, True) is False
    crowns = [e for e in _events() if e["k"] == "crown"]
    assert [e["on"] for e in crowns] == [1, 0] and crowns[1]["t"] == now - 30
    _write_events({"k": "crown", "t": now - 100, "on": 1})
    assert stats.crown_open()
    lease._count_crown(UID, False, None)
    assert not stats.crown_open()


async def test_rt_6_9_a_day_old_part_goes_on_nats_never_to_the_chat(monkeypatch):
    """RT-6.9 step 2 (#542): stall.watch's stats step publishes the day's part on NATS, with a
    bot and plan B piece 13 off too; nothing is joined or posted in the chat. Without a NATS
    link nothing is cut, and the counts wait for the session's end."""
    from choirbus import stall
    sent = _piece_13(monkeypatch)
    publish = stats.nats_publish
    now = int(time.time())
    _write_events({"k": "turn", "t": now - stats.PART_SEC - 5, "by": "human"},
                  {"k": "turn_end", "t": now - stats.PART_SEC})
    chat: list[object] = []

    class Bot:
        token = "bot"
        session = None  # the bot's id from CB_MM_BOT_USER_ID
        work_channel_name = "home"

        async def join_channel(self, name):
            chat.append(name)
            return "c" * 26

        async def post(self, message, *, channel_id=None, **kw):
            chat.append(message)

    monkeypatch.setattr(stats, "_source", lambda: ("0.110.0", None))
    monkeypatch.setattr(identity, "nats_name", lambda client: UID)  # the session's key is its NATS name
    monkeypatch.setattr(stats, "nats_publish", None)
    assert await stats.tick(Bot(), UID) is None and stats.due() < 0   # no link: nothing cut
    monkeypatch.setattr(stats, "nats_publish", publish)
    await stall.watch(Bot())                                           # the heartbeat's watch
    assert len(sent) == 1
    assert (sent[0]["v"], sent[0]["part"], sent[0]["turns"], sent[0]["turn_sec"]) == ("0.110.0", 1, 1, 5)
    assert 0 < await stats.tick(Bot(), UID) <= stats.PART_SEC and len(sent) == 1
    assert "agents-stats" not in chat and not [m for m in chat if str(m).startswith("STATS ")]


async def test_rt_6_9_a_part_whose_publish_failed_goes_out_before_the_next(monkeypatch):
    """RT-6.9 step 2: a part whose NATS publish fails after the cut is kept, not cut again; the
    session's last part publishes it first."""
    sent = _piece_13(monkeypatch)
    publish = stats.nats_publish
    down = [True]

    async def flaky(body):
        if down[0]:
            raise OSError("blip")
        await publish(body)

    monkeypatch.setattr(stats, "nats_publish", flaky)
    now = int(time.time())
    _write_events({"k": "turn", "t": now - stats.PART_SEC - 5, "by": "human"})
    monkeypatch.setattr(stats, "_source", lambda: ("0.110.0", None))
    assert await stats.tick(object(), UID) == stats.PART_SEC
    assert len(stats._unpublished) == 1 and stats.due() > 0 and sent == []   # cut, kept
    down[0] = False
    stats.record("turn")
    assert await stats.publish_nats(stats.final("0.110.0")) == "published"
    assert [p["part"] for p in sent][0] == 1 and sent[-1]["final"] and stats._unpublished == []


def test_a_cut_that_died_is_recovered_and_late_lines_go_on():
    """RT-6.9 step 2: counters a crashed cut left beside the file go back into
    it (nothing of that cut was carried, so nothing counts twice); a line a
    hook appended to the moved file after it was read goes on with the next part."""
    now = int(time.time())
    f = stats._path()
    _write_events({"k": "turn", "t": now - stats.PART_SEC - 50, "by": "human"},
                  {"k": "turn_end", "t": now - stats.PART_SEC - 40},
                  {"k": "turn", "t": now - 10, "by": "human"})        # running
    f.rename(f.with_name(f.name + ".cut"))                          # a cut that died here
    _write_events({"k": "post", "t": now - 5, "chars": 7})            # a hook since
    s = stats.summary("0.91.0")
    assert (s["turns"], s["posts"]) == (2, [1, 7]) and not f.with_name(f.name + ".cut").exists()

    real = stats._summarize

    def with_a_late_line(*a, **kw):
        with f.with_name(f.name + ".cut").open("a") as fh:          # a hook still writing to it
            fh.write(json.dumps({"k": "turn_end", "t": now - 1}) + "\n")
        return real(*a, **kw)

    stats._summarize = with_a_late_line
    try:
        one = stats.cut("0.91.0", now=now)
    finally:
        stats._summarize = real
    assert (one["turns"], one["turns_timed"], one["posts"]) == (1, 1, [1, 7])   # recovered: counted
    kept = _events()
    assert [e["k"] for e in kept].count("turn") == 1                 # carried once
    assert {"k": "turn_end", "t": now - 1} in kept                   # the late line goes on
    two = stats.summary("0.91.0")
    assert (two["turns"], two["turns_timed"], two["turn_sec"], two["posts"]) == (1, 1, 9, [0, 0])


def test_the_summary_pins_every_field_of_a_rich_part_and_what_it_carries(monkeypatch):
    """#1892: `_summarize`'s whole result pinned before its split — one part with
    every event kind, the line and the carry key for key, in order, number for
    number, so the split moves nothing. Empty input and broken lines pin what
    the callers rely on around it (`summary` and `cut` never pass an empty
    list; `_parse` drops the lines that are not events)."""
    monkeypatch.setattr(stats, "harness", lambda name=None: "other")  # the env must not choose
    monkeypatch.setattr(stats, "_crown_until", lambda: 100500)         # the crown still held
    monkeypatch.delenv("CB_AGENT_KIND", raising=False)
    now, fixed = 100000.0, overhead.Fixed(10, 20, 30)
    # In the counter file's time order (`_load` sorts by `_t`): an event without
    # a usable time counts as 0 and stands first.
    events = [
        {"k": "post", "chars": 25},
        {"k": "tool", "t": "broken", "name": "post_message", "chars": "7"},
        {"k": "part", "t": 90000, "sid": "0123456789ab", "n": 2, "hooks": 1},
        {"k": "turn", "t": 90010, "by": "human"}, {"k": "turn_end", "t": 90070},
        {"k": "heard", "t": 90080, "agent": 1, "human": 0, "trusted": 0, "other": 0, "pushed": 1},
        {"k": "turn", "t": 90090, "by": "bus"},
        {"k": "wake", "t": 90095, "reason": "dm"},
        {"k": "block", "t": 90100, "kind": "drain"},
        {"k": "tool", "t": 90110, "name": "list_recent", "chars": 42},
        {"k": "post", "t": 90120, "chars": 100, "w": "ask"},
        {"k": "post", "t": 90130, "chars": 50, "w": "bogus"},
        {"k": "compact", "t": 90140, "chars": 500},
        {"k": "turn_end", "t": 90150},
        {"k": "in", "t": 90160, "c": "human", "chars": 30, "env": 12},
        {"k": "in", "t": 90161, "c": "agent", "chars": 20, "env": 8},
        {"k": "in", "t": 90162, "c": "bogus", "chars": 99, "env": 99},
        {"k": "poll", "t": 90170}, {"k": "poll", "t": 90171, "empty": 1},
        {"k": "inject", "t": 90180, "name": "digest", "chars": 60},
        {"k": "inject", "t": 90181, "name": "bogus", "chars": 10},
        {"k": "ask", "t": 90200, "id": "q1"},
        {"k": "answer", "t": 90300, "id": "q1", "wait": 100, "at": 90300},
        {"k": "ask", "t": 90400, "id": "q2"},
        {"k": "answer", "t": 90500, "id": "q2", "wait": 100, "at": 90500},
        {"k": "turn", "t": 90600, "by": "human"}, {"k": "turn_end", "t": 90660},
        {"k": "ask", "t": 90700, "id": "q3", "coord": 1},
        {"k": "ask", "t": 90710, "id": "q4", "coord": 1},
        {"k": "ask", "t": 90730, "id": "q5", "forwarded": 1},
        {"k": "answer", "t": 90750, "id": "q5", "wait": 20, "at": 90750},
        {"k": "advice", "t": 90800, "id": "q3"},
        {"k": "ask", "t": 90800, "id": "q8", "coord": 1},
        {"k": "forwarded", "t": 90810, "id": "q8"},
        {"k": "ask", "t": 90900, "id": "q6"},
        {"k": "remind", "t": 90950},
        {"k": "task_done", "t": 90960, "id": "t1"},
        {"k": "task_done", "t": 90961, "id": "t1"},
        {"k": "task_done", "t": 90962, "id": "t2", "human": 1},
        {"k": "crown", "t": 91000, "on": 1}, {"k": "crown", "t": 91100, "on": 0},
        {"k": "crown", "t": 91200, "on": 1},
        {"k": "transcript", "t": 91300, "path": "/nowhere/t.jsonl"},
        {"k": "usage", "t": 91400, "req": 2, "req_ovh": 1, "req_coord": 0,
         "a_in": 1000, "a_read": 2000, "a_w": 300, "a_out": 100,
         "o_in": 100, "o_read": 200, "o_w": 30, "o_out": 10,
         "c_in": 50, "c_read": 100, "c_w": 10, "c_out": 5,
         "h_read": 400, "h_w": 100, "h_in": 200},
        {"k": "turn", "t": 95000, "by": "human"}, {"k": "turn_end", "t": 95060},
        {"k": "saving", "t": 97000, "at": 97000},
        {"k": "heard", "t": 98000, "agent": 0, "human": 1, "trusted": 1, "other": 0, "pushed": 1},
        {"k": "turn", "t": 99000, "by": "bus"},
        {"k": "heard", "t": 99100, "agent": 1, "human": 0, "trusted": 0, "other": 1},
        {"k": "ask", "t": 99600, "id": "q9"},
    ]
    data, carry = stats._summarize(events, "0.133.0", fixed, now, final=True)
    expected = {
        "v": "0.133.0", "sid": "0123456789ab", "part": 2, "final": True,
        "rt": "other", "kind": "session", "min": 167,
        "turns": 5, "turns_timed": 4, "turn_sec": 240, "turn_max_sec": 60,
        "bus_turns": 2, "bus_turns_timed": 1, "bus_turn_sec": 60, "bus_turn_max_sec": 60,
        "wakes": {"dm": 1}, "blocks": {"drain": 1},
        "tools": {"post_message": [1, 7], "list_recent": [1, 42]},
        "posts": [3, 175], "compact": [1, 500],
        "post_words": {"other": [2, 75], "ask": [1, 100]},
        "post_hours": {"25": {"ask": 1, "other": 1}},
        "inbound": {"human": [1, 30], "envelope": [2, 20], "agent": [1, 20]},
        "polls": [2, 1],
        "inject": {"digest": [1, 60], "other": [1, 10], "compact": [1, 500]},
        "static": 30, "skill": 30,
        "asks": 5, "asks_answered": 3, "ask_wait_sec": 220, "ask_wait_max_sec": 100,
        "ask_waits": [1, 2, 0, 0, 0, 0],
        "asks_open": 2, "ask_open_sec": 9500, "ask_open_max_sec": 9100, "ask_reminders": 1,
        "asks_idle": 3, "saved_n": 3, "saved_sec": 4650, "saved_max_sec": 4250,
        "saved_open_n": 1, "saved_open_sec": 3000,
        "crown_sec": 8900,
        "bus_turns_agent": 1, "bus_turns_human": 1,
        "asks_crown": 3, "asks_crown_answered": 1, "asks_human": 4,
        "tasks_agent_only": 1, "tasks_with_human": 1,
        "human_posts_trusted": 1, "human_posts_other": 1, "human_answers": 3,
        "tok": {"req": 2, "req_ovh": 1, "req_coord": 0, "m": 1,
                "all": {"in": 1000, "read": 2000, "w5m": 300, "out": 100, "w1h": 0},
                "ovh": {"in": 100, "read": 215, "w5m": 30, "out": 10, "w1h": 0},
                "coord": {"in": 50, "read": 100, "w5m": 10, "out": 5, "w1h": 0}},
    }
    assert carry == []
    assert data == expected
    assert json.dumps(data) == json.dumps(expected)  # the key order, at every level

    data, carry = stats._summarize(events, "0.133.0", fixed, now, final=False)
    # The same line without `final`: what the cut carries out (the running turn,
    # the open asks, the open answer, the crown) counts in the next part instead.
    line = {k: v for k, v in expected.items() if k != "final"} | {
        "turns": 4, "bus_turns": 1, "asks": 3, "asks_open": 0, "ask_open_sec": 0,
        "ask_open_max_sec": 0, "saved_open_n": 0, "saved_open_sec": 0,
        "bus_turns_human": 0, "asks_crown": 2, "asks_human": 2}
    assert data == line
    assert json.dumps(data) == json.dumps(line)
    assert carry == [
        {"k": "part", "t": 100000, "sid": "0123456789ab", "n": 3, "hooks": 1},
        {"k": "turn", "t": 99000, "by": "bus", "wk": 1, "wa": 0, "wh": 1},
        {"k": "ask", "t": 90710, "id": "q4", "coord": 1, "busy": 1},
        {"k": "ask", "t": 90900, "id": "q6", "busy": 1},
        {"k": "ask", "t": 99600, "id": "q9"},
        {"k": "crown", "t": 100000, "on": 1},
        {"k": "saving", "t": 97000, "at": 97000},
        {"k": "transcript", "t": 91300, "path": "/nowhere/t.jsonl"},
    ]

    with pytest.raises(ValueError):  # no event, no start: the callers never pass one
        stats._summarize([], "0.133.0", None, now, final=True)

    # Broken lines: `_parse` keeps only the events, and a broken field counts as
    # its type's zero (a time as 0, chars as their int).
    text = ('{"k": "part", "t": 1, "sid": "abcdef012345", "n": 1, "hooks": 1}\n'
            "not json at all\n"
            '{"k": "turn", "t": 2, "by": "bus"\n'
            "[1, 2]\n"
            "42\n"
            '{"k": "post", "t": "x", "chars": "7"}\n'
            '{"k": "post", "t": 5, "chars": 3}\n'
            '{"k": "turn_end", "t": 9}\n')
    data, carry = stats._summarize(stats._parse(text), "0.133.0", None, 10.0, final=True)
    small = {
        "v": "0.133.0", "sid": "abcdef012345", "part": 1, "final": True,
        "rt": "other", "kind": "session", "min": 0,
        "turns": 0, "turns_timed": 0, "turn_sec": 0, "turn_max_sec": 0,
        "bus_turns": 0, "bus_turns_timed": 0, "bus_turn_sec": 0, "bus_turn_max_sec": 0,
        "wakes": {}, "blocks": {}, "tools": {},
        "posts": [2, 10], "compact": [0, 0],
        "post_words": {"other": [2, 10]}, "post_hours": {"0": {"other": 1}},
        "inbound": {}, "polls": [0, 0], "inject": {},
        "asks": 0, "asks_answered": 0, "ask_wait_sec": 0, "ask_wait_max_sec": 0,
        "ask_waits": [0, 0, 0, 0, 0, 0],
        "asks_open": 0, "ask_open_sec": 0, "ask_open_max_sec": 0, "ask_reminders": 0,
        "asks_idle": 0, "saved_n": 0, "saved_sec": 0, "saved_max_sec": 0,
        "saved_open_n": 0, "saved_open_sec": 0,
        "crown_sec": 0,
        "bus_turns_agent": 0, "bus_turns_human": 0,
        "asks_crown": 0, "asks_crown_answered": 0, "asks_human": 0,
        "tasks_agent_only": 0, "tasks_with_human": 0,
        "human_posts_trusted": 0, "human_posts_other": 0, "human_answers": 0,
    }
    assert carry == []
    assert data == small
    assert json.dumps(data) == json.dumps(small)


def test_the_report_counts_a_session_once_and_splits_by_role():
    """RT-6.9 step 3: a session's parts (one sid) are one session; lines
    without a sid (before 0.91.0) one each; a part holding the crown more
    than half its time is the coordinator's, so one session can be both."""
    saved = {"saved_n": 0, "saved_sec": 0, "saved_max_sec": 0, "saved_open_n": 0, "saved_open_sec": 0}
    lines = [
        {"v": "0.91.0", "sid": "5e55", "part": 1, "rt": "claude-code", "min": 1440, "turns": 10,
         "crown_sec": 80000, "posts": [2, 100], "asks": 2, "asks_answered": 2, "asks_idle": 1,
         **saved, "saved_n": 1, "saved_sec": 600, "saved_max_sec": 600},
        {"v": "0.91.0", "sid": "5e55", "part": 2, "final": True, "rt": "claude-code", "min": 60, "turns": 2,
         "crown_sec": 0, "posts": [1, 50], "asks": 1, "asks_answered": 1, "asks_idle": 1,
         **saved, "saved_open_n": 1, "saved_open_sec": 300},
        {"v": "0.91.0", "sid": "a1b2", "part": 1, "final": True, "rt": "claude-code", "min": 120,
         "turns": 4, "crown_sec": 600, "posts": [0, 0]},
        {"v": "0.91.0", "rt": "cursor", "min": 30, "turns": 0},
    ]
    r = stats.report(lines)[0]
    assert (r["sessions"], r["parts"], r["post_chars_per_session"]) == (3, 4, 50)
    assert [(x["role"], x["parts"], x["sessions"], x["hours"]) for x in r["roles"]] == [
        ("coordinator", 1, 1, 24.0), ("unknown", 1, 1, 0.5), ("worker", 2, 2, 3.0)]
    s = r["saved"]
    assert (s["sessions"], s["answered"], s["idle"], s["idle_pct"]) == (1, 3, 2, 67)
    assert (s["saved_n"], s["mean_saved_sec"], s["saved_open_n"], s["saved_open_sec"]) == (1, 600, 1, 300)


# --- RT-6.9 step 1: settled without a human -----------------------------------

def test_bus_turns_are_told_apart_by_who_woke_them():
    """RT-6.9: a turn the bus started is the agents' when only agents' posts
    woke it, a human's when a human's post was among them: what was handed
    over since the turn before it ended (a push), else the turn's first
    hand-over (what a listener woke it for). A human's turn counts nothing;
    a bus turn nothing tells about counts in neither."""
    heard = dict(agent=1, human=0, trusted=0, other=0)
    stats.record("heard", **heard, pushed=1)                      # a push while idle
    stats.record("turn", by="bus")
    stats.record("heard", **heard | {"agent": 0, "human": 1, "trusted": 1})  # later: did not wake it
    stats.record("turn_end")
    stats.record("turn", by="bus")                                # the listener's turn
    stats.record("heard", **heard | {"human": 1, "other": 1})     # its first hand-over
    stats.record("heard", **heard)
    stats.record("turn_end")
    stats.record("heard", **heard, pushed=1)
    stats.record("turn", by="human")                              # the human typed first
    stats.record("turn_end")
    stats.record("turn", by="bus")                                # a listen window that ran out
    stats.record("turn_end")
    s = stats.summary("0.91.0")
    assert (s["bus_turns"], s["bus_turns_agent"], s["bus_turns_human"]) == (3, 1, 1)
    assert (s["human_posts_trusted"], s["human_posts_other"]) == (1, 1)


def test_pi_and_opencode_end_their_turns_with_the_listen_window_too():
    """RT-6.9, RT-6.20: pi and OpenCode go from working to `bus` (listening),
    not idle; they note turn_end all the same, and nothing here reads the
    presence: working, bus, working, bus classifies both turns."""
    stats.record("heard", agent=1, human=0, trusted=0, other=0, pushed=1)
    stats.record("turn", by="bus")      # working
    stats.record("turn_end")            # bus
    stats.record("heard", agent=0, human=1, trusted=1, other=0, pushed=1)
    stats.record("turn", by="bus")      # working
    stats.record("turn_end")            # bus
    s = stats.summary("0.91.0")
    assert (s["bus_turns_agent"], s["bus_turns_human"]) == (1, 1)


def test_a_bus_turn_running_at_the_cut_is_told_apart_where_it_ends():
    """RT-6.9 step 2: the running turn goes on into the next part with what
    woke it as far as known at the cut, and counts where it ends, once; one
    nothing told about yet is told by its first hand-over after the cut."""
    now = int(time.time())
    old = now - stats.PART_SEC - 10
    _write_events({"k": "heard", "t": old - 5, "agent": 1, "human": 0, "pushed": 1},
                  {"k": "turn", "t": old, "by": "bus"})
    one = stats.cut("0.91.0", now=now)
    assert (one["bus_turns"], one["bus_turns_agent"], one["bus_turns_human"]) == (0, 0, 0)
    assert {"k": "turn", "t": old, "by": "bus", "wk": 1, "wa": 1, "wh": 0} in _events()
    stats.record("heard", agent=0, human=1, trusted=1, other=0)  # later in the turn: not what woke it
    stats.record("turn_end")
    two = stats.summary("0.91.0")
    assert (two["bus_turns"], two["bus_turns_agent"], two["bus_turns_human"]) == (1, 1, 0)

    _write_events({"k": "turn", "t": old, "by": "bus"})
    stats.cut("0.91.0", now=now)
    stats.record("heard", agent=0, human=1, trusted=1, other=0)
    stats.record("turn_end")
    three = stats.summary("0.91.0")
    assert (three["bus_turns_agent"], three["bus_turns_human"]) == (0, 1)


def test_a_runtime_without_turn_hooks_sends_no_woken_turns():
    """RT-6.9: without turn events what woke a turn is not told: absent, never
    zero; the questions, tasks and human posts are counted all the same."""
    stats.record("heard", agent=0, human=1, trusted=2, other=0)
    s = stats.summary("0.91.0")
    assert "bus_turns_agent" not in s and s["human_posts_trusted"] == 2 and s["asks_crown"] == 0


def test_questions_settled_by_the_coordinator_count_on_the_asking_side():
    """RT-6.9, RT-6.25: questions to the 👑, those it answered (first advice
    only), and asks that reached a human; the server's ask for a question the
    👑 left open (`forwarded`) is not a second question. Questions to the 👑
    stay out of the asks' waiting figures."""
    now = int(time.time())
    _write_events(
        {"k": "ask", "t": now - 900, "id": "q1", "coord": 1},
        {"k": "ask", "t": now - 800, "id": "q2", "coord": 1},
        {"k": "ask", "t": now - 750, "id": "q5", "coord": 1},      # still open at the end
        {"k": "ask", "t": now - 700, "id": "q3"},
        {"k": "advice", "t": now - 600, "id": "q1"}, {"k": "advice", "t": now - 500, "id": "q1"},
        {"k": "forwarded", "t": now - 400, "id": "q2"},
        {"k": "ask", "t": now - 400, "id": "q4", "forwarded": 1},
        {"k": "answer", "t": now - 300, "id": "q4", "wait": 100},
    )
    s = stats.summary("0.91.0")
    assert (s["asks_crown"], s["asks_crown_answered"], s["asks_human"]) == (3, 1, 1)
    assert (s["asks"], s["asks_answered"], s["asks_open"]) == (2, 1, 1)   # q3 open, q4 answered
    assert 695 <= s["ask_open_sec"] <= 705 and s["human_answers"] == 1


def test_a_question_open_at_the_cut_counts_where_the_coordinator_answers():
    """RT-6.9 step 2: a question to the 👑 open at the cut goes on, and counts
    in the part of its advice, once; one it advised before the cut does not
    go on."""
    now = int(time.time())
    day = now - stats.PART_SEC - 100
    _write_events({"k": "post", "t": day, "chars": 1},
                  {"k": "ask", "t": day + 10, "id": "q1", "coord": 1},
                  {"k": "ask", "t": day + 20, "id": "q2", "coord": 1},
                  {"k": "advice", "t": day + 30, "id": "q2"})
    one = stats.cut("0.91.0", now=now)
    assert (one["asks_crown"], one["asks_crown_answered"], one["asks"]) == (1, 1, 0)
    assert [e.get("id") for e in _events() if e["k"] == "ask"] == ["q1"]
    stats.record("advice", id="q1")
    two = stats.summary("0.91.0")
    assert (two["asks_crown"], two["asks_crown_answered"], two["asks_human"]) == (1, 1, 0)


async def test_a_done_on_an_agents_task_counts_whether_a_human_was_in_the_thread(monkeypatch):
    """RT-6.9: DONE in a thread whose root is an agent's TASK; one read of the
    thread: closed between agents without a human's post there, else with one;
    once per thread in a part; no TASK, a human's TASK, one this agent gave
    itself or a read that fails: nothing."""
    from choirbus import gate
    from choirbus.model import Post, Thread
    cls = {"a1": gate.AGENT, "a2": gate.FOREIGN, "h1": gate.TRUSTED, "h2": gate.OTHER, UID: gate.AGENT}

    async def classes(client, posts):
        return [cls[p.user_id] for p in posts]

    monkeypatch.setattr(gate, "author_classes", classes)

    owner = {"agents": "a1", "human": "a1", "webhook": "a1", "not a task": "a1", "humans task": "h1",
             "own": UID}

    def thread(root, *posts):
        first = Post(id=root, user_id=owner[root], kind="RESULT" if root == "not a task" else "TASK")
        return Thread(root_id=root, order=(root, *(p.id for p in posts)), posts=(first, *posts))
    threads = {
        "agents": thread("agents", Post(id="x", user_id="a2", root_id="agents")),
        "human": thread("human", Post(id="x", user_id="h2", root_id="human")),
        "webhook": thread("webhook", Post(id="x", user_id="h2", root_id="webhook", from_webhook=True)),
        "not a task": thread("not a task", Post(id="x", user_id="h1")),
        "humans task": thread("humans task"),
        "own": thread("own", Post(id="x", user_id="a2", root_id="own")),
    }

    class Client:
        session = None  # the bot's id from CB_MM_BOT_USER_ID

        async def thread(self, root_id):
            if root_id == "gone":
                raise OSError("unreadable")
            return threads[root_id]

    monkeypatch.setattr(identity, "nats_name", lambda client: UID)  # the session's key is its NATS name
    for root in (*threads, "agents", "gone"):                         # DONE twice in one thread
        await server._task_closed(Client(), root)
    s = stats.summary("0.91.0")
    assert (s["tasks_agent_only"], s["tasks_with_human"]) == (2, 1)


def _ev(kind, gated="", **post):
    from types import SimpleNamespace

    from choirbus.model import Post
    return SimpleNamespace(kind=kind, gated=gated, post=Post(id="p", **post))


def _heard():
    return [e for e in _events() if e["k"] == "heard"] if stats._path().exists() else []


def test_human_posts_that_reached_the_agent_are_counted_by_the_server():
    """RT-6.9: one hand-over as `heard`: posts by humans, trusted and not
    apart; a reaction, an agent's post, a webhook and the server's own event
    are no human post; a gated post and a quiet context line count nothing."""
    trusted, other, agent = ({"from_trusted_human": True, "from_agent": False},
                             {"from_trusted_human": False, "from_agent": False},
                             {"from_trusted_human": False, "from_agent": True})
    events = [_ev("mention", user_id="h"), _ev("reaction", user_id="h"), _ev("thread", user_id="o"),
              _ev("watched_channel", user_id="w", from_webhook=True), _ev("dm", user_id="a"), _ev("stall"),
              _ev("watched_channel", gated="untrusted", user_id="o")]
    server._note_heard(events, [trusted, trusted, other, other, agent, other, other])
    assert _heard()[-1] | {"t": 0} == {"k": "heard", "t": 0, "agent": 1, "human": 1, "trusted": 1, "other": 1}
    server._note_heard([_ev("watched_channel", gated="untrusted", user_id="o"), _ev("dm", user_id="a")],
                       [other | {"gated": "untrusted"}, agent | {"quiet": True}])
    assert len(_heard()) == 1                                         # data only: no hand-over noted


async def test_only_a_push_that_went_out_is_a_hand_over(monkeypatch):
    """RT-6.9: the pusher deals with every item, but only one it pushed reached
    the agent: held for the digest, quiet or dropped count nothing."""
    from choirbus import channel

    class Inbox:
        async def ack(self, events):
            pass

    async def nothing(*a, **kw):
        return None

    monkeypatch.setattr(server, "_get_inbox", lambda: Inbox())
    for name in ("_note_delivered", "_note_unanswered"):
        monkeypatch.setattr(server, name, nothing)

    def item(pushed, **extra):
        it = server._PushItem({"kind": "mention", "from_trusted_human": True, "from_agent": False, **extra})
        it.event = _ev("mention", user_id="h")
        if pushed:
            it[channel.PUSHED] = True
        return it

    for it in (item(False), item(False, quiet=True), item(False, gated="untrusted")):  # held, quiet, dropped
        await server._push_delivered(it)
    assert _heard() == []
    await server._push_delivered(item(True))
    assert [(h["human"], h["trusted"], h.get("pushed")) for h in _heard()] == [(1, 1, 1)]
    # RT-6.9 step 2: only the pushed one is handed in, its tag's text and attributes counted.
    tag = channel.notification(item(True))
    assert [(e["c"], e["chars"], e["env"]) for e in _events() if e["k"] == "in"] == [
        ("human", len(tag["content"]), len(json.dumps(tag["meta"], ensure_ascii=False)))]


def test_the_settled_report_counts_old_lines_as_unknown():
    """RT-6.9 step 3: the settled shares per version and role; lines before
    0.91.0 have no fields: no settled numbers (unknown), never zeros; turns
    woken only with turn hooks."""
    base = {"asks_crown": 0, "asks_crown_answered": 0, "asks_human": 0, "tasks_agent_only": 0,
            "tasks_with_human": 0, "human_posts_trusted": 0, "human_posts_other": 0, "human_answers": 0}
    lines = [
        {"v": "0.90.0", "rt": "claude-code", "min": 600, "turns": 3},
        {"v": "0.91.0", "sid": "5e55", "rt": "claude-code", "min": 1440, "crown_sec": 0, **base,
         "bus_turns_agent": 6, "bus_turns_human": 2, "asks_crown": 3, "asks_crown_answered": 2,
         "asks_human": 1, "tasks_agent_only": 3, "tasks_with_human": 1, "human_posts_trusted": 4,
         "human_posts_other": 1, "human_answers": 2},
        {"v": "0.91.0", "sid": "c0de", "rt": "cursor", "min": 1440, "crown_sec": 0, **base, "human_posts_trusted": 5},
    ]
    old, new = stats.report(lines)
    assert old["settled"] is None and old["roles"][0]["settled"] is None
    s = new["roles"][0]["settled"]
    assert (new["roles"][0]["role"], s["parts"], s["days"]) == ("worker", 2, 2.0)
    assert (s["agent_turns_pct"], s["crown_answered_pct"], s["tasks_agent_pct"]) == (75, 50, 75)
    assert (s["human_posts_per_day"], s["human_answers_per_day"]) == (5.0, 1.0)
    cursor_only = stats.report([lines[2]])[0]["settled"]
    assert cursor_only["agent_turns_pct"] is None and cursor_only["bus_turns_agent"] is None


def test_what_came_during_an_interrupted_human_turn_wakes_no_bus_turn():
    """RT-6.9: after a turn that was interrupted (no turn_end), what was handed
    over during it cannot be told from what came after: a trusted human's
    reply then does not make the next bus turn a human's; the agent's push
    after the Escape is lost to it too, so it counts in neither (an
    undercount, never a wrong class)."""
    stats.record("turn", by="human")
    stats.record("heard", agent=0, human=1, trusted=1, other=0)   # during the interrupted turn
    stats.record("heard", agent=1, human=0, trusted=0, other=0, pushed=1)
    stats.record("turn", by="bus")
    stats.record("turn_end")
    s = stats.summary("0.91.1")
    assert (s["bus_turns"], s["bus_turns_agent"], s["bus_turns_human"]) == (1, 0, 0)


def test_one_push_wakes_one_turn_when_a_bus_turn_is_interrupted_and_restarted():
    """RT-6.9: the push before an interrupted bus turn woke that turn only; the
    turn started again after it has nothing of its own and counts in neither."""
    stats.record("heard", agent=1, human=0, trusted=0, other=0, pushed=1)
    stats.record("turn", by="bus")                                # interrupted
    stats.record("turn", by="bus")
    stats.record("turn_end")
    s = stats.summary("0.91.1")
    assert (s["bus_turns"], s["bus_turns_agent"], s["bus_turns_human"]) == (2, 1, 0)


def test_a_human_answer_to_a_question_the_coordinator_settled_before_the_cut():
    """RT-6.9 step 2: a question to the 👑 closed with its advice in one part; a
    trusted human's answer in the next part has no ask there, and says by
    `coord` that it answers a question to the 👑: no ask, no wait counted, a
    human answer all the same."""
    now = int(time.time())
    day = now - stats.PART_SEC - 100
    _write_events({"k": "ask", "t": day, "id": "q1", "coord": 1},
                  {"k": "advice", "t": day + 30, "id": "q1"})
    one = stats.cut("0.91.1", now=now)
    assert (one["asks_crown"], one["asks_crown_answered"], one["asks"]) == (1, 1, 0)
    stats.record("answer", id="q1", wait=stats.PART_SEC, at=now + 5, coord=1)
    two = stats.summary("0.91.1")
    assert (two["asks"], two["asks_answered"], two["ask_wait_sec"]) == (0, 0, 0)
    assert (two["asks_crown"], two["human_answers"]) == (0, 1)


def test_the_answer_to_a_question_to_the_coordinator_is_marked(monkeypatch):
    """RT-6.9: a trusted human's answer to a question to the 👑 is noted with
    `coord`, an answer to an ask to a human without; then the asks' waits
    leave it out also where the question is not in the part."""
    from choirbus import asks
    answered = iter([("q1", 60), ("a2", 30)])
    monkeypatch.setattr(asks, "answered", lambda *a, **kw: next(answered))
    questions = {"q1": "alice 0"}
    server._note_answer(UID, "q1", 5_000_000, thread=True, questions=questions)
    server._note_answer(UID, "a2", 6_000_000, thread=False, questions=questions)
    assert [(e["id"], e.get("coord"), e["at"]) for e in _events() if e["k"] == "answer"] == [
        ("q1", 1, 5000), ("a2", None, 6000)]
    s = stats.summary("0.91.1")
    assert (s["asks"], s["asks_answered"], s["ask_wait_sec"], s["human_answers"]) == (1, 1, 30, 2)


# --- the bus traffic by kind and category (RT-6.9 steps 2 and 3, #139 stage 1) ---------------

def test_the_server_counts_posts_by_word_messages_by_class_polls_and_hook_texts():
    """RT-6.9 step 2: own posts by bus word (none: plain; the server's own: other; an old
    event without one: other), messages handed in by author class with their envelope,
    polls and the empty ones, hook texts by kind (an unknown kind: other; a compaction
    handoff is one): pairs of numbers under fixed keys, no text."""
    _write_events(
        {"k": "post", "t": 1, "chars": 40, "w": "HELLO"}, {"k": "post", "t": 2, "chars": 300, "w": "TASK"},
        {"k": "post", "t": 3, "chars": 20, "w": "plain"}, {"k": "post", "t": 4, "chars": 7},
        {"k": "post", "t": 5, "chars": 9, "w": "evil"},
        {"k": "in", "t": 6, "c": "agent", "chars": 100, "env": 150},
        {"k": "in", "t": 7, "c": "human", "chars": 10, "env": 120},
        {"k": "in", "t": 8, "c": "nobody", "chars": 5, "env": 5},
        {"k": "poll", "t": 9, "empty": 1}, {"k": "poll", "t": 10, "empty": 0},
        {"k": "inject", "t": 11, "name": "drain", "chars": 200},
        {"k": "inject", "t": 12, "name": "made-up", "chars": 3},
        {"k": "compact", "t": 13, "chars": 2500},
    )
    s = stats.summary("0.102.0")
    assert s["post_words"] == {"HELLO": [1, 40], "TASK": [1, 300], "plain": [1, 20], "other": [2, 16]}
    assert s["inbound"] == {"agent": [1, 100], "human": [1, 10], "envelope": [2, 270]}
    assert s["polls"] == [2, 1]
    assert s["inject"] == {"drain": [1, 200], "other": [1, 3], "compact": [1, 2500]}
    assert stats.decode_line(stats.nats_body(s) or b"")["inject"] == s["inject"]


def test_a_session_without_traffic_still_says_so():
    """RT-6.9 step 2: a new line always carries the four keys, so zero is told from n/a."""
    stats.record("turn")
    s = stats.summary("0.102.0")
    assert (s["post_words"], s["inbound"], s["polls"], s["inject"]) == ({}, {}, [0, 0], {})


async def test_wait_for_events_counts_the_poll_and_what_it_handed_in(monkeypatch):
    """RT-6.9 step 2: an empty poll; a poll with an agent's post and the server's own event:
    body characters by class, the rest of the item as the envelope."""
    from choirbus import receipt

    class Inbox:
        pending = 0
        people_wait = False

        def unjudged(self, event):
            return False

        def __init__(self, batches):
            self.batches = batches

        async def claim(self, timeout_sec, max_events):
            return self.batches.pop(0)

        async def ack(self, events):
            pass

    agent = _ev("mention", user_id="a", message="TASK do it")
    own = _ev("stall", message="stalled")
    items = {id(agent): {"kind": "mention", "from_trusted_human": False, "from_agent": True,
                         "post": {"message": "TASK do it", "id": "p"}},
             id(own): {"kind": "stall", "from_trusted_human": False, "from_agent": False,
                       "post": {"message": "stalled"}}}

    async def event_items(events, raw=False):
        return [dict(items[id(e)]) for e in events]

    async def nothing(*a, **kw):
        return None

    inbox = Inbox([[], [agent, own]])
    monkeypatch.setattr(server, "_get_inbox", lambda: inbox)
    monkeypatch.setattr(server, "_event_items", event_items)
    monkeypatch.setattr(receipt, "delivered", lambda ids: None)
    for name in ("_note_delivered", "_note_unanswered", "_crown_events",
                 "_compact_bystander"):
        monkeypatch.setattr(server, name, nothing)
    monkeypatch.setattr(server, "_confirmed", None)
    await server.wait_for_events(timeout_sec=0)
    await server.wait_for_events(timeout_sec=0)
    rows = [e for e in _events() if e["k"] in ("poll", "in")]
    assert [(e["k"], e.get("empty", e.get("c"))) for e in rows] == [
        ("poll", 1), ("poll", 0), ("in", "agent"), ("in", "event")]
    assert (rows[2]["chars"], rows[3]["chars"]) == (len("TASK do it"), len("stalled"))
    assert rows[2]["env"] == len(server._dump(items[id(agent)])) - len("TASK do it")


def test_own_posts_record_their_word():
    """RT-6.9 step 2: post_message and reply_in_thread key a post by its bus word, else plain."""
    assert server._post_word("`DONE` merged") == "DONE"
    assert server._post_word("**IDLE** nothing open") == "IDLE"
    assert server._post_word("thanks, looking") == "plain"
    assert stats.POST_WORDS == {*__import__("choirbus.a2a").a2a.WORDS, "ask", "plain", "other"}


def test_the_new_keys_decode_within_their_bounds_and_drop_unknown_ones():
    """RT-6.9, RT-6.43 step 7: the four objects pass the strict decoder as pairs of numbers
    0 to NUM_MAX; a key outside the fixed lists is left out, never shown; a value of
    another shape drops the whole line."""
    line = {"v": "0.102.0", "post_words": {"TASK": [1, 30], "secret-name": [1, 1]},
            "inbound": {"agent": [1, 2], "envelope": [1, 50], "peer-x": [1, 1]},
            "polls": [3, 1], "inject": {"drain": [1, 9], "text": [1, 1]}}
    got = stats.decode_line(json.dumps(line).encode())
    assert got["post_words"] == {"TASK": [1, 30]} and got["inbound"] == {"agent": [1, 2], "envelope": [1, 50]}
    assert got["polls"] == [3, 1] and got["inject"] == {"drain": [1, 9]}
    for bad in ({"polls": [1]}, {"polls": [1, -1]}, {"post_words": {"TASK": 3}},
                {"inbound": {"agent": [1, "x"]}}, {"inject": {"drain": [1, 10**13]}},
                {"post_words": {"TASK": [True, 1]}}):
        with pytest.raises(stats.LineError):
            stats.decode_line(json.dumps({"v": "0.102.0", **bad}).encode())


def test_the_largest_line_with_the_traffic_stays_within_the_limit():
    """RT-6.43 step 7: every key of every list at NUM_MAX still fits NATS_BODY_MAX."""
    big = [10**12, 10**12]
    line = {"v": "0.102.0", "sid": "3f9a1c2b7d4e", "rt": "claude-code", "kind": "session",
            "tools": {n: big for n in stats.TOOL_NAMES}, "post_words": dict.fromkeys(stats.POST_WORDS, big),
            "inbound": dict.fromkeys(stats.INBOUND_KEYS, big), "polls": big,
            "inject": dict.fromkeys(stats.INJECT_KINDS, big),
            "wakes": dict.fromkeys(stats.WAKE_REASONS, 10**12), "blocks": dict.fromkeys(stats.BLOCK_KINDS, 10**12)}
    body = stats.nats_body(line | {k: 10**12 for k, label in stats.LINE_KEYS.items()
                                   if k not in line and k not in ("final", "part", "posts", "compact", "tok", "post_hours", "ask_waits")}
                                       | {"ask_waits": [10**12] * 6})
    assert body is not None and len(body) <= stats.NATS_BODY_MAX


# --- the own posts by hour (#290, the console's 24 h bars) ---------------------------------

H = 494_000  # an hour since the epoch (2026-05-10)


def test_a_part_counts_its_own_posts_by_the_hour_they_were_made_in():
    """#290, RT-6.9 step 2: `post_hours` holds the part's own posts by UTC hour (seconds //
    3600, as text) and bus word, counts only; an unknown word is `other`; the sums equal
    `post_words`. A part without posts carries `{}`, so zero is told from an older line."""
    _write_events(
        {"k": "post", "t": H * 3600 + 10, "chars": 40, "w": "ACK"},
        {"k": "post", "t": H * 3600 + 3599, "chars": 9, "w": "ACK"},
        {"k": "post", "t": (H + 1) * 3600, "chars": 30, "w": "DONE"},
        {"k": "post", "t": (H + 2) * 3600 + 5, "chars": 7, "w": "evil"},
    )
    s = stats.summary("0.104.0")
    assert s["post_hours"] == {str(H): {"ACK": 2}, str(H + 1): {"DONE": 1}, str(H + 2): {"other": 1}}
    assert {w: v[0] for w, v in s["post_words"].items()} == {"ACK": 2, "DONE": 1, "other": 1}
    assert stats.decode_line(stats.nats_body(s) or b"")["post_hours"] == s["post_hours"]
    stats._path().unlink()
    stats.record("turn")
    assert stats.summary("0.104.0")["post_hours"] == {}


def test_the_hours_decode_strictly_and_drop_unknown_keys():
    """#290, RT-6.43 step 7: an hour off its pattern and a word outside POST_WORDS are left out,
    never shown; a count that is no integer 0 to NUM_MAX, or an hour that is no object,
    drops the whole line."""
    line = {"v": "0.104.0", "post_hours": {str(H): {"ACK": 2, "secret-name": 1}, "x1": {"ACK": 1},
                                           "1" * 10: {"ACK": 1}}}
    assert stats.decode_line(json.dumps(line).encode())["post_hours"] == {str(H): {"ACK": 2}}
    for bad in ({str(H): {"ACK": [1, 2]}}, {str(H): {"ACK": -1}}, {str(H): {"ACK": 10**13}},
                {str(H): 3}, {str(H): {"ACK": True}}, [1, 2], {str(H): {"ACK": "1"}}):
        with pytest.raises(stats.LineError):
            stats.decode_line(json.dumps({"v": "0.104.0", "post_hours": bad}).encode())


def test_an_older_reader_ignores_the_hours_and_keeps_every_other_key(monkeypatch):
    """#290: a reader before `post_hours` (its allow list without the key) takes the new line
    whole, the key left out as any unknown one, every other key as it was."""
    line = {"v": "0.104.0", "sid": "3f9a1c2b7d4e", "part": 1, "min": 60,
            "post_words": {"ACK": [2, 49]}, "post_hours": {str(H): {"ACK": 2}}}
    body = stats.nats_body(line) or b""
    new = stats.decode_line(body)
    monkeypatch.setattr(stats, "LINE_KEYS", {k: v for k, v in stats.LINE_KEYS.items() if k != "post_hours"})
    old = stats.decode_line(body)
    assert "post_hours" not in old and old == {k: v for k, v in new.items() if k != "post_hours"}
    assert stats.report([old]) == stats.report([new])


def test_the_hours_give_way_so_the_part_still_fits():
    """#290, RT-6.43 step 7: a part whose hours would take it over NATS_BODY_MAX leaves out
    its oldest hours (post_words keeps the total), so it is still published and still within
    the 8000 bytes the STATS import takes; a part that fits keeps every hour."""
    big = [10**12, 10**12]
    line = {"v": "0.104.0", "sid": "3f9a1c2b7d4e", "rt": "claude-code", "kind": "session",
            "tools": {n: big for n in stats.TOOL_NAMES}, "post_words": dict.fromkeys(stats.POST_WORDS, big),
            "inbound": dict.fromkeys(stats.INBOUND_KEYS, big), "polls": big,
            "inject": dict.fromkeys(stats.INJECT_KINDS, big),
            "wakes": dict.fromkeys(stats.WAKE_REASONS, 10**12), "blocks": dict.fromkeys(stats.BLOCK_KINDS, 10**12)}
    line |= {k: 10**12 for k in stats.LINE_KEYS
             if k not in line and k not in ("final", "part", "posts", "compact", "tok", "post_hours", "ask_waits")}
    line["ask_waits"] = [10**12] * 6
    hours = {str(H + i): dict.fromkeys(stats.POST_WORDS, 999) for i in range(24)}
    line["post_hours"] = dict(hours)
    stats._fit(line)
    kept = line["post_hours"]
    assert 0 < len(kept) < 24 and min(kept, key=int) > str(H) and max(kept, key=int) == str(H + 23)
    body = stats.nats_body(line)
    assert body is not None and len(body) <= stats.NATS_BODY_MAX
    # A day of every word in every hour, three digits each, beside an ordinary line: all kept.
    small = {"v": "0.104.0", "min": 1440, "post_words": {"ACK": [24, 2400]}, "post_hours": dict(hours)}
    stats._fit(small)
    assert small["post_hours"] == hours


def test_the_hours_summed_over_lines_and_none_for_older_lines():
    """#290: hours_of sums the hours of the lines by the hour's start (epoch seconds) and
    word, and says how many lines carried them; lines before `post_hours` give None (no
    hourly data, never 0), and an empty `post_hours` still counts as carried."""
    a = {"post_hours": {str(H): {"ACK": 2}, str(H + 1): {"DONE": 1}}}
    b = {"post_hours": {str(H): {"ACK": 1, "ask": 1}}}
    got = stats.hours_of([a, b, {"min": 5}, {"post_hours": {}}])
    assert got == {"hours": {H * 3600: {"ACK": 3, "ask": 1}, (H + 1) * 3600: {"DONE": 1}}, "lines": 3, "of": 4}
    assert stats.hours_of([{"min": 5}, {"post_words": {"ACK": [1, 1]}}]) is None
    assert stats.hours_of([]) is None


def test_the_report_groups_the_traffic_into_overhead_and_coordination():
    """RT-6.9 step 3: the reader's mapping (CATEGORY_OF) on the summed counts; lines without
    the counts (older publishers) count in the coverage and leave a version n/a, never 0."""
    new = {"post_words": {"HELLO": [1, 40], "BYE": [1, 20], "RESULT": [2, 400], "ask": [1, 300], "other": [1, 5]},
           "inbound": {"agent": [2, 600], "human": [1, 30], "event": [1, 40], "envelope": [4, 800]},
           "polls": [4, 1], "inject": {"check": [1, 200], "digest": [1, 700]}}
    lines = [{"v": "0.101.0", "min": 10}, {"v": "0.102.0", "sid": "a" * 12, "min": 10, **new},
             {"v": "0.102.0", "sid": "b" * 12, "min": 10, **new}, {"v": "0.102.0", "min": 5}]
    rows = {r["version"]: r for r in stats.report(lines)}
    assert rows["0.101.0"]["traffic"] is None
    t = rows["0.102.0"]["traffic"]
    assert (t["lines"], t["of"]) == (2, 3)
    assert t["posts"]["RESULT"] == [4, 800] and t["polls"] == 8 and t["empty_polls"] == 2
    # Overhead: HELLO, BYE, other (3 items, 65), event (1, 40), envelope (800, no items),
    # hook texts (2, 900), the empty poll (1 item); twice.
    assert t["overhead"] == [2 * (3 + 1 + 2 + 1), 2 * (65 + 40 + 800 + 900)]
    assert t["coordination"] == [2 * (2 + 1 + 2 + 1), 2 * (400 + 300 + 600 + 30)]
    assert t["empty_polls_pct"] == 25 and t["overhead_chars_pct"] == round(1805 * 100 / (1805 + 1330))
    assert stats.traffic_summary(lines) == t | {"of": 4}
    assert stats.traffic_summary([{"v": "0.101.0"}]) is None
    # Every key of the fixed lists has a category; the mapping lives on the reader's side.
    assert set(stats.CATEGORY_OF["post_words"]) == stats.POST_WORDS
    assert set(stats.CATEGORY_OF["inbound"]) == stats.INBOUND_KEYS
    assert set(stats.CATEGORY_OF["inject"]) == stats.INJECT_KINDS


def test_every_post_of_the_server_is_counted():
    """RT-6.9 step 1: every chat post an MCP server module makes notes `post` with its word
    (or `other`) just before it: none of the server's own posts is missing from `posts`
    and `post_words`. Leaves out the chat adapters themselves, the STATS lines (to a
    channel no agent reads) and the login's HTTP calls."""
    import re
    from pathlib import Path

    src = Path(stats.__file__).parent
    skip = {"port.py", "nats_port.py", "natsbus.py", "compose.py", "login.py", "stats.py"}
    missing = []
    for f in sorted(src.glob("*.py")):
        if f.name in skip:
            continue
        lines = f.read_text().splitlines()
        for i, line in enumerate(lines):
            if re.search(r"\b(?:self\.)?client\.post\(", line) and "def " not in line:
                if not any('stats.record("post"' in x for x in lines[max(0, i - 10):i + 1]):
                    missing.append(f"{f.name}:{i + 1}")
    assert missing == []


async def test_the_servers_own_posts_count_as_other(monkeypatch):
    """RT-6.9 step 1: the answer on departed or absent agents is the server's own post."""
    from types import SimpleNamespace

    from choirbus import departed, lease

    posted = []

    class Client:
        permalink_base, work_channel_name = "https://x", "agents"

        async def post(self, text, **kw):
            posted.append(text)

    async def here(*a, **kw):
        return False

    monkeypatch.setattr(lease, "crown_here", here)
    monkeypatch.setattr(departed, "reply_text", lambda *a: "agent-x left the bus")
    await departed.tell(Client(), SimpleNamespace(thread="r", channel_id="c"), UID, [])
    assert posted and [(e["w"], e["chars"]) for e in _events() if e["k"] == "post"] == [("other", len(posted[0]))]


async def test_a_counter_that_fails_never_fails_wait_for_events(monkeypatch):
    """RT-6.9: the poll's counting is bookkeeping: should it raise, the events still go out."""
    class Inbox:
        pending = 0
        people_wait = False

        def unjudged(self, event):
            return False

        async def claim(self, timeout_sec, max_events):
            return []

        async def ack(self, events):
            pass

    def boom(*a, **kw):
        raise OSError("disk full")

    async def nothing(*a, **kw):
        return None

    async def no_items(events, raw=False):
        return []

    monkeypatch.setattr(server, "_get_inbox", lambda: Inbox())
    monkeypatch.setattr(server, "_event_items", no_items)
    for name in ("_note_delivered", "_note_unanswered", "_crown_events",
                 "_compact_bystander"):
        monkeypatch.setattr(server, name, nothing)
    monkeypatch.setattr(server, "_confirmed", None)
    monkeypatch.setattr(stats, "record", lambda kind, **v: boom() if kind == "poll" else None)
    assert json.loads(await server.wait_for_events(timeout_sec=0)) == []


SPLIT_TOK = {"req": 50, "bus_req": 9, "fixed": 1000,
             "all": {"in": 1000, "read": 80_000, "w5m": 2000, "w1h": 1000, "out": 3000},
             "bus": {"in": 400, "read": 9000, "w5m": 800, "w1h": 0, "out": 900},
             "ovh": {"in": 100, "read": 8000, "w5m": 200, "w1h": 0, "out": 400},
             "coord": {"in": 300, "read": 1000, "w5m": 600, "w1h": 0, "out": 500},
             "req_ovh": 4, "req_coord": 6, "m": 1}


def test_the_token_split_decodes_within_its_bounds_and_drops_unknown_keys():
    """RT-6.9 step 2, RT-6.43 step 7: tok.ovh and tok.coord pass the strict decoder as
    objects of numbers 0 to NUM_MAX, req_ovh, req_coord and m as numbers; a token type or
    a key outside the lists is left out, never shown; another shape drops the line."""
    tok = SPLIT_TOK | {"ovh": SPLIT_TOK["ovh"] | {"peer": 7}, "per_agent": {"x": 1}}
    got = stats.decode_line(json.dumps({"v": "0.103.0", "tok": tok}).encode())["tok"]
    assert got == SPLIT_TOK
    for bad in ({"ovh": {"in": -1}}, {"coord": {"out": 10**13}}, {"coord": 5}, {"m": 1.5},
                {"req_ovh": True}, {"ovh": {"in": [1, 2]}}):
        with pytest.raises(stats.LineError):
            stats.decode_line(json.dumps({"v": "0.103.0", "tok": SPLIT_TOK | bad}).encode())
    big = {k: 10**12 for k in overhead.KEYS}
    line = {"v": "0.103.0", "sid": "3f9a1c2b7d4e", "rt": "claude-code", "tok": {
        "req": 10**12, "bus_req": 10**12, "fixed": 10**12, "skill": 1, "all": big, "bus": big,
        "ovh": big, "coord": big, "req_ovh": 10**12, "req_coord": 10**12, "m": 1}}
    body = stats.nats_body(line)
    assert body is not None and len(body) <= stats.NATS_BODY_MAX
    assert len(json.dumps(line["tok"], separators=(",", ":"))) < 600   # RT-6.9: a whole tok at its bounds


def test_the_report_splits_the_tokens_by_category():
    """RT-6.9 step 3: the tokens by category, an estimate: task work the remainder per
    token type, shares in raw tokens and input-token equivalents; lines without the split
    (older publishers, other harnesses) count in the coverage and leave a version n/a,
    never 0; forged values stay within 0 to 100 %."""
    lines = [{"v": "0.102.0", "rt": "claude-code", "tok": {"req": 5, "all": {"in": 10}}},
             {"v": "0.103.0", "sid": "a" * 12, "rt": "claude-code", "min": 60, "crown_sec": 3600,
              "tok": SPLIT_TOK},
             {"v": "0.103.0", "sid": "b" * 12, "rt": "opencode", "min": 60},
             {"v": "0.103.0", "sid": "c" * 12, "rt": "claude-code", "min": 60, "crown_sec": 0,
              "tok": {"all": {"in": 10}, "ovh": {"in": 50}, "coord": {"in": 50}, "m": 1}}]
    rows = {r["version"]: r for r in stats.report(lines)}
    assert rows["0.102.0"]["split"] is None
    s = rows["0.103.0"]["split"]
    assert (s["lines"], s["of"], s["harnesses"], s["estimated"]) == (2, 3, ["claude-code"], True)
    assert s["types"]["overhead"]["in"] == 110 and s["types"]["coordination"]["in"] == 300
    assert s["types"]["task"] == {"in": 600, "read": 71_000, "w5m": 1200, "w1h": 1000, "out": 2100}
    assert s["raw"] == {"task": 75_900, "overhead": 8710, "coordination": 2400}
    assert s["eq"]["overhead"] == round(110 + 800 + 250 + 2000)
    assert all(0 <= p <= 100 for p in (*s["eq_pct"].values(), *s["raw_pct"].values()))
    assert (s["req_ovh"], s["req_coord"]) == (4, 6)
    roles = {r["role"]: r["split"] for r in rows["0.103.0"]["roles"]}
    assert roles["coordinator"]["lines"] == 1 and roles["unknown"] is None
    assert stats.split_summary(lines) == s | {"of": 4}
    # Another method's lines are kept apart: not summed, counted in the coverage only.
    assert stats.split_summary([lines[1] | {"tok": SPLIT_TOK | {"m": 2}}]) is None


# --- RT-6.9 steps 1 to 3: the token split of OpenCode and pi (#139 stage 2b) -------------------

def _usage(**v):
    e = dict.fromkeys(stats.USAGE_FIELDS, 0) | v
    stats.record("usage", **e)


def test_usage_events_fold_into_tok_with_the_bus_head():
    """RT-6.9 step 2: without a transcript the server reads, the plugin's usage events of the
    part make `tok`: their sums, cache write as 5 min, plus the bus's fixed head as overhead
    per request in the uncovered input, cache read first; no measure by cause (`bus`,
    `bus_req`, `fixed`, `skill`)."""
    _usage(req=2, req_ovh=1, a_in=500, a_read=10_000, a_w=300, a_out=200,
           o_in=50, o_read=1000, o_w=30, o_out=20, c_in=100, c_read=2000, c_w=60, c_out=40,
           h_in=350, h_read=7000, h_w=210)
    _usage(req=1, req_coord=1, a_in=100, a_read=5000, a_out=50, c_in=80, c_out=10, h_read=3000)
    s = stats.summary("0.103.0", overhead.Fixed(2000, 2000, 22000))   # head 1000 tokens per request
    assert s["tok"] == {
        "req": 3, "req_ovh": 1, "req_coord": 1, "m": overhead.METHOD,
        "all": {"in": 600, "read": 15_000, "w5m": 300, "w1h": 0, "out": 250},
        "ovh": {"in": 50, "read": 1000 + 3000, "w5m": 30, "w1h": 0, "out": 20},
        "coord": {"in": 180, "read": 2000, "w5m": 60, "w1h": 0, "out": 50}}
    assert stats.decode_line(stats.nats_body(s) or b"")["tok"] == s["tok"]


def test_the_head_goes_only_into_the_uncovered_input():
    """RT-6.9 step 2: the head goes into the input the plugin's segments did not cover, cache
    read, then cache write, then fresh input, never beyond it; the rest is dropped. A part
    whose context was rewritten (write-heavy) gets its head in cache write, not in cache read
    or fresh input it does not have uncovered. Without the fixed sizes no head; a part
    without requests has no tok."""
    _usage(req=2, a_in=1000, a_read=500, a_w=3000, a_out=10, h_in=800, h_read=500, h_w=2000,
           o_w=100, c_in=100)
    tok = stats.summary("0.103.0", overhead.Fixed(4000, 4000, 0))["tok"]    # head 2000 per request
    assert (tok["ovh"]["read"], tok["ovh"]["w5m"], tok["ovh"]["in"]) == (500, 100 + 2000, 800)
    assert all(tok["ovh"][k] + tok["coord"][k] <= tok["all"][k] for k in overhead.KEYS)
    stats._path().unlink()
    _usage(req=1, a_read=9000, a_in=500, h_read=100)                         # room, but only 100 uncovered
    tok = stats.summary("0.103.0", overhead.Fixed(4000, 4000, 0))["tok"]
    assert (tok["ovh"]["read"], tok["ovh"]["in"]) == (100, 0)
    stats._path().unlink()
    _usage(req=1, a_read=1000, o_read=10, h_read=900)
    assert stats.summary("0.103.0")["tok"]["ovh"]["read"] == 10
    stats._path().unlink()
    _usage(req=0)
    assert "tok" not in stats.summary("0.103.0", overhead.Fixed(4000, 4000, 0))


def test_the_head_is_what_the_harness_sends(monkeypatch):
    """RT-6.9 step 2: the head per harness, from a small explicit table: pi sends the bus's
    tool docs but not its MCP instructions (direct exposure); OpenCode and any other harness
    both."""
    fixed = overhead.Fixed(instructions=3000, tools=5000, skill=22000)
    assert stats.HEAD_PARTS == {"pi": ("tools",)}
    assert stats.head_chars(fixed, "pi") == 5000
    assert stats.head_chars(fixed, "opencode") == stats.head_chars(fixed, "other") == 8000
    for client, ovh_read in (("pi", 5000 // 4), ("opencode", 8000 // 4)):
        monkeypatch.setattr(stats, "_client_name", client)
        _usage(req=1, a_read=10_000, h_read=9000)
        assert stats.summary("0.103.0", fixed)["tok"]["ovh"]["read"] == ovh_read
        stats._path().unlink()


def test_a_usage_event_counts_in_the_part_it_arrived_in():
    """RT-6.9 step 2: usage events are not carried over a cut; the next part has its own."""
    now = int(time.time())
    _write_events({"k": "turn", "t": now - stats.PART_SEC - 100, "by": "human"},
                  {"k": "turn_end", "t": now - stats.PART_SEC - 50})
    _usage(req=1, a_in=10)
    one = stats.cut("0.103.0", overhead.Fixed(0, 0, 0), now=now)
    assert one["tok"]["all"]["in"] == 10
    assert not any(e.get("k") == "usage" for e in _events())
    _usage(req=2, a_in=7)
    assert stats.summary("0.103.0", overhead.Fixed(0, 0, 0))["tok"]["req"] == 2


def test_a_usage_line_counts_in_the_split_not_in_the_bus_share():
    """RT-6.9 step 3: a line whose tok came from usage events (no `tok.bus`) counts in the
    tokens by category (method 1) and stays out of the bus share by cause, never a 0 % there."""
    usage_tok = {"req": 3, "req_ovh": 1, "req_coord": 1, "m": 1,
                 "all": {"in": 600, "read": 15_000, "w5m": 300, "w1h": 0, "out": 250},
                 "ovh": {"in": 50, "read": 4000, "w5m": 30, "w1h": 0, "out": 20},
                 "coord": {"in": 180, "read": 2000, "w5m": 60, "w1h": 0, "out": 50}}
    lines = [{"v": "0.103.0", "sid": "a" * 12, "rt": "opencode", "min": 60, "tok": usage_tok},
             {"v": "0.103.0", "sid": "b" * 12, "rt": "claude-code", "min": 60, "tok": SPLIT_TOK}]
    row = stats.report(lines)[0]
    assert row["split"]["lines"] == 2 and row["split"]["harnesses"] == ["claude-code", "opencode"]
    assert row["tok"]["sessions"] == 1 and row["tok"]["req"] == SPLIT_TOK["req"]
    only = stats.report(lines[:1])[0]
    assert only["tok"] is None and only["split"]["types"]["overhead"]["read"] == 4000


class _NatsHome:
    """A client over NATS with no Mattermost token (plan B piece 13)."""
    token = ""
    session = None
    work_channel_name = "home"

    async def join_channel(self, name):  # pragma: no cover - must not be called
        raise AssertionError("no chat read or post over NATS")


def _piece_13(monkeypatch):
    sent = []

    async def publish(body):
        sent.append(json.loads(body))

    monkeypatch.setattr(stats, "nats_publish", publish)
    monkeypatch.setattr(stats, "_unpublished", [])
    monkeypatch.setattr(stats, "final_nats", None)
    return sent


async def test_rt_6_43_piece_13_a_part_goes_on_nats_alone(monkeypatch):
    """RT-6.43 step 7, plan B piece 13: no token, no channel join, no chat line; the part is
    published on NATS by the heartbeat's tick."""
    sent = _piece_13(monkeypatch)
    now = int(time.time())
    _write_events({"k": "turn", "t": now - stats.PART_SEC - 5, "by": "human"})
    monkeypatch.setattr(stats, "_source", lambda: ("0.104.0", None))
    assert 0 < await stats.tick(_NatsHome(), UID) <= stats.PART_SEC
    assert [p["v"] for p in sent] == ["0.104.0"]


def test_rt_6_43_piece_13_the_last_part_is_not_posted_and_the_files_go(monkeypatch, state):
    """Plan B piece 13: end() posts nothing to the chat (the last part went on NATS) and
    removes the counter file as before."""
    _piece_13(monkeypatch)
    monkeypatch.setattr(stats, "final_nats", "published")
    stats.record("turn")
    data = stats.summary("0.104.0")
    assert stats.end(data) == "last part on NATS"
    assert not (state / "choirbus" / f"stats-{UID}.jsonl").exists()


async def test_rt_6_43_piece_13_tick_logs_by_the_answer(monkeypatch, caplog):
    """Plan B piece 13: a part whose publish failed is not logged as published."""
    import logging
    _piece_13(monkeypatch)
    now = int(time.time())
    _write_events({"k": "turn", "t": now - stats.PART_SEC - 5, "by": "human"})
    monkeypatch.setattr(stats, "_source", lambda: ("0.104.0", None))

    async def down(body):
        raise OSError("down")

    monkeypatch.setattr(stats, "nats_publish", down)
    with caplog.at_level(logging.INFO):
        await stats.tick(_NatsHome(), UID)
    assert "not on NATS yet (kept)" in caplog.text and "published on NATS\n" not in caplog.text.replace("not published on NATS", "")


# --- plan B gate 7: a session without a Mattermost bot (RT-6.43 step 7, RT-6.9 step 2) ---

async def test_rt_6_9_bot_less_day_part_goes_on_nats_not_to_the_chat(monkeypatch):
    """RT-6.9 step 2: a bot-less session's day part is published on NATS even with piece 13 off,
    and nothing is joined or posted in the chat (the fake client raises on both)."""
    sent = _piece_13(monkeypatch)
    now = int(time.time())
    _write_events({"k": "turn", "t": now - stats.PART_SEC - 5, "by": "human"})
    monkeypatch.setattr(stats, "_source", lambda: ("0.104.0", None))
    assert 0 < await stats.tick(_NatsHome(), UID) <= stats.PART_SEC
    assert [p["v"] for p in sent] == ["0.104.0"]


async def test_rt_6_43_the_last_part_goes_on_nats_once(monkeypatch):
    """RT-6.43 step 7 (#542): the lifespan's end and a signal's exit work may both try the last
    part; once it was published it is not sent again."""
    sent = _piece_13(monkeypatch)

    monkeypatch.setattr(server, "_client", object())
    monkeypatch.setattr(server, "_exit_handled", False)
    stats.record("turn")
    await server._final_stats_on_nats()
    await server._final_stats_on_nats()
    assert len(sent) == 1 and sent[0]["final"] and stats.final_nats == "published"


# --- the missing rows of the six functions, green before their splits --------------------

def test_a_skewed_clocks_wait_counts_zero_never_below():
    """A `wait` below 0 (a skewed clock) counts 0: the sum never goes negative,
    and the answer still falls into the first bucket."""
    events = [{"k": "ask", "t": 100, "id": "q1"}, {"k": "answer", "t": 200, "id": "q1", "wait": -50}]
    got = stats._asks(events, 300.0)
    assert (got["asks"], got["asks_answered"], got["ask_wait_sec"]) == (1, 1, 0)
    assert got["ask_waits"] == [1, 0, 0, 0, 0, 0] and got["asks_open"] == 0


def test_an_ask_or_answer_without_an_id_is_ignored():
    """No id: no question to count. The ask without one is neither posted nor
    open, the answer without one answers nothing."""
    events = [{"k": "ask", "t": 100}, {"k": "answer", "t": 200, "wait": 30},
              {"k": "ask", "t": 100, "id": "q1"}]
    got = stats._asks(events, 300.0)
    assert (got["asks"], got["asks_answered"], got["asks_open"]) == (1, 0, 1)
    assert got["ask_open_sec"] == 200 and got["ask_open_max_sec"] == 200


def test_an_answer_whose_ask_is_not_in_the_part_counts_as_answered():
    """The union of posted and answered: an answer whose question is not in the
    part (closed in an earlier one, not carried, not marked `coord`) counts as
    answered here and is never open."""
    events = [{"k": "answer", "t": 200, "id": "q9", "wait": 30}]
    got = stats._asks(events, 300.0)
    assert (got["asks"], got["asks_answered"], got["ask_wait_sec"]) == (1, 1, 30)
    assert got["asks_open"] == 0 and got["ask_open_sec"] == 0 and got["ask_open_max_sec"] == 0


def test_a_second_answer_to_the_same_ask_saves_once():
    """`_saved` sees each answer once: a second answer to the same ask is no
    second idle answer and saves nothing more."""
    events = [{"k": "ask", "t": 100, "id": "q1"},
              {"k": "answer", "t": 200, "id": "q1", "at": 200},
              {"k": "answer", "t": 300, "id": "q1", "at": 300},
              {"k": "turn", "t": 400, "by": "human"}]
    got, pending = stats._saved(events)
    assert got == {"asks_idle": 1, "saved_n": 1, "saved_sec": 200, "saved_max_sec": 200}
    assert pending == []


def test_a_coord_ask_answered_while_idle_is_not_idle():
    """A question to the 👑 is no wait for a human: answered while the terminal
    was idle, it saves nothing."""
    events = [{"k": "ask", "t": 100, "id": "q1", "coord": 1},
              {"k": "answer", "t": 200, "id": "q1", "at": 200},
              {"k": "turn", "t": 400, "by": "human"}]
    got, pending = stats._saved(events)
    assert got == {"asks_idle": 0, "saved_n": 0, "saved_sec": 0, "saved_max_sec": 0}
    assert pending == []


def test_an_answer_whose_ask_is_not_in_the_part_saves_nothing():
    """An answer without its ask in the part is not an idle answer (and not a
    `saving` event either): nothing saved, nothing pending."""
    events = [{"k": "answer", "t": 200, "id": "q9", "at": 200},
              {"k": "turn", "t": 400, "by": "human"}]
    got, pending = stats._saved(events)
    assert got == {"asks_idle": 0, "saved_n": 0, "saved_sec": 0, "saved_max_sec": 0}
    assert pending == []


def test_the_servers_own_hand_over_wakes_no_turn():
    """A `heard` with neither agent nor human (the server's own event) is no
    hand-over: the bus turn it precedes counts in neither class."""
    stats.record("heard", agent=0, human=0, trusted=0, other=0, pushed=1)
    stats.record("turn", by="bus")
    stats.record("turn_end")
    s = stats.summary("0.91.1")
    assert (s["bus_turns"], s["bus_turns_agent"], s["bus_turns_human"]) == (1, 0, 0)


def test_an_advice_without_an_id_answers_no_question():
    events = [{"k": "ask", "t": 100, "id": "q1", "coord": 1}, {"k": "advice", "t": 200}]
    got = stats._settled(events, events)
    assert (got["asks_crown"], got["asks_crown_answered"]) == (1, 0)


def test_an_answer_without_an_id_is_no_human_answer():
    events = [{"k": "answer", "t": 200, "wait": 30}]
    got = stats._settled(events, events)
    assert got["human_answers"] == 0


def test_two_tasks_done_without_an_id_count_as_two():
    """No id: no thread to dedup by, so each event counts once (the id-less key
    is the event's own identity)."""
    events = [{"k": "task_done", "t": 100}, {"k": "task_done", "t": 200}]
    got = stats._settled(events, events)
    assert (got["tasks_agent_only"], got["tasks_with_human"]) == (2, 0)


def test_allowed_passes_what_it_does_not_list_through():
    """An unlisted key and a value that is not an object pass through unchanged;
    the filtering happens only below the listed keys."""
    assert stats._allowed("min", 5) == 5
    assert stats._allowed("post_words", 5) == 5
    assert stats._allowed("post_words", {"TASK": [1, 2], "secret": [3, 4]}) == {"TASK": [1, 2]}


def test_allowed_filters_the_token_types_below_every_tok_object():
    """The types below `tok.all`, `tok.bus`, `tok.ovh` and `tok.coord` are
    filtered like the keys beside them, each object on its own."""
    tok = {"req": 3, "all": {"in": 10, "peer": 7}, "bus": {"read": 5, "peer": 7},
           "ovh": {"in": 2}, "coord": {"out": 1, "peer": 7}, "m": 1}
    assert stats._allowed("tok", tok) == {"req": 3, "all": {"in": 10}, "bus": {"read": 5},
                                          "ovh": {"in": 2}, "coord": {"out": 1}, "m": 1}


def test_the_split_names_a_line_without_a_runtime_other():
    line = {"v": "0.103.0", "min": 60,
            "tok": {"req": 7, "m": 1, "all": {"in": 10}, "ovh": {"in": 2}, "coord": {"in": 3}}}
    got = stats._split_of([line])
    assert got["harnesses"] == ["other"]
    assert (got["req"], got["lines"], got["of"]) == (7, 1, 1)
    assert got["raw"] == {"task": 5, "overhead": 2, "coordination": 3}


def test_the_split_of_all_zero_tokens_gives_no_shares():
    """Shares are None, never 0, when there is nothing to share out."""
    line = {"v": "0.103.0", "rt": "claude-code", "min": 60,
            "tok": {"req": 0, "m": 1, "all": {"in": 0}, "ovh": {"in": 0}, "coord": {"in": 0}}}
    got = stats._split_of([line])
    assert got["raw"] == {"task": 0, "overhead": 0, "coordination": 0}
    assert got["raw_pct"] == {"task": None, "overhead": None, "coordination": None}
    assert got["eq_pct"] == {"task": None, "overhead": None, "coordination": None}


def test_a_turn_woken_by_several_hand_overs_counts_the_humans_too():
    """RT-6.9: what woke a bus turn is read from every hand-over since the turn before it ended,
    not from the first one — an agent's push and then a human's post is the human's."""
    events = [
        {"k": "turn", "t": 100.0, "by": "human"},
        {"k": "turn_end", "t": 200.0},
        {"k": "heard", "t": 210.0, "agent": True},
        {"k": "heard", "t": 220.0, "human": True},
        {"k": "turn", "t": 300.0, "by": "bus"},
    ]
    assert stats._woke(events, 4) == (True, True)


def test_a_hand_over_only_in_a_later_turn_does_not_wake_this_one():
    """The first hand-over is looked for up to the next turn, not past it: what came after a turn
    ended woke that one, not this."""
    events = [
        {"k": "turn", "t": 100.0, "by": "bus"},
        {"k": "turn_end", "t": 150.0},
        {"k": "heard", "t": 200.0, "human": True},
        {"k": "turn", "t": 300.0, "by": "bus"},
    ]
    assert stats._first_wake_after(events, 0) == []
    assert stats._woke(events, 0) is None


def test_the_advice_is_looked_for_in_all_events_not_only_the_counted_ones():
    """RT-6.9 step 2: a question to the 👑 may be answered in a part that is not this one — the
    advice is looked for in the whole session, the questions only in what this part counted."""
    ask = {"k": "ask", "t": 100.0, "id": "p1", "coord": True}
    figures = stats._questions_settled([ask], [{"k": "advice", "t": 50.0, "id": "p1"}, ask])
    assert (figures["asks_crown"], figures["asks_crown_answered"], figures["asks_human"]) == (1, 1, 0)


def test_the_first_closing_of_a_thread_decides_whether_a_human_was_in_it():
    """A thread closed twice counts once, as it was closed first: the first `task_done` decides."""
    counted = [
        {"k": "task_done", "t": 100.0, "id": "th1"},
        {"k": "task_done", "t": 200.0, "id": "th1", "human": True},
    ]
    figures = stats._tasks_settled(counted)
    assert (figures["tasks_agent_only"], figures["tasks_with_human"]) == (1, 0)


def test_a_negative_overhead_or_coordination_count_counts_zero():
    """RT-6.9: the overhead is held to the total and the coordination to the rest, and neither may
    come out negative — a forged negative counts as none, never as task work handed back."""
    assert stats._split_type({"all": {"in": 10}, "ovh": {"in": -5}, "coord": {"in": 3}}, "in") == (10, 0, 3)
    assert stats._split_type({"all": {"in": 10}, "ovh": {"in": 4}, "coord": {"in": -2}}, "in") == (10, 4, 0)
