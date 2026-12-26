"""Brotli for browsers that accept it (every current one), gzip for the rest. Same rules as Starlette's GZipMiddleware:
size floor, excluded media types, no range answers, Vary: Accept-Encoding."""
import brotli
from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware, IdentityResponder
from starlette.types import Receive, Scope, Send


def accepts_br(accept_encoding: str) -> bool:
    for part in accept_encoding.lower().split(","):
        name, _, params = part.strip().partition(";")
        if name.strip() == "br":
            return params.replace(" ", "") not in ("q=0", "q=0.0", "q=0.00", "q=0.000")
    return False


class BrotliResponder(IdentityResponder):
    content_encoding = "br"

    async def apply_compression(self, body: bytes, *, more_body: bool) -> bytes:
        # shortcut: compresses on the event loop (quality 5 is a few ms for a 1 MB bundle); move to a thread if CPU shows up
        if not hasattr(self, "_br"):
            self._br = brotli.Compressor(quality=5)
        out = self._br.process(body) if body else b""
        return out + self._br.finish() if not more_body else out + self._br.flush()


class CompressionMiddleware(GZipMiddleware):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and accepts_br(Headers(scope=scope).get("Accept-Encoding", "")):
            await BrotliResponder(self.app, self.minimum_size, exclude_content_types=self.exclude_content_types)(scope, receive, send)
            return
        await super().__call__(scope, receive, send)
