"""Run the Telemetry HUD in a local browser window using Python's standard library."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import inspect
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import webbrowser

from . import hud_server


TOOLS = {
    "open_dashboard": hud_server.open_dashboard,
    "get_overview": hud_server.get_overview,
    "get_conversation_detail": hud_server.get_conversation_detail,
    "get_usage_cockpit": hud_server.get_usage_cockpit,
    "poll_cockpit": hud_server.poll_usage_delta,
    "update_pricing": hud_server.save_pricing,
}
APP_HTML = Path(__file__).with_name("app.html")
CSP_META = re.compile(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', re.I)
MAX_BODY = 1024 * 1024


def _desktop_page(token):
    page = APP_HTML.read_text(encoding="utf-8")
    meta = CSP_META.search(page)
    if not meta:
        raise ValueError("Missing Content-Security-Policy in the UI bundle")
    policy = meta[1].rstrip("; ") + "; connect-src 'self';"
    bootstrap = (f'<meta http-equiv="Content-Security-Policy" content="{policy}">\n'
                 f'<script>window.__TELEMETRY_DESKTOP_TOKEN__ = {json.dumps(token)};</script>\n'
                 '<link rel="icon" href="data:,">')
    return page[:meta.start()] + bootstrap + page[meta.end():], policy


def _arguments(tool, body):
    args = json.loads(body)
    if not isinstance(args, dict):
        raise ValueError("Expected a JSON object")
    signature = inspect.signature(tool)
    signature.bind(**args)
    for key, value in args.items():
        if key == "pricing":
            if not isinstance(value, dict) or not all(
                isinstance(rates, dict) and all(type(n) in (int, float) and n >= 0 and math.isfinite(n)
                                                for n in rates.values())
                for rates in value.values()
            ):
                raise ValueError("Invalid prices")
        elif key in ("days", "since_seq", "last_bucket_minute"):
            if type(value) is not int:
                raise ValueError("Expected an integer")
        elif not isinstance(value, str) and not (value is None and signature.parameters[key].default is None):
            raise ValueError("Expected a string")
    return args


class DesktopServer(ThreadingHTTPServer):
    def __init__(self, port=0):
        self.token = secrets.token_urlsafe(24)
        super().__init__(("127.0.0.1", port), DesktopHandler)


class DesktopHandler(BaseHTTPRequestHandler):
    server: DesktopServer

    def _reply(self, code, data, content_type="application/json", policy=None):
        body = (json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                if content_type == "application/json" else data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if policy:
            self.send_header("Content-Security-Policy", policy + " frame-ancestors 'none';")
            self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code, message):
        self._reply(code, {"ok": False, "error": message})

    def _local_request(self):
        # A browser must not be able to read the bootstrap under a rebound DNS name.
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            hosts.update(("127.0.0.1", "localhost"))
        host = self.headers.get("Host")
        if host not in hosts or self.headers.get("Origin") not in (None, f"http://{host}"):
            self._error(403, "Forbidden")
            return False
        return True

    def do_GET(self):
        if not self._local_request():
            return
        if self.path != "/":
            self._error(404, "Not found")
            return
        try:
            page, policy = _desktop_page(self.server.token)
        except (OSError, ValueError) as exc:
            self.log_error("UI bundle unavailable (%s)", type(exc).__name__)
            self._error(500, "UI bundle unavailable")
            return
        self._reply(200, page, "text/html", policy)

    def do_POST(self):
        if not self._local_request():
            return
        prefix = "/api/tool/"
        tool = TOOLS.get(self.path[len(prefix):]) if self.path.startswith(prefix) else None
        if tool is None:
            self._error(404, "Unknown tool")
            return
        tokens = self.headers.get_all("X-Telemetry-Token", [])
        if len(tokens) != 1 or not tokens[0].isascii() or not secrets.compare_digest(tokens[0], self.server.token):
            self._error(403, "Forbidden")
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or self.headers.get("Transfer-Encoding"):
                raise ValueError("Expected a JSON body with Content-Length")
            if size > MAX_BODY:
                self._error(413, "Request too large")
                return
            args = _arguments(tool, self.rfile.read(size))
        except (TypeError, ValueError, OverflowError, RecursionError):
            self._error(400, "Invalid tool arguments")
            return
        try:
            result = tool(**args)
        except Exception as exc:
            self.log_error("Tool %s failed (%s)", tool.__name__, type(exc).__name__)
            self._error(500, "Tool request failed")
            return
        self._reply(200, {"ok": True, "result": result})

    def log_request(self, code="-", size="-"):
        """Keep request URLs and routine polling out of logs."""


def _browser_candidates():
    if sys.platform == "darwin":
        for name in ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium"):
            for root in (Path("/Applications"), Path.home() / "Applications"):
                yield root / f"{name}.app" / "Contents/MacOS" / name
    elif sys.platform == "win32":
        for app in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe",
                    "BraveSoftware/Brave-Browser/Application/brave.exe"):
            for var in ("PROGRAMFILES", "ProgramW6432", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
                if root := os.environ.get(var):
                    yield Path(root) / app
    for name in ("google-chrome", "google-chrome-stable", "microsoft-edge", "microsoft-edge-stable",
                 "brave-browser", "brave-browser-stable", "chromium", "chromium-browser",
                 "chrome", "msedge", "brave"):
        if executable := shutil.which(name):
            yield Path(executable)


def open_window(url):
    for executable in _browser_candidates():
        if executable.is_file() and os.access(executable, os.X_OK):
            try:
                subprocess.Popen([str(executable), f"--app={url}", "--window-size=1180,820"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            except OSError:
                continue
    webbrowser.open(url)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0, help="local port (0 selects a free port)")
    parser.add_argument("--no-open", action="store_true", help="print the URL without opening a browser")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    try:
        server = DesktopServer(args.port)
    except OSError as exc:
        parser.exit(1, f"Could not start Telemetry HUD: {exc.strerror}\n")
    with server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"Telemetry HUD: {url}  (Ctrl+C to stop)", flush=True)
        try:
            if not args.no_open:
                open_window(url)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
