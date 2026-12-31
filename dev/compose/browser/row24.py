"""TEMPORARY, for one run on GitHub: row 24 of the smoke test, with a report that may be read in public.

    row24.py <report file> <folder for the agents' files>

What the row prints goes to stdout as ever, which run.sh keeps in a private file. The report is built from other
things alone, so no value can get into it: counts, `file:line` of dev/compose/smoke*.py, the literal parts of a check's
name as they stand in that file, times, and an exception's type. It is written anew at each check, so it is there
when the row is stopped. Exit 0 only when the row ended by itself, something passed, and nothing failed or was not run.
"""

from __future__ import annotations

import ast
import asyncio
import functools
import os
import sys
import time
import traceback
from collections.abc import Iterable, Iterator
from pathlib import Path
from types import FrameType

COMPOSE = Path(__file__).resolve().parent.parent
SAYS = {"check": 2, "ok": 1, "bad": 1, "skip": 1, "known": 1}  # smoke_common's functions: where the name stands


@functools.cache
def _calls(file: str) -> list[ast.Call]:
    return [n for n in ast.walk(ast.parse((COMPOSE / file).read_text()))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and len(n.args) > SAYS.get(n.func.id, 99)]


def _literal(node: ast.AST) -> str:
    """What the source says of a check's name; "…" for whatever is only known at run time."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return "".join(map(_literal, node.values)) if isinstance(node, ast.JoinedStr) else "…"


def _name(file: str, line: int) -> str:
    around = [c for c in _calls(file) if c.lineno <= line <= (c.end_lineno or c.lineno)]
    if not around:
        return "…"
    call = min(around, key=lambda c: (c.end_lineno or c.lineno) - c.lineno)
    assert isinstance(call.func, ast.Name)
    return " ".join(_literal(call.args[SAYS[call.func.id]]).split())


def _places(frames: Iterable[tuple[FrameType, int]]) -> list[tuple[str, int]]:
    """Those in dev/compose/smoke*.py, without the functions that only count a result."""
    paths = [(Path(f.f_code.co_filename), f.f_code.co_name, line) for f, line in frames]
    return [(p.name, line) for p, name, line in paths if p.parent == COMPOSE and p.name.startswith("smoke")
            and not (p.name == "smoke_common.py" and name in SAYS)]


def _callers(frame: FrameType | None) -> Iterator[tuple[FrameType, int]]:
    while frame:
        yield frame, frame.f_lineno
        frame = frame.f_back


def _path(places: list[tuple[str, int]]) -> str:
    return " < ".join(f"{file}:{line}" for file, line in places) or "outside of the row's files"


class Report(list):
    """In the place of `smoke_common.results`, to which every PASS, FAIL, KNOWN and NOT RUN is appended."""

    def __init__(self, file: Path) -> None:
        super().__init__()
        self.file, self.began = file, time.monotonic()
        self.counts = dict.fromkeys(("PASS", "FAIL", "KNOWN", "NOT RUN"), 0)
        self.state, self.last, self.lines = "NOT FINISHED", "none", []
        self.write()

    def append(self, result: tuple[str, str, str]) -> None:
        super().append(result)
        status = next(s for s in self.counts if s == result[1])
        places = _places(_callers(sys._getframe(1)))
        where = f"{_name(*places[0]) if places else '…'}  [{_path(places)}]"
        self.counts[status] += 1
        self.last = f"after {time.monotonic() - self.began:.0f} s: {where}"
        if status != "PASS":
            self.lines.append(f"{status}: {where}")
        self.write()

    def crashed(self, exc: BaseException) -> None:
        self.state = "CRASHED"
        for one in getattr(exc, "exceptions", None) or [exc]:
            places = _places(traceback.walk_tb(one.__traceback__))[::-1]
            self.lines.append(f"CRASH: {type(one).__name__}  [{_path(places)}]")
        self.write()

    def ended(self) -> None:
        self.state = "ended by itself (a failed check can make it leave out the cases after it)"
        self.write()

    def green(self) -> bool:
        return self.state.startswith("ended") and self.counts["PASS"] > 0 and not (
            self.counts["FAIL"] or self.counts["NOT RUN"])

    def write(self) -> None:
        text = [f"row 24: {'GREEN' if self.green() else 'RED'}, {', '.join(f'{n} {s}' for s, n in self.counts.items())}",
                f"the row: {self.state}", f"last check: {self.last}", *self.lines]
        new = self.file.with_suffix(".new")
        new.write_text("\n".join(text) + "\n")
        os.replace(new, self.file)


async def _row(report: Report, folder: Path) -> None:
    try:
        sys.path.insert(0, str(COMPOSE))
        import smoke_common

        smoke_common.results = report
        # Not below secrets/: logcheck.py takes every line of a file there for a secret and would withhold every log.
        smoke_common.RUN = folder
        import smoke

        if not smoke_common.SERVER.exists():
            raise FileNotFoundError(smoke_common.SERVER)
        await smoke.settle_bridge()
        await smoke.ROWS["24"]()
    except BaseException as exc:  # noqa: BLE001 - approve.py raises SystemExit; its text stays in the private file
        report.crashed(exc)
        traceback.print_exc()
    else:
        report.ended()


if __name__ == "__main__":
    REPORT = Report(Path(sys.argv[1]))
    asyncio.run(_row(REPORT, Path(sys.argv[2])))
    sys.exit(0 if REPORT.green() else 1)
