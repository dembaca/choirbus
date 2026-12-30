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
4. The short host name; one that looks like a container id states nothing.

A name over ``MAX`` characters or with a character that is not printable
(``str.isprintable``: control and direction characters are not, letters of
any alphabet are) states nothing: "nothing" is an accepted outcome, and a
value that cannot be shown whole is never cut into another one.
"""

from __future__ import annotations

import os
import re
import socket
from typing import Callable, Mapping

MACHINE_ENV = "CB_AGENT_MACHINE"  # a setting per machine, no old spelling
K8S_MARKER_ENV = "KUBERNETES_SERVICE_HOST"  # every pod carries it, a node name never
K8S_NAMESPACE_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"
K8S_NAMESPACE_ENV = "POD_NAMESPACE"  # where the file is not mounted
CLOUD_ENV = "CLAUDE_CODE_REMOTE"  # a Claude Code cloud session names itself
MAX = 64  # the most characters a machine name may state, else nothing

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
        return whole("Kubernetes · " + namespace) if (namespace := _namespace(env, read_namespace_file)) else whole("Kubernetes")
    if env.get(CLOUD_ENV, "").strip().lower() == "true":
        return whole("Cloud")
    host = (hostname if hostname is not None else socket.gethostname()).split(".")[0].strip()
    if not host or CONTAINER_ID_RE.fullmatch(host):
        return None
    return whole(host)


def whole(name: str) -> str | None:
    """The name if it may be stated whole: at most MAX characters, every one printable
    (``str.isprintable``: control and direction characters are not, letters of any
    alphabet are), else None. The record's reader (natsbus.decode_machine) keeps the
    same rule, so nothing shows what no host would have stated."""
    name = name.strip()
    return name if name and len(name) <= MAX and name.isprintable() else None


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
