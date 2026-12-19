"""Zero-dependency pure-Python ntfy push notification client for IO Agent.

Uses only Python's standard library (urllib + ssl) so it runs cleanly on
Windows 10/11, macOS Intel/ARM, Linux Mint LMDE, antiX, and Raspberry Pi Zero W.
"""

from __future__ import annotations

import logging
import ssl
import threading
import urllib.parse
import urllib.request
from typing import Iterable, Optional, Union

from .version import DEFAULT_NTFY_SERVER

logger = logging.getLogger("io_agent.ntfy")


def _ascii_header(value: str) -> str:
    """HTTP headers in urllib/http.client must be latin-1/ASCII safe."""
    cleaned = value.replace("\r", " ").replace("\n", " ").strip()
    return cleaned.encode("ascii", errors="ignore").decode("ascii").strip()


def format_ntfy_url(topic: str, server: str = DEFAULT_NTFY_SERVER) -> str:
    """Return the normalized publish URL for a given ntfy server and topic."""
    clean_server = (server or DEFAULT_NTFY_SERVER).strip().rstrip("/")
    clean_topic = (topic or "").strip().strip("/")
    if not clean_topic:
        return ""
    return f"{clean_server}/{urllib.parse.quote(clean_topic, safe='-_.~')}"


def publish_ntfy(
    topic: str,
    message: str,
    title: Optional[str] = None,
    tags: Optional[Union[str, Iterable[str]]] = None,
    priority: str = "default",
    server: str = DEFAULT_NTFY_SERVER,
    timeout: float = 8.0,
) -> bool:
    """Publish a push notification to an ntfy topic. Never raises."""
    url = format_ntfy_url(topic=topic, server=server)
    if not url:
        return False

    body = (message or "").strip().encode("utf-8")
    if not body:
        return False

    headers = {
        "Content-Type": "text/plain; charset=utf-8",
        "User-Agent": "IOModule-Agent",
    }
    if title:
        safe_title = _ascii_header(title)
        if safe_title:
            headers["Title"] = safe_title
    if priority:
        safe_prio = _ascii_header(priority)
        if safe_prio:
            headers["Priority"] = safe_prio
    if tags:
        if isinstance(tags, str):
            tag_str = _ascii_header(tags)
        else:
            tag_str = _ascii_header(",".join(str(t).strip() for t in tags if str(t).strip()))
        if tag_str:
            headers["Tags"] = tag_str

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            status = getattr(resp, "status", 200)
            return 200 <= int(status) < 300
    except Exception as exc:
        logger.warning("ntfy publish failed (%s): %s", url, exc)
        return False


def publish_ntfy_async(
    topic: str,
    message: str,
    title: Optional[str] = None,
    tags: Optional[Union[str, Iterable[str]]] = None,
    priority: str = "default",
    server: str = DEFAULT_NTFY_SERVER,
    timeout: float = 8.0,
) -> threading.Thread:
    """Publish an ntfy notification on a background daemon thread."""
    t = threading.Thread(
        target=publish_ntfy,
        kwargs={
            "topic": topic,
            "message": message,
            "title": title,
            "tags": tags,
            "priority": priority,
            "server": server,
            "timeout": timeout,
        },
        name="IONtfyPublish",
        daemon=True,
    )
    t.start()
    return t
