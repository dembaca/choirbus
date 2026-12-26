"""The hook tests' fixtures. Everything they need is in hook_rig.py: a test imports
from there, never from a `conftest`, a name mcp/tests has too (one run takes both)."""

from hook_rig import (  # noqa: F401
    _card_reminder_given,
    _the_hook_clients_have_a_nats_name,
    mm,
    run,
    tmp_path,
)
