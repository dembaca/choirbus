"""`choirbus-trust`: the person's command at the host's terminal for the host's pins (ADR-024
point 2, RT-6.52). Only this command writes `trust.json` and its mark, in the person's own
shell on the host's side, never inside a sandbox; its yes is read from the controlling
terminal (`/dev/tty`), never at a harness's permission prompt, from the bus or the console.

Built in 0.119.0, not active: `list` shows the pins, `reset` takes them away, `init` refuses
until the console's pages that make the owner's first key exist (0.120.0, #817). The pin writes
of `init`, `confirm`, `renew` and `remove` follow with the objects at the host."""
from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Sequence
from typing import TextIO

from . import joincmd, joinfile, trust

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
        removed = trust.reset()
    except OSError as exc:
        out.write(f"choirbus-trust: {exc}; the mark stays, so nobody is trusted until it is removed\n")
        return 1
    out.write("Removed: " + (", ".join(removed) or "nothing") + "\n")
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
