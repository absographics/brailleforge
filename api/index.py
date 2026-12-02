"""Vercel entry point: a WSGI bridge to BrailleForge's http.server app.

Vercel's Python runtime serves this module's `app` callable. The real app
(repo-root app.py) is a BaseHTTPRequestHandler; the bridge synthesizes a
raw HTTP request from the WSGI environ, runs it through that Handler with
in-memory streams, and parses the raw response back out. App logic is
untouched, so local and hosted behaviour stay identical.

Hosted differences, handled here BEFORE app.py is imported:
- BRAILLEFORGE_DATA -> /tmp/brailleforge-data (the only writable place on
  Vercel), seeded from seed/ on cold start — the same copy the Docker
  image made into /data.
- Vendored liblouis (vendor/ in the repo): the lou_translate binary, its
  library and the needed tables are put on PATH / LD_LIBRARY_PATH /
  LOUIS_TABLEPATH, so the Arabic engine and the QA oracle work without
  any system packages.
"""
import io
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

VENDOR = os.path.join(ROOT, "vendor")
os.environ["PATH"] = (os.path.join(VENDOR, "bin") + os.pathsep
                      + os.environ.get("PATH", ""))
_ld = os.path.join(VENDOR, "lib")
os.environ["LD_LIBRARY_PATH"] = _ld + (
    os.pathsep + os.environ["LD_LIBRARY_PATH"]
    if os.environ.get("LD_LIBRARY_PATH") else "")
os.environ["LOUIS_TABLEPATH"] = os.path.join(VENDOR, "tables")

DATA = os.environ.setdefault("BRAILLEFORGE_DATA", "/tmp/brailleforge-data")


def _seed():
    """Copy the baked-in demo project into the data dir on cold start."""
    try:
        seed = os.path.join(ROOT, "seed")
        marker = os.path.join(DATA, "asan-sarf-vol3", "project.json")
        if os.path.isdir(seed) and not os.path.exists(marker):
            os.makedirs(DATA, exist_ok=True)
            for name in os.listdir(seed):
                src = os.path.join(seed, name)
                dst = os.path.join(DATA, name)
                if os.path.isdir(src) and not os.path.exists(dst):
                    shutil.copytree(src, dst)
    except Exception:
        pass  # a failed seed must never take the app down


_seed()

import app as _bf  # noqa: E402  (repo-root app.py; reads the env at import)


class _Conn:
    """Minimal stand-in for a socket connection.

    socketserver's unbuffered writer bypasses makefile and calls
    connection.sendall() directly, so both paths are provided.
    """

    def __init__(self, rfile, wfile):
        self._r = rfile
        self._w = wfile

    def makefile(self, mode, *args, **kwargs):
        return self._r if mode.startswith("r") else self._w

    def sendall(self, data):
        self._w.write(data)

    def settimeout(self, *args):
        pass

    def setsockopt(self, *args):
        pass

    def shutdown(self, *args):
        pass

    def close(self):
        pass


class _Server:
    server_name = "vercel"
    server_port = 443
    daemon_threads = True


def app(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET")
    path = environ.get("PATH_INFO", "/") or "/"
    qs = environ.get("QUERY_STRING", "")
    full = path + ("?" + qs if qs else "")
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError):
        length = 0
    body = environ["wsgi.input"].read(length) if length else b""

    lines = ["%s %s HTTP/1.1" % (method, full)]
    lines.append("Host: " + (environ.get("HTTP_HOST")
                             or environ.get("SERVER_NAME", "localhost")))
    skip = ("host", "content-length", "content-type", "connection")
    for key, val in environ.items():
        if key.startswith("HTTP_"):
            name = key[5:].replace("_", "-").title()
            if name.lower() not in skip:
                lines.append("%s: %s" % (name, val))
    if environ.get("CONTENT_TYPE"):
        lines.append("Content-Type: " + environ["CONTENT_TYPE"])
    if length:
        lines.append("Content-Length: %d" % length)
    lines.append("Connection: close")
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1") + body

    rfile, wfile = io.BytesIO(raw), io.BytesIO()
    _bf.Handler(_Conn(rfile, wfile), ("127.0.0.1", 0), _Server())
    out = wfile.getvalue()

    head, _, resp_body = out.partition(b"\r\n\r\n")
    head_lines = head.decode("iso-8859-1").split("\r\n")
    status = head_lines[0].split(" ", 1)[1] if " " in head_lines[0] else "200 OK"
    headers = []
    for line in head_lines[1:]:
        if ": " in line:
            k, v = line.split(": ", 1)
            headers.append((k, v))
    start_response(status, headers)
    return [resp_body]
