"""The console's entry for a login that waits (ADR-040 point 3 and 4, RT-6.51 step 12):
the decoder, the bounds, the store and the two routes."""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from console_server import config, joinpending
from console_server.app import Console
from console_server.joinpending import Create, End, Entries, Renew

SITE = "http://127.0.0.1:8747"
ID = "0123456789abcdef0123456789abcdef"


def create(**over: Any) -> dict[str, Any]:
    return {"v": 1, "owner": "nobody", "home": "dev", "host": "mbp-1", "project": "choirbus",
            "harness": "claude-code", **over}


def raw(doc: Any) -> bytes:
    return doc if isinstance(doc, bytes) else json.dumps(doc).encode()


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


# --- the decoder ----------------------------------------------------------------------------

def test_the_three_forms_decode() -> None:
    assert joinpending.decode(raw(create())) == Create("nobody", "dev", "mbp-1", "choirbus", "claude-code")
    assert joinpending.decode(raw({"v": 1, "id": ID})) == Renew(ID)
    assert joinpending.decode(raw({"v": 1, "id": ID, "end": True})) == End(ID)


@pytest.mark.parametrize("doc,field", [
    (b"[]", "body"), (b"{", "body"), (b"\xff", "body"), (b'{"v":1,"v":1,"id":"x"}', "body"),
    ({"v": 1}, "body"), ({**create(), "extra": 1}, "body"), ({"v": 1, "id": ID, "end": True, "x": 1}, "body"),
    (create(v=2), "v"), (create(v=True), "v"), (create(v="1"), "v"), (create(v=1.0), "v"),
    (create(owner=""), "owner"), (create(owner="a b"), "owner"), (create(owner="Alice"), "owner"), (create(owner="x" * 65), "owner"),
    (create(owner=1), "owner"),
    (create(home="Dev"), "home"), (create(home=""), "home"), (create(home="a/b"), "home"),
    (create(host=""), "host"), (create(host="host\u202eevil"), "host"), (create(host="a\u200bb"), "host"),
    (create(project="x\ud800"), "project"), (create(project="a\u2028b"), "project"), (create(host="x" * 65), "host"), (create(host="a\nb"), "host"),
    (create(project="a\x00b"), "project"), (create(project=3), "project"),
    (create(harness="emacs"), "harness"), (create(harness=None), "harness"),
    ({"v": 1, "id": "ABC"}, "id"), ({"v": 1, "id": ID.upper()}, "id"), ({"v": 1, "id": 5}, "id"),
    ({"v": 1, "id": ID, "end": False}, "end"), ({"v": 1, "id": ID, "end": 1}, "end"),
])
def test_anything_else_is_a_400_naming_the_key(doc: Any, field: str) -> None:
    with pytest.raises(joinpending.BadRequest) as exc:
        joinpending.decode(raw(doc))
    assert exc.value.field == field


def test_the_body_is_at_most_1_kib() -> None:
    with pytest.raises(joinpending.BadRequest):
        joinpending.decode(b" " * (joinpending.REQUEST_MAX + 1))


def test_every_harness_of_the_list_is_taken() -> None:
    for harness in joinpending.HARNESSES:
        assert isinstance(joinpending.decode(raw(create(harness=harness))), Create)


# --- the store --------------------------------------------------------------------------------

def test_the_source_network_is_a_24_or_a_64() -> None:
    assert joinpending.net_of("10.1.2.3") == "10.1.2.0/24"
    assert joinpending.net_of("::ffff:10.1.2.99") == "10.1.2.0/24"
    assert joinpending.net_of("2001:db8:1:2:3:4:5:6") == "2001:db8:1:2::/64"
    assert joinpending.net_of("") == "unknown" == joinpending.net_of("not an address")


def test_an_entry_runs_out_ten_minutes_after_its_last_renewal() -> None:
    clock = Clock()
    e = Entries(now=clock)
    entry = e.create(Create("a", "dev", "h", "p", "pi"), "10.0.0.1")
    clock.t += joinpending.TTL_SEC - 1
    assert e.renew(entry.id)
    clock.t += joinpending.TTL_SEC - 1
    assert [x["host"] for x in e.of("a")] == ["h"]
    clock.t += 2
    assert e.of("a") == [] and not e.renew(entry.id)


