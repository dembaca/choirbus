"""`choirbus-trust`: the person's command at the host's terminal for the host's pins (ADR-024
point 2, RT-6.52). Only this command writes `trust.json` and its mark, in the person's own
shell on the host's side, never inside a sandbox; its yes is read from the controlling
terminal (`/dev/tty`), never at a harness's permission prompt, from the bus or the console.

`list` shows the pins, `reset` takes them away, `receive` takes the envelopes of signed objects from
files or the trust inbox, `confirm` is the owner's yes to what waits, `renew` and `remove` change a
pin at the terminal, and `init` makes the owner's first pin (ADR-024 point 3): it prints a one-time
code, waits for the owner-key the console's page makes with it, and pins it after the yes."""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import socket
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO
from urllib.parse import urlsplit

from . import config, joincmd, joinfile, pinning, signedobj, trust, trustinbox, trustops, trustwrite
from .served import Refused, has_control
from .signedobj import SignedObjectError

YES = "yes"


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="choirbus-trust",
        description="The people this host trusts by key (ADR-024). Run it in your own shell on the "
                    "host, never an agent: its yes is read from this terminal only.")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="show the pins, with each key's label and when it was confirmed")
    sub.add_parser("reset", help="take every pin and the mark away: the host then trusts by names again")
    ini = sub.add_parser("init", help="pin the owner's first key: print a one-time code, wait for the "
                                       "console's owner-key, pin it after your yes")
    ini.add_argument("--anchor", help="your anchor, as the console's page shows it (default: the owner the "
                                      "join file records; a held or renamed name needs this)")
    ini.add_argument("--host-name", help="the name to print for this host (default: its host name)")
    ini.add_argument("--inbox", nargs="?", const="", default=None, metavar="DIR",
                     help="the trust inbox to read the owner-key from: DIR or the state directory's "
                          "trust-inbox (a corral session's is <private home>/.local/state/choirbus/trust-inbox)")
    rec = sub.add_parser("receive", help="take envelopes of signed objects (invitations, acceptances, new keys, "
                                          "renewals, removals) from files and judge them")
    rec.add_argument("files", nargs="*")
    rec.add_argument("--inbox", nargs="?", const="", default=None, metavar="DIR",
                     help="also the envelopes this host's servers kept from the carrier (RT-6.52 step 10b), "
                          "from DIR or the state directory's trust-inbox; each is removed once judged")
    for p in (rec, sub.add_parser("confirm", help="your yes to what waits: a person's acceptance, a new key")):
        p.add_argument("--home", action="append", default=[], help="a home of this host's agents (also CB_AGENT_HOMES)")
        p.add_argument("--agent", action="append", default=[], help="the NATS name of one of this host's agents")
    ren = sub.add_parser("renew", help="renew a pin at the host: a term of 1 to 90 days from now")
    ren.add_argument("anchor")
    ren.add_argument("--days", type=int, default=30)
    rem = sub.add_parser("remove", help="remove a person, or one of their keys, at the terminal")
    rem.add_argument("anchor")
    rem.add_argument("--key", default="", help="the start of the key's credential id; without it the whole person")
    return ap


def _when(ts: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts)) if ts else "never"


def _list(out: TextIO) -> int:
    st = trust.load()
    if not st.pinned:
        out.write("This host pins no key: it trusts the people CB_TRUSTED_HUMANS and the login "
                  "service's attestation name (ADR-024 point 9).\n")
        if st.hidden:
            out.write("The settings directory is not visible from here; grant ~/.config/choirbus "
                      "read-only under corral.\n")
        return 0
    out.write(f"This host pins ({joinfile.directory()}): the pins alone say who is trusted.\n")
    if st.problem:
        out.write(f"PROBLEM: {st.problem}: nobody is trusted until `choirbus-trust reset`.\n")
    if st.writable:
        out.write("WARNING: this process can write " + ", ".join(st.writable) + "\n")
    now = time.time()
    for p in st.pins:
        out.write(f"\n{p.name} <{p.anchor}>{' (owner)' if p.owner else ''}"
                  f"{'' if p.live(now) else '  ENDED'}\n"
                  f"  classes {', '.join(p.classes)} · agents {', '.join(p.agents) or '-'} · "
                  f"homes {', '.join(p.homes) or '-'}\n"
                  f"  until {_when(p.until)} · last confirmed {_when(p.confirmed)}"
                  f"{' · invitation ' + p.invitation[:12] if p.invitation else ''}\n")
        for k in p.keys:
            out.write(f"  key {k['label']} ({k['alg']}) credential {k['cred'][:16]}\n")
    if not st.pins and not st.problem:
        out.write("No pin is in the file.\n")
    return 0


