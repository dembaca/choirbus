"""The private nats-server's users and rights (#1473), and how host and client log in to it.

Two users, nothing else (no `no_auth_user`, no anonymous connection), `<m>` the machine:

  client  publish   acpx.ctl.<m>  acpx.<m>.*.in  acpx.<m>.*.ack
          subscribe acpx.<m>.*.out  _INBOX.>
  host    publish   acpx.<m>.*.out, and a reply to a request it received (`allow_responses`)
          subscribe acpx.ctl.<m>  acpx.<m>.*.in  acpx.<m>.*.ack

That is all the two use: the host subscribes the control subject and each session's `.in` and
`.ack` (`Host.start`), publishes `.out` (`Host._publish`) and answers a control request with
`msg.respond` (`Host._on_ctl`), which goes to the request's reply subject: `allow_responses` lets
it publish there once, and nowhere else under `_INBOX`. The client publishes `.in` and `.ack`
(`Tunnel`), subscribes `.out`, and sends `start`/`stop` as requests (`nc.request`), whose answer
comes to a `_INBOX.<id>.*` subscription of its own. A flush is a PING, no subject.

So only the client publishes on `.in`, `.ack` and the control subject. An agent that shares the
host's sandbox and reads the host's password gets the host's rights only: it can read `.in` (the
prompts and the client's answers), forge `.out` towards the client and answer a control request,
but never publish a permission answer, a prompt or a start. Its forged `.out` can still show a
permission question with harmless text and the id of a real pending request (`resume.InOrder` takes a
newer epoch), so the person's yes approves something other than what they read: a point for ADR-034.

  python -m acpx.natsconf --port P --machine M --client-password-file F --host-password-file F --out FILE

writes the server's configuration (0600, never overwritten), listening on 127.0.0.1 only. The
passwords stand in it in plain text; the file is the client's, outside the agent's sandbox.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from typing import Any

#: a machine name, as the host takes it (`host.MACHINE_RE`); one subject token
MACHINE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
#: what a password must look like to be written into the server's configuration unquoted-safe
CONF_PASSWORD_RE = re.compile(r"[A-Za-z0-9._~+/=-]{16,256}")
PRIVATE_MODES = (0o600, 0o400)


class PasswordFileError(ValueError):
    pass


def read_password(path: str) -> str:
    """The password in `path`: one trailing newline stripped; refused when the file is a link, not
    a regular file, readable or writable by group or others (mode 0600 or 0400 only), or empty."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise PasswordFileError(f"{path}: cannot open ({exc.strerror})") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise PasswordFileError(f"{path}: not a regular file")
        if stat.S_IMODE(st.st_mode) not in PRIVATE_MODES:
            raise PasswordFileError(f"{path}: mode must be 0600 or 0400, is {stat.S_IMODE(st.st_mode):04o}")
        raw = f.read(4097)
    if len(raw) > 4096:
        raise PasswordFileError(f"{path}: too long")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise PasswordFileError(f"{path}: not UTF-8") from None
    text = text[:-1] if text.endswith("\n") else text
    if not text:
        raise PasswordFileError(f"{path}: empty")
    return text


def credentials(user: str | None, password_file: str | None) -> dict[str, str]:
    """`nats.connect`'s `user` and `password` from the switches, both or neither; {} for neither."""
    if (user is None) != (password_file is None):
        raise PasswordFileError("--nats-user and --nats-password-file go together")
    if user is None or password_file is None:
        return {}
    if not user:
        raise PasswordFileError("--nats-user: empty")
    return {"user": user, "password": read_password(password_file)}


def add_switches(p: argparse.ArgumentParser) -> None:
    p.add_argument("--nats-user", help="the NATS user (with --nats-password-file)")
    p.add_argument("--nats-password-file",
                   help="a file (mode 0600 or 0400) with the user's password; never on the command line")


def permissions(machine: str) -> dict[str, dict[str, Any]]:
    """Each user's rights on the server for `machine` (the module's docstring)."""
    if not MACHINE_RE.fullmatch(machine):
        raise ValueError("machine name")
    ctl, base = f"acpx.ctl.{machine}", f"acpx.{machine}.*"
    return {
        "client": {"publish": {"allow": [ctl, f"{base}.in", f"{base}.ack"]},
                   "subscribe": {"allow": [f"{base}.out", "_INBOX.>"]}},
        "host": {"publish": {"allow": [f"{base}.out"]},
                 "subscribe": {"allow": [ctl, f"{base}.in", f"{base}.ack"]},
                 "allow_responses": True},
    }


def server_conf(port: int, machine: str, client_password: str, host_password: str) -> str:
    """A nats-server configuration: 127.0.0.1:`port`, the users `client` and `host`, nobody else."""
    if not 0 < port < 65536:
        raise ValueError("port")
    for who, pw in (("client", client_password), ("host", host_password)):
        if not CONF_PASSWORD_RE.fullmatch(pw):
            raise PasswordFileError(f"the {who} password: 16 to 256 of A-Z a-z 0-9 . _ ~ + / = -")
    if client_password == host_password:
        raise PasswordFileError("the client and the host need different passwords")
    rights = permissions(machine)
    users = [{"user": name, "password": pw, "permissions": rights[name]}
             for name, pw in (("client", client_password), ("host", host_password))]
    body = ",\n".join("    " + json.dumps(u, separators=(", ", ": ")) for u in users)
    return (f"# acpx (#1473): written by python -m acpx.natsconf; holds passwords, keep it 0600\n"
            f"host: 127.0.0.1\nport: {port}\n"
            f"authorization {{\n  users: [\n{body}\n  ]\n}}\n")


def write_private(path: str, text: str) -> None:
    """`text` into a new file `path`, 0600; an existing one is never overwritten."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(text)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m acpx.natsconf",
                                description="the private nats-server's configuration (#1473)")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--machine", required=True)
    p.add_argument("--client-password-file", required=True)
    p.add_argument("--host-password-file", required=True)
    p.add_argument("--out", required=True, help="the new configuration file (0600, never overwritten)")
    return p


def main(argv: list[str] | None = None) -> int:
    p = parser()
    args = p.parse_args(argv)
    try:
        text = server_conf(args.port, args.machine, read_password(args.client_password_file),
                           read_password(args.host_password_file))
        write_private(args.out, text)
    except (PasswordFileError, ValueError) as exc:
        p.error(str(exc))
    except FileExistsError:
        p.error(f"{args.out} exists; it is never overwritten")
    except OSError as exc:
        p.error(f"{args.out}: {exc.strerror}")
    print(f"wrote {args.out} (users client and host, 127.0.0.1:{args.port})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
