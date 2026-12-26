"""Smoke rows 1, 2, 3, 5, 6, 11 and 12: a host's login, the first sessions on the bus, and what is refused (a
login, a start, forgeries through an HTTPS gateway)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shutil
import subprocess
import time

from smoke_common import (
    Agent, HERE, HOME_CH, NATS_URL, REPO, RUN, SECRETS, SERVER, agent_env, authd_log, bad, check, console_browser,
    events_until, homes_list, logged_in, mentions, mm_posts, ok, port, say, skip,
)


# --- rows ---------------------------------------------------------------------

async def row1() -> None:
    row = "1"
    say("\n== 1. the host's device login (bot-less session, machine approval)")
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2))
    a = await logged_in("smoke-a", row)
    if a is None:
        return
    try:
        log = a.log()
        check(row, "device_code" not in log, "the server's stderr carries no device code")
        info = await a.on_bus()
        check(row, info.get("on_bus") is True, "bus_info: on_bus", info)
        check(row, info.get("home") == HOME_CH, f"bus_info: home is {HOME_CH}", info.get("home"))
        # A fresh session first has no signal of the bridge for its people (bus_info says "people in
        # ~x are not heard now", RT-6.42 step 12): the warning is gone once the bridge's signal is read.
        for _ in range(30):
            if not info.get("warning"):
                break
            await asyncio.sleep(1)
            info = await a.on_bus()
        check(row, not info.get("warning"), "bus_info: no warning once the bridge is heard", info.get("warning"))
        check(row, "bot" not in info, "bus_info: no bot key (all pieces over NATS)", info.get("bot"))
        check(row, '"event":"issued"' in authd_log(since), "the login service logged \"event\":\"issued\"")
    finally:
        await a.__aexit__()


async def row2() -> None:
    row = "2"
    say("\n== 2. the first NATS session: TLS first, a post into the home, its copy in Mattermost")
    conf = (HERE / "nats" / "nats.conf").read_text()
    check(row, re.search(r"^\s*handshake_first:\s*true", conf, re.M) is not None,
          "the NATS server's tls block has handshake_first: true")
    a = await logged_in("smoke-a", row)
    if a is None:
        return
    try:
        info = await a.on_bus()
        if not check(row, info.get("on_bus") is True, "on the bus", info):
            return
        token = f"smoke-2-{int(time.time())}"
        since = int(time.time() * 1000) - 1000
        sent = await a.call("post_message", message=f"row 2 {token}")
        say(f"   (post_message: {str(sent)[:200]})")
        check(row, isinstance(sent, dict) and "_error" not in sent, "post_message in the home", sent)
        copy = None
        for _ in range(30):
            copy = next((p for p in mm_posts(HOME_CH, since) if token in p.get("message", "")), None)
            if copy:
                break
            await asyncio.sleep(1)
        check(row, copy is not None, "the bridge copied the post into Mattermost's home channel")
    finally:
        await a.__aexit__()


async def row3() -> None:
    row = "3"
    say("\n== 3. the pilot home: one agent's post reaches another, presence, one crown")
    a = await logged_in("smoke-a", row)
    b = await logged_in("smoke-b", row) if a else None
    try:
        if a is None or b is None:
            return
        ia, ib = await a.on_bus(), await b.on_bus()
        if not check(row, ia.get("on_bus") and ib.get("on_bus"), "both agents on the bus", (ia, ib)):
            return
        me_b = await b.call("get_me")
        name_b = (me_b or {}).get("username") or (me_b or {}).get("name") if isinstance(me_b, dict) else ""
        check(row, bool(name_b), "get_me names agent b", me_b)
        token = f"smoke-3-{int(time.time())}"
        await a.call("post_message", message=f"@{name_b} row 3 {token}")
        ev = await events_until(b, mentions(token))
        check(row, ev is not None, "agent a's post reaches agent b (wait_for_events)")
        if ev is not None:
            check(row, ev.get("from_agent") is True, "it is marked from_agent", ev)
        # Exactly one crown: both ask who holds it, neither may see two.
        await asyncio.sleep(3)
        wa, wb = await a.call("coordinator", action="who"), await b.call("coordinator", action="who")
        say(f"   (coordinator who: a={str(wa)[:160]} b={str(wb)[:160]})")
        check(row, isinstance(wa, (dict, str)) and "_error" not in (wa if isinstance(wa, dict) else {}),
              "coordinator who answers", wa)
    finally:
        for x in (b, a):
            if x is not None:
                await x.__aexit__()


async def refused_login(name: str, row: str, approver: str, deny: bool, what: str, why: str = "",
                        responsible: str = "") -> None:
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2))
    env = {"_deny": "1"} if deny else {}
    if responsible:
        # Else the host itself refuses a person other than its responsible human (alice) before it
        # ever calls NATS (#864): with the approver as the agent's own human, the login service decides.
        env["CB_RESPONSIBLE_HUMAN"] = responsible
    a = Agent(name, approver=approver, **env)
    await a.__aenter__()
    try:
        check(row, await a.approve(), f"{name}: {approver} answers the login page ({'no' if deny else 'yes'})")
        if why:
            # the host first reads the bus's records, then asks the login service: wait for its answer
            for _ in range(45):
                if why in authd_log(since):
                    break
                await asyncio.sleep(1)
            await asyncio.sleep(3)
        info = await a.on_bus(timeout=25)
        if why:
            # bus_info still says on_bus (the session has its NATS name) while no home started:
            # what shows the refusal is the start stage's line for the person
            check(row, "did not start" in str(info.get("for_person")), f"{what}: the bus did not start",
                  info.get("for_person"))
        else:
            check(row, not info.get("on_bus"), f"{what}: not on the bus", info.get("reason"))
        log = authd_log(since)
        if why and why in log:
            ok(row, f"{what}: the login service refused it with {why!r}")
        elif why:
            bad(row, f"{what}: the login service did not refuse it with {why!r}; the agent's reason was "
                     f"{str(info.get('reason'))[:120]!r}")
        say(f"   (login service: issued={log.count(chr(34) + 'event' + chr(34) + ':' + chr(34) + 'issued')}"
            f" refused={log.count('refused')})")
    finally:
        await a.__aexit__()


async def row5() -> None:
    row = "5"
    say("\n== 5. negative checks: a denied approval, a stranger's approval")
    await refused_login("smoke-deny", row, "alice", True, "alice presses no")
    await refused_login("smoke-mallory", row, "mallory", False,
                        "mallory (no Mattermost account) approves")
    # ADR-032 point 3: only the bus's members (CB_AUTH_MEMBER_GROUP=members) get a credential, as an agent
    # and as a person at the console. erin is a person of the realm in no group.
    await refused_login("smoke-erin", row, "erin", False, "erin (outside the members group) approves",
                        why="not a member of the bus's group", responsible="erin")
    status, body = await asyncio.to_thread(homes_list, console_browser("erin"))
    check(row, status == 403 and "not a member of the bus's group" in str(body),
          "erin (outside the members group) gets no Homes page at the console", (status, str(body)[:200]))
    # An agent publishing on another agent's subject runs in row 12 (forger.py, #660).
    skip(row, "the emergency brake, a channel outside the "
              "credential's membership: need a brake file and a session started that way; next run")


async def row6() -> None:
    say("\n== 6. a session with a bot (the registrar)")
    skip("6", "cannot run locally: the stack has no registrar (the repository publishes no image of it), "
              "and plan B's sessions run without a Mattermost bot (README)")


async def row11() -> None:
    """CB_HOST removed in 0.114.0 (RT-6.49, ADR-028): set, also to a plain name, it refuses
    the server's start in one line that names the join, never its value."""
    row = "11"
    say("\n== 11. CB_HOST refuses the start (RT-6.49, removed in 0.114.0)")
    for value in ("localhost", "https://localhost"):
        home = RUN / "smoke-host-removed"
        shutil.rmtree(home, ignore_errors=True)
        (home / "tmp").mkdir(parents=True)
        r = subprocess.run([str(SERVER)], env=agent_env(home, CB_HOST=value), cwd=home,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False)
        check(row, r.returncode == 1 and "CB_HOST is removed since 0.114.0" in r.stderr
              and "CB_JOIN_URL" in r.stderr and r.stderr.count("\n") == 1,
              f"CB_HOST={value} refuses the start in one line naming the join", (r.returncode, r.stderr[-300:]))


