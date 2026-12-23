"""RT-6.23 step 5: a document is read in a process of its own, which has nothing of the
server's, ends in time, and never holds up the event loop."""

import asyncio
import json
import os
import subprocess
import sys
import time

import pytest

from choirbus import docout, doctext, documents
from pdfs import WHOLE

# What the interpreter or macOS puts into an empty environment by itself.
OWN = {"LC_CTYPE", "__CF_USER_TEXT_ENCODING", "LD_LIBRARY_PATH"}


def _reader(monkeypatch, script: str) -> None:
    monkeypatch.setattr(documents, "READER", (sys.executable, "-I", "-c", script))


async def test_the_reader_gets_nothing_of_the_servers(monkeypatch):
    """No variable of the session's, no stream of the server's (JSON-RPC runs there), no other
    open file, a working directory outside the project."""
    monkeypatch.setenv("CB_BUS_KEY", "secret")
    extra = os.open(os.devnull, os.O_RDONLY)
    os.set_inheritable(extra, True)
    _reader(monkeypatch, "import json, os, sys\n"
            "open_ = []\n"
            "for fd in range(256):\n"
            "    try: s = os.fstat(fd); open_.append([fd, s.st_dev, s.st_ino])\n"
            "    except OSError: pass\n"
            "print(json.dumps({'env': json.dumps(sorted(os.environ)), 'fds': json.dumps(open_),"
            " 'cwd': os.getcwd(), 'got': len(sys.stdin.buffer.read())}))")
    try:
        got = await documents.read(b"x" * 300_000)
    finally:
        os.close(extra)
    assert got["got"] == "300000" and got["cwd"] == "/"
    assert set(json.loads(got["env"])) <= OWN
    fds = json.loads(got["fds"])
    assert [fd for fd, _, _ in fds] == [0, 1, 2]
    mine = {(os.fstat(fd).st_dev, os.fstat(fd).st_ino) for fd in (0, 1)}
    assert not mine & {(dev, ino) for fd, dev, ino in fds if fd < 2}


async def test_a_reader_that_hangs_is_killed_and_the_loop_runs_on(monkeypatch, tmp_path):
    pid = tmp_path / "pid"
    _reader(monkeypatch, f"import os, time; open({str(pid)!r}, 'w').write(str(os.getpid())); time.sleep(60)")
    monkeypatch.setattr(documents, "READ_SEC", 1.0)
    began = time.monotonic()
    reading = asyncio.create_task(documents.read(b"x"))
    ticks = 0
    while not reading.done():
        await asyncio.sleep(0.01)
        ticks += 1
    assert await reading == {"refused": "reading it takes over 1 s"}
    assert ticks > 20 and time.monotonic() - began < 10
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


async def test_a_cancelled_call_leaves_no_reader(monkeypatch, tmp_path):
    pid = tmp_path / "pid"
    _reader(monkeypatch, f"import os, time; open({str(pid)!r}, 'w').write(str(os.getpid())); time.sleep(60)")
    reading = asyncio.create_task(documents.read(b"x"))
    while not (pid.exists() and pid.read_text()):
        await asyncio.sleep(0.01)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


@pytest.mark.parametrize("script, why", [
    ("import sys; sys.exit(1)", "its reader broke off"),
    ("print('[1]')", "its reader broke off"),
    ("print('{\"text\": \"' + 'x' * 3_000_000 + '\"}')", "its reader broke off"),  # valid, but too long
    (f"import os; os._exit({docout.MEMORY_EXIT})", docout.TOO_LARGE),
])
async def test_a_reader_that_breaks_off_is_a_reason(monkeypatch, script, why):
    _reader(monkeypatch, script)
    assert await documents.read(b"x" * 2_000_000) == {"refused": why}


async def test_a_reader_that_does_not_start_is_a_reason(monkeypatch):
    monkeypatch.setattr(documents, "READER", ("/nowhere/python",))
    assert await documents.read(b"x") == {"refused": "its reader did not start (FileNotFoundError)"}


async def test_one_document_is_read_at_a_time(monkeypatch, tmp_path):
    log = tmp_path / "log"
    _reader(monkeypatch, "import time\n"
            f"f = open({str(log)!r}, 'a'); f.write('['); f.flush(); time.sleep(0.2); f.write(']'); print('{{}}')")
    await asyncio.gather(*(documents.read(b"x") for _ in range(3)))
    assert log.read_text() == "[][][]"


LIMITED = ("import json, os, resource, sys, time\n"
           "from choirbus import doctext\n"
           "doctext._limit_process()\n")


def _limited(script: str, timeout: float = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-I", "-c", LIMITED + script],
                          capture_output=True, text=True, timeout=timeout)