def test_end_is_the_same_for_a_known_and_an_unknown_id() -> None:
    e = Entries()
    entry = e.create(Create("a", "dev", "h", "p", "pi"), "10.0.0.1")
    e.end(entry.id)
    e.end(entry.id)
    e.end(ID)
    assert e.of("a") == []


def test_three_open_entries_per_owner_ten_per_network() -> None:
    clock = Clock()
    e = Entries(now=clock)
    for i in range(3):
        e.create(Create("a", "dev", f"h{i}", "p", "pi"), f"10.0.{i}.1")
    with pytest.raises(joinpending.Limit) as exc:
        e.create(Create("a", "dev", "h", "p", "pi"), "10.9.9.1")
    assert exc.value.wait >= 1.0
    for i in range(10):
        e.create(Create(f"b{i}", "dev", "h", "p", "pi"), "10.7.7.1")
    with pytest.raises(joinpending.Limit):
        e.create(Create("c", "dev", "h", "p", "pi"), "10.7.7.200")
    e.create(Create("c", "dev", "h", "p", "pi"), "10.8.8.8")     # another network is free
    clock.t += joinpending.TTL_SEC + 1                              # all ran out
    e.create(Create("a", "dev", "h", "p", "pi"), "10.9.9.1")


def test_thirty_posts_a_minute_per_network_bad_ones_counted() -> None:
    clock = Clock()
    e = Entries(now=clock)
    for _ in range(joinpending.POSTS_PER_MIN):
        assert joinpending.answer(e, b"{", "10.0.0.1").status == 400
    again = joinpending.answer(e, raw(create()), "10.0.0.2")
    assert again.status == 429 and again.retry_after >= 1.0
    assert joinpending.answer(e, raw(create()), "10.0.1.1").status == 200      # another network
    clock.t += 60.0
    assert joinpending.answer(e, raw(create()), "10.0.0.1").status == 200


def test_all_networks_together_are_bound_too() -> None:
    clock = Clock()
    e = Entries(now=clock)
    for i in range(joinpending.POSTS_PER_MIN_ALL):
        assert e.admit(f"10.{i // 256}.{i % 256}.0/24") == 0.0
    wait = e.admit("10.99.99.0/24")
    assert wait >= 1.0                       # a 301st network in the minute, whatever its own count
    clock.t += 60.0
    assert e.admit("10.99.99.0/24") == 0.0


def test_rotating_networks_never_resets_a_counter_that_still_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(joinpending, "NETS_MAX", 8)
    monkeypatch.setattr(joinpending, "POSTS_PER_MIN_ALL", 1000)
    clock = Clock()
    e = Entries(now=clock)
    for _ in range(joinpending.POSTS_PER_MIN):
        assert e.admit("held") == 0.0       # the network's own bound is used up
    for i in range(20):                      # twenty other networks: the table is full many times over
        e.admit(f"other{i}")
    assert e.admit("held") > 0.0             # still counted, not cleared by the eviction
    clock.t += 61.0
    for i in range(20):
        e.admit(f"later{i}")
    assert "other0" not in e.posts and e.admit("held") == 0.0      # the quiet ones went, none that counts


def test_the_global_bound_keeps_the_network_table_below_its_size() -> None:
    # more than NETS_MAX networks cannot all have posted within one minute
    assert joinpending.POSTS_PER_MIN_ALL < joinpending.NETS_MAX


def test_open_entries_in_all_are_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(joinpending, "OPEN_MAX", 4)
    e = Entries()
    for i in range(4):
        e.create(Create(f"o{i}", "dev", "h", "p", "pi"), f"10.{i}.0.1")
    with pytest.raises(joinpending.Limit):
        e.create(Create("late", "dev", "h", "p", "pi"), "10.9.0.1")


def test_the_owner_alone_sees_an_entry_and_never_its_id() -> None:
    e = Entries()
    entry = e.create(Create("a", "dev", "h", "p", "pi"), "10.0.0.1")
    e.create(Create("b", "dev", "other", "p", "pi"), "10.0.0.1")
    shown = e.of("a")
    assert [s["host"] for s in shown] == ["h"] and e.of("c") == []
    assert entry.id not in json.dumps(shown) and entry.id[:8] not in json.dumps(shown)
    assert shown[0]["source"] == "10.0.0.1" and len(shown[0]["key"]) == 16


