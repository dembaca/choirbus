"""A field that holds tool-call markup is refused, naming the field (RT-6.14 step 11, #992).
A model that wrote its call badly left `</recommendation>` and the next argument as
`<parameter name="decision">` in one value; the server took it and the ask reached the
owner with that text. Markup in a code span is quoted on purpose and goes through."""

import json

import pytest

from choirbus import remnants, server

from fakes import FakeChat

BOT = "b" * 26
HUMAN = "h" * 26
BAD = 'ja, mit Schritt 1.</recommendation>\n<parameter name="decision">Go?'


class _Client(FakeChat):
    def __init__(self):
        super().__init__(uid=BOT, username="agent-vtpm-hogan-1", trusted={HUMAN: "dembaca"},
                         names={HUMAN: "dembaca"}, channel="proj-vtpm", post_id="a" * 26)

    async def add_reaction(self, post_id, emoji):
        pass


@pytest.fixture
def chat(monkeypatch):
    c = _Client()
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    for v in ("CB_RESPONSIBLE_HUMAN", "CB_AGENT_KIND"):
        monkeypatch.delenv(v, raising=False)
    return c


def test_the_check_finds_a_parameter_tag_and_a_closing_field_tag():
    assert "recommendation" in remnants.find({"recommendation": BAD}, ("recommendation", "decision"))
    assert remnants.find({"m": "x </parameter> y"})
    assert remnants.find({"m": "x </ Message >"}, ("message",))
    assert remnants.find({"m": '<PARAMETER NAME="a">'})
    # the tags with a namespace prefix, and the call's own wrapper tags
    assert remnants.find({"m": 'x </ns:parameter>'})
    assert remnants.find({"m": '<ns:parameter name="a">'})
    assert remnants.find({"m": 'x </invoke> y'}) and remnants.find({"m": '<ns:invoke name="a">'})
    assert remnants.find({"m": 'x </function_calls>'})
    # a span or fence left open hides nothing: that is what a spilled field looks like
    assert remnants.find({"message": "``` never closed\n</message>"}, ("message",))
    assert remnants.find({"message": 'run `make</message>\n<parameter name="kind">use `x` '}, ("message",))


def test_it_leaves_alone_what_is_no_remnant_or_is_quoted():
    assert remnants.find({"message": "a <b>tag</b> and 1 < 2 > 0"}, ("message",)) == ""
    assert remnants.find({"message": "the field </other> is not ours"}, ("message",)) == ""
    assert remnants.find({"message": 'quote `<parameter name="x">` here'}, ("message",)) == ""
    assert remnants.find({"message": 'fence:\n```\n<parameter name="x">\n</message>\n```\nend'}, ("message",)) == ""
    assert remnants.find({"message": "`a` then </message>"}, ("message",))  # outside the span


@pytest.mark.asyncio
async def test_ask_human_refuses_each_text_field_and_posts_nothing(chat):
    for field in ("need", "context", "recommendation", "decision", "where"):
        args = {"need": "Go?", field: BAD}
        out = json.loads(await server.ask_human(**args))
        assert out["posted"] is False and out["refused"].startswith(field + ":"), (field, out)
    out = json.loads(await server.ask_human(need="Go?", answers=["go", BAD]))
    assert out["posted"] is False and out["refused"].startswith("answers:")
    assert chat.posted == []


@pytest.mark.asyncio
async def test_ask_human_takes_the_markup_in_a_code_span(chat):
    out = json.loads(await server.ask_human(need="Go?", recommendation='Write `</recommendation>` as is.'))
    assert "refused" not in out and len(chat.posted) == 1


@pytest.mark.asyncio
async def test_post_message_and_reply_in_thread_refuse_and_post_nothing(chat):
    out = json.loads(await server.post_message("fertig</message>\n<parameter name=\"kind\">DONE"))
    assert out["posted"] is False and out["refused"].startswith("message:")
    out = json.loads(await server.reply_in_thread("c" * 26, "ok </parameter>"))
    assert out["posted"] is False and out["refused"].startswith("message:")
    assert chat.posted == []


@pytest.mark.asyncio
async def test_resolve_ask_refuses_a_note_with_remnants_and_closes_nothing(chat):
    out = json.loads(await server.resolve_ask("a" * 26, note="done </note>"))
    assert out["posted"] is False and out["refused"].startswith("note:")
    assert chat.posted == []


@pytest.mark.asyncio
async def test_a_queued_ask_is_withdrawn_whatever_the_note_says(chat):
    """A `q-` ask is withdrawn and the note thrown away, so it is not checked (RT-6.14 step 11)."""
    out = json.loads(await server.resolve_ask("q-12345678", note="done </note>"))
    assert out["queued"] is True and "refused" not in out and chat.posted == []
