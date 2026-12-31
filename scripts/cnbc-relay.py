#!/usr/bin/env python3
"""Local relay for the rate-limited CNBC HLS origin.

The CNBC origin serves a live 720p H.264/AAC stream, but it allows only 30
requests per rolling minute per client IP and answers HTTP 403 after that.
Jellyfin's stream probe and live player use more than 30 requests a minute, so
the channel stops after a minute or two.

This relay sits between Jellyfin and the origin. It mirrors the origin's path
layout under /cnbc/, caches playlists and segments in memory, and spends at
most CNBC_RELAY_MAX_RPM (default 24) upstream requests in any rolling minute.
Jellyfin's own requests are answered from the cache, and repeated probes do not
cost upstream requests.

    Jellyfin -> http://172.18.0.1:8422/cnbc/index.m3u8?token=test

The relay is started by systemd/monarch-cnbc-relay.service. GET /healthz returns
the cache state, the upstream request count for the last minute, and the last
error. Nothing here needs a third-party package.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = os.environ.get("CNBC_RELAY_UPSTREAM", "http://4.30.180.36:8420").rstrip("/")
LISTEN = os.environ.get("CNBC_RELAY_LISTEN", "0.0.0.0")
PORT = int(os.environ.get("CNBC_RELAY_PORT", "8422"))
USER_AGENT = os.environ.get(
    "CNBC_RELAY_USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
)
MAX_RPM = int(os.environ.get("CNBC_RELAY_MAX_RPM", "24"))
REFRESH_SECONDS = float(os.environ.get("CNBC_RELAY_REFRESH_SECONDS", "8"))
IDLE_SECONDS = float(os.environ.get("CNBC_RELAY_IDLE_SECONDS", "120"))
SEGMENT_CACHE = int(os.environ.get("CNBC_RELAY_SEGMENT_CACHE", "16"))
PREFIX = "/cnbc/"
# A cached playlist is served stale for this long while a fresh copy is fetched.
PLAYLIST_STALE = max(REFRESH_SECONDS + 4.0, 10.0)
# When the origin is unreachable, keep serving a playlist for this long.
PLAYLIST_MAX_STALE = 90.0


class UpstreamError(RuntimeError):
    """The origin could not be reached or refused the request."""


class RollingBudget:
    """At most `limit` requests in any rolling `window` seconds."""

    def __init__(self, limit: int, window: float = 60.0):
        self.limit = max(1, limit)
        self.window = window
        self.times: deque[float] = deque()
        self._lock = threading.Lock()

    def _trim(self, now: float) -> None:
        while self.times and now - self.times[0] >= self.window:
            self.times.popleft()

    def take(self) -> bool:
        now = time.monotonic()
        with self._lock:
            self._trim(now)
            if len(self.times) >= self.limit:
                return False
            self.times.append(now)
            return True

    def count(self) -> int:
        now = time.monotonic()
        with self._lock:
            self._trim(now)
            return len(self.times)


class Relay:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.fetch_lock = threading.Lock()
        self.budget = RollingBudget(MAX_RPM)
        self.playlists: dict[str, tuple[bytes, float, str]] = {}
        self.segments: OrderedDict[str, bytes] = OrderedDict()
        self.master_key: str | None = None
        self.media_key: str | None = None
        self.last_client = 0.0
        self.last_error = ""
        self.last_error_at = 0.0
        self.last_success_at = 0.0
        self.requests = 0
        self.blocked_until = 0.0
        self.wake = threading.Event()

    def touch(self) -> None:
        self.last_client = time.monotonic()
        self.wake.set()

    def note_error(self, message: str) -> None:
        now = time.monotonic()
        if message != self.last_error or now - self.last_error_at > 15:
            print(f"cnbc-relay: {message}", file=sys.stderr, flush=True)
        self.last_error = message
        self.last_error_at = now

    def fetch(self, key: str, timeout: float) -> tuple[bytes, str]:
        if time.monotonic() < self.blocked_until:
            remaining = self.blocked_until - time.monotonic()
            raise UpstreamError(f"origin cooldown ({remaining:.0f}s left)")
        if not self.budget.take():
            raise UpstreamError("local request budget spent")
        request = urllib.request.Request(
            UPSTREAM + key,
            headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
                content_type = response.headers.get("Content-Type", "")
                status = response.status
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code == 403:
                # The origin's limiter is per IP and resets within a minute.
                self.blocked_until = time.monotonic() + 20
                self.note_error("origin returned HTTP 403 (rate limit); backing off")
            else:
                self.note_error(f"origin returned HTTP {code} for {key}")
            raise UpstreamError(f"HTTP {code}") from exc
        except Exception as exc:  # timeout, TLS, connection reset, ...
            self.note_error(f"origin request failed for {key}: {type(exc).__name__}: {exc}")
            raise UpstreamError(f"{type(exc).__name__}: {exc}") from exc
        if status >= 400:
            self.note_error(f"origin returned HTTP {status} for {key}")
            raise UpstreamError(f"HTTP {status}")
        self.requests += 1
        self.last_success_at = time.monotonic()
        return body, content_type

    def child_key(self, base_key: str, uri: str) -> str | None:
        """Resolve a playlist URI against the origin and return its local key."""
        resolved = urllib.parse.urljoin(UPSTREAM + base_key, uri.strip())
        if not resolved.startswith(UPSTREAM + "/"):
            return None
        key = resolved[len(UPSTREAM):]
        parsed = urllib.parse.urlparse(key)
        if not parsed.path.startswith(PREFIX) or ".." in parsed.path.split("/"):
            return None
        return key

    def note_playlist(self, key: str, body: bytes) -> None:
        text = body.decode("utf-8", "replace")
        if "#EXTINF" in text:
            with self.lock:
                if self.media_key is None or self.media_key == key:
                    self.media_key = key
            return
        if "#EXT-X-STREAM-INF" not in text:
            return
        with self.lock:
            self.master_key = key
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                child = self.child_key(key, line)
                if child and urllib.parse.urlparse(child).path.endswith(".m3u8"):
                    with self.lock:
                        self.media_key = child
                break

    def playlist(self, key: str, max_age: float | None = None) -> tuple[bytes, str]:
        entry = self.playlists.get(key)
        now = time.monotonic()
        if entry is not None:
            body, fetched, content_type = entry
            if max_age is None:
                max_age = PLAYLIST_STALE if b"#EXTINF" in body else 300.0
            if now - fetched <= max_age:
                return body, content_type
        with self.fetch_lock:
            entry = self.playlists.get(key)
            now = time.monotonic()
            if entry is not None:
                body, fetched, content_type = entry
                age_limit = max_age
                if age_limit is None:
                    age_limit = PLAYLIST_STALE if b"#EXTINF" in body else 300.0
                if now - fetched <= age_limit:
                    return body, content_type
            try:
                body, content_type = self.fetch(key, timeout=15)
            except UpstreamError:
                if entry is not None and now - entry[1] <= PLAYLIST_MAX_STALE:
                    return entry[0], entry[2]
                raise
            content_type = content_type or "application/vnd.apple.mpegurl"
            with self.lock:
                self.playlists[key] = (body, time.monotonic(), content_type)
            self.note_playlist(key, body)
            return body, content_type

    def segment(self, key: str) -> bytes:
        with self.lock:
            body = self.segments.get(key)
            if body is not None:
                self.segments.move_to_end(key)
                return body
        with self.fetch_lock:
            with self.lock:
                body = self.segments.get(key)
                if body is not None:
                    self.segments.move_to_end(key)
                    return body
            body, _content_type = self.fetch(key, timeout=30)
            with self.lock:
                self.segments[key] = body
                self.segments.move_to_end(key)
                while len(self.segments) > SEGMENT_CACHE:
                    self.segments.popitem(last=False)
            return body

    def refresh_loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self.wake.wait(timeout=1.0)
            self.wake.clear()
            if stop.is_set():
                break
            now = time.monotonic()
            with self.lock:
                active = self.last_client > 0 and now - self.last_client <= IDLE_SECONDS
                media_key = self.media_key
            if not active or not media_key:
                continue
            try:
                self.playlist(media_key, max_age=REFRESH_SECONDS)
            except UpstreamError:
                pass

    def health(self) -> dict:
        now = time.monotonic()
        with self.lock:
            playlists = {key: round(now - value[1], 1)
                         for key, value in self.playlists.items()}
            return {
                "service": "cnbc-relay",
                "upstream": UPSTREAM,
                "requests_last_minute": self.budget.count(),
                "max_requests_per_minute": MAX_RPM,
                "upstream_requests_total": self.requests,
                "playlists_age_seconds": playlists,
                "media_key": self.media_key,
                "segments_cached": len(self.segments),
                "active": bool(self.last_client and now - self.last_client <= IDLE_SECONDS),
                "blocked_seconds": round(max(0.0, self.blocked_until - now), 1),
                "last_error": self.last_error or None,
                "last_error_age_seconds": (round(now - self.last_error_at, 1)
                                           if self.last_error_at else None),
            }


class Handler(BaseHTTPRequestHandler):
    relay: Relay
    server_version = "cnbc-relay/1.0"

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        self.serve(send_body=True)

    def do_HEAD(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        self.serve(send_body=False)

    def serve(self, send_body: bool) -> None:
        parsed = urllib.parse.urlparse(self.path)
        raw_path = urllib.parse.unquote(parsed.path)
        if raw_path == "/healthz":
            body = (json.dumps(self.relay.health(), indent=2) + "\n").encode("utf-8")
            self.send(200, "application/json", body, send_body, "no-store")
            return
        if not raw_path.startswith(PREFIX) or ".." in raw_path.split("/"):
            self.send(404, "text/plain; charset=utf-8", b"not found\n", send_body, "no-store")
            return
        key = self.path
        self.relay.touch()
        try:
            if raw_path.endswith(".m3u8"):
                body, content_type = self.relay.playlist(key)
                self.send(200, content_type or "application/vnd.apple.mpegurl",
                          body, send_body, "no-cache")
            elif raw_path.endswith((".ts", ".m4s")):
                body = self.relay.segment(key)
                self.send(200, "video/mp2t", body, send_body, "max-age=60")
            else:
                self.send(404, "text/plain; charset=utf-8", b"not found\n",
                          send_body, "no-store")
        except UpstreamError as exc:
            message = f"upstream unavailable: {exc}\n".encode("utf-8")
            self.send(503, "text/plain; charset=utf-8", message, send_body, "no-store",
                      extra={"Retry-After": "2"})
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send(self, status: int, content_type: str, body: bytes, send_body: bool,
             cache_control: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def log_message(self, *args) -> None:  # keep the journal for errors only
        pass


def main() -> int:
    relay = Relay()
    Handler.relay = relay
    server = ThreadingHTTPServer((LISTEN, PORT), Handler)
    server.daemon_threads = True
    stop = threading.Event()
    thread = threading.Thread(target=relay.refresh_loop, args=(stop,),
                              name="cnbc-refresh", daemon=True)
    thread.start()
    print(f"cnbc-relay: listening on http://{LISTEN}:{PORT}{PREFIX} -> "
          f"{UPSTREAM}{PREFIX} (max {MAX_RPM} upstream requests/minute)",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        relay.wake.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