def _reset(tty: TextIO, out: TextIO) -> int:
    st = trust.load()
    if not st.pinned:
        out.write("choirbus-trust: this host pins nothing; nothing to reset\n")
        return 0
    try:
        answer = joincmd._ask(tty, f"Take every pin and the mark away from {joinfile.directory()}? "
                                   f"The host then trusts the names in CB_TRUSTED_HUMANS and the login "
                                   f"service's attestation again. Type {YES}: ")
    except EOFError:
        out.write("choirbus-trust: no answer from the terminal; nothing changed\n")
        return 2
    if answer != YES:
        out.write("choirbus-trust: not confirmed; nothing changed\n")
        return 1
    try:
        with trustwrite.locked():
            removed = trust.reset()
    except OSError as exc:
        out.write(f"choirbus-trust: {exc}; the mark stays, so nobody is trusted until it is removed\n")
        return 1
    out.write("Removed: " + (", ".join(removed) or "nothing") + "\n")
    return 0


def _world(args: argparse.Namespace) -> trustops.World:
    env = {h for h in config.env("CB_AGENT_HOMES").replace(",", " ").split() if h}
    return trustops.World(int(time.time()), frozenset(env | set(getattr(args, "home", []))),
                          frozenset(getattr(args, "agent", [])))


def _usable(out: TextIO) -> trust.State | None:
    """The pins to work on: the host's, or None (said) when it holds none to judge by or the file is
    broken: an object is judged by the pinned owner's key, so a host without pins takes none."""
    st = trust.load()
    if not st.pinned or st.problem:
        out.write("choirbus-trust: " + (st.problem or "this host has no owner's key pinned yet (`init`)")
                  + "; nothing changed\n")
        return None
    return st


def _receive(files: Sequence[str], args: argparse.Namespace, out: TextIO) -> int:
    w = _world(args)
    bad = 0
    base: Path | None = None
    inbox: dict[str, trustinbox.Item] = {}  # label -> the kept envelope, read once by its hash name
    if args.inbox is not None:
        base = Path(args.inbox) if args.inbox else None
        for item in trustinbox.items(base):
            label = f"inbox:{item.name[:12]}"
            inbox[label] = item
        files = [*files, *inbox]
    if not files:
        out.write("nothing to receive\n")
        return 0
    with trustwrite.locked():  # no prompt here: the whole run reads, judges and writes under the lock
        state = _usable(out)
        if state is None:
            return 1
        store = trustwrite.read_store()
        for name in files:
            try:
                if name in inbox:
                    raw = inbox[name].raw
                else:
                    with open(name, "rb") as fh:
                        raw = fh.read(trustwrite.ENVELOPE_MAX + 1)
                new_state, new_store, line = trustops.receive(raw, state, store, w)
            except trustops.ConflictError as exc:
                store = exc.store
                trustwrite.write_store(store)
                out.write(f"{name}: {exc}\n")
                bad += 1
                _drop(name, inbox, base)
                continue
            except (OSError, SignedObjectError, Refused) as exc:
                out.write(f"{name}: refused: {exc}\n")
                bad += 1
                _drop(name, inbox, base, judged=not isinstance(exc, OSError))
                continue
            if new_state is not state:
                trustwrite.write_state(new_state)
            if new_store != store:
                trustwrite.write_store(new_store)
            state, store = new_state, new_store
            out.write(f"{name}: {line}\n")
            _drop(name, inbox, base)
    return 1 if bad else 0


def _drop(name: str, inbox: dict[str, trustinbox.Item], base: Path | None, judged: bool = True) -> None:
    """Remove an inbox file once it was judged (kept, applied or refused): it is a copy of what the
    carrier delivered, removed by its hash name through the folder (never a link's target), and a
    file that could not be judged stays for the next run."""
    if judged and name in inbox:
        trustinbox.remove(inbox[name], base)


