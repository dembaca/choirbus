"""When a dotted link label is a file name and no host (RT-6.15)."""
from __future__ import annotations

# What a file name in a post really ends in (the bridge's linkguard fileExtensions), never
# `com`, `zip` or
# `java`. `md`, `py` and `sh` are top-level domains too: accepted (RT-6.15).
_EXTENSIONS = frozenset(
    "cfg conf css csv docx gif go gz html ini jpeg jpg js json lock log md mjs mod pdf png pptx py "
    "rst sh sql sum svg tgz toml ts tsv tsx txt xlsx xml yaml yml".split())


def is_file_link(label: str, path: str) -> bool:
    """`README.md` is a file name, not a host, where the link's path ends in it."""
    return label.rsplit(".", 1)[-1].lower() in _EXTENSIONS and path.endswith(label)
