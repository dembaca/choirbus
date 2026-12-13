"""`choirbus-trust`: the person's command at the host's terminal for the host's pins (ADR-024
point 2, RT-6.52). Only this command writes `trust.json` and its mark, in the person's own
shell on the host's side, never inside a sandbox; its yes is read from the controlling
terminal (`/dev/tty`), never at a harness's permission prompt, from the bus or the console.

Built in 0.119.0, not active: `list` shows the pins, `reset` takes them away, `receive` takes the
envelopes of signed objects from files, `confirm` is the owner's yes to what waits, `renew` and
`remove` change a pin at the terminal; `init` refuses until the console's pages that make the
owner's first key exist (0.120.0, #817). Nothing brings an envelope to a host before then, so no
host pins."""
from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from . import config, joincmd, joinfile, trust, trustinbox, trustops, trustwrite
from .served import Refused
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
    sub.add_parser("init", help="pin the owner's first key (not active yet)")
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
    out.write("choirbus-trust init: not active yet. The owner's first key is made on a page of the "
              "operator console, which is built for 0.120.0 (ADR-024 point 3, #817); nothing is written.\n")
    return 2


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