def _show(item: trustops.Waiting) -> str:
    p = item.pending
    assert p is not None
    what = "a new key for" if item.kind == "key-added" else "pin"
    return (f"\n{what} {p.person}\n  device {p.key['label']} ({p.key['alg']}) credential {p.key['cred'][:16]}\n"
            f"  classes {', '.join(p.classes)} · agents {', '.join(p.agents) or '-'} · "
            f"homes {', '.join(p.homes) or '-'}\n  until {_when(p.until)}"
            f"{' · from invitation ' + p.invitation[:12] if p.invitation else ''}\n")


def _pin_after_yes(raw: bytes, w: trustops.World, out: TextIO) -> int:
    """After the owner's yes, under the lock, with the state read again: what another run applied
    while the prompt was open (a removal above all) is seen by `pinning.confirm`, and the write
    carries it along instead of writing over it."""
    with trustwrite.locked():
        state = trustwrite.fresh_state()
        items, store = trustops.waiting(trustwrite.read_store(), state, w)
        item = next((i for i in items if i.raw == raw and i.pending is not None), None)
        if item is None or item.pending is None:
            trustwrite.write_store(store)
            out.write("it no longer waits (removed, run out or confirmed elsewhere); nothing pinned\n")
            return 1
        try:
            state, store = trustops.confirmed(item, state, store, w)
        except (SignedObjectError, Refused) as exc:
            trustwrite.write_store(store)
            out.write(f"refused at the check again: {exc}\n")
            return 1
        trustwrite.write_state(state)
        trustwrite.write_store(store)
        out.write(f"pinned {item.pending.person}\n")
    return 0


def _confirm(args: argparse.Namespace, tty: TextIO, out: TextIO) -> int:
    w = _world(args)
    with trustwrite.locked():
        state = _usable(out)
        if state is None:
            return 1
        items, store = trustops.waiting(trustwrite.read_store(), state, w)
        trustwrite.write_store(store)  # what can no longer be pinned leaves the store here
    for item in items:
        if item.pending is None:
            out.write(f"dropped: {item.why}\n")
    code = 0
    for item in items:
        if item.pending is None:
            continue
        tty.write(_show(item))
        try:
            ok = joincmd._ask(tty, f"Pin this on {joinfile.directory()}? Type {YES}: ") == YES
        except EOFError:
            out.write("choirbus-trust: no answer from the terminal; nothing more changed\n")
            return 2
        if not ok:
            out.write("not confirmed: it stays waiting\n")
            continue
        code = max(code, _pin_after_yes(item.raw, w, out))
    return code


def _preview(args: argparse.Namespace, state: trust.State, now: int) -> tuple[trust.State, str]:
    if args.command == "renew":
        return (trustops.renew(state, args.anchor, args.days, now),
                f"Renew {args.anchor} for {args.days} days from now?")
    return (trustops.remove(state, args.anchor, args.key, now),
            f"Remove {args.anchor}{' key ' + args.key if args.key else ''} now?")


def _change(args: argparse.Namespace, tty: TextIO, out: TextIO) -> int:
    state = _usable(out)
    if state is None:
        return 1
    try:
        _, question = _preview(args, state, int(time.time()))
        if joincmd._ask(tty, f"{question} Type {YES}: ") != YES:
            out.write("choirbus-trust: not confirmed; nothing changed\n")
            return 1
    except EOFError:
        out.write("choirbus-trust: no answer from the terminal; nothing changed\n")
        return 2
    except (SignedObjectError, Refused) as exc:
        out.write(f"choirbus-trust: {exc}; nothing changed\n")
        return 1
    with trustwrite.locked():  # the same change on the pins as they are now, not as the prompt found them
        fresh = trustwrite.fresh_state()
        try:
            new, _ = _preview(args, fresh, int(time.time()))
        except (SignedObjectError, Refused) as exc:
            out.write(f"choirbus-trust: {exc}; nothing changed\n")
            return 1
        trustwrite.write_state(new)
        if args.command == "remove":
            store = trustwrite.read_store()
            trustwrite.write_store(trustwrite.Store(store.invitations, trustops.without(store.items, args.anchor)))
    out.write("Done.\n")
    return 0


# --- init: the owner's first key (ADR-024 point 3) -----------------------------------------------

INIT_WAIT_SEC = signedobj.OWNER_KEY_LIFE  # the code holds as long as an owner-key may live
INIT_POLL_SEC = 2


