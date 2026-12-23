"""A person's document for the agent (RT-6.23 step 5, ADR-042): a PDF as its text, or whole for a
harness that takes it.

The parsers never run here: `read` starts `doctext` as a process of its own, gives it the bytes on
its stdin and reads one JSON object from its stdout. This server's own stdin and stdout carry
JSON-RPC and are never the child's, its environment holds nothing (no token, no setting), and it is
killed when it takes too long. Nothing is written to a file.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import TYPE_CHECKING, Any

from .docout import MEMORY_EXIT, TOO_LARGE

if TYPE_CHECKING:
    from .files import Fetched

READ_SEC = 20.0  # one document, the process's start included
ANSWER_MAX = 1024 * 1024  # the child's JSON: its text, at most 12 bytes a character
READER = (sys.executable, "-I", "-m", "choirbus.doctext")
# The one variable the interpreter itself may need to start; nothing of the session's.
_ENV = ("LD_LIBRARY_PATH",)
BROKE_OFF = "its reader broke off"
WHOLE_PDF = "the whole PDF follows as a resource"
_one = asyncio.Lock()  # one document is parsed at a time: each may take the reader's memory


def takes_pdf(client: str) -> bool:
    """Whether the MCP client of this name is known to hand the model a PDF from a tool's result.
    Claude Code saves the resource in its session's folder and names the path, which its Read tool
    opens without a prompt (tried with 2.1.345, up to 9 MB). Any other client, one without a name
    too, gets the text: not tried, or not able to."""
    return client.strip().lower().startswith("claude-code")


async def show(got: Fetched, whole_pdf: bool) -> None:
    """Put a fetched document's content into `got`: the PDF itself where the harness takes it,
    else the text or the reason why there is none."""
    if whole_pdf and got.document.startswith(b"%PDF-"):
        got.pdf = got.document
        got.meta["note"] = WHOLE_PDF
        return
    got.meta |= _shown(await read(got.document))


def _shown(answer: dict[str, str]) -> dict[str, str]:
    """The reader's answer as fields of the result: what was left out before the text."""
    if refused := answer.get("refused"):
        return {"note": f"not read: {refused}; metadata only"}
    if not answer.get("text"):
        return {"note": "; ".join(x for x in ("no text in it", answer.get("note")) if x)}
    return {k: answer[k] for k in ("note", "text") if answer.get(k)}


async def read(data: bytes) -> dict[str, str]:
    """The text of a document, or `refused` with the reason. Never raises for a bad file."""
    async with _one:
        try:
            code, body = await asyncio.wait_for(_ask(data), READ_SEC)
        except asyncio.TimeoutError:
            return {"refused": f"reading it takes over {READ_SEC:.0f} s"}
        except OSError as exc:
            return {"refused": f"its reader did not start ({type(exc).__name__})"}
        except ValueError:
            return {"refused": BROKE_OFF}
    if code == MEMORY_EXIT:
        return {"refused": TOO_LARGE}
    return _parsed(body)


def _parsed(body: bytes) -> dict[str, str]:
    try:
        answer = json.loads(body)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        return {"refused": BROKE_OFF}
    return {str(k): str(v) for k, v in answer.items()}


async def _ask(data: bytes) -> tuple[int, bytes]:
    """The child's exit code and answer; it is gone when this returns or is cancelled."""
    child = await asyncio.create_subprocess_exec(
        *READER, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, cwd="/", start_new_session=True,
        env={k: os.environ[k] for k in _ENV if k in os.environ})
    try:
        _, body = await asyncio.gather(_feed(child.stdin, data), _answer(child.stdout))
        return await child.wait(), body
    finally:
        if child.returncode is None:
            child.kill()
            await child.communicate()  # not wait(): that never ends while its output is unread


async def _feed(stdin: Any, data: bytes) -> None:
    try:
        stdin.write(data)
        await stdin.drain()
        stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        pass  # the child refused the file before it read it all: its answer says why


async def _answer(stdout: Any) -> bytes:
    body = bytearray()
    while chunk := await stdout.read(65536):
        body += chunk
        if len(body) > ANSWER_MAX:  # no reader of ours writes that much
            raise ValueError("the reader's answer is too long")
    return bytes(body)
