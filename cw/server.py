"""A small local web server: the map page plus one JSON endpoint."""

import json
import mimetypes
import os
import re
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .stats import NoData, build_state
from .store import read_meta

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


def make_handler(cfg):
    db_path = cfg["database"]
    cache = {}
    cache_lock = threading.Lock()

    def state_json(window):
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            key = (window, read_meta(conn, "data_clock_ms"), read_meta(conn, "collector_running"))
            with cache_lock:
                if key in cache:
                    return cache[key]
            body = json.dumps(build_state(conn, cfg, window), separators=(",", ":")).encode()
        finally:
            conn.close()
        with cache_lock:
            cache.clear()
            cache[key] = body
        return body

    detail_cache = {}

    def details(only=None):
        """Charger details, cached until the next poll."""
        from . import chargers
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            clock = read_meta(conn, "data_clock_ms")
            key = (clock, None if only is None else tuple(sorted(only)))
            if key not in detail_cache:
                if len(detail_cache) > 50:
                    detail_cache.clear()
                detail_cache[key] = chargers.build(conn, cfg, only)
            return detail_cache[key]
        finally:
            conn.close()

    def find(cid):
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            from .chargers import charger_id
            for feed, ref in conn.execute("SELECT DISTINCT feed, ref FROM sockets"):
                if charger_id(feed, ref) == cid:
                    return feed, ref
        finally:
            conn.close()
        return None

    class Handler(BaseHTTPRequestHandler):
        server_version = "chargewatch"

        def log_message(self, fmt, *args):  # keep the console quiet
            pass

        def _send(self, status, body, ctype):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            m = re.fullmatch(r"/api/state-(24h|7d|30d)\.json", url.path)
            if url.path == "/api/state" or m:
                window = m.group(1) if m else parse_qs(url.query).get("window", ["7d"])[0]
                try:
                    self._send(200, state_json(window), "application/json")
                except (sqlite3.OperationalError, NoData) as e:
                    msg = {"error": f"No charger data yet ({e}). Start the collector and wait for the first poll."}
                    self._send(503, json.dumps(msg).encode(), "application/json")
                return
            m = re.fullmatch(r"/api/charger/([A-Za-z0-9_-]+)\.json", url.path) or \
                re.fullmatch(r"/feeds/charger/([A-Za-z0-9_-]+)\.xml", url.path)
            if m or url.path == "/feeds/out-of-order.xml":
                from . import feeds
                try:
                    if url.path == "/feeds/out-of-order.xml":
                        body = feeds.out_of_order(details(), cfg.get("site_url") or "").encode()
                        self._send(200, body, "application/atom+xml; charset=utf-8")
                        return
                    key = find(m.group(1))
                    d = details({key}).get(m.group(1)) if key else None
                    if not d:
                        self._send(404, b'{"error": "No charger with that id."}', "application/json")
                    elif url.path.endswith(".json"):
                        self._send(200, json.dumps(d, separators=(",", ":")).encode(), "application/json")
                    else:
                        self._send(200, feeds.charger(d, cfg.get("site_url") or "").encode(), "application/atom+xml; charset=utf-8")
                except (sqlite3.OperationalError, NoData) as e:
                    self._send(503, json.dumps({"error": str(e)}).encode(), "application/json")
                return
            path = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
            full = os.path.normpath(os.path.join(WEB_DIR, path))
            if not full.startswith(WEB_DIR + os.sep) or not os.path.isfile(full):
                self._send(404, b"Not found", "text/plain")
                return
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript",):
                ctype += "; charset=utf-8"
            with open(full, "rb") as fh:
                self._send(200, fh.read(), ctype)

    return Handler


def serve(cfg):
    httpd = ThreadingHTTPServer((cfg["host"], int(cfg["port"])), make_handler(cfg))
    httpd.daemon_threads = True
    return httpd