def test_the_answers() -> None:
    e = Entries()
    made = joinpending.answer(e, raw(create()), "10.0.0.1")
    assert made.status == 200 and set(made.doc) == {"id", "renew_sec", "ttl_sec"}
    assert (made.doc["renew_sec"], made.doc["ttl_sec"]) == (120, 600)
    assert joinpending.answer(e, raw({"v": 1, "id": made.doc["id"]}), "10.0.0.1").doc == {"ttl_sec": 600}
    assert joinpending.answer(e, raw({"v": 1, "id": made.doc["id"], "end": True}), "10.0.0.1") \
        == joinpending.Reply(200, {})
    gone = joinpending.answer(e, raw({"v": 1, "id": made.doc["id"]}), "10.0.0.1")
    assert (gone.status, gone.doc) == (410, {"error": "gone"})
    bad = joinpending.answer(e, raw(create(host="")), "10.0.0.1")
    assert (bad.status, bad.doc) == (400, {"error": "bad_request", "field": "host"})


# --- the routes -----------------------------------------------------------------------------

JSON = "Content-Type: application/json\r\n"


async def request(c: Console, line: str, body: bytes = b"", head: str = JSON
                  ) -> tuple[int, dict[str, str], dict[str, Any]]:
    """One raw request, ``line`` its method and path; ``head`` the header lines after Host (a
    POST also gets its length)."""
    reader, writer = await asyncio.open_connection("127.0.0.1", c._http.bound_port)  # type: ignore[union-attr]
    length = f"Content-Length: {len(body)}\r\n" if line.startswith("POST") else ""
    writer.write(f"{line} HTTP/1.1\r\nHost: x\r\n{head}{length}\r\n".encode() + body)
    head_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
    lines = head_bytes[:-4].decode().split("\r\n")
    headers = {k.lower(): v for k, v in (ln.split(": ", 1) for ln in lines[1:])}
    rest = await asyncio.wait_for(reader.readexactly(int(headers.get("content-length", "0"))), 5.0)
    writer.close()
    try:
        doc = json.loads(rest) if rest else {}
    except ValueError:
        doc = {"text": rest.decode()}          # the 405 and 413 are plain text
    return int(lines[0].split()[1]), headers, doc


async def console(**over: Any) -> Console:
    c = Console(config.Settings(public_url=SITE, login_off=True, nats_url="", listen_port=0,
                                served=(("CB_LOGIN_ISSUER", "https://kc.example.org/realms/ops/"),), **over))
    await c.start()
    return c


async def test_a_host_posts_renews_ends_and_the_owner_sees_it() -> None:
    c = await console()
    try:
        status, headers, made = await request(c, f"POST {joinpending.PATH}", raw(create()))
        assert status == 200 and headers["cache-control"] == "no-store"
        status, _h, seen = await request(c, f"GET {joinpending.LIST_PATH}")
        assert status == 200 and [e["host"] for e in seen["entries"]] == ["mbp-1"]
        assert seen["sign_in"] == "https://kc.example.org/realms/ops/device"
        assert made["id"] not in json.dumps(seen)
        assert (await request(c, f"POST {joinpending.PATH}", raw({"v": 1, "id": made["id"]})))[0] == 200
        assert (await request(c, f"POST {joinpending.PATH}", raw({"v": 1, "id": made["id"], "end": True})))[0] == 200
        assert (await request(c, f"GET {joinpending.LIST_PATH}"))[2]["entries"] == []
        status, _h, doc = await request(c, f"POST {joinpending.PATH}", raw({"v": 1, "id": made["id"]}))
        assert (status, doc) == (410, {"error": "gone"})
    finally:
        await c.stop()


async def test_an_entry_of_another_owner_is_not_shown_to_this_person() -> None:
    c = await console()
    try:
        assert (await request(c, f"POST {joinpending.PATH}", raw(create(owner="someone-else"))))[0] == 200
        assert (await request(c, f"GET {joinpending.LIST_PATH}"))[2]["entries"] == []
    finally:
        await c.stop()


