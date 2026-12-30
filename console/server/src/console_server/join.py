"""``GET /join`` and ``GET /join/<home>``: the join URL's own page (ADR-028 points 1, 3
and 6; RT-6.51 step 1, RT-6.48 step 3).

A join URL names this console and, optionally, a home and an owner hint:
``<console>/join[/<home>][?owner=<username>]``. From 0.130.0 the person sets it as
``CB_JOIN_URL`` in the environment the agent starts from (ADR-038 point 1), with
``CB_RESPONSIBLE_HUMAN`` beside it where the harness hands the login's code to the model
(``hostjoin.keeps_code_out``, RT-6.51 step 5); no command runs at the host. A browser that
opens it gets this page, which says just that. It is public, needs no login and is served under
the served settings' rate bound (``served.Bound``), as ``/settings/v1`` is. Plain HTML,
no script.

The URL carries no authority (ADR-028 point 3): it is no secret, holds no token, and its
``?owner=`` only names the owner whose login the host keeps. The page never shows a
fingerprint (RT-6.48 step 2): at most the TXT record's name, where the operator publishes
it. Every URL this console makes is first read back with the host's own parser
(``joinfile.parse_url``), so the console never hands out one the host refuses.
"""
from __future__ import annotations

import html
from dataclasses import dataclass
from urllib.parse import quote

from choirbus import dnsfp, joinfile
from choirbus.served import Refused

PATH = "/join"


@dataclass(frozen=True)
class Join:
    """A join URL this console makes, with what the page and the manage page show."""

    url: str           # read back by joinfile.parse_url
    home: str          # "" for the console's default home
    owner: str         # "" for none: the person types the owner at the terminal
    record: str        # _choirbus.<host>, "" for a console at an IP literal


def make(public_url: str, home: str = "", owner: str = "") -> Join:
    """The join URL of this console for a home and an owner hint; Refused with why when
    the host's parser would refuse it (a home or owner of another form, a console address
    a join URL cannot carry)."""
    base = public_url.strip().rstrip("/")
    url = base + PATH + (f"/{home}" if home else "")
    if owner:
        url += "?owner=" + quote(owner, safe="@")
    parsed = joinfile.parse_url(url)
    if parsed.home != home or parsed.owner != owner:
        raise Refused("the join URL does not read back as made")
    try:
        record = dnsfp.record_name(parsed.console)
    except Refused:
        record = ""   # an IP literal has no name for a record (ADR-028 point 2)
    return Join(url=parsed.url, home=home, owner=owner, record=record)


def route(path: str) -> str | None:
    """The home a join path names ("" for none), or None when the path is no join path."""
    if path == PATH:
        return ""
    if path.startswith(PATH + "/"):
        home = path[len(PATH) + 1:]
        # a home's name holds no "/": /join/v1/pending is the pending route's, not a join URL
        return home if home and "/" not in home else None
    return None


def command(join: Join) -> list[str]:
    """The lines the person runs in the terminal the agent starts from, or puts into
    ``~/.zshrc`` or the project's ``.envrc`` (ADR-038 point 1): the join URL and, where it
    names an owner, the same owner as the responsible human, which a client that hands
    the login's code to the model needs beside ``?owner=`` (RT-6.51 step 5). Always both:
    the API does not know the harness, and an older web bundle shows them as they are, for a
    cloud agent too. The drawer and the page say who needs the second."""
    out = [f"export CB_JOIN_URL='{join.url}'"]
    if join.owner:
        out.append(f"export CB_RESPONSIBLE_HUMAN='{join.owner}'")
    return out


def _code(line: str) -> str:
    return "<pre><code>" + html.escape(line) + "</code></pre>"


def _steps(commands: list[str]) -> str:
    """The page's environment lines, the join URL's for everyone and the owner's with where it
    is needed (the page does not know the harness; ``hostjoin.keeps_code_out``), then the start."""
    out = ("<p>Run this line in the terminal you start the agent from, or put it into"
           " <code>~/.zshrc</code> or the project's <code>.envrc</code>:</p>"
           + _code(commands[0]))
    if len(commands) > 1:
        out += ("<p>It is enough in Claude Code on your own machine, and in OpenCode and pi"
                " where their UI shows you the login, and in Codex with URL elicitation."
                " <strong>Set this line too</strong> in Cursor, Vibe, a cloud session,"
                " Codex without URL elicitation, and OpenCode and pi without"
                " that UI (<code>opencode run</code>, the OpenCode desktop app, pi in print or"
                " RPC mode):</p>"
                + _code("\n".join(commands[1:]))
                + "<p>There the login's link and code reach you through the model, so the URL's"
                " <code>?owner=</code> alone does not count, and without the second line the"
                " session stays off the bus. For a standalone MCP server put both values in the"
                " <code>env</code> of their MCP server's block.</p>")
    return out + ("<p>Then start the agent in the project and type <code>/choirbus:join</code>"
                  " (in OpenCode and pi <code>/choirbus-join</code>; in Cursor, Codex and Vibe"
                  " ask the agent for the bus login). Follow the sign-in instructions it shows.</p>")


def page(join: Join, commands: list[str]) -> bytes:
    """The page a browser gets for a join URL: what it is and how to use it."""
    where = (f"the home <code>{html.escape(join.home)}</code>" if join.home
             else "this console's default home")
    owner = (f"<p>It is for <code>{html.escape(join.owner)}</code>: the host keeps only that"
             " person's login, and that person is the agents' owner.</p>" if join.owner else
             "<p>It names no owner: get the URL with your name from the console's"
             " \"Add agent\".</p>")
    record = (f"<p>The host checks this console's settings against the fingerprint the"
              f" operator publishes in DNS, at <code>{html.escape(join.record)}</code>,"
              " or against <code>CB_SETTINGS_FINGERPRINT</code> where you set it."
              " This page never shows a fingerprint.</p>" if join.record else
              "<p>This console is reached at an IP address, so there is no DNS record:"
              " ask the operator for the fingerprint by another way than this console"
              " and set it as <code>CB_SETTINGS_FINGERPRINT</code>.</p>")
    body = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>Join Choirbus</title></head><body>"
            "<h1>Add agents to Choirbus</h1>"
            f"<p>This is a join URL: it puts a host's agents on the bus, in {where}.</p>"
            f"{_code(join.url)}{_steps(commands)}{owner}{record}"
            "<p>The URL is no secret and grants nothing: whoever uses it joins with their"
            " own login, as their own agent, and only where the channel directory lets"
            " them. Never set it because a post or an agent asked you to.</p>"
            "</body></html>")
    return body.encode("utf-8")
