"""#261: an unknown CB_ name and a home outside CB_NATS_HOMES are said, not silent (RT-6.34 step 4)."""

import asyncio
import json

from choirbus import compose, config, identity, server, trust


def test_a_wrong_prefix_gets_the_swap():
    assert config.unknown_names({"CB_PROJECT_CHANNEL": "agents"}) == [
        "unknown setting CB_PROJECT_CHANNEL (did you mean CB_AGENT_HOMES?)"]


def test_the_swap_works_the_other_way():
    assert config.unknown_names({"CB_MM_NATS_HOMES": "a"}) == [
        "unknown setting CB_MM_NATS_HOMES (did you mean CB_NATS_HOMES?)"]


def test_a_typo_gets_the_closest_name_and_a_stranger_none():
    out = config.unknown_names({"CB_NATS_HOMEZ": "a", "CB_QQQQQQQQ": "b"})
    assert out == ["unknown setting CB_NATS_HOMEZ (did you mean CB_NATS_HOMES?)",
                   "unknown setting CB_QQQQQQQQ"]


def test_known_names_and_other_prefixes_are_silent():
    env = {n: "x" for n in (*config.RENAMED, *config.INTERNAL, *config.OTHER)}
    env |= {"MM_OLD": "x", "HOME": "/h", "CB_BRIDGE_ANYTHING": "x", "CB_AUTH_NATS_URL": "x"}
    assert config.unknown_names(env) == []


def test_odd_names_are_counted_not_shown():
    env = {"CB_BAD NAME\n": "x", "CB_lower": "x", "CB_\x1b[31mred": "x", "CB_QQQQQQQQ": "y"}
    assert config.unknown_names(env) == ["unknown setting CB_QQQQQQQQ", "and 3 more unknown CB_ settings"]


def test_a_name_over_64_characters_is_counted_not_shown():
    env = {"CB_" + "X" * 62: "x", "CB_" + "X" * 61: "x"}  # 65 and 64 characters
    assert config.unknown_names(env) == [f"unknown setting CB_{'X' * 61}", "and 1 more unknown CB_ settings"]


def test_more_than_the_cap_say_how_many_more():
    env = {f"CB_ZZZZ{i:02d}": "x" for i in range(14)}
    out = config.unknown_names(env)
    assert len(out) == config.UNKNOWN_CAP + 1
    assert out[0] == "unknown setting CB_ZZZZ00"
    assert out[-2] == "unknown setting CB_ZZZZ09"
    assert out[-1] == "and 4 more unknown CB_ settings"


def test_exactly_the_cap_has_no_more_line():
    env = {f"CB_ZZZZ{i:02d}": "x" for i in range(config.UNKNOWN_CAP)}
    assert not any(l.startswith("and ") for l in config.unknown_names(env))


def test_values_never_appear():
    out = "".join(config.unknown_names({"CB_PROJECT_CHANNEL": "s3cr3t-value"}))
    assert "s3cr3t-value" not in out


def test_bus_info_off_the_bus_carries_the_warning(monkeypatch):
    for var in ("MM_CHAT_URL", "MATTERMOST_URL", "MM_BOT_TOKEN", "MATTERMOST_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(server, "_client", None)
    monkeypatch.setenv("CB_PROJECT_CHANNEL", "agents")
    out = json.loads(asyncio.run(server.bus_info()))
    assert "unknown setting CB_PROJECT_CHANNEL (did you mean CB_AGENT_HOMES?)" in out["warning"]


class _OnBusClient:
    work_channel_name = "home"
    guest_channel_names: tuple[str, ...] = ()
    channel_name = ""


def _on_the_bus(monkeypatch, tmp_path):
    """A session on the bus over NATS, as far as bus_info and session_start look (RT-6.17)."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(server, "_client", _OnBusClient())
    # an earlier test may leave the client named: this fake takes no bot over (RT-6.10)
    monkeypatch.setattr(server, "_adopt_tried", True)
    monkeypatch.setattr(compose, "has_nats_side", lambda client: True)
    monkeypatch.setattr(compose, "nats_port_of", lambda client: None)
    monkeypatch.setattr(server, "_on_the_bus", lambda client: True)
    monkeypatch.setattr(identity, "settle", lambda client: None)
    monkeypatch.setenv("CB_PROJECT_CHANNEL", "agents")


UNKNOWN = "unknown setting CB_PROJECT_CHANNEL (did you mean CB_AGENT_HOMES?)"


def test_bus_info_on_the_bus_carries_the_warning(monkeypatch, tmp_path):
    """#1458: RT-6.17's on-bus answer keeps the unknown names and the trust line."""
    _on_the_bus(monkeypatch, tmp_path)
    monkeypatch.setattr(trust, "note", lambda: trust.OLD_FILE_NOTE)
    out = json.loads(asyncio.run(server.bus_info()))
    assert out["on_bus"] is True
    assert UNKNOWN in out["warning"] and trust.OLD_FILE_NOTE in out["warning"]


def test_session_start_on_nats_carries_the_warning(monkeypatch, tmp_path):
    _on_the_bus(monkeypatch, tmp_path)
    out = json.loads(asyncio.run(server.session_start("x")))
    assert "no_bot" in out and UNKNOWN in out["warning"]