@pytest.mark.parametrize("served, want", [
    ((("CB_LOGIN_ISSUER", "https://kc.example.org/realms/ops/"), ("CB_LOGIN_CLIENT_ID", "agent-bus")),
     {"page": "https://kc.example.org/realms/ops/account/applications", "client_id": "agent-bus"}),
    ((("CB_LOGIN_ISSUER", "https://kc.example.org/realms/ops"),), None),
    ((("CB_LOGIN_CLIENT_ID", "agent-bus"),), None),
    ((), None)])
async def test_the_answer_names_where_a_person_ends_their_agents_logins(served: Any, want: Any) -> None:
    """#1378: from the console's own served settings alone; an entry a host sent changes nothing."""
    c = Console(config.Settings(public_url=SITE, login_off=True, nats_url="", listen_port=0, served=served))
    await c.start()
    try:
        assert (await request(c, f"POST {joinpending.PATH}", raw(create())))[0] == 200
        assert (await request(c, f"GET {joinpending.LIST_PATH}"))[2]["agent_logins"] == want
    finally:
        await c.stop()


async def test_no_issuer_served_no_sign_in_link() -> None:
    c = Console(config.Settings(public_url=SITE, login_off=True, nats_url="", listen_port=0))
    await c.start()
    try:
        assert (await request(c, f"GET {joinpending.LIST_PATH}"))[2]["sign_in"] is None
    finally:
        await c.stop()


async def test_the_route_wants_json_and_post_and_the_list_a_login() -> None:
    c = await console()
    try:
        assert (await request(c, f"POST {joinpending.PATH}", raw(create()), "Content-Type: text/plain\r\n"))[0] == 415
        assert (await request(c, f"GET {joinpending.PATH}"))[0] == 405
        status, headers, _d = await request(c, f"POST {joinpending.PATH}", b"x" * 2000)
        assert status in (400, 413), headers
        status, _h, doc = await request(c, f"POST {joinpending.PATH}", raw({"v": 1}))
        assert (status, doc) == (400, {"error": "bad_request", "field": "body"})
    finally:
        await c.stop()


async def test_the_429_names_retry_after() -> None:
    c = await console()
    try:
        for _ in range(joinpending.POSTS_PER_MIN):
            assert (await request(c, f"POST {joinpending.PATH}", b"{"))[0] == 400
        status, headers, doc = await request(c, f"POST {joinpending.PATH}", raw(create()))
        assert (status, doc) == (429, {"error": "limit"}) and int(headers["retry-after"]) >= 1
    finally:
        await c.stop()


async def test_behind_a_trusted_proxy_the_client_is_the_source_and_the_network() -> None:
    c = await console(trusted_proxies=("127.0.0.1",))
    try:
        for i in range(joinpending.PER_NET):
            xff = f"X-Forwarded-For: 192.0.2.{i + 1}\r\n"
            doc = create(owner=f"o{i}")
            assert (await request(c, f"POST {joinpending.PATH}", raw(doc), JSON + xff))[0] == 200
        # the eleventh from the same /24 is over the bound; a client of another network is not
        assert (await request(c, f"POST {joinpending.PATH}", raw(create(owner="x")),
                              JSON + "X-Forwarded-For: 192.0.2.99\r\n"))[0] == 429
        assert (await request(c, f"POST {joinpending.PATH}", raw(create(owner="y")),
                              JSON + "X-Forwarded-For: 198.51.100.7\r\n"))[0] == 200
    finally:
        await c.stop()


async def test_a_forged_forwarded_for_from_an_untrusted_peer_changes_nothing() -> None:
    c = await console()
    try:
        for i in range(joinpending.PER_NET):
            xff = f"X-Forwarded-For: 192.0.2.{i + 1}\r\n"
            assert (await request(c, f"POST {joinpending.PATH}", raw(create(owner=f"o{i}")), JSON + xff))[0] == 200
        # all of them came from the loopback peer: one network, so the next is refused
        assert (await request(c, f"POST {joinpending.PATH}", raw(create(owner="z")),
                              JSON + "X-Forwarded-For: 203.0.113.5\r\n"))[0] == 429
    finally:
        await c.stop()


def test_a_home_with_a_slash_is_no_join_url() -> None:
    from console_server import join
    assert join.route("/join/v1/pending") is None
    assert join.route("/join/dev") == "dev" and join.route("/join") == ""
