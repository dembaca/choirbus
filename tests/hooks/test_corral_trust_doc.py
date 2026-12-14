"""RT-6.52, ADR-024 point 2: what the corral adapter tells a person to grant is what the server reads.

The pins (`trust.json`, the mark `trust.pinned`) lie in the host's settings directory, beside the
join file. The worked `.corral.yml` grants that directory read-only: that one grant keeps the pins out
of the agent's hands. The server's code is not mounted read-only (corral 0.26.0 cannot run the host's copy
in the plugin tree's place), and ADR-024 says so instead of promising it.
"""

from __future__ import annotations

import re
from pathlib import Path

from choirbus import joinfile, trust

ROOT = Path(__file__).resolve().parents[2]
CORRAL = (ROOT / "adapters" / "corral.md").read_text()
ADR = (ROOT / "docs" / "arc42" / "09-architecture-decisions.md").read_text()


def _ro_grants() -> list[str]:
    block = CORRAL[CORRAL.index("## A worked `.corral.yml`"):]
    yaml = block[block.index("```yaml"):].split("```")[1]
    ro = yaml[yaml.index("    ro:") + len("    ro:"):]
    end = re.search(r"^ {0,4}\S", ro, re.MULTILINE)  # the next key at the same indent or less
    ro = ro[:end.start()] if end else ro
    return re.findall(r"^\s+- (\S+)", ro, re.MULTILINE)


def test_the_worked_example_grants_the_directory_the_server_reads_the_pins_from() -> None:
    folder = "~/" + "/".join(joinfile.DIR_PARTS)
    assert folder in _ro_grants()
    assert trust.FILE == "trust.json" and trust.MARK == "trust.pinned"
    for name in (trust.FILE, trust.MARK):
        assert name in CORRAL[CORRAL.index("## A worked `.corral.yml`"):]


def test_the_adapter_says_what_the_grant_does_not_close() -> None:
    text = CORRAL[CORRAL.index("- **The pins**"):]
    text = text[:text.index("\n- **The settings**")]
    assert "choirbus-trust" in text and "never in the sandbox" in text
    # the tool that takes the owner's yes runs from the host's installation, not the sandbox's copy
    assert "from the host's own installation" in text and "uvx --no-config --from 'git+https://github.com/dembaca/choirbus@v<version>#subdirectory=mcp' choirbus-trust" in text
    assert "host's own plugin\n  directory" not in text  # a plugin tree unsandboxed sessions can write is no place for the judge
    assert "RISK-37" in text and "ADR-020 point 5" in text


def test_the_adapter_names_the_inbox_the_server_writes_and_the_host_judges() -> None:
    from choirbus import trustinbox

    text = CORRAL[CORRAL.index("- **The inbox for the console's trust objects**"):]
    text = text[:text.index("\n- **The settings**")]
    assert f"/.local/state/choirbus/{trustinbox.DIR_NAME}" in text
    assert "choirbus-trust receive --inbox" in text and "nothing is judged in the sandbox" in text


def test_adr_024_does_not_promise_a_read_only_mount_of_the_servers_code() -> None:
    adr = ADR[ADR.index("## ADR-024"):]
    adr = adr[:adr.index("\n## ADR-025")]
    assert "The server's code is not on that side" in adr
    assert "`from_trusted_human` or `mandated` for every session" in adr
    assert "the server's\n       code and the settings it starts with then lie" not in adr
    assert "read-only mounts of the file, the mark and the server's\n    code and settings" not in adr
