"""Per-IP rate limiting, plus a temporary block after repeated wrong keys or invite codes.

State is kept in memory: it resets on restart and is not shared between server instances.
"""
import math
import os
import threading
import time
from collections import deque

from starlette.responses import JSONResponse

REQUESTS_PER_MINUTE = int(os.environ.get("MCP_REQUESTS_PER_MINUTE", "10"))
MAX_FAILURES = int(os.environ.get("MCP_MAX_FAILURES", "3"))
BLOCK_SECONDS = int(os.environ.get("MCP_BLOCK_MINUTES", "5")) * 60
# Number of trusted proxies in front of the server. Set to 0 if clients connect directly,
# otherwise they can fake their IP with an X-Forwarded-For header.
PROXY_HOPS = int(os.environ.get("MCP_PROXY_HOPS", "1"))


def client_ip(scope):
    if PROXY_HOPS > 0:
        forwarded = [
            part.strip()
            for name, value in scope.get("headers", [])
            if name == b"x-forwarded-for"
            for part in value.decode("latin-1").split(",")
        ]
        # Clients can prepend anything, so count from the end where our proxies append
        if len(forwarded) >= PROXY_HOPS and forwarded[-PROXY_HOPS]:
            return forwarded[-PROXY_HOPS]
    client = scope.get("client")
    return client[0] if client else "unknown"


class Limiter:
    def __init__(self, requests_per_minute, max_failures, block_seconds, clock=time.monotonic):
        self.requests_per_minute = requests_per_minute
        self.max_failures = max_failures
        self.block_seconds = block_seconds
        self.clock = clock
        self._requests = {}
        self._failures = {}
        self._blocked = {}
        self._next_sweep = 0
        # Failures are recorded from worker threads
        self._lock = threading.Lock()

    def check(self, ip):
        """Count a request from ip. Return 0 if allowed, else the seconds to wait."""
        with self._lock:
            now = self.clock()
            self._sweep(now)
            blocked_until = self._blocked.get(ip, 0)
            if blocked_until > now:
                return math.ceil(blocked_until - now)
            recent = self._requests.setdefault(ip, deque())
            self._expire(recent, now - 60)
            if len(recent) >= self.requests_per_minute:
                return math.ceil(recent[0] + 60 - now)
            recent.append(now)
            return 0

    def record_failure(self, ip):
        with self._lock:
            now = self.clock()
            failures = self._failures.setdefault(ip, deque())
            self._expire(failures, now - self.block_seconds)
            failures.append(now)
            if len(failures) >= self.max_failures:
                self._blocked[ip] = now + self.block_seconds
                del self._failures[ip]

    @staticmethod
    def _expire(times, cutoff):
        while times and times[0] <= cutoff:
            times.popleft()

    def _sweep(self, now):
        """Drop idle IPs once a minute so memory does not keep growing."""
        if now < self._next_sweep:
            return
        self._next_sweep = now + 60
        for table, window in ((self._requests, 60), (self._failures, self.block_seconds)):
            for ip in [ip for ip, times in table.items() if not times or times[-1] <= now - window]:
                del table[ip]
        for ip in [ip for ip, until in self._blocked.items() if until <= now]:
            del self._blocked[ip]


limiter = Limiter(REQUESTS_PER_MINUTE, MAX_FAILURES, BLOCK_SECONDS)


class RateLimitMiddleware:
    def __init__(self, app, limiter=limiter):
        self.app = app
        self.limiter = limiter

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            wait = self.limiter.check(client_ip(scope))
            if wait:
                response = JSONResponse(
                    {"error": f"Too many requests. Try again in {wait} seconds."},
                    status_code=429,
                    headers={"Retry-After": str(wait)},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
