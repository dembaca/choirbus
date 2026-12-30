"""An agent's attestation across host versions (RT-6.41 step 3, #1494): the login service of 0.133.0
says in `owner_key_list` whether a key list was ever kept for the agent's owner, and no host may lose
the record over it.

The fixture `testdata/login_records/attestation.json` is what the Go writer emits (its test in
`services/auth/internal/callout` compares it, `-update-login-records` rewrites it). Each host's own
`decode_attestation`, loaded from the release tag (older_hosts.py), reads it as it reads the same
record without the key. Without the tags PROVEN (the fixture's digest) stands in: a tag's code never
changes, so the proof holds while the fixture does, and CI fails once it changed until the rows run
again with the tags.
"""

from __future__ import annotations

import json

import pytest
from older_hosts import OLDER_HOSTS, RENAMED_HOSTS, TESTDATA, check_proven, file_digest, older

from choirbus import natsbus

TEST = "mcp/tests/test_attest_older_hosts.py"
FIXTURE = TESTDATA / "login_records" / "attestation.json"
AGENT = "q7k2m9x4p3r5t6v2w3y4z5a6b"  # the fixture's agent, the Go test's
PROVEN = {"login_records/attestation.json": "2747bf971c8ebfa3f001c3052160e53f8266b69fe6f4de4ac382646c728f1f5c"}


def _digests() -> dict[str, str]:
    return {"login_records/attestation.json": file_digest(FIXTURE)}


@pytest.mark.parametrize("host", ("today", *OLDER_HOSTS, *RENAMED_HOSTS, "v0.130.0", "v0.131.0"))
@pytest.mark.parametrize("value", ["never", "listed"])
def test_every_host_keeps_an_attestation_that_speaks_of_a_key_list(host: str, value: str,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    mods, from_tag = {"natsbus": natsbus}, False
    if host != "today":
        mods, from_tag = older(host, mods, PROVEN, _digests, monkeypatch, TEST)
    record = json.loads(FIXTURE.read_bytes())
    assert record.pop("owner_key_list") == "never"
    read = mods["natsbus"].decode_attestation(json.dumps(record | {"owner_key_list": value}).encode(), AGENT)
    without = mods["natsbus"].decode_attestation(json.dumps(record).encode(), AGENT)
    assert (read.owner_anchor, read.home, read.cut, read.exp) == ("alice", "home", False, 1_800_000_900.0)
    if from_tag:  # today's host reads the key, and stands in for a tag this checkout lacks
        assert read == without
    check_proven(from_tag, _digests, PROVEN)


@pytest.mark.parametrize("host", ("today", *OLDER_HOSTS, *RENAMED_HOSTS, "v0.130.0", "v0.131.0", "v0.133.0"))
def test_every_host_keeps_an_attestation_that_speaks_of_remarks(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """#770: the login service of 0.134.0 states `remarks` for a host that reads them; the others ignore the key."""
    mods, from_tag = {"natsbus": natsbus}, False
    if host != "today":
        mods, from_tag = older(host, mods, PROVEN, _digests, monkeypatch, TEST)
    record = json.loads(FIXTURE.read_bytes())
    read = mods["natsbus"].decode_attestation(json.dumps(record | {"remarks": True}).encode(), AGENT)
    without = mods["natsbus"].decode_attestation(json.dumps(record).encode(), AGENT)
    if from_tag:
        assert read == without
    else:
        assert (read.remarks, without.remarks) == (True, False)
    check_proven(from_tag, _digests, PROVEN)
