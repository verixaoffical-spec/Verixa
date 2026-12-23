"""T-056: finished JSON answers kept in memory, so opening the same screen again does not work it out again.

An answer is only used while its `version` is the one it was made from. The caller reads the version from the database
on every request (a count and the newest change), so a saved analysis shows at once and nobody sees old data. The key
starts with the project's id: one account never gets another's answer. Browsers still store nothing (no-store)."""
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable

from fastapi import Response

KEEP = 256               # answers, the least used one goes first
LARGEST = 512 * 1024     # bytes; a bigger one is not kept, so the memory stays under 128 MB
SECONDS = 60             # "the last 30 days" moves on by itself, so even an unchanged answer is made again after this

_kept: OrderedDict[Hashable, tuple[Hashable, float, bytes]] = OrderedDict()
_lock = threading.Lock()


def answer(key: Hashable, version: Hashable, build: Callable[[], dict]) -> Response:
    """The kept answer when it is still true, else a new one. `build` returns plain JSON values only."""
    with _lock:
        kept = _kept.get(key)
        if kept and kept[0] == version and time.monotonic() - kept[1] < SECONDS:
            _kept.move_to_end(key)
            return Response(kept[2], media_type="application/json")
    body = json.dumps(build(), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")  # as JSONResponse does
    if len(body) <= LARGEST:
        with _lock:
            _kept[key] = (version, time.monotonic(), body)
            _kept.move_to_end(key)
            while len(_kept) > KEEP:
                _kept.popitem(last=False)
    return Response(body, media_type="application/json")


def forget() -> None:
    """Empties the cache (tests)."""
    with _lock:
        _kept.clear()
