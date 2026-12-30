"""Which machine an agent runs on (#1623): the name its machine record states.

The agent states the value itself, so no right, filter or decision ever follows
from it; the console alone reads it, and an older login service that refuses
the publish leaves the host quiet (natsbus). The order:

1. ``CB_AGENT_MACHINE``, a setting of the machine it runs on.
2. In Kubernetes (``KUBERNETES_SERVICE_HOST``): "Kubernetes" and the pod's
   namespace, one frame per namespace — first same cluster, maybe separate
   namespaces. The namespace comes from the service-account file the pod
   mounts, else ``POD_NAMESPACE``, else "Kubernetes" alone. Never the node's
   name: the pod's host name is one.
3. A Claude Code cloud session (``CLAUDE_CODE_REMOTE=true``): "Cloud".
4. The short host name; an IP address or one that looks like a container id
   states nothing.

A name over ``MAX`` characters or with a character that is not printable
(``str.isprintable``: control and direction characters are not, letters of
any alphabet are), shows as nothing (``INVISIBLE_RE``) or stacks more than
``MARKS_MAX`` combining marks on a letter states nothing: "nothing" is an accepted outcome, and a
value that cannot be shown whole is never cut into another one.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import unicodedata
from typing import Callable, Mapping

MACHINE_ENV = "CB_AGENT_MACHINE"  # a setting per machine, no old spelling
K8S_MARKER_ENV = "KUBERNETES_SERVICE_HOST"  # every pod carries it, a node name never
K8S_NAMESPACE_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"
K8S_NAMESPACE_ENV = "POD_NAMESPACE"  # where the file is not mounted
CLOUD_ENV = "CLAUDE_CODE_REMOTE"  # a Claude Code cloud session names itself
MARKS_MAX = 3  # the most combining marks one letter may carry: more stack over the lines around
MAX = 80  # the most characters a machine name may state ("Kubernetes · " and a namespace of 63), else nothing

# Characters str.isprintable counts but that show as nothing: the fillers, the
# blank braille pattern, the grapheme joiner and the variation selectors.
INVISIBLE_RE = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0"
                          "\U000e0100-\U000e01ef]")

# A container id as a host name (docker's --hostname, docker-desktop and the
# like): 12 or more lower-case hex characters, digits first included.
CONTAINER_ID_RE = re.compile(r"[0-9a-f]{12,}")


def name_of(environ: Mapping[str, str] | None = None, *,
            hostname: str | None = None,
            read_namespace_file: Callable[[str], str] | None = None) -> str | None:
    """The machine name this agent states, None for none. ``environ`` defaults to the
    process environment; ``hostname`` and ``read_namespace_file`` are the seams the
    tests set, so a test never reads the machine it runs on."""
    env = os.environ if environ is None else environ
    given = env.get(MACHINE_ENV, "").strip()
    if given:
        return whole(given)
    if env.get(K8S_MARKER_ENV, "").strip():
        namespace = _namespace(env, read_namespace_file)
        # a namespace that cannot be shown whole (a hand-set one) is left out, never the cluster
        return (whole("Kubernetes · " + namespace) if namespace else None) or whole("Kubernetes")
    if env.get(CLOUD_ENV, "").strip().lower() == "true":
        return whole("Cloud")
    full = (hostname if hostname is not None else socket.gethostname()).strip()
    if _is_ip(full):
        return None
    host = full.split(".")[0].strip()
    if not host or CONTAINER_ID_RE.fullmatch(host):
        return None
    return whole(host)


def whole(name: str) -> str | None:
    """The name if it may be stated whole: at most MAX characters, every one printable
    (``str.isprintable``: control and direction characters are not, letters of any
    alphabet are), else None. The record's reader (natsbus.decode_machine) keeps the
    same rule, so nothing shows what no host would have stated."""
    name = name.strip()
    if not name or len(name) > MAX or not name.isprintable() or INVISIBLE_RE.search(name):
        return None
    return None if _stacked(name) else name


def _stacked(name: str) -> bool:
    """Whether more than MARKS_MAX combining marks stand in a row: the ones that stack
    (categories Mn and Me); a spacing mark (Mc) takes its own room."""
    run = 0
    for ch in name:
        run = run + 1 if unicodedata.category(ch) in ("Mn", "Me") else 0
        if run > MARKS_MAX:
            return True
    return False


def _is_ip(host: str) -> bool:
    """Whether a host name is an IP address (an IPv6 zone aside): it names no machine."""
    try:
        ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    return True


def _namespace(env: Mapping[str, str], read: Callable[[str], str] | None) -> str:
    """The pod's namespace: the service-account file the pod mounts, else the setting, else ""
    (the name states "Kubernetes" alone). One that is not printable text states none."""
    try:
        ns = (read or _read_file)(K8S_NAMESPACE_FILE).strip()
    except (OSError, UnicodeDecodeError):
        ns = ""
    if ns and ns.isprintable():
        return ns
    ns = env.get(K8S_NAMESPACE_ENV, "").strip()
    return ns if ns and ns.isprintable() else ""


def _read_file(path: str) -> str:
    """The namespace file the pod mounts, read for real: without a reader the host on a
    pod states the cluster's namespace without a setting of its own."""
    with open(path, encoding="utf-8") as mounted:
        return mounted.read()
