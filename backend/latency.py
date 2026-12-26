"""Hardening 31: how long each answer took. Every answer gets a Server-Timing header (time to the first byte, so a live
stream counts its start, not its whole life). With LOG_FORMAT=json each request is also one log line with its route
template (never the raw path, which holds IDs), status and ms; scripts/p95.py or any log service turns those into P95."""
import logging
import time

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .logs import json_logs

log = logging.getLogger("verixa.http")


class Timing:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()

        async def timed(message: Message) -> None:
            if message["type"] == "http.response.start":
                ms = round((time.perf_counter() - started) * 1000, 1)
                MutableHeaders(scope=message).append("Server-Timing", f"app;dur={ms}")
                if json_logs():
                    route = getattr(scope.get("route"), "path", None) or "unmatched"
                    log.info("%s %s %s %sms", scope["method"], route, message["status"], ms,
                             extra={"fields": {"method": scope["method"], "route": route,
                                               "status": message["status"], "ms": ms}})
            await send(message)

        await self.app(scope, receive, timed)
