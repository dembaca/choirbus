"""The hooks' words to the host about its permission prompts and turns, over the hook API's real routes
(RT-6.13 step 5, #1680): for test_permission_next_prompt.py and test_permission_turn_end.py. The host is
prompt_host's; only its bus login and the status the presence would write are left out."""
from __future__ import annotations

import contextlib
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from prompt_host import BASH, Host, once

from choirbus import background, hookapi, lease, promptorigin, promptrelay, server


class Turns:
    """One session: `now` is the time that prompts, reports and routes see."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, host: Host, http: httpx.AsyncClient) -> None:
        self.host, self.http, self.now = host, http, float(int(time.time()))
        monkeypatch.setattr(time, "time", lambda: self.now)

    def later(self, sec: float) -> None:
        self.now += sec

    async def post(self, route: str, body: dict[str, Any]) -> int:
        """The status a hook gets for this body, once the lines left to the background are out."""
        answer = await self.http.post(route, json=body)
        await once(lambda: not server._background)
        return answer.status_code

    async def reported(self, tool: str = "Bash", *, subagent: bool = False) -> None:
        """The PermissionRequest hook's word."""
        assert await self.post("/v1/permission/asked", {"tool": tool, "subagent": subagent}) == 200

    async def asked(self, *, subagent: bool = False, params: dict[str, Any] = BASH) -> dict[str, Any]:
        """Claude Code opens a prompt: the channel's request and the hook's word."""
        made = await self.host.asks(params)
        await self.reported(params["tool_name"], subagent=subagent)
        return made

    async def works(self, **more: Any) -> None:
        assert await self.post("/v1/presence", {"state": "working", "label": "x", **more}) == 200

    async def person_prompts(self) -> None:
        """The person sends the next prompt, a minute later."""
        self.later(60)
        await self.works(prompt_at=int(self.now))

    def open(self) -> set[str]:
        return set(promptrelay._relay.pending)


@contextlib.asynccontextmanager
async def session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Turns]:
    async def no_status(*_a: Any) -> None:
        return None

    promptorigin.forget()
    background.clear()
    monkeypatch.setattr(lease, "set_status", no_status)
    monkeypatch.setattr(lease, "background_changed", no_status)
    monkeypatch.setattr(hookapi, "served", lambda _client: True)
    host = Host(monkeypatch, tmp_path)

    async def port() -> Any:
        return host.port

    api = hookapi.HookAPI(port)
    await api.start(write_file=False)
    async with httpx.AsyncClient(base_url=api.endpoint, headers={"Authorization": f"Bearer {api.key}"}) as http:
        yield Turns(monkeypatch, host, http)
    await api.close()
    background.clear()
