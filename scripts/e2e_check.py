#!/usr/bin/env python3
"""
BenchCraft Subpath Static Server + Playwright Headless E2E Inspector
Serves web/dist/ mounted at --base-path (default /BenchCraft/) on localhost,
checks bundle base-path prefixes, and runs web/scripts/e2e_playwright.mjs.
Zero heavy dependencies: Python 3.11+ stdlib only.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import posixpath
import socketserver
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class SubpathHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".html": "text/html; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".svg": "image/svg+xml",
        ".zip": "application/zip",
    }

    def __init__(self, *args, directory: str, base_path: str, **kwargs):
        self._base_prefix = "/" + base_path.strip("/")
        if self._base_prefix == "/":
            self._base_prefix = ""
        super().__init__(*args, directory=directory, **kwargs)

    def translate_path(self, path: str) -> str:
        clean = path.split("?", 1)[0].split("#", 1)[0]
        if self._base_prefix:
            if clean == self._base_prefix or clean == self._base_prefix + "/":
                clean = "/index.html"
            elif clean.startswith(self._base_prefix + "/"):
                clean = clean[len(self._base_prefix):]
            else:
                # Force 404 outside mount prefix to catch broken absolute root URLs
                return str(Path(self.directory) / "__OUTSIDE_BASE_PATH_404__")
        elif clean == "/":
            clean = "/index.html"

        rel = posixpath.normpath(clean).lstrip("/")
        if rel.startswith(".."):
            return str(Path(self.directory) / "__TRAVERSAL_404__")
        return str(Path(self.directory) / rel)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BenchCraft Subpath E2E Check")
    parser.add_argument("--dist", type=Path, default=ROOT / "web" / "dist", help="Built web/dist directory")
    parser.add_argument("--base-path", default="/BenchCraft/", help="Mount prefix matching VITE_BASE_PATH")
    args = parser.parse_args(argv)

    dist_dir = args.dist.resolve()
    index_html = dist_dir / "index.html"
    if not index_html.is_file():
        print(f"ERROR: Missing built frontend {index_html}", file=sys.stderr)
        return 1

    norm_base = "/" + args.base_path.strip("/") + "/"
    if args.base_path.strip("/") == "":
        norm_base = "/"

    html_text = index_html.read_text(encoding="utf-8")
    if norm_base != "/" and f'src="{norm_base}assets/' not in html_text:
        print(f"ERROR: web/dist/index.html assets missing base prefix {norm_base}", file=sys.stderr)
        return 1

    handler_cls = functools.partial(SubpathHandler, directory=str(dist_dir), base_path=norm_base)
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler_cls) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            target_url = f"http://127.0.0.1:{port}{norm_base}"
            script = ROOT / "web" / "scripts" / "e2e_playwright.mjs"
            proc = subprocess.run(
                ["node", str(script), "--url", target_url, "--base-path", norm_base],
                cwd=str(ROOT / "web"),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if proc.stdout:
                print(proc.stdout.strip())
            if proc.stderr:
                print(proc.stderr.strip(), file=sys.stderr)
            return proc.returncode
        finally:
            httpd.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
