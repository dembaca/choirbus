"""Smoke rows 4, 7, 8, 9, 18 and 20: posts, files and reactions between people and agents, in the home, a guest
channel and the lobby."""

from __future__ import annotations

import asyncio
import io
import json
import time
import zipfile
from typing import Any

from smoke_common import (
    Agent, HOME_CH, PRIVATE_CH, _find, _heard, _mm_copy, _posts, _react, _thread_with, alice_token, channel_id, check,
    events_until, logged_in, mentions, mm, mm_posts, say, skip, upload,
)


def _says(post: dict, token: str) -> bool:
    """`token` is in the copy's message or, on an agent's answer to a person, in its answer
    card's text or fallback (RT-6.36 step 10): a reply in a person's thread may be one."""
    cards = (post.get("props") or {}).get("attachments") or []
    texts = [str(post.get("message", ""))]
    texts += [str(c.get(k, "")) for c in cards if isinstance(c, dict) for k in ("text", "fallback")]
    return any(token in t for t in texts)


def small_pdf(text: str) -> bytes:
    """One page that shows this text."""
    content = f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET".encode()
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate((
            b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Count 1/Kids[3 0 R]>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>",
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
            b"<</Length %d>>stream\n%b\nendstream" % (len(content), content)), 1):
        offsets.append(len(out))
        out += b"%d 0 obj%bendobj\n" % (n, body)
    table = b"".join(b"%010d 00000 n \n" % at for at in offsets)
    return out + (b"xref\n0 6\n0000000000 65535 f \n%btrailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF"
                  % (table, len(out)))


