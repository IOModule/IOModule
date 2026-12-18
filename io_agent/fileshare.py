"""Built-in lightweight LAN Web File Sharing server for IO Agent.

Serves a configurable shared directory (default ~/IOShared) with a clean
dark-mode web interface supporting browsing, downloading, uploading, and
creating subfolders across Windows, macOS, Linux Mint LMDE, and Raspberry Pi.
Uses Python standard library only (zero external dependencies).
"""

from __future__ import annotations

import html
import mimetypes
import os
import shutil
import threading
import urllib.parse
from datetime import datetime
from email.parser import BytesParser
from email.policy import default as email_default_policy
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional


def _format_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} PB"


def _safe_resolve(root: Path, rel_path: str) -> Optional[Path]:
    """Resolve rel_path strictly inside root, preventing path traversal."""
    root_resolved = root.resolve()
    cleaned = urllib.parse.unquote(rel_path).lstrip("/")
    candidate = (root_resolved / cleaned).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError:
        return None
    return candidate


class _FileShareHandler(BaseHTTPRequestHandler):
    server_version = "IOFileShare/1.0"

    @property
    def share_root(self) -> Path:
        return self.server.share_root  # type: ignore[attr-defined]

    @property
    def device_name(self) -> str:
        return self.server.device_name  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: object) -> None:
        # Keep stdout quiet during background tray operation
        return

    def _send_html(self, body: str, status: int = HTTPStatus.OK) -> None:
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _redirect(self, location: str) -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        target = _safe_resolve(self.share_root, parsed.path)
        if target is None or not target.exists():
            self._send_html("<h2>404 - Not Found</h2>", HTTPStatus.NOT_FOUND)
            return

        if target.is_file():
            self._serve_file(target)
            return

        self._serve_directory(target, parsed.path)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        target_dir = _safe_resolve(self.share_root, parsed.path)
        if target_dir is None or not target_dir.is_dir():
            self._send_html("<h2>400 - Invalid Directory</h2>", HTTPStatus.BAD_REQUEST)
            return

        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" in content_type:
            length = int(self.headers.get("Content-Length", "0") or "0")
            # Cap single upload at 512 MB to protect low-RAM devices like Pi Zero W
            if 0 < length <= 512 * 1024 * 1024:
                body = self.rfile.read(length)
                header_bytes = (
                    f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n"
                ).encode("utf-8")
                msg = BytesParser(policy=email_default_policy).parsebytes(header_bytes + body)
                if msg.is_multipart():
                    for part in msg.iter_parts():
                        filename = part.get_filename()
                        if filename:
                            safe_name = os.path.basename(filename).strip()
                            if safe_name and safe_name not in (".", ".."):
                                payload = part.get_payload(decode=True) or b""
                                (target_dir / safe_name).write_bytes(payload)
        elif "application/x-www-form-urlencoded" in content_type:
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(min(length, 65536)).decode("utf-8", errors="replace")
            params = urllib.parse.parse_qs(body)
            folder = (params.get("mkdir", [""])[0]).strip()
            safe_folder = os.path.basename(folder)
            if safe_folder and safe_folder not in (".", ".."):
                (target_dir / safe_folder).mkdir(exist_ok=True)

        redirect_path = parsed.path if parsed.path.endswith("/") else parsed.path + "/"
        self._redirect(redirect_path or "/")

    def _serve_file(self, file_path: Path) -> None:
        ctype, _ = mimetypes.guess_type(str(file_path))
        ctype = ctype or "application/octet-stream"
        stat = file_path.stat()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(stat.st_size))
        self.send_header(
            "Content-Disposition",
            f'attachment; filename="{urllib.parse.quote(file_path.name)}"',
        )
        self.end_headers()
        with open(file_path, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile, length=64 * 1024)

    def _serve_directory(self, dir_path: Path, req_path: str) -> None:
        rel_display = urllib.parse.unquote(req_path)
        if not rel_display.startswith("/"):
            rel_display = "/" + rel_display
        if not rel_display.endswith("/"):
            rel_display += "/"

        entries = sorted(
            dir_path.iterdir(),
            key=lambda p: (not p.is_dir(), p.name.lower()),
        )

        rows = []
        if dir_path.resolve() != self.share_root.resolve():
            parent_url = urllib.parse.urljoin(rel_display, "..")
            rows.append(
                f'<tr><td><a class="item dir" href="{html.escape(parent_url)}">.. (Parent Folder)</a></td>'
                f'<td>Folder</td><td>-</td></tr>'
            )

        for entry in entries:
            if entry.name.startswith("."):
                continue
            stat = entry.stat()
            mtime = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
            quoted = urllib.parse.quote(entry.name)
            if entry.is_dir():
                href = f"{rel_display}{quoted}/"
                rows.append(
                    f'<tr><td><a class="item dir" href="{html.escape(href)}">📁 {html.escape(entry.name)}/</a></td>'
                    f'<td>Folder</td><td>{mtime}</td></tr>'
                )
            else:
                href = f"{rel_display}{quoted}"
                rows.append(
                    f'<tr><td><a class="item file" href="{html.escape(href)}">📄 {html.escape(entry.name)}</a></td>'
                    f'<td>{_format_size(stat.st_size)}</td><td>{mtime}</td></tr>'
                )

        if not rows:
            rows.append('<tr><td colspan="3" class="empty">This shared folder is empty. Upload files below!</td></tr>')

        page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>IO File Share - {html.escape(self.device_name)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         background: #0f172a; color: #e2e8f0; margin: 0; padding: 24px; }}
  .wrap {{ max-width: 900px; margin: 0 auto; }}
  .header {{ display: flex; justify-content: space-between; align-items: center;
             background: #1e293b; padding: 16px 20px; border-radius: 12px; margin-bottom: 18px;
             border: 1px solid #334155; }}
  .badge {{ background: #10b981; color: #042f2e; font-weight: 800; padding: 4px 10px;
            border-radius: 8px; margin-right: 10px; }}
  .path {{ color: #94a3b8; font-size: 13px; margin-top: 4px; }}
  .card {{ background: #1e293b; border-radius: 12px; padding: 16px 20px;
           border: 1px solid #334155; margin-bottom: 16px; }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{ text-align: left; padding: 10px 8px; border-bottom: 1px solid #334155; font-size: 14px; }}
  th {{ color: #94a3b8; font-weight: 600; }}
  a.item {{ color: #38bdf8; text-decoration: none; font-weight: 500; }}
  a.item.dir {{ color: #fbbf24; }}
  a.item:hover {{ text-decoration: underline; }}
  .empty {{ color: #64748b; text-align: center; padding: 24px; }}
  .forms {{ display: flex; flex-wrap: wrap; gap: 16px; }}
  form {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }}
  input[type=text], input[type=file] {{ background: #0f172a; color: #e2e8f0;
         border: 1px solid #475569; border-radius: 8px; padding: 8px 10px; }}
  button {{ background: #10b981; color: #042f2e; border: none; border-radius: 8px;
            padding: 8px 14px; font-weight: 700; cursor: pointer; }}
  button:hover {{ background: #34d399; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="header">
    <div>
      <div><span class="badge">IO</span><strong>{html.escape(self.device_name)}</strong> — File Share</div>
      <div class="path">Path: {html.escape(rel_display)}</div>
    </div>
    <div class="path">Folder: {html.escape(str(self.share_root))}</div>
  </div>

  <div class="card">
    <div class="forms">
      <form method="POST" enctype="multipart/form-data">
        <input type="file" name="file" multiple required />
        <button type="submit">Upload File(s)</button>
      </form>
      <form method="POST">
        <input type="text" name="mkdir" placeholder="New folder name..." required />
        <button type="submit">Create Folder</button>
      </form>
    </div>
  </div>

  <div class="card">
    <table>
      <thead><tr><th>Name</th><th>Size</th><th>Modified</th></tr></thead>
      <tbody>{"".join(rows)}</tbody>
    </table>
  </div>
</div>
</body>
</html>"""
        self._send_html(page)


class FileShareServer:
    """Background HTTP server exposing ~/IOShared on the local network."""

    def __init__(self, share_dir: str, device_name: str, port: int = 8787) -> None:
        self.share_root = Path(share_dir).expanduser()
        self.share_root.mkdir(parents=True, exist_ok=True)
        self.device_name = device_name
        self.requested_port = port
        self.actual_port = port
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> int:
        """Bind on requested_port (or next free port) and serve in background."""
        for candidate in range(self.requested_port, self.requested_port + 20):
            try:
                httpd = ThreadingHTTPServer(("0.0.0.0", candidate), _FileShareHandler)
                httpd.daemon_threads = True
                httpd.share_root = self.share_root  # type: ignore[attr-defined]
                httpd.device_name = self.device_name  # type: ignore[attr-defined]
                self._httpd = httpd
                self.actual_port = candidate
                self._thread = threading.Thread(
                    target=httpd.serve_forever,
                    name="IOFileShareServer",
                    daemon=True,
                )
                self._thread.start()
                return candidate
            except OSError:
                continue
        return 0

    def stop(self) -> None:
        if self._httpd:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
