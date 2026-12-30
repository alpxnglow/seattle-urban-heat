"""Local static server for the LST heatmap, with HTTP Range support.

    .venv\\Scripts\\python serve.py            # http://127.0.0.1:8000
    .venv\\Scripts\\python serve.py --port 9000
    .venv\\Scripts\\python serve.py --dir dist   # preview the GitHub Pages demo

Standard library only. Serves the web/ folder. PMTiles archives are read by
the browser in small byte ranges, which Python's built-in http.server does not
support on its own.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import webbrowser
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent / "web"
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class RangeHandler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"   # keep-alive: many small range reads per view
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".pmtiles": "application/octet-stream",
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".json": "application/json",
        ".css": "text/css",
        ".svg": "image/svg+xml",
    }

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        path = self.path.split("?", 1)[0]
        if path.endswith(".pmtiles"):
            # Archives are immutable once written; let the browser cache ranges.
            self.send_header("Cache-Control", "public, max-age=86400")
        else:
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def send_head(self):
        rng = self.headers.get("Range")
        if not rng:
            return super().send_head()

        path = self.translate_path(self.path)
        if os.path.isdir(path):
            return super().send_head()
        m = RANGE_RE.match(rng.strip())
        try:
            f = open(path, "rb")
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return None
        size = os.fstat(f.fileno()).st_size
        start = end = None
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:                       # suffix range: last N bytes
                start = max(0, size - int(m.group(2)))
                end = size - 1
            end = min(end, size - 1)
        if start is None or start > end or start >= size:
            f.close()
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None

        self.send_response(HTTPStatus.PARTIAL_CONTENT)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        f.seek(start)
        self._range_left = end - start + 1
        return f

    def copyfile(self, source, outputfile):
        left = getattr(self, "_range_left", None)
        if left is None:
            return shutil.copyfileobj(source, outputfile)
        self._range_left = None
        while left > 0:
            chunk = source.read(min(64 * 1024, left))
            if not chunk:
                break
            outputfile.write(chunk)
            left -= len(chunk)

    def log_message(self, fmt, *args):
        if self.quiet:
            return
        super().log_message(fmt, *args)


def main():
    ap = argparse.ArgumentParser(description="Serve the LST heatmap locally.")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--dir", type=Path, default=WEB_DIR, help="folder to serve (default: web/)")
    ap.add_argument("--open", action="store_true", help="open the page in a browser")
    ap.add_argument("--verbose", action="store_true", help="log every request")
    args = ap.parse_args()

    root = args.dir.resolve()
    if not (root / "tiles" / "manifest.json").exists():
        print("warning: web/tiles/manifest.json not found - run `python -m pipeline.make_tiles` first",
              file=sys.stderr)

    RangeHandler.quiet = not args.verbose
    handler = partial(RangeHandler, directory=str(root))
    httpd = ThreadingHTTPServer((args.host, args.port), handler)
    url = f"http://{args.host}:{args.port}/"
    print(f"Serving {root} at {url}  (Ctrl+C to stop)", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