def _code() -> str:
    """The one-time code: 16 characters of base32, 80 bits. Held in memory only."""
    return base64.b32encode(secrets.token_bytes(10)).decode("ascii")


def _spaced(code: str) -> str:
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def _host_name(given: str | None) -> str:
    raw = given or socket.gethostname().split(".")[0]
    name = re.sub(r"[^a-z0-9-]+", "-", raw.lower()).strip("-")[:64]
    return name or "host"


def _init_facts(args: argparse.Namespace, out: TextIO) -> tuple[str, str, str, str] | None:
    """(anchor, host name, rp, origin) this host will accept, or None (said): the console and the
    owner come from the join file the person's `choirbus join` wrote at this host."""
    try:
        rec = joinfile.read()
    except (joinfile.Unreadable, OSError, Refused) as exc:
        out.write(f"choirbus-trust: the join file cannot be read ({exc}); nothing changed\n")
        return None
    if rec is None:
        out.write("choirbus-trust: no join file: run `choirbus join` first, the console's address and the "
                  "owner are taken from it; nothing changed\n")
        return None
    anchor = (args.anchor or rec.owner).strip()
    if not anchor or len(anchor) > 128 or has_control(anchor) or re.search(r"\s", anchor):
        out.write("choirbus-trust: the anchor is one word of at most 128 characters; nothing changed\n")
        return None
    parts = urlsplit(rec.url.console)
    return anchor, _host_name(args.host_name), parts.hostname or "", f"{parts.scheme}://{parts.netloc}"


def _judge_owner_keys(base: Path | None, code: str, facts: tuple[str, str, str, str], state: trust.State,
                      out: TextIO) -> list[tuple[trustinbox.Item, pinning.Checked, trust.State]]:
    """The owner-keys in the inbox that pass every check against the code, this host's anchor,
    name and console, and the state: each with the state it would pin. One that fails is said and
    removed (a planted one costs a line); an envelope of another kind is not ours and stays."""
    anchor, host, rp, origin = facts
    good = []
    for item in trustinbox.items(base):
        try:
            c = pinning.parse_envelope(item.raw)
        except (SignedObjectError, Refused):
            trustinbox.remove(item, base)
            continue
        if c.kind != "owner-key":
            continue
        try:
            new = pinning.owner_key(c, code=code, login_anchor=anchor, name=anchor, rp=rp, origin=origin,
                                    state=state, now=int(time.time()), host=host)
        except (SignedObjectError, Refused) as exc:
            out.write(f"an owner-key was refused: {exc}\n")
            trustinbox.remove(item, base)
            continue
        good.append((item, c, new))
    return good


def _key_of(c: pinning.Checked) -> str:
    """The key an owner-key object enrols, as one string: two envelopes of the same key (the
    same signed object with a second valid signature, an ECDSA s flipped to n−s, which an agent
    that reads the inbox can make) are one key, not a conflict."""
    return json.dumps(c.obj["key"], sort_keys=True, separators=(",", ":"))


def _keys(good: list[tuple[trustinbox.Item, pinning.Checked, trust.State]]) -> set[str]:
    return {_key_of(c) for _, c, _ in good}


def _init(args: argparse.Namespace, tty: TextIO, out: TextIO) -> int:
    state = trust.load()
    if state.problem:
        out.write(f"choirbus-trust: {state.problem}; `choirbus-trust reset` first; nothing changed\n")
        return 1
    if any(p.owner for p in state.pins):
        out.write("choirbus-trust: this host has an owner's key; `choirbus-trust reset` first; nothing changed\n")
        return 1
    facts = _init_facts(args, out)
    if facts is None:
        return 1
    anchor, host, rp, origin = facts
    base = Path(args.inbox) if args.inbox else None
    if base is not None and not base.is_dir():
        out.write(f"choirbus-trust: {base} is no folder: name the trust inbox (a corral session's is "
                  "<private home>/.local/state/choirbus/trust-inbox); nothing changed\n")
        return 1
    code = _code()
    out.write(f"\nPin your first key at this host (ADR-024 point 3). In the console, open Manage and enter\n"
              f"under \"Your key at a host\":\n\n  Host name:  {host}\n  Your anchor: {anchor}\n"
              f"  Code:       {_spaced(code)}\n\nConsole: {origin}\nThe code holds for {INIT_WAIT_SEC // 60} minutes and "
              f"once; it is shown here only. Waiting for the key...\n")
    deadline = time.monotonic() + INIT_WAIT_SEC
    try:
        while True:
            good = _judge_owner_keys(base, code, facts, state, out)
            if len(_keys(good)) > 1:  # one key per code: a second key is a conflict, and neither pins
                out.write("two owner-keys came for this code: neither is pinned, the code is spent; "
                          "run `choirbus-trust init` again\n")
                for item, _, _ in good:
                    trustinbox.remove(item, base)
                return 1
            if good:
                return _pin_owner(good[0], facts, tty, out, base, code)
            if time.monotonic() >= deadline:
                out.write("the code has run out; nothing pinned\n")
                return 1
            time.sleep(INIT_POLL_SEC)
    except KeyboardInterrupt:
        out.write("\nstopped; nothing pinned\n")
        return 130