def test_the_reader_ends_itself_over_its_memory():
    got = _limited("x = []\n"
                   "for _ in range(100): x.append(b'x' * (20 << 20)); time.sleep(0.02)\n"
                   "print('all of it')")
    assert "all of it" not in got.stdout
    assert got.returncode == docout.MEMORY_EXIT or "MemoryError" in got.stderr


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS takes no RLIMIT_AS")
def test_on_linux_one_large_allocation_fails_at_once():
    assert "MemoryError" in _limited("bytearray(800 << 20)").stderr


def test_the_reader_writes_no_file_and_has_its_seconds(tmp_path):
    got = _limited(f"print(resource.getrlimit(resource.RLIMIT_CPU)[1])\n"
                   f"with open({str(tmp_path / 'f')!r}, 'w') as f: f.write('x')")
    assert got.stdout.strip() == str(doctext.CPU_SEC)
    assert "File too large" in got.stderr and (tmp_path / "f").read_text() == ""


def test_a_file_over_the_limit_is_not_read():
    got = subprocess.run(documents.READER, input=b"%PDF-" + b"x" * doctext.INPUT_MAX, capture_output=True, timeout=30)
    assert json.loads(got.stdout) == {"refused": "over 8 MB"}


def test_the_server_never_loads_a_parser():
    """A start is no slower for it: pypdf and the readers load in the reader's process only."""
    probe = ("import sys, choirbus.server\n"
             "print([m for m in ('pypdf', 'choirbus.doctext', 'choirbus.pdftext', 'choirbus.office',"
             " 'choirbus.officexml', 'choirbus.ooxml', 'choirbus.sheets')"
             " if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True, cwd="/")
    assert out.stdout.strip() == "[]", out.stdout


STDIO = """
import base64, sys
from mcp.server.mcpserver import MCPServer
from choirbus import documents
server = MCPServer("t")
@server.tool()
async def look() -> str:
    return (await documents.read(base64.b64decode(sys.argv[1])))["text"]
server.run("stdio")
"""


def test_a_stdio_server_reads_a_document_while_it_speaks_json_rpc():
    """The reader takes nothing from the server's stdin and writes nothing to its stdout."""
    import base64
    server = subprocess.Popen([sys.executable, "-c", STDIO, base64.b64encode(WHOLE).decode()], text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def say(**message):
        server.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        server.stdin.flush()

    try:
        say(id=1, method="initialize", params={"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "t", "version": "1"}})
        assert json.loads(server.stdout.readline())["id"] == 1
        say(method="notifications/initialized")
        say(id=2, method="tools/call", params={"name": "look", "arguments": {}})
        say(id=3, method="ping")  # waits in the server's stdin while the document is read
        answers = {a["id"]: a for a in (json.loads(server.stdout.readline()) for _ in range(2))}
    finally:
        server.kill()
        server.wait()
    assert answers[2]["result"]["content"][0]["text"] == "--- page 1\none"
    assert "result" in answers[3]


def test_the_wait_is_longer_than_the_readers_own():
    from choirbus import pdftext
    assert pdftext.READ_SEC < doctext.CPU_SEC <= documents.READ_SEC


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux keeps a parent's peak memory across an exec")
def test_a_server_that_once_used_much_memory_still_reads_documents():
    """#1483: `ru_maxrss` starts with the parent's peak there. The parent is a process of its own here, so
    this suite's own peak stays small."""
    parent = ("import subprocess, sys\n"
              f"held = bytearray({doctext.MEMORY_MAX + (64 << 20)})\n"
              "held[::4096] = b'x' * len(held[::4096])\n"
              "del held\n"
              "sys.exit(subprocess.run(sys.argv[1:]).returncode)\n")
    got = subprocess.run([sys.executable, "-c", parent, *documents.READER], input=WHOLE, capture_output=True, timeout=60)
    assert got.returncode == 0 and json.loads(got.stdout)["text"]


def test_the_reader_ends_itself_once_its_own_memory_passes_the_limit():
    """The watch alone, without RLIMIT_AS, on every platform: what it measures is the reader's own peak."""
    script = ("import threading, time\n"
              "from choirbus import doctext\n"
              "assert doctext._peak_memory() < doctext.MEMORY_MAX // 2\n"
              "threading.Thread(target=doctext._watch_memory, daemon=True).start()\n"
              "held = bytearray(doctext.MEMORY_MAX + (64 << 20))\n"
              "held[::4096] = b'x' * len(held[::4096])\n"
              "time.sleep(10)\n")
    assert subprocess.run([sys.executable, "-I", "-c", script], timeout=60).returncode == docout.MEMORY_EXIT
