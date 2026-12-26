"""RT-6.13 step 2, RT-6.43 step 15 (#1680): the form of a permission prompt's direct message. The console's page
reads the tool and the command of an answered prompt back from the record's copy of it (promptRecord.ts), so a change
of the form here needs the page's too: both are held to tests/vectors/permission-dm.json."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from choirbus import permission

CASES = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "permission-dm.json").read_text())["cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda c: str(c["why"]))
def test_the_host_writes_the_text_the_page_reads(case: dict[str, Any]) -> None:
    text = permission.prompt(case["params"], pinned=case["pinned"], how=case["how"])
    assert text[:case.get("cut")] == case["text"]