def _pin_owner(found: tuple[trustinbox.Item, pinning.Checked, trust.State],
               facts: tuple[str, str, str, str], tty: TextIO, out: TextIO, base: Path | None, code: str) -> int:
    item, c, new = found
    anchor, host, rp, origin = facts
    key = c.obj["key"]
    out.write(f"\nAn owner-key came for this code:\n  owner {anchor} at host {host}\n  device {key['label']} "
              f"({key['alg']}) credential {key['cred'][:16]}\n  console {origin} (relying party {rp})\n"
              f"  all classes, all of this host's agents, 90 days from now\n")
    try:
        answer = joincmd._ask(tty, f"Pin this key as the owner of this host? Type {YES}: ")
    except EOFError:
        out.write("choirbus-trust: no answer from the terminal; nothing pinned\n")
        return 2
    if answer != YES:
        out.write("choirbus-trust: not confirmed; nothing pinned, the code is spent\n")
        trustinbox.remove(item, base)
        return 1
    with trustwrite.locked():  # the state as it is now: what another run did while the prompt was open
        fresh = trustwrite.fresh_state()
        if fresh.problem:
            out.write(f"choirbus-trust: {fresh.problem}; nothing pinned\n")
            return 1
        try:
            pinned = pinning.owner_key(c, code=code, login_anchor=anchor, name=anchor, rp=rp, origin=origin,
                                       state=fresh, now=int(time.time()), host=host)
        except (SignedObjectError, Refused) as exc:
            out.write(f"choirbus-trust: {exc}; nothing pinned\n")
            trustinbox.remove(item, base)
            return 1
        # a second key for this code that came while the prompt was open: still a conflict
        others = [g for g in _judge_owner_keys(base, code, facts, fresh, out) if _key_of(g[1]) != _key_of(c)]
        if others:
            out.write("two owner-keys came for this code: neither is pinned, the code is spent; "
                      "run `choirbus-trust init` again\n")
            for other, _, _ in others:
                trustinbox.remove(other, base)
            trustinbox.remove(item, base)
            return 1
        trustwrite.write_state(pinned)
    for same in trustinbox.items(base):  # other envelopes of the key just pinned: done with
        try:
            sc = pinning.parse_envelope(same.raw)
        except (SignedObjectError, Refused):
            continue
        if sc.kind == "owner-key" and _key_of(sc) == _key_of(c):
            trustinbox.remove(same, base)
    trustinbox.remove(item, base)
    out.write("Pinned. This host now trusts you by this key; `choirbus-trust list` shows it.\n")
    return 0


def run(argv: Sequence[str] | None, tty: TextIO, out: TextIO) -> int:
    args = parser().parse_args(argv)
    if os.environ.get("CORRAL_SANDBOX", "").strip():
        out.write("choirbus-trust: run it in your own shell on the host, never inside the sandbox "
                  "(ADR-024 point 2)\n")
        return 2
    if args.command == "list":
        return _list(out)
    if args.command == "reset":
        return _reset(tty, out)
    if args.command == "receive":
        return _receive(args.files, args, out)
    if args.command == "confirm":
        return _confirm(args, tty, out)
    if args.command in ("renew", "remove"):
        return _change(args, tty, out)
    return _init(args, tty, out)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        tty = joincmd.terminal()
    except OSError:
        print("choirbus-trust: it needs your terminal (/dev/tty): its yes is never read from a pipe, "
              "a harness or the bus", file=sys.stderr)
        return 2
    with tty:
        return run(argv, tty, sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