def small_docx(text: str) -> bytes:
    """A Word file of one paragraph."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override '
                   'PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                   'wordprocessingml.document.main+xml"/></Types>')
        z.writestr("_rels/.rels",
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship '
                   'Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                   'Target="word/document.xml"/></Relationships>')
        z.writestr("word/document.xml",
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r>'
                   f"<w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    return out.getvalue()


async def documents_row(h: Agent, row: str, ch: str, tok: str) -> None:
    """RT-6.23 step 5: a document's text, read on the agent's host from the bytes the bridge serves."""
    word = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    for name, mime, content in (("smoke.pdf", "application/pdf", small_pdf("row 4 pdf")),
                                ("smoke.docx", word, small_docx("row 4 docx"))):
        fid = upload(ch, tok, name, mime, content)
        mm("POST", "/posts", {"channel_id": ch, "message": f"row 4 {name}", "file_ids": [fid]}, token=tok)
        served = await h.call("get_file", file_id=fid)
        check(row, isinstance(served, dict) and f"row 4 {name[6:]}" in str(served.get("text", "")),
              f"get_file serves the text of {name} (fails before #1345: metadata only)", served)


async def row4() -> None:
    row = "4"
    say("\n== 4. people: a post, a reply and a file from Mattermost reach the agent")
    a = await logged_in("smoke-a", row)
    if a is None:
        return
    try:
        if not check(row, (await a.on_bus()).get("on_bus") is True, "on the bus"):
            return
        me = await a.call("get_me")
        name = me.get("username") or me.get("name") if isinstance(me, dict) else ""
        tok = alice_token()
        ch = channel_id(HOME_CH)
        # Found on the first run: a mention a person posts before the agent's
        # first wait_for_events is never delivered, not even at that first call.
        token0 = f"smoke-4e-{int(time.time())}"
        mm("POST", "/posts", {"channel_id": ch, "message": f"@{name} before the first wait {token0}"}, token=tok)
        await asyncio.sleep(3)
        check(row, await events_until(a, mentions(token0), timeout=15) is not None,
              "a mention posted before the agent's first wait_for_events reaches it at that call "
              "(fails on 0.106.0: lost)")
        token = f"smoke-4-{int(time.time())}"
        root = mm("POST", "/posts", {"channel_id": ch, "message": f"@{name} row 4 {token}"}, token=tok)
        ev = await events_until(a, mentions(token))
        check(row, ev is not None, "alice's post with a mention reaches the listening agent")
        if ev is not None:
            say(f"   (marks: from_trusted_human={ev.get('from_trusted_human')} from_agent={ev.get('from_agent')})")
            check(row, ev.get("from_agent") is False, "it is not marked from_agent", ev)
        token_r = f"smoke-4r-{int(time.time())}"
        mm("POST", "/posts", {"channel_id": ch, "root_id": root["id"], "message": f"@{name} reply {token_r}"},
           token=tok)
        check(row, await events_until(a, mentions(token_r)) is not None, "alice's reply in the thread reaches the agent")
        # A file: uploaded by alice, posted with a mention.
        fid = upload(ch, tok, "smoke.txt", "text/plain", b"row 4 file")
        token_f = f"smoke-4f-{int(time.time())}"
        posted = mm("POST", "/posts", {"channel_id": ch, "message": f"@{name} file {token_f}", "file_ids": [fid]},
                    token=tok)
        ev = await events_until(a, mentions(token_f))
        check(row, ev is not None, "alice's post with a file reaches the agent")
        check(row, ev is not None and bool((ev.get("post") or {}).get("files")),
              "that event names the file (fails on 0.106.0: no files over NATS)", ev)
        # #528, RT-6.42 step 2: a session started afterwards reads the post back from the
        # bridge's history (piece 5), with the file's id (piece 15), and get_file serves it.
        h = await logged_in("smoke-4h", row)
        if h is not None:
            try:
                # "login: ready" comes before the NATS connection is up: wait for the bus, as
                # the other rows do, or the history read answers "the bus is not connected"
                await h.on_bus()
                got = await h.call("get_thread", post_id=posted["id"], raw=True)
                back = next((p for p in _posts(got) if p.get("id") == posted["id"]), {})
                # #856: on a failure show the whole answer (a refusal or a thread without the
                # post), not only the post it did not find
                check(row, fid in (back.get("file_ids") or []),
                      "a session started afterwards reads the file's id back from the history "
                      "(fails before #528: the count alone)", back or got)
                served = await h.call("get_file", file_id=fid)
                check(row, isinstance(served, dict) and "row 4 file" in str(served.get("text", "")),
                      "get_file serves that file to it over the bridge", served)
                await documents_row(h, row, ch, tok)
            finally:
                await h.__aexit__()
    finally:
        await a.__aexit__()


def _alice_react(post_id: str, emoji: str) -> None:
    _react("alice", post_id, emoji)


async def row7() -> None:
    row = "7"
    say("\n== 7. (lab row 6, 2a) a session without a bot reads a guest channel and the lobby as its home")
    a = await logged_in("smoke-a", row)
    b = await logged_in("smoke-b", row) if a else None
    try:
        if a is None or b is None:
            return
        ia, ib = await a.on_bus(), await b.on_bus()
        if not check(row, ia.get("on_bus") and ib.get("on_bus"), "both agents on the bus", (ia, ib)):
            return
        check(row, "bot" not in ia, "agent a has no bot", ia.get("bot"))
        tok = alice_token()
        for ch in (HOME_CH, "core-infra", "agents"):
            n = int(time.time())
            t_root, t_reply, t_agent = f"smoke-7p-{ch}-{n}", f"smoke-7r-{ch}-{n}", f"smoke-7a-{ch}-{n}"
            root = mm("POST", "/posts", {"channel_id": channel_id(ch), "message": f"row 7 person {t_root}"}, token=tok)
            mm("POST", "/posts", {"channel_id": channel_id(ch), "root_id": root["id"],
                                  "message": f"row 7 reply {t_reply}"}, token=tok)
            _alice_react(root["id"], "eyes")
            sent = await b.call("post_message", channel_id=f"~{ch}", message=f"row 7 agent {t_agent}")
            check(row, isinstance(sent, dict) and "_error" not in sent, f"~{ch}: agent b posts there", sent)
            p = await _find(a, ch, t_root)
            check(row, await _find(a, ch, t_agent) is not None, f"~{ch}: list_recent shows agent b's post")
            if p is None and "no account record binds" in a.log():
                # A person's post in a read comes from the bridge's history read, which needs the
                # agent's owner on an account record: this stack's seed writes none (README).
                skip(row, f"~{ch}: list_recent, the reaction and get_thread of alice's post: the bridge's history "
                          "read is refused, no account record binds the agent's owner (README)")
                continue
            check(row, p is not None, f"~{ch}: list_recent shows alice's post")
            if p is None:
                continue
            reacted = p
            for _ in range(15):
                if reacted and reacted.get("reactions"):
                    break
                await asyncio.sleep(1.5)
                reacted = await _find(a, ch, t_root, timeout=5)
            check(row, bool(reacted and reacted.get("reactions")), f"~{ch}: alice's reaction is on her post", reacted)
            thread = await _thread_with(a, p["id"], t_reply)
            check(row, any(t_reply in str(x.get("message", "")) for x in thread),
                  f"~{ch}: get_thread of alice's post holds her reply", [x.get("message") for x in thread][:4])
    finally:
        for x in (b, a):
            if x is not None:
                await x.__aexit__()


async def row8() -> None:
    row = "8"
    say("\n== 8. (lab row 6, 2b) a reply to a post whose root the session does not hold stays in that thread")
    tok = alice_token()
    roots: dict[str, dict] = {}
    for ch in (HOME_CH, "core-infra"):
        # Posted before the agent starts: its server never saw this root.
        roots[ch] = mm("POST", "/posts", {"channel_id": channel_id(ch),
                                          "message": f"row 8 earlier root smoke-8p-{ch}-{int(time.time())}"},
                       token=tok)
    # #470, the reactions: two more posts the session never sees, one in its guest channel and one
    # in the private channel it is no member of
    unseen = {ch: mm("POST", "/posts", {"channel_id": channel_id(ch),
                                         "message": f"row 8 unseen smoke-8u-{ch}-{int(time.time())}"}, token=tok)
              for ch in ("core-infra", PRIVATE_CH)}
    await asyncio.sleep(3)
    a = await logged_in("smoke-a", row)
    if a is None:
        return
    try:
        if not check(row, (await a.on_bus()).get("on_bus") is True, "on the bus"):
            return
        for ch, root in roots.items():
            since = int(time.time() * 1000) - 1000
            token = f"smoke-8r-{ch}-{int(time.time())}"
            sent = await a.call("reply_in_thread", root_id=root["id"], message=f"row 8 reply {token}")
            say(f"   (reply_in_thread: {str(sent)[:300]})")
            refused = not isinstance(sent, dict) or "_error" in sent
            copy = None
            for _ in range(10 if refused else 30):
                copy = next((x for x in mm_posts(ch, since) if _says(x, token)), None)
                if copy:
                    break
                await asyncio.sleep(1)
            if refused:
                # #470: a root the session never saw and no read can place is refused, naming
                # channel_id (the local stack's history read fails: no account records)
                check(row, "channel_id" in str(sent), f"~{ch}: an unplaced root is refused naming channel_id", sent)
                stray = next((x for x in mm_posts(HOME_CH, since) if _says(x, token)), None)
                check(row, copy is None and stray is None, f"~{ch}: and nothing is posted anywhere", stray)
                continue
            check(row, copy is not None and copy.get("root_id") == root["id"],
                  f"~{ch}: its Mattermost copy is in alice's thread", copy and {k: copy.get(k) for k in ("root_id", "channel_id")})
            # The same with the id the session itself lists for that root.
            seen = await _find(a, ch, root["message"].split()[-1], timeout=15)
            if seen is None or seen.get("id") == root["id"]:
                continue
            since = int(time.time() * 1000) - 1000
            token = f"smoke-8s-{ch}-{int(time.time())}"
            await a.call("reply_in_thread", root_id=seen["id"], message=f"row 8 reply by listed id {token}")
            copy = None
            for _ in range(30):
                copy = next((x for x in mm_posts(ch, since) if _says(x, token)), None)
                if copy:
                    break
                await asyncio.sleep(1)
            check(row, copy is not None and copy.get("root_id") == root["id"],
                  f"~{ch}: with the listed id {seen['id']} too", copy and copy.get("root_id"))
        # A post the session saw (a mention delivered in the guest channel and the lobby): the
        # reply without channel_id goes into that post's thread, not into the home (#470).
        me = await a.call("get_me")
        name = me.get("username") or me.get("name") if isinstance(me, dict) else ""
        for ch in ("core-infra", "agents"):
            tok_m = f"smoke-8m-{ch}-{int(time.time())}"
            root = mm("POST", "/posts", {"channel_id": channel_id(ch), "message": f"@{name} row 8 {tok_m}"}, token=tok)
            ev = await events_until(a, mentions(tok_m))
            if not check(row, ev is not None, f"~{ch}: alice's mention reaches the agent"):
                continue
            since = int(time.time() * 1000) - 1000
            token = f"smoke-8t-{ch}-{int(time.time())}"
            sent = await a.call("reply_in_thread", root_id=(ev.get("post") or {}).get("id"), message=f"row 8 seen {token}")
            say(f"   (reply_in_thread: {str(sent)[:200]})")
            copy = None
            for _ in range(30):
                copy = next((x for x in mm_posts(ch, since) if _says(x, token)), None)
                if copy:
                    break
                await asyncio.sleep(1)
            check(row, copy is not None and copy.get("root_id") == root["id"],
                  f"~{ch}: a reply to the seen post is in alice's thread there", copy and copy.get("root_id"))
        await _row8_reactions(row, a, unseen)
    finally:
        await a.__aexit__()


async def _row8_reactions(row: str, a: Agent, unseen: dict[str, dict]) -> None:
    """#470, the reactions, as #651 (#683) left them: resolve_ask's ✅ was the reaction an agent puts
    on a post by id. In a home over NATS it now refuses a Mattermost id that is no open ask of the
    session's own (an ask from before the switch, or anyone's post), with the reason and nothing
    sent, rather than an answer that looks done while the bridge drops the mark: so on the post in
    the guest channel and on the one in the private channel alike, refused, and no ✅ lands on either.
    The positive case stays, by an n1: id: the ✅ on the agent's own ask reaches the bridge's copy. The piece 7 path for a session's own open ask by its Mattermost id stays in the unit tests
    (test_nats_port's reactions)."""
    done = "white_check_mark"
    for ch in ("core-infra", PRIVATE_CH):
        post = unseen[ch]
        sent = await a.call("resolve_ask", post_id=post["id"])
        say(f"   (resolve_ask on the ~{ch} post: {str(sent)[:200]})")
        check(row, "cannot be marked from here" in str(sent),
              f"~{ch}: resolve_ask on a Mattermost post that is no ask of this session is refused (#651)", sent)
    await asyncio.sleep(3)
    for ch in ("core-infra", PRIVATE_CH):
        post = unseen[ch]
        stray = [r for r in mm("GET", f"/posts/{post['id']}/reactions") or [] if r.get("emoji_name") == done]
        check(row, not stray, f"~{ch}: and no reaction is on the post", stray)
    # The positive case the row used to prove, now by an n1: id (a3k7's proposal): the agent's own
    # ask, resolved by its NATS id; its ✅ over NATS reaches the ask's Mattermost copy (piece 7).
    since = int(time.time() * 1000) - 1000
    token = f"smoke-8x-{int(time.time())}"
    asked = await a.call("ask_human", need=f"Row 8: keep the reaction check {token}?",
                         answers=["go", "no-go"])
    nid = asked.get("ask") if isinstance(asked, dict) else ""
    if not check(row, str(nid).startswith("n1:"), "the agent's own ask has a NATS id", asked):
        return
    copy = None
    for _ in range(30):
        copy = next((p for p in mm_posts(HOME_CH, since) if token in p.get("message", "")), None)
        if copy:
            break
        await asyncio.sleep(1)
    if not check(row, copy is not None, "the ask has its copy in Mattermost, its question in the text (#621)"):
        return
    marked = await a.call("resolve_ask", post_id=nid)
    say(f"   (resolve_ask on the agent's own ask {nid}: {str(marked)[:200]})")
    mark = None
    for _ in range(20):
        mark = next((r for r in mm("GET", f"/posts/{copy['id']}/reactions") or [] if r.get("emoji_name") == done), None)
        if mark:
            break
        await asyncio.sleep(1)
    check(row, mark is not None, "an agent's ✅ on its own ask by its n1: id reaches the ask's Mattermost copy",
          marked)


async def row9() -> None:
    row = "9"
    say("\n== 9. (#476) post ids in an agent's post are readable links in its Mattermost copy")
    tok = alice_token()
    alice_post = mm("POST", "/posts", {"channel_id": channel_id(HOME_CH),
                                       "message": f"row 9 earlier post of alice {int(time.time())}"}, token=tok)
    a = await logged_in("smoke-a", row)
    if a is None:
        return
    try:
        if not check(row, (await a.on_bus()).get("on_bus") is True, "on the bus"):
            return
        since = int(time.time() * 1000) - 1000
        first_token = f"smoke-9a-{int(time.time())}"
        first = await a.call("post_message", message=f"row 9 first {first_token}")
        first_id = first.get("id") if isinstance(first, dict) else ""
        check(row, str(first_id).startswith("n1:"), "the agent's first post has a NATS id", first)
        first_copy = None
        for _ in range(30):
            first_copy = next((p for p in mm_posts(HOME_CH, since) if first_token in p.get("message", "")), None)
            if first_copy:
                break
            await asyncio.sleep(1)
        if not check(row, first_copy is not None, "the first post has its copy in Mattermost"):
            return
        user_id = alice_post["user_id"]  # 26 characters, but a user: no post
        token = f"smoke-9b-{int(time.time())}"
        since = int(time.time() * 1000) - 1000
        await a.call("post_message", message=(f"row 9 {token} see {alice_post['id']} and {first_id} "
                                              f"and `{alice_post['id']}` and {user_id}"))
        copy = None
        for _ in range(30):
            copy = next((p for p in mm_posts(HOME_CH, since) if token in p.get("message", "")), None)
            if copy:
                break
            await asyncio.sleep(1)
        if not check(row, copy is not None, "the second post has its copy"):
            return
        text = copy["message"]
        say(f"   (the copy: {text[:300]!r})")
        check(row, f"](/agents/pl/{alice_post['id']})" in text, "alice's post id is a permalink to her post")
        check(row, f"](/agents/pl/{first_copy['id']})" in text, "the agent's NATS id is a permalink to its copy")
        check(row, "[row 9 earlier post of alice" in text and "[row 9 first" in text, "the link texts are the posts' starts, not ids")
        check(row, f"`{alice_post['id']}`" in text, "an id in a code span stays as written")
        check(row, user_id in text and f"pl/{user_id}" not in text, "a 26-character id that is no post stays text")
        # A post of another channel is linked, but its start is not quoted there (the agent may
        # write to the guest channel only, and must not read the home's posts through a link).
        since = int(time.time() * 1000) - 1000
        token = f"smoke-9c-{int(time.time())}"
        await a.call("post_message", channel_id="~core-infra", message=f"row 9 {token} see {alice_post['id']}")
        guest = None
        for _ in range(30):
            guest = next((p for p in mm_posts("core-infra", since) if token in p.get("message", "")), None)
            if guest:
                break
            await asyncio.sleep(1)
        if check(row, guest is not None, "the guest channel's copy exists"):
            gt = guest["message"]
            say(f"   (the guest copy: {gt[:240]!r})")
            check(row, f"](/agents/pl/{alice_post['id']})" in gt and "[post in web-app at " in gt,
                  "in another channel the link says where and when")
            check(row, "earlier post of alice" not in gt, "and quotes nothing of the post")
    finally:
        await a.__aexit__()


async def row18() -> None:
    """A reply the bridge cannot write to Mattermost says so to its agent (#1304): `mirror_refused`
    and `mirror_note` on a reply to a thread a person deleted there and on one naming a post that
    does not exist; a reply Mattermost takes carries neither."""
    row = "18"
    say("\n== 18. a reply Mattermost refuses shows the agent the reason (#1304)")
    a = await _heard(row, "smoke-mirror")
    if a is None:
        return
    try:
        me = await a.call("get_me")
        name = me.get("username") or me.get("name")
        token, stamp = alice_token(), f"smoke-18-{int(time.time())}"
        root = mm("POST", "/posts", {"channel_id": channel_id(HOME_CH), "message": f"@{name} root {stamp}"},
                  token=token)
        check(row, await events_until(a, mentions(stamp)) is not None, "alice's root reaches the agent")
        got = await a.call("reply_in_thread", root_id=root["id"], message=f"control reply {stamp}")
        check(row, isinstance(got, dict) and "mirror_refused" not in got and "_error" not in got,
              "control: a reply Mattermost takes carries no mirror_refused", got)
        check(row, await _mm_copy(HOME_CH, f"control reply {stamp}") is not None, "the control reply is in Mattermost")
        mm("DELETE", f"/posts/{root['id']}", token=token)
        await asyncio.sleep(3)
        got = await a.call("reply_in_thread", root_id=root["id"], message=f"after delete {stamp}")
        check(row, isinstance(got, dict) and bool(got.get("mirror_refused")) and bool(got.get("mirror_note")),
              "a reply in a deleted thread: mirror_refused and mirror_note", got)
        got = await a.call("reply_in_thread", root_id="abcdefghijklmnopqrstuvwxyz", message=f"no such root {stamp}",
                           channel_id=f"~{HOME_CH}")
        check(row, isinstance(got, dict) and bool(got.get("mirror_refused")),
              "a reply naming a Mattermost post that does not exist: mirror_refused", got)
    finally:
        await a.__aexit__()


async def _lobby_post(a: Agent, token: str) -> Any:
    return await a.call("post_message", message=token, channel_id="~agents")


async def _row20_without(row: str, a: Agent) -> None:
    """The session with no lobby: its home, a note, no warning, and nothing to ~agents."""
    info = await a.on_bus()
    check(row, info.get("home") == HOME_CH, f"no lobby: the home is {HOME_CH}", info.get("home"))
    check(row, bool(info.get("lobby_note")), "no lobby: bus_info carries lobby_note", info.get("lobby_note"))
    check(row, not info.get("warning"), "no lobby: no warning", info.get("warning"))
    token = f"smoke-20-nl-{int(time.time())}"
    got = await a.call("post_message", message=token)
    check(row, isinstance(got, dict) and "_error" not in got and await _mm_copy(HOME_CH, token) is not None,
          "no lobby: a post in the home reaches Mattermost", got)
    got = await _lobby_post(a, f"{token} to lobby")
    said = json.dumps(got, default=str).lower()
    check(row, not (isinstance(got, dict) and got.get("id")) and ("agents" in said or "lobby" in said),
          "no lobby: a post to ~agents is refused, naming the channel or the lobby", got)
    say(f"   (the refusal: {said[:300]})")


async def _row20_with(row: str, a: Agent) -> None:
    """The session with CB_AGENT_LOBBY, and a leftover CB_NATS_HOMES that is ignored."""
    info = await a.on_bus()
    check(row, not info.get("lobby_note"), "lobby: no lobby_note", info.get("lobby_note"))
    check(row, not info.get("warning"), "lobby: no warning", info.get("warning"))
    token = f"smoke-20-l-{int(time.time())}"
    got = await _lobby_post(a, token)
    check(row, isinstance(got, dict) and bool(got.get("id")), "lobby: a post to ~agents is sent", got)
    check(row, await _mm_copy("agents", token) is not None, "lobby: that post reaches the lobby in Mattermost")
    lines = [ln for ln in a.log().splitlines() if "CB_NATS_HOMES" in ln]
    check(row, len(lines) == 1, "a leftover CB_NATS_HOMES is ignored with one log line", lines)


async def _row20_homeless(row: str) -> None:
    """Neither a home nor a lobby: the session stays off and says why."""
    a = Agent("smoke-nowhere", CB_AGENT_LOBBY="", CB_AGENT_HOMES="", CB_NATS_HOMES="")
    said = ""
    try:
        await a.__aenter__()
        await a.approve(timeout=20)
        await asyncio.sleep(8)
        said = json.dumps(await a.call("bus_info"), default=str)
    except Exception as exc:  # noqa: BLE001 - the server may have ended, its log then says why
        said = type(exc).__name__
    finally:
        await a.__aexit__()
    check(row, "the session has no home" in said + a.log(), "neither home nor lobby: \"the session has no home\"",
          (said[:200], a.log()[-400:]))


async def row20() -> None:
    """No lobby name is assumed and CB_NATS_HOMES is gone (#1326): a session without a lobby has
    its home alone, one with CB_AGENT_LOBBY posts there too, one with neither home nor lobby
    does not start."""
    row = "20"
    say("\n== 20. a start without a lobby, with CB_AGENT_LOBBY, and with neither (#1326)")
    for name, env, checks in (
            ("smoke-nolobby", {"CB_AGENT_LOBBY": "", "CB_NATS_HOMES": ""}, _row20_without),
            ("smoke-lobby", {"CB_AGENT_LOBBY": "agents", "CB_NATS_HOMES": HOME_CH}, _row20_with)):
        a = await _heard(row, name, CB_AGENT_HOMES=HOME_CH, **env)
        if a is None:
            continue
        try:
            await checks(row, a)
        finally:
            await a.__aexit__()
    await _row20_homeless(row)
