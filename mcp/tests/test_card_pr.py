"""#201: the pull request on the card (RT-6.37): a number and a GitHub `owner/repo`, never a URL;
kept by a new announce until the branch or the project changes; older hosts read past it."""

import json
from types import ModuleType

import pytest

from choirbus import natsbus, ownpost, server, workspace_project
from choirbus.natsbus import PresenceCard

from fakes import FakeChat
from older_hosts import OLDER_HOSTS, RENAMED_HOSTS, load, tag_source


@pytest.fixture
def chat(monkeypatch):
    for v in ("CB_RESPONSIBLE_HUMAN", "CB_AGENT_KIND"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    c = FakeChat(uid="b" * 26, username="agent-x", trusted={"h" * 26: "dembaca"}, channel="proj", post_id="p1")
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server, "_hello", server.hellocard.CARD)
    server.hellocard.CARD.clear()
    monkeypatch.setattr(workspace_project, "from_workspace", lambda: "acme/atlas")
    monkeypatch.setattr(workspace_project, "remote_url", lambda: "git@github.com:acme/atlas.git")
    return c


def card_pr() -> tuple[int | None, str | None]:
    card = server._presence_card()
    return card.pr, card.pr_repo


async def announce(**more) -> dict:
    return json.loads(await server.announce(project="atlas", task="notes", model="Opus", **more))


@pytest.mark.parametrize("url", ["https://github.com/acme/atlas.git", "https://github.com/acme/atlas/",
                                 "https://x-token@github.com/acme/atlas", "git@github.com:acme/atlas",
                                 "ssh://git@github.com/acme/atlas.git"])
def test_a_github_remote_gives_the_repository(url: str) -> None:
    assert workspace_project.github_repo(url) == "acme/atlas"


@pytest.mark.parametrize("url", ["", "/srv/git/atlas.git", "https://gitlab.com/acme/atlas.git",
                                 "https://github.com.example.com/acme/atlas", "https://example.com/github.com/a/b",
                                 "git@github-work:acme/atlas.git", "https://github.com/acme/atlas/tree/main"])
def test_any_other_remote_gives_none(url: str) -> None:
    assert workspace_project.github_repo(url) == ""


@pytest.mark.parametrize("bad", [0, -1, True, "48", 48.0, natsbus.CARD_PR_MAX + 1, None])
def test_the_card_drops_a_number_that_is_none(bad: object) -> None:
    body = json.dumps({"v": 1, "status": "online", "pr": bad, "pr_repo": "acme/atlas"}).encode()
    card = natsbus.decode_presence_card(body)
    assert (card.pr, card.pr_repo) == (None, None)


@pytest.mark.parametrize("bad", ["https://evil.example/x", "acme", "acme/atlas/..", "acme/..", "acme/.",
                                 "a.b/c", "-a/b", "a/b?c", "a/b#c", "a b/c", 3])
def test_the_card_drops_a_repository_that_is_none(bad: object) -> None:
    body = json.dumps({"v": 1, "status": "online", "pr": 48, "pr_repo": bad}).encode()
    card = natsbus.decode_presence_card(body)
    assert (card.pr, card.pr_repo) == (48, None)


def test_the_number_travels_and_is_shed_before_the_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    card = PresenceCard(branch="feat/x", pr=48, pr_repo="acme/atlas")
    assert natsbus.decode_presence_card(natsbus.encode_presence("online", card=card)) == card
    monkeypatch.setattr(natsbus, "PRESENCE_BODY_MAX", 50)
    got = json.loads(natsbus.encode_presence("online", card=card))
    assert "branch" in got and "pr" not in got and "pr_repo" not in got


@pytest.mark.asyncio
async def test_announce_takes_the_number_and_keeps_it_until_the_branch_changes(
        chat, monkeypatch: pytest.MonkeyPatch) -> None:
    record: dict[str, str] = {}
    monkeypatch.setattr(ownpost, "read", lambda uid: record)
    await announce(branch="feat/notes", pr="#48")
    record.update(HELLO="hello-root", CHANNEL=await chat.work_channel_id())  # a HELLO this session has
    assert card_pr() == (48, "acme/atlas")
    await announce(branch="feat/notes")
    assert card_pr() == (48, "acme/atlas")
    await announce(branch="feat/notes", pr=49)
    assert card_pr() == (49, "acme/atlas") and "pr: #48 → #49" in chat.posted[-1]["message"]
    await announce(branch="main")
    assert card_pr() == (None, None) and "pr: #49 → –" in chat.posted[-1]["message"]
    await announce(branch="main")
    assert "pr:" not in chat.posted[-1]["message"]


@pytest.mark.asyncio
async def test_pr_0_takes_it_off_for_a_restarted_server_too(chat, monkeypatch: pytest.MonkeyPatch) -> None:
    await announce(branch="main", pr="48")
    await announce(branch="main", pr=0)
    assert card_pr() == (None, None)
    monkeypatch.setattr(server, "_hello", {})  # the new process
    assert card_pr() == (None, None)


@pytest.mark.parametrize("url", ["ssh://git@github.com:22/b", "git@github.com/acme/atlas",
                                 "ssh://git@github.com:acme/atlas"])
def test_a_port_is_no_owner(url: str) -> None:
    assert workspace_project.github_repo(url) == ""


def test_an_ssh_port_is_left_out() -> None:
    assert workspace_project.github_repo("ssh://git@github.com:22/acme/atlas.git") == "acme/atlas"


@pytest.mark.asyncio
async def test_a_project_change_clears_it_too(chat, monkeypatch: pytest.MonkeyPatch) -> None:
    await announce(branch="main", pr="48")
    monkeypatch.setattr(workspace_project, "from_workspace", lambda: "acme/other")
    await announce(branch="main")
    assert card_pr() == (None, None)


@pytest.mark.asyncio
async def test_without_a_github_remote_the_number_has_no_repository(chat, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workspace_project, "remote_url", lambda: "git@gitlab.com:acme/atlas.git")
    await announce(branch="x", pr="48")
    assert card_pr() == (48, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["https://github.com/a/b/pull/1", "acme/atlas#48", "00", "048", "48; rm", "#"])
async def test_announce_refuses_anything_but_a_number(chat, bad: str) -> None:
    assert "refused" in await announce(pr=bad)
    assert not chat.posted


@pytest.mark.parametrize("tag", ("today", *OLDER_HOSTS, *RENAMED_HOSTS, "v0.133.0"))
def test_every_host_and_console_reads_a_presence_with_a_pull_request(tag: str,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """An older host, and a console built on an older package, ignores the two new keys."""
    old: ModuleType = natsbus
    if tag != "today":
        source = tag_source(tag, "natsbus")
        if source is None:
            pytest.skip(f"{tag} is not fetched")
        old = load(tag, "natsbus", source, monkeypatch)
    body = natsbus.encode_presence("online", "b" * 26, "a-bot",
                                   PresenceCard(harness="claude-code", branch="x", pr=48, pr_repo="acme/atlas", untaken=1_790_000_000))
    assert old.decode_presence(body) == "online"
    read = old.decode_presence_card(body)
    assert (read.harness, read.branch) == ("claude-code", "x")
