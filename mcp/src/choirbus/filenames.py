"""When a dotted link label is a file name and no host (RT-6.15)."""
from __future__ import annotations

# What a file name in a post really ends in (the bridge's linkguard fileExtensions), never
# `com` or `zip`. `md`, `py` and `sh` are top-level domains too: accepted (RT-6.15).
_EXTENSIONS = frozenset(
    "conf css go html js json lock log md mjs mod png py sh sum svg toml ts tsx txt yaml yml".split())


def is_file_link(label: str, path: str) -> bool:
    """`README.md` is a file name, not a host, where the link's path ends in it."""
    return label.rsplit(".", 1)[-1].lower() in _EXTENSIONS and path.endswith(label)