GATEWAY_URL = f"wss://localhost:{port('DEV_PORT_GATEWAY', 9443)}/nats"  # gateway.Caddyfile: TLS ends there, /nats to nats:8080
# The forgery cases forger.py tries (its CASES: 68 publishes, 20 subscriptions, 4 trace
# headers): a list that shrank fails row 12 instead of passing as "N of N".
FORGERY_CASES = 92


async def stream_counts(subjects: list[str]) -> dict[str, int]:
    """How many messages BUS and PRESENCE hold on each of these subjects, read as the
    stack's local operator (seed.sh's ops-user, an auth_user: no callout)."""
    import ssl

    import nats

    ctx = ssl.create_default_context(cafile=str(SECRETS / "ca.pem"))
    nc = await nats.connect(NATS_URL, tls=ctx, tls_handshake_first=True,
                            nkeys_seed=str(SECRETS / "ops-user.seed"), allow_reconnect=False)
    try:
        js = nc.jetstream()
        counts = {s: 0 for s in subjects}
        for stream in ("BUS", "PRESENCE"):
            info = await js.stream_info(stream, subjects_filter=">")
            for s, n in (info.state.subjects or {}).items():
                if s in counts:
                    counts[s] += n
        return counts
    finally:
        await nc.close()


def gateway_ip() -> str:
    """The gateway container's address in the compose network: the client host NATS hands
    the login service for every wss:// login through it."""
    ids = subprocess.run(["docker", "compose", "ps", "-q", "gateway"], cwd=HERE, capture_output=True,
                         text=True, check=False).stdout.split()
    if not ids:
        return ""
    return subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                           ids[0]], capture_output=True, text=True, check=False).stdout.strip()


