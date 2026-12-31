"""#1861, RT-6.14 step 3: a task window read whose second page fails, or a whole one, for the tests
of the answers built on that read. The reach is a real walk's (`history_cache.walk`) over a stub
channel of two pages; the posts are the chat fake's own."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from choirbus.history_cache import Reach, walk


async def reach_of(*, second_fails: bool) -> Reach:
    """How far a walk over two pages of three posts reached: partial when the second page's
    request times out, the whole window otherwise."""
    raws = [{"id": f"{i:026d}", "create_at": 1_700_000_000_000 + i * 1000} for i in range(6)]
    asked: list[str] = []

    async def page(before: str) -> tuple[dict[str, Any] | None, list[Any]]:
        asked.append(before)
        if second_fails and len(asked) == 2:
            raise TimeoutError("the bridge did not answer within 35 s")
        at = 0 if not before else next(i for i, r in enumerate(raws[::-1]) if r["id"] == before) + 1
        got = raws[::-1][at:at + 3]
        return ({"more": True, "before": got[-1]["id"]} if at + 3 < len(raws) else {}), got

    known = await walk(page, None, 0, 25, time_of=lambda r: int(r["create_at"]))
    return known.reach(0)


def give_reach(client: Any, reach: Callable[[str | None], Reach]) -> None:
    """The client's `posts_after_reach`: its own `posts_after`, with `reach(channel_id)`. It takes the
    coordinator's `deadline` and `floor_ms` (#1862) and ignores them: the reach is given (the server
    adds the floor to it, `history_cache.posts_with_reach`)."""
    orig = client.posts_after

    async def posts_after_reach(since_ms: int, channel_id: str | None = None,
                                deadline: float | None = None, floor_ms: int | None = None) -> tuple[list[Any], Reach]:
        posts = await (orig(since_ms, channel_id=channel_id) if channel_id else orig(since_ms))
        return posts, reach(channel_id)

    client.posts_after_reach = posts_after_reach
