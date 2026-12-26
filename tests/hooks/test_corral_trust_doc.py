"""ADR-038 points 3 and 4, RT-6.51, RT-6.55: what the corral adapter tells a person to set is what
the server reads.

From 0.130.0 nothing runs at the host and `~/.config/choirbus` holds nothing the server reads: the
join is `CB_JOIN_URL` and the pin `CB_OWNER_PIN` (or the login service's key list record), passed
through from the host's environment, never set where the agent writes. The worked `.corral.yml`
grants no settings directory. The server's code is not mounted read-only (corral 0.26.0 cannot run
the host's copy in the plugin tree's place), and ADR-024 says so instead of promising it.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CORRAL = (ROOT / "adapters" / "corral.md").read_text()
ADR = (ROOT / "docs" / "arc42" / "09-architecture-decisions.md").read_text()


def _yaml() -> str:
    block = CORRAL[CORRAL.index("## A worked `.corral.yml`"):]
    return block[block.index("```yaml"):].split("```")[1]


def _listed(key: str) -> list[str]:
    yaml = _yaml()
    part = yaml[yaml.index(key) + len(key):]
    end = re.search(r"^ {0,4}\S", part, re.MULTILINE)  # the next key at the same indent or less
    part = part[:end.start()] if end else part
    return re.findall(r"^\s+- (\S+)", part, re.MULTILINE)


def test_the_worked_example_passes_the_join_and_the_pin_through_from_the_host() -> None:
    names = _listed("    passthrough:")
    for name in ("CB_JOIN_URL", "CB_SETTINGS_FINGERPRINT", "CB_OWNER_PIN"):
        assert name in names
    assert not any("config/choirbus" in g for g in _listed("    ro:"))  # nothing there is read


def test_the_adapter_names_no_host_command_and_keeps_the_values_out_of_the_agents_reach() -> None:
    assert "choirbus join" not in CORRAL and "choirbus-trust" not in CORRAL
    said = " ".join(CORRAL.split())
    assert "A project file an agent can write may still replace it" in said
    assert "`env` of `.claude/settings.json`, RISK-50; [checked values](../docs/join.md#checked-values)" in said


def test_the_adapter_says_what_no_grant_closes() -> None:
    text = CORRAL[CORRAL.index("- **The join and the pin**"):]
    text = text[:text.index("\n- **The settings**")]
    assert "RISK-37" in text and "ADR-020 point 5" in text


def test_adr_024_does_not_promise_a_read_only_mount_of_the_servers_code() -> None:
    adr = ADR[ADR.index("## ADR-024"):]
    adr = adr[:adr.index("\n## ADR-025")]
    assert "The server's code is not on that side" in adr
    assert "`from_trusted_human` or `mandated` for every session" in adr
    assert "the server's\n       code and the settings it starts with then lie" not in adr
    assert "read-only mounts of the file, the mark and the server's\n    code and settings" not in adr
