"""T-056: how much this server does at once. What does not fit waits its turn on the event loop, holding no thread."""
import asyncio
import weakref


class Slots:
    """A semaphore for each event loop: the server has one, the tests start several."""

    def __init__(self, size: int):
        self.size = size
        self._by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = weakref.WeakKeyDictionary()

    def _here(self) -> asyncio.Semaphore:
        return self._by_loop.setdefault(asyncio.get_running_loop(), asyncio.Semaphore(self.size))

    def full(self) -> bool:
        return self._here().locked()

    async def take(self, timeout: float | None = None) -> bool:
        """False when no slot came free in time."""
        try:
            async with asyncio.timeout(timeout):
                return await self._here().acquire()
        except TimeoutError:
            return False

    def give_back(self) -> None:
        self._here().release()

    async def __aenter__(self) -> None:
        await self.take()

    async def __aexit__(self, *exc) -> None:
        self.give_back()
