"""Authenticated localhost JSON IPC bridge between IO Agent daemon and UI process.

Keeping the tray/agent daemon and the Tkinter UI in separate processes guarantees
zero Cocoa/AppKit vs Tk main-thread conflicts on macOS (Intel & ARM) while working
identically on Windows 10/11, Linux Mint LMDE, and Raspberry Pi OS.
"""

from __future__ import annotations

import json
import secrets
import threading
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .config import get_data_dir


def get_ipc_info_path() -> Path:
    return get_data_dir() / "ipc.json"


class IPCServer:
    """Localhost-only JSON API server for UI <-> Agent communication."""

    def __init__(self, handler_fn: Callable[[str, Dict[str, Any]], Dict[str, Any]]) -> None:
        self._handler_fn = handler_fn
        self.token = secrets.token_hex(16)
        self.port = 0
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> int:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def _auth_ok(self) -> bool:
                return self.headers.get("X-IO-Token") == parent.token

            def _reply(self, payload: Dict[str, Any], status: int = HTTPStatus.OK) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if not self._auth_ok():
                    self._reply({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                try:
                    res = parent._handler_fn(self.path, {})
                    self._reply(res)
                except Exception as exc:
                    self._reply({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

            def do_POST(self) -> None:
                if not self._auth_ok():
                    self._reply({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(min(length, 256 * 1024)).decode("utf-8", errors="replace")
                try:
                    body = json.loads(raw) if raw.strip() else {}
                except Exception:
                    body = {}
                try:
                    res = parent._handler_fn(self.path, body)
                    self._reply(res)
                except Exception as exc:
                    self._reply({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        httpd.daemon_threads = True
        self._httpd = httpd
        self.port = httpd.server_address[1]
        self._write_ipc_info()
        self._thread = threading.Thread(target=httpd.serve_forever, name="IOIPCServer", daemon=True)
        self._thread.start()
        return self.port

    def _write_ipc_info(self) -> None:
        info_path = get_ipc_info_path()
        info_path.write_text(
            json.dumps({"port": self.port, "token": self.token}),
            encoding="utf-8",
        )

    def stop(self) -> None:
        if self._httpd:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        try:
            get_ipc_info_path().unlink(missing_ok=True)
        except Exception:
            pass


class IPCClient:
    """Lightweight client used by the UI process to call the local IO Agent."""

    def __init__(self, port: int, token: str, timeout: float = 5.0) -> None:
        self.port = port
        self.token = token
        self.timeout = timeout

    @classmethod
    def from_disk(cls) -> Optional["IPCClient"]:
        info_path = get_ipc_info_path()
        if not info_path.exists():
            return None
        try:
            data = json.loads(info_path.read_text(encoding="utf-8"))
            return cls(int(data["port"]), str(data["token"]))
        except Exception:
            return None

    def get(self, endpoint: str) -> Dict[str, Any]:
        url = f"http://127.0.0.1:{self.port}{endpoint}"
        req = urllib.request.Request(url, headers={"X-IO-Token": self.token}, method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def post(self, endpoint: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = f"http://127.0.0.1:{self.port}{endpoint}"
        data = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "X-IO-Token": self.token,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