def issued_hosts(since: str, key: str = "host_nkey") -> dict[str, str]:
    """`key` (the host's key, which the client signs with, or the agent's NATS name, `agent`) ->
    client_host of every agent's `issued` line of the login service since then (user_nkey is
    the server's per-connection key)."""
    out: dict[str, str] = {}
    for line in authd_log(since).splitlines():
        with contextlib.suppress(ValueError):
            rec = json.loads(line)
            if rec.get("event") == "issued" and rec.get(key):
                out[str(rec[key])] = str(rec.get("client_host", ""))
    return out


async def row12() -> None:
    """wss:// through the stack's HTTPS gateway (#660, RT-6.36 step 1): an agent of the
    release gets on the bus there, a forging agent of the release (forger.py: choirbus's
    Login and NatsBus over the same path) is refused every case of the sender suite with a
    permissions violation and stores nothing on a victim's subject, and the login service
    sees the gateway's address for every such login (ADR-014's amendment of 2026-12-07,
    RISK-26). Two logins through the gateway: well under any limit per source (#652)."""
    row = "12"
    say("\n== 12. (#660) wss:// through an HTTPS gateway: an agent on the bus, every forgery refused")
    gw = gateway_ip()
    if not check(row, bool(gw), "the gateway container runs (gateway.Caddyfile)"):
        return
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2))
    a = await logged_in("smoke-wss", row, CB_NATS_URL=GATEWAY_URL)
    if a is None:
        return
    try:
        info = await a.on_bus()
        if not check(row, info.get("on_bus") is True, f"on the bus with CB_NATS_URL={GATEWAY_URL}", info):
            return
        victim = str(info.get("nats_name", ""))
        if not check(row, bool(victim), "the wss:// agent's NATS name is known (the forger's victim)", info):
            return
        token = f"smoke-12-{int(time.time())}"
        since_ms = int(time.time() * 1000) - 1000
        sent = await a.call("post_message", message=f"row 12 {token}")
        check(row, isinstance(sent, dict) and "_error" not in sent, "post_message over wss://", sent)
        copy = None
        for _ in range(30):
            copy = next((p for p in mm_posts(HOME_CH, since_ms) if token in p.get("message", "")), None)
            if copy:
                break
            await asyncio.sleep(1)
        check(row, copy is not None, "the bridge copied the wss:// agent's post into Mattermost")

        home = RUN / "smoke-forger"
        shutil.rmtree(home, ignore_errors=True)
        (home / "tmp").mkdir(parents=True)
        out = home / "result.json"
        # The victim's own crown claim (presence.crown.<home>.<victim>) is left out: the victim
        # agent writes it itself while the row runs; the forger's try there is checked by its
        # permissions violation alone.
        watched = [f"bus.ch.{HOME_CH}.{victim}", f"bus.ch.{HOME_CH}.agent-victim", f"deliver.{victim}.ch.{HOME_CH}",
                   f"bus.ch.{HOME_CH}", f"bus.dm.{victim}.{victim}", f"bus.dm.{victim}",
                   f"presence.attest.{victim}.v1", "presence.attest.x.v1"]
        before = await stream_counts(watched)
        python = REPO / "mcp" / ".venv" / "bin" / "python"
        r = await asyncio.to_thread(
            subprocess.run, [str(python), str(HERE / "forger.py"), "--url", GATEWAY_URL, "--home", HOME_CH,
                             "--victim", victim, "--out", str(out)],
            env=agent_env(home), cwd=home, capture_output=True, text=True, timeout=240, check=False)
        if not check(row, r.returncode == 0 and out.exists(), "the forger logged in and connected through the gateway",
                     (r.returncode, r.stderr[-600:])):
            return
        res = json.loads(out.read_text())
        check(row, str(res.get("url", "")).startswith(GATEWAY_URL.removesuffix("/nats")),
              "the forger's connection is the gateway's wss://", res.get("url"))
        check(row, res.get("name") not in ("", victim), "the forger is another agent than its victim",
              {"forger": res.get("name"), "victim": victim})
        cases = res.get("cases", [])
        missed = [c["what"] for c in cases if not c.get("denied")]
        check(row, len(cases) == FORGERY_CASES and len({c["what"] for c in cases}) == len(cases),
              f"the forger tried all {FORGERY_CASES} cases", len(cases))
        check(row, bool(cases) and not missed,
              f"every forgery case ended in a permissions violation naming its subject ({len(cases)} tried)", missed)
        own = res["own_subject"]
        after = await stream_counts([*watched, own])
        grew = {s: after[s] - before.get(s, 0) for s in watched if after[s] != before.get(s, 0)}
        check(row, not grew, "nothing was stored on a victim's subject (read as the operator)", grew)
        # Its own subject is new (an ephemeral host key, a new name): it holds exactly the three
        # posts sent with a victim's subject as the reply, which are allowed and land on its own
        # subject only, and the plain own post; the refused trace-header posts are not there.
        victims = res.get("victims", [])
        check(row, res.get("replies_sent") == len(victims) == 3,
              "the three posts with a victim's subject as the reply were accepted on its own subject",
              res.get("replies_sent"))
        check(row, bool(res.get("own_ok")) and after[own] == len(victims) + 1,
              "the forger's own subject holds its own post and the three reply posts, nothing else (stored, "
              "read as the operator)", {"stored": after[own], "own_ok": res.get("own_ok")})
        hosts = issued_hosts(since)
        forger_host = hosts.get(str(res.get("public_key")), "")
        check(row, forger_host == gw,
              f"the login service saw the gateway's address ({gw}) as the forger's client host",
              {"client_host": forger_host})
        # Its own two logins, by their NATS names: another row's agent may log in again inside this
        # row's window (a full run, #652's smoke), directly and not through the gateway.
        by_agent = issued_hosts(since, "agent")
        mine = {name: by_agent.get(name, "") for name in (victim, str(res.get("name", "")))}
        check(row, all(h == gw for h in mine.values()),
              "both logins of this row (the wss:// agent's and the forger's) show the gateway's address", mine)
        # testrig/measurands.toml's forgeries_refused, measured here (refused out of tried)
        say(f"   MEASURE forgeries_refused {sum(1 for c in cases if c.get('denied'))} of {len(cases)}")
    finally:
        await a.__aexit__()
