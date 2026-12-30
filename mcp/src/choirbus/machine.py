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

A name over ``MAX`` characters or with a character that is not printable states
nothing: "nothing" is an accepted outcome, and a value that cannot be shown
whole is never cut into another one.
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

# A character that is not plain text, for the parts the machine itself states
# (a namespace); the middle dot of the fixed wording is not one of them.
_PLAIN_RE = re.compile(r"[^\x20-\x7e]")

# A character that is neither printable ASCII nor the middle dot of the fixed
# "Kubernetes · <namespace>" wording (U+00B7).
PRINTABLE_RE = re.compile(r"[^\x20-\x7e\u00b7]")


def name_of(environ: Mapping[str, str] | None = None, *,
            hostname: str | None = None,
            read_namespace_file: Callable[[str], str] | None = None) -> str | None:
    """The machine name this agent states, None for none. ``environ`` defaults to the
    process environment; ``hostname`` and ``read_namespace_file`` are the seams the
    tests set, so nothing here reads the machine it runs on by itself."""
    env = os.environ if environ is None else environ
    given = env.get(MACHINE_ENV, "").strip()
    if given:
        return _whole(given)
    if env.get(K8S_MARKER_ENV, "").strip():
        return _whole("Kubernetes · " + namespace) if (namespace := _namespace(env, read_namespace_file)) else _whole("Kubernetes")
    if env.get(CLOUD_ENV, "").strip().lower() == "true":
        return _whole("Cloud")
    host = (hostname if hostname is not None else socket.gethostname()).split(".")[0].strip()
    if not host or CONTAINER_ID_RE.fullmatch(host):
        return None
    return _whole(host)


def _namespace(env: Mapping[str, str], read: Callable[[str], str] | None) -> str:
    """The pod's namespace: the service-account file the pod mounts, else the setting, else ""
    (the name states "Kubernetes" alone). One that is not plain printable text states none."""
    if read is not None:
        try:
            ns = read(K8S_NAMESPACE_FILE).strip()
        except OSError:
            ns = ""
        if ns and not _PLAIN_RE.search(ns):
            return ns
    ns = env.get(K8S_NAMESPACE_ENV, "").strip()
    return ns if ns and not _PLAIN_RE.search(ns) else ""


def _whole(name: str) -> str | None:
    """The name if it may be stated whole: at most MAX printable characters, else None."""
    name = name.strip()
    return name if name and len(name) <= MAX and not PRINTABLE_RE.search(name) else None
