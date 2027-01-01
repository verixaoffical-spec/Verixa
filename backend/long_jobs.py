"""Hardening item 11: work that can take minutes (the models) never holds a request that long.

The work runs as a task of its own. The request waits WAIT seconds for it: quick work is answered as before, longer work
with 202 and {"running": true}. The page then asks again (a GET, which waits the same way) until it gets the result or
the error. Hosts and browsers cut a request off after a minute or so; the work goes on when they do.
shortcut: kept in this server's memory, like the Run Now guard (D-022); move to the queue of hardening item 22.
"""
import asyncio
from collections.abc import Coroutine
from typing import Any

from fastapi import HTTPException
from fastapi.responses import JSONResponse

WAIT = 25.0   # seconds a request waits for the work
KEEP = 600.0  # seconds a finished answer stays for a page that comes back for it

_jobs: dict[tuple, asyncio.Task] = {}


def start(key: tuple, work: Coroutine[Any, Any, Any]) -> None:
    task = asyncio.create_task(work)
    _jobs[key] = task

    def forget() -> None:
        if _jobs.get(key) is task:
            _jobs.pop(key)

    def finished(done: asyncio.Task) -> None:
        if not done.cancelled():
            done.exception()  # read here, so an error nobody comes back for is not reported as lost
        done.get_loop().call_later(KEEP, forget)
    task.add_done_callback(finished)


async def result(key: tuple) -> Any:
    """What the work returned, or raises what it raised. Still going after WAIT seconds: the 202."""
    task = _jobs.get(key)
    if task is None:
        raise HTTPException(404, "This is not running any more. Start it again")
    done, _ = await asyncio.wait({task}, timeout=WAIT)  # a page that leaves stops the waiting, never the work
    return task.result() if done else JSONResponse({"running": True}, status_code=202)
