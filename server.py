#!/usr/bin/env python3
"""愛宿「無名」 status card HTTP server (WSGI).

Endpoints:
  GET /s.png?...       -> PNG status card
  GET /status.png?...  -> same
  GET /health , GET /  -> "ok"

Run:
  gunicorn --bind 0.0.0.0:8080 --workers 2 --threads 4 server:app
  python3 server.py            # stdlib threaded WSGI server (PORT env, default 8080)

Query keys (short or full): d/day, g/gold, c/guest, p/drug, r/restraint, t/tool, o/outfits, m/mind
"""
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import render_status  # noqa: E402

log = logging.getLogger("aiyado_status")

PNG_PATHS = {"/s.png", "/status.png"}
OK_PATHS = {"/", "/health", "/healthz"}

PNG_HEADERS = [
    ("Content-Type", "image/png"),
    ("Cache-Control", "public, max-age=86400"),
    ("Access-Control-Allow-Origin", "*"),
    ("X-Content-Type-Options", "nosniff"),
]
TEXT_HEADERS = [
    ("Content-Type", "text/plain; charset=utf-8"),
    ("Access-Control-Allow-Origin", "*"),
    ("X-Content-Type-Options", "nosniff"),
]

try:
    render_status.preload()
except Exception:  # never fail to boot because of warm-up; first request will render
    log.exception("preload failed")


def _respond(start_response, status, headers, body, method):
    headers = list(headers) + [("Content-Length", str(len(body)))]
    start_response(status, headers)
    return [b"" if method == "HEAD" else body]


def app(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET").upper()
    path = environ.get("PATH_INFO", "/") or "/"
    if len(path) > 1 and path.endswith("/") and path not in OK_PATHS:
        path = path.rstrip("/") or "/"

    if method == "OPTIONS":
        start_response("204 No Content", [
            ("Access-Control-Allow-Origin", "*"),
            ("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS"),
            ("Access-Control-Allow-Headers", "*"),
            ("Content-Length", "0"),
        ])
        return [b""]
    if method not in ("GET", "HEAD"):
        return _respond(start_response, "405 Method Not Allowed",
                        TEXT_HEADERS + [("Allow", "GET, HEAD, OPTIONS")], b"method not allowed", method)

    if path in OK_PATHS:
        return _respond(start_response, "200 OK", TEXT_HEADERS + [("Cache-Control", "no-store")], b"ok", method)

    if path in PNG_PATHS:
        qs = environ.get("QUERY_STRING", "") or ""
        try:
            data = render_status.render_png_bytes(qs)
        except Exception:
            log.exception("render failed for query %r", qs[:500])
            # last resort: default card, so the chat never shows a broken image
            try:
                data = render_status.render_png_bytes("")
            except Exception:
                return _respond(start_response, "500 Internal Server Error", TEXT_HEADERS, b"render error", method)
        return _respond(start_response, "200 OK", PNG_HEADERS, data, method)

    return _respond(start_response, "404 Not Found", TEXT_HEADERS, b"not found", method)


def main():
    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

    class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
        daemon_threads = True

    class QuietHandler(WSGIRequestHandler):
        def log_message(self, fmt, *args):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "0.0.0.0")
    httpd = make_server(host, port, app, server_class=ThreadingWSGIServer, handler_class=QuietHandler)
    print(f"serving on http://{host}:{port}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
