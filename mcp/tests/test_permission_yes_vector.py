"""RT-6.13 step 7, RT-6.67 step 7: the host reads a verdict on a permission prompt as
tests/vectors/permission-yes.json says, and so does the bridge
(services/bridge/internal/permission/yes_vector_test.go): a yes counts only from a post never edited, a no
always, so the bridge carries no edited text the host would take as a yes."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from choirbus import permission

VECTOR = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "permission-yes.json").read_text())


def test_the_vectors_space_and_letters_are_what_the_hosts_pattern_reads() -> None:
    """The vector's lists are this host's own: every code point `\\s` matches, and those above ASCII that the
    id's letters take without case."""
    assert VECTOR["space"] == [c for c in range(0x110000) if re.match(r"\s", chr(c))]
    assert VECTOR["letters"] == [c for c in range(128, 0x110000) if re.fullmatch(r"[a-km-z]", chr(c), re.I)]
    for c in VECTOR["space"]:
        assert permission.parse(f"yes{chr(c)}abcde") == ("allow", "abcde"), hex(c)


@pytest.mark.parametrize("case", VECTOR["cases"], ids=[c["why"] for c in VECTOR["cases"]])
def test_the_host_reads_each_form_as_the_vector_says(case: dict[str, Any]) -> None:
    parsed = permission.parse(case["text"])
    assert (parsed[0] if parsed else None) == case["verdict"]
