"""Local configuration management for IO Agent."""

from __future__ import annotations

import json
import os
import socket
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from .version import (
    DEFAULT_FILE_SHARE_PORT,
    DEFAULT_NTFY_SERVER,
    DEFAULT_NTFY_TOPIC,
    DEFAULT_RETENTION_DAYS,
)


def get_data_dir() -> Path:
    """Return the per-user IO Agent data directory (~/.io-agent)."""
    override = os.environ.get("IO_AGENT_HOME")
    if override:
        path = Path(override).expanduser()
    else:
        path = Path.home() / ".io-agent"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_config_path() -> Path:
    return get_data_dir() / "config.json"


def get_default_share_dir() -> Path:
    share = Path.home() / "IOShared"
    share.mkdir(parents=True, exist_ok=True)
    return share


@dataclass
class IOConfig:
    device_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    device_name: str = field(default_factory=lambda: socket.gethostname() or "IO-Device")
    file_share_enabled: bool = True
    file_share_port: int = DEFAULT_FILE_SHARE_PORT
    file_share_dir: str = field(default_factory=lambda: str(get_default_share_dir()))
    sound_enabled: bool = True
    retention_days: int = DEFAULT_RETENTION_DAYS
    smb_share_name: str = ""
    github_repo: str = ""
    ntfy_enabled: bool = True
    ntfy_server: str = DEFAULT_NTFY_SERVER
    ntfy_topic: str = DEFAULT_NTFY_TOPIC

    def save(self, path: Optional[Path] = None) -> Path:
        target = path or get_config_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        tmp.replace(target)
        return target

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "IOConfig":
        target = path or get_config_path()
        if not target.exists():
            cfg = cls()
            cfg.save(target)
            return cfg
        try:
            raw: Dict[str, Any] = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            cfg = cls()
            cfg.save(target)
            return cfg
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        cfg = cls(**filtered)
        if not cfg.device_id:
            cfg.device_id = uuid.uuid4().hex[:16]
        if not cfg.device_name:
            cfg.device_name = socket.gethostname() or "IO-Device"
        Path(cfg.file_share_dir).expanduser().mkdir(parents=True, exist_ok=True)
        return cfg
