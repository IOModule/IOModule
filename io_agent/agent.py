"""Core background engine for the IO Multi-Platform Agent."""

from __future__ import annotations

import logging
import socket
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from .commands import (
    execute_power_command,
    open_local_folder,
    open_smb_file_share,
    open_web_file_share,
)
from .config import IOConfig, get_data_dir
from .fileshare import FileShareServer
from .firebase_client import FirestoreClient, FirestoreError
from .firebase_config import (
    COLLECTION_COMMANDS,
    COLLECTION_DEVICES,
    COLLECTION_EVENTS,
    COLLECTION_MESSAGES,
)
from .ipc import IPCServer
from .metrics import collect_system_resources, detect_platform_label, get_local_ip
from .sound import play_notification_sound
from .version import (
    APP_AUTHOR,
    APP_NAME,
    APP_TITLE,
    CLEANUP_INTERVAL_SEC,
    DEVICE_REFRESH_IDLE_SEC,
    GITHUB_URL,
    HEARTBEAT_INTERVAL_SEC,
    ONLINE_TIMEOUT_SEC,
    POLL_INTERVAL_ACTIVE_SEC,
    POLL_INTERVAL_SEC,
    RELEASE_DATE,
    __version__,
)

logger = logging.getLogger("io_agent")


def _fmt_time(ts: Optional[float] = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time()).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


class IOAgent:
    """Manages Firebase presence, system metrics, messaging, commands, and file sharing."""

    def __init__(
        self,
        config: Optional[IOConfig] = None,
        firestore: Optional[FirestoreClient] = None,
        on_state_change: Optional[Callable[[], None]] = None,
        on_show_ui: Optional[Callable[[str], None]] = None,
        on_quit_requested: Optional[Callable[[], None]] = None,
    ) -> None:
        self.config = config or IOConfig.load()
        self.firestore = firestore or FirestoreClient()
        self.on_state_change = on_state_change
        self.on_show_ui = on_show_ui
        self.on_quit_requested = on_quit_requested

        self._lock = threading.RLock()
        self._stop_event = threading.Event()

        self.started_ts = int(time.time())
        self.started_str = _fmt_time(self.started_ts)
        self.platform_info = detect_platform_label()
        self.hostname = socket.gethostname() or self.config.device_name

        # Shared state
        self.devices: List[Dict[str, Any]] = []
        self.messages: List[Dict[str, Any]] = []
        self.pending_toasts: List[Dict[str, Any]] = []
        self.unread_count: int = 0
        self.firebase_connected: bool = False
        self.last_error: str = ""
        self.activity_until: float = 0.0

        # Tracking sets & incremental cursors (keeps Firebase free-tier reads minimal)
        self._seen_message_ids: set = set()
        self._seen_command_ids: set = set()
        self._known_online_ids: Dict[str, bool] = {}
        self._initial_sync_done: bool = False
        self._last_msg_ts: int = 0
        self._last_cmd_ts: int = max(0, self.started_ts - 5)
        self._last_devices_fetch_ts: float = 0.0
        self._ui_active_until: float = 0.0
        self._last_cleanup_ts: float = 0.0

        # Sub-services
        self.file_share: Optional[FileShareServer] = None
        self.ipc_server: Optional[IPCServer] = None
        self._threads: List[threading.Thread] = []

    @property
    def active_file_share_port(self) -> int:
        if self.file_share and self.file_share.actual_port:
            return self.file_share.actual_port
        return self.config.file_share_port

    def get_tray_state(self) -> str:
        with self._lock:
            if not self.firebase_connected:
                return "offline"
            if self.unread_count > 0:
                return "alert"
            if time.time() < self.activity_until:
                return "activity"
            return "online"

    def start(self) -> None:
        """Start file share server, local IPC server, and Firebase sync loops."""
        if self.config.file_share_enabled:
            self.file_share = FileShareServer(
                share_dir=self.config.file_share_dir,
                device_name=self.config.device_name,
                port=self.config.file_share_port,
            )
            self.file_share.start()

        self.ipc_server = IPCServer(self._handle_ipc)
        self.ipc_server.start()

        hb_thread = threading.Thread(
            target=self._heartbeat_loop, name="IOHeartbeatLoop", daemon=True
        )
        poll_thread = threading.Thread(
            target=self._poll_loop, name="IOPollLoop", daemon=True
        )
        cleanup_thread = threading.Thread(
            target=self._cleanup_loop, name="IOCleanupLoop", daemon=True
        )
        self._threads = [hb_thread, poll_thread, cleanup_thread]
        hb_thread.start()
        poll_thread.start()
        cleanup_thread.start()

        # Log startup event in background
        threading.Thread(
            target=self._log_event,
            args=("device_online", f"{self.config.device_name} came online"),
            daemon=True,
        ).start()

    def stop(self) -> None:
        """Gracefully mark device offline in Firebase and stop all background services."""
        self._stop_event.set()
        try:
            self._mark_offline()
        except Exception:
            pass
        if self.file_share:
            self.file_share.stop()
        if self.ipc_server:
            self.ipc_server.stop()

    def _notify_state_change(self) -> None:
        if self.on_state_change:
            try:
                self.on_state_change()
            except Exception:
                pass

    def _build_self_payload(self, online: bool = True) -> Dict[str, Any]:
        now = int(time.time())
        resources = collect_system_resources()
        return {
            "device_id": self.config.device_id,
            "device_name": self.config.device_name,
            "hostname": self.hostname,
            "os_name": self.platform_info["os_name"],
            "os_badge": self.platform_info["os_badge"],
            "os_version": self.platform_info["os_version"],
            "arch": self.platform_info["arch"],
            "local_ip": get_local_ip(),
            "file_share_enabled": bool(self.config.file_share_enabled),
            "file_share_port": int(self.active_file_share_port),
            "smb_share_name": self.config.smb_share_name or "",
            "agent_version": __version__,
            "online": bool(online),
            "online_since_ts": self.started_ts,
            "online_since_str": self.started_str,
            "last_seen_ts": now,
            "last_seen_str": _fmt_time(now),
            "resources": resources,
        }

    def publish_heartbeat(self) -> bool:
        """Push current device online status, online date/time, and resources to Firestore."""
        payload = self._build_self_payload(online=True)
        try:
            self.firestore.set_document(COLLECTION_DEVICES, self.config.device_id, payload)
            with self._lock:
                self.firebase_connected = True
                self.last_error = ""
            self._notify_state_change()
            return True
        except FirestoreError as exc:
            with self._lock:
                self.firebase_connected = False
                self.last_error = str(exc)
            logger.warning("Heartbeat failed: %s", exc)
            self._notify_state_change()
            return False

    def _mark_offline(self) -> None:
        now = int(time.time())
        self.firestore.set_document(
            COLLECTION_DEVICES,
            self.config.device_id,
            {
                "online": False,
                "last_seen_ts": now,
                "last_seen_str": _fmt_time(now),
            },
            merge=True,
        )
        self._log_event("device_offline", f"{self.config.device_name} went offline")

    def _log_event(self, event_type: str, detail: str) -> None:
        try:
            now = int(time.time())
            self.firestore.add_document(
                COLLECTION_EVENTS,
                {
                    "device_id": self.config.device_id,
                    "device_name": self.config.device_name,
                    "event_type": event_type,
                    "detail": detail,
                    "timestamp": now,
                    "time_str": _fmt_time(now),
                },
            )
        except Exception:
            pass

    def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            self.publish_heartbeat()
            self._stop_event.wait(HEARTBEAT_INTERVAL_SEC)

    def _poll_loop(self) -> None:
        # Give initial heartbeat a moment to write self first
        self._stop_event.wait(0.6)
        while not self._stop_event.is_set():
            try:
                self.sync_once()
            except Exception as exc:
                logger.debug("Sync error: %s", exc)
            interval = (
                POLL_INTERVAL_ACTIVE_SEC
                if time.time() < self._ui_active_until
                else POLL_INTERVAL_SEC
            )
            self._stop_event.wait(interval)

    def _cleanup_loop(self) -> None:
        # Wait briefly after startup, then purge expired docs periodically
        if self._stop_event.wait(25.0):
            return
        while not self._stop_event.is_set():
            try:
                self.cleanup_expired_data()
            except Exception as exc:
                logger.debug("Auto-cleanup skipped: %s", exc)
            self._stop_event.wait(CLEANUP_INTERVAL_SEC)

    def cleanup_expired_data(self) -> Dict[str, int]:
        """Auto-delete messages, commands, and events older than config.retention_days."""
        days = int(getattr(self.config, "retention_days", 0) or 0)
        if days <= 0:
            return {"deleted": 0}
        cutoff = int(time.time()) - (days * 86400)
        deleted_total = 0
        for col in (COLLECTION_MESSAGES, COLLECTION_COMMANDS, COLLECTION_EVENTS):
            try:
                expired = self.firestore.query_older_than(col, "timestamp", cutoff, limit=50)
            except FirestoreError:
                continue
            for doc in expired:
                doc_id = str(doc.get("_doc_id") or "")
                if not doc_id:
                    continue
                try:
                    self.firestore.delete_document(col, doc_id)
                    deleted_total += 1
                except FirestoreError:
                    pass
        self._last_cleanup_ts = time.time()
        if deleted_total > 0:
            logger.info("Auto-cleanup purged %d expired Firebase record(s) older than %dd.", deleted_total, days)
        return {"deleted": deleted_total, "retention_days": days}

    def clear_all_messages(self) -> Dict[str, Any]:
        """Delete all stored messages from Firebase and clear local history."""
        deleted = 0
        try:
            docs = self.firestore.list_documents(COLLECTION_MESSAGES)
            for doc in docs:
                doc_id = str(doc.get("_doc_id") or doc.get("message_id") or "")
                if doc_id:
                    self.firestore.delete_document(COLLECTION_MESSAGES, doc_id)
                    deleted += 1
        except FirestoreError as exc:
            return {"ok": False, "error": str(exc), "deleted": deleted}

        now = int(time.time())
        with self._lock:
            self.messages = []
            self._seen_message_ids.clear()
            self._last_msg_ts = now
            self.unread_count = 0
        self._notify_state_change()
        return {"ok": True, "deleted": deleted}

    def sync_once(self, force_devices: bool = False) -> None:
        """Incrementally fetch latest devices, NEW messages, and NEW commands from Firestore."""
        now = int(time.time())
        now_f = time.time()
        ui_active = now_f < self._ui_active_until
        should_fetch_devices = (
            (not self._initial_sync_done)
            or force_devices
            or ui_active
            or (now_f - self._last_devices_fetch_ts >= DEVICE_REFRESH_IDLE_SEC)
        )

        try:
            raw_devices = (
                self.firestore.list_documents(COLLECTION_DEVICES)
                if should_fetch_devices
                else None
            )
            if not self._initial_sync_done:
                days = int(getattr(self.config, "retention_days", 30) or 30)
                msg_since = max(0, now - (days * 86400)) if days > 0 else 0
                raw_messages = self.firestore.query_since(
                    COLLECTION_MESSAGES, "timestamp", msg_since, limit=100
                )
                raw_commands = self.firestore.query_since(
                    COLLECTION_COMMANDS, "timestamp", self._last_cmd_ts, limit=50
                )
            else:
                # Avoid missing same-second messages while still returning 0 docs when quiet
                msg_cursor = (
                    max(0, self._last_msg_ts - 1)
                    if (now - self._last_msg_ts) < 3
                    else self._last_msg_ts
                )
                cmd_cursor = (
                    max(0, self._last_cmd_ts - 1)
                    if (now - self._last_cmd_ts) < 3
                    else self._last_cmd_ts
                )
                raw_messages = self.firestore.query_since(
                    COLLECTION_MESSAGES, "timestamp", msg_cursor, limit=50
                )
                raw_commands = self.firestore.query_since(
                    COLLECTION_COMMANDS, "timestamp", cmd_cursor, limit=25
                )
        except FirestoreError as exc:
            with self._lock:
                self.firebase_connected = False
                self.last_error = str(exc)
            self._notify_state_change()
            return

        new_toasts: List[Dict[str, Any]] = []
        sound_needed = False

        # 1. Process devices and compute live online status
        processed_devices: Optional[List[Dict[str, Any]]] = None
        if raw_devices is not None:
            self._last_devices_fetch_ts = now_f
            processed_devices = []
            for doc in raw_devices:
                dev_id = str(doc.get("device_id") or doc.get("_doc_id") or "")
                if not dev_id:
                    continue
                last_seen = int(doc.get("last_seen_ts") or 0)
                is_online = bool(doc.get("online", False)) and (now - last_seen <= ONLINE_TIMEOUT_SEC)
                doc["device_id"] = dev_id
                doc["is_online"] = is_online
                doc["is_self"] = dev_id == self.config.device_id
                processed_devices.append(doc)

                # Detect presence transitions for peer devices after initial sync
                if self._initial_sync_done and dev_id != self.config.device_id:
                    prev = self._known_online_ids.get(dev_id)
                    dev_name = str(doc.get("device_name") or dev_id)
                    if prev is False and is_online:
                        new_toasts.append(
                            {
                                "id": uuid.uuid4().hex[:10],
                                "kind": "presence",
                                "title": f"{dev_name} is Online",
                                "body": f"{doc.get('os_name', '')} • {doc.get('online_since_str', _fmt_time(now))}",
                                "from_device_id": dev_id,
                                "from_device_name": dev_name,
                                "is_broadcast": False,
                                "time_str": _fmt_time(now),
                                "can_reply": True,
                            }
                        )
                    elif prev is None and is_online:
                        new_toasts.append(
                            {
                                "id": uuid.uuid4().hex[:10],
                                "kind": "presence",
                                "title": f"New Device Online: {dev_name}",
                                "body": f"{doc.get('os_name', '')} joined at {_fmt_time(now)}",
                                "from_device_id": dev_id,
                                "from_device_name": dev_name,
                                "is_broadcast": False,
                                "time_str": _fmt_time(now),
                                "can_reply": True,
                            }
                        )
                self._known_online_ids[dev_id] = is_online

            processed_devices.sort(
                key=lambda d: (
                    not d.get("is_online", False),
                    not d.get("is_self", False),
                    str(d.get("device_name", "")).lower(),
                )
            )

        # 2. Merge newly fetched messages incrementally
        new_relevant_msgs: List[Dict[str, Any]] = []
        max_msg_ts = self._last_msg_ts
        for msg in raw_messages:
            msg_id = str(msg.get("message_id") or msg.get("_doc_id") or "")
            if not msg_id:
                continue
            msg["message_id"] = msg_id
            ts = int(msg.get("timestamp") or 0)
            if ts > max_msg_ts:
                max_msg_ts = ts
            to_id = str(msg.get("to_device_id") or "ALL")
            from_id = str(msg.get("from_device_id") or "")
            if msg_id in self._seen_message_ids:
                continue
            self._seen_message_ids.add(msg_id)
            if to_id not in ("ALL", self.config.device_id) and from_id != self.config.device_id:
                continue
            new_relevant_msgs.append(msg)

            # Alert on incoming messages sent after initial sync
            if self._initial_sync_done and from_id != self.config.device_id and (now - ts <= 180):
                is_bc = to_id == "ALL"
                sender = str(msg.get("from_device_name") or "Unknown Device")
                new_toasts.append(
                    {
                        "id": msg_id,
                        "kind": "message",
                        "title": f"{'Broadcast' if is_bc else 'Message'} from {sender}",
                        "body": str(msg.get("text") or ""),
                        "from_device_id": from_id,
                        "from_device_name": sender,
                        "is_broadcast": is_bc,
                        "time_str": str(msg.get("time_str") or _fmt_time(ts)),
                        "can_reply": True,
                    }
                )
                sound_needed = True

        if max_msg_ts > self._last_msg_ts:
            self._last_msg_ts = max_msg_ts
        elif not self._initial_sync_done:
            self._last_msg_ts = max(0, now - 5)

        # 3. Process incoming remote commands targeting this device
        commands_to_run: List[Dict[str, Any]] = []
        max_cmd_ts = self._last_cmd_ts
        for cmd in raw_commands:
            cmd_id = str(cmd.get("command_id") or cmd.get("_doc_id") or "")
            ts = int(cmd.get("timestamp") or 0)
            if ts > max_cmd_ts:
                max_cmd_ts = ts
            if not cmd_id or cmd_id in self._seen_command_ids:
                continue
            target_id = str(cmd.get("target_device_id") or "")
            status = str(cmd.get("status") or "pending")
            from_id = str(cmd.get("from_device_id") or "")

            self._seen_command_ids.add(cmd_id)
            if status != "pending":
                continue
            if target_id != self.config.device_id:
                continue
            # Never execute stale commands older than startup or >120s old
            if ts < self.started_ts - 5 or (now - ts) > 120:
                continue
            if from_id == self.config.device_id and not cmd.get("allow_self", False):
                continue
            cmd["command_id"] = cmd_id
            commands_to_run.append(cmd)

        if max_cmd_ts > self._last_cmd_ts:
            self._last_cmd_ts = max_cmd_ts

        with self._lock:
            self.firebase_connected = True
            self.last_error = ""
            if processed_devices is not None:
                self.devices = processed_devices
            if new_relevant_msgs:
                merged = self.messages + new_relevant_msgs
                merged.sort(key=lambda m: int(m.get("timestamp") or 0))
                self.messages = merged[-100:]
            if new_toasts:
                self.pending_toasts.extend(new_toasts)
                self.unread_count += len(new_toasts)
            self._initial_sync_done = True

        if sound_needed:
            play_notification_sound(self.config.sound_enabled)

        if new_toasts:
            self._notify_state_change()

        # Execute any newly arrived remote preset commands
        for cmd in commands_to_run:
            self._handle_incoming_command(cmd)

    def _handle_incoming_command(self, cmd: Dict[str, Any]) -> None:
        cmd_id = cmd["command_id"]
        action = str(cmd.get("command") or "").lower().strip()
        sender = str(cmd.get("from_device_name") or "Remote Device")

        # Immediately mark executed in Firestore to prevent re-triggering
        try:
            self.firestore.set_document(
                COLLECTION_COMMANDS,
                cmd_id,
                {"status": "executing", "executed_at": _fmt_time()},
                merge=True,
            )
        except Exception:
            pass

        with self._lock:
            self.pending_toasts.append(
                {
                    "id": cmd_id,
                    "kind": "command",
                    "title": f"Remote Command: {action.upper()}",
                    "body": f"Requested by {sender} at {_fmt_time()}",
                    "from_device_id": str(cmd.get("from_device_id") or ""),
                    "from_device_name": sender,
                    "is_broadcast": False,
                    "time_str": _fmt_time(),
                    "can_reply": False,
                }
            )
            self.unread_count += 1
        play_notification_sound(self.config.sound_enabled)
        self._notify_state_change()

        ok, detail = execute_power_command(
            action, allow_remote_power=self.config.allow_remote_power
        )
        try:
            self.firestore.set_document(
                COLLECTION_COMMANDS,
                cmd_id,
                {
                    "status": "completed" if ok else "failed",
                    "result": detail,
                    "completed_at": _fmt_time(),
                },
                merge=True,
            )
        except Exception:
            pass

    def send_message(
        self,
        text: str,
        to_device_id: str = "ALL",
        to_device_name: str = "ALL Devices",
    ) -> Dict[str, Any]:
        """Send a direct or broadcast message via Cloud Firestore."""
        cleaned = text.strip()
        if not cleaned:
            return {"ok": False, "error": "Message cannot be empty."}
        now = int(time.time())
        msg_id = f"msg_{now}_{uuid.uuid4().hex[:8]}"
        payload = {
            "message_id": msg_id,
            "from_device_id": self.config.device_id,
            "from_device_name": self.config.device_name,
            "to_device_id": to_device_id or "ALL",
            "to_device_name": to_device_name or "ALL Devices",
            "text": cleaned,
            "timestamp": now,
            "time_str": _fmt_time(now),
            "type": "broadcast" if (to_device_id or "ALL") == "ALL" else "direct",
        }
        try:
            self.firestore.set_document(COLLECTION_MESSAGES, msg_id, payload)
            with self._lock:
                self._seen_message_ids.add(msg_id)
                self.messages.append(payload)
                self.activity_until = time.time() + 3.0
            self._notify_state_change()
            return {"ok": True, "message": payload}
        except FirestoreError as exc:
            return {"ok": False, "error": str(exc)}

    def send_preset_command(
        self,
        command: str,
        target_device_id: str,
        target_device_name: str = "",
    ) -> Dict[str, Any]:
        """Dispatch a preset command (restart/shutdown) to one device or all online devices."""
        action = command.lower().strip()
        if action not in ("restart", "shutdown"):
            return {"ok": False, "error": f"Unsupported command: {command}"}

        now = int(time.time())
        targets: List[Dict[str, Any]] = []
        with self._lock:
            if target_device_id == "ALL":
                targets = [
                    d for d in self.devices if d.get("is_online") and not d.get("is_self")
                ]
            else:
                targets = [
                    {"device_id": target_device_id, "device_name": target_device_name}
                ]

        if not targets:
            return {"ok": False, "error": "No online target devices found."}

        sent = []
        for t in targets:
            tid = str(t["device_id"])
            tname = str(t.get("device_name") or tid)
            if tid == self.config.device_id:
                ok, detail = execute_power_command(
                    action, allow_remote_power=self.config.allow_remote_power
                )
                return {"ok": ok, "detail": detail}
            cmd_id = f"cmd_{now}_{uuid.uuid4().hex[:8]}"
            payload = {
                "command_id": cmd_id,
                "from_device_id": self.config.device_id,
                "from_device_name": self.config.device_name,
                "target_device_id": tid,
                "target_device_name": tname,
                "command": action,
                "status": "pending",
                "timestamp": now,
                "time_str": _fmt_time(now),
            }
            try:
                self.firestore.set_document(COLLECTION_COMMANDS, cmd_id, payload)
                sent.append(tname)
            except FirestoreError as exc:
                return {"ok": False, "error": str(exc)}

        with self._lock:
            self.activity_until = time.time() + 4.0
        self._notify_state_change()
        return {"ok": True, "sent_to": sent}

    def clear_unread(self) -> None:
        with self._lock:
            self.unread_count = 0
        self._notify_state_change()

    def pop_pending_toasts(self) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self.pending_toasts)
            self.pending_toasts.clear()
            return items

    def get_snapshot(self, consume_toasts: bool = False) -> Dict[str, Any]:
        with self._lock:
            toasts = list(self.pending_toasts)
            if consume_toasts:
                self.pending_toasts.clear()
            online_count = sum(1 for d in self.devices if d.get("is_online"))
            return {
                "app_name": APP_NAME,
                "app_title": APP_TITLE,
                "author": APP_AUTHOR,
                "version": __version__,
                "release_date": RELEASE_DATE,
                "github_url": GITHUB_URL,
                "device_id": self.config.device_id,
                "device_name": self.config.device_name,
                "online_since_str": self.started_str,
                "file_share_port": self.active_file_share_port,
                "file_share_dir": self.config.file_share_dir,
                "sound_enabled": self.config.sound_enabled,
                "retention_days": int(getattr(self.config, "retention_days", 30) or 0),
                "firebase_connected": self.firebase_connected,
                "last_error": self.last_error,
                "unread_count": self.unread_count,
                "tray_state": self.get_tray_state(),
                "online_count": online_count,
                "devices": list(self.devices),
                "messages": list(self.messages),
                "toasts": toasts,
            }

    def _handle_ipc(self, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
        if path.startswith("/state"):
            consume = "consume=1" in path
            if "active=1" in path:
                self._ui_active_until = time.time() + 12.0
            return self.get_snapshot(consume_toasts=consume)
        if path == "/clear_messages":
            return self.clear_all_messages()
        if path == "/cleanup_expired":
            return self.cleanup_expired_data()
        if path == "/send_message":
            return self.send_message(
                text=str(body.get("text") or ""),
                to_device_id=str(body.get("to_device_id") or "ALL"),
                to_device_name=str(body.get("to_device_name") or "ALL Devices"),
            )
        if path == "/send_command":
            return self.send_preset_command(
                command=str(body.get("command") or ""),
                target_device_id=str(body.get("target_device_id") or ""),
                target_device_name=str(body.get("target_device_name") or ""),
            )
        if path == "/clear_unread":
            self.clear_unread()
            return {"ok": True}
        if path == "/refresh":
            threading.Thread(target=self.sync_once, kwargs={"force_devices": True}, daemon=True).start()
            threading.Thread(target=self.publish_heartbeat, daemon=True).start()
            return {"ok": True}
        if path == "/open_web_share":
            ok, msg = open_web_file_share(
                str(body.get("ip") or ""),
                int(body.get("port") or 8787),
            )
            return {"ok": ok, "message": msg}
        if path == "/open_smb_share":
            ok, msg = open_smb_file_share(
                str(body.get("ip") or ""),
                str(body.get("share_name") or ""),
            )
            return {"ok": ok, "message": msg}
        if path == "/open_local_share":
            open_local_folder(self.config.file_share_dir)
            return {"ok": True}
        if path == "/toggle_sound":
            self.config.sound_enabled = not self.config.sound_enabled
            self.config.save()
            return {"ok": True, "sound_enabled": self.config.sound_enabled}
        if path == "/rename_device":
            new_name = str(body.get("device_name") or "").strip()
            if not new_name:
                return {"ok": False, "error": "Device name cannot be empty."}
            self.config.device_name = new_name
            self.config.save()
            if self.file_share:
                self.file_share.device_name = new_name
            threading.Thread(target=self.publish_heartbeat, daemon=True).start()
            return {"ok": True, "device_name": new_name}
        if path == "/quit":
            if self.on_quit_requested:
                threading.Thread(target=self.on_quit_requested, daemon=True).start()
            else:
                self.stop()
            return {"ok": True}
        return {"error": f"Unknown endpoint: {path}"}


def setup_logging() -> None:
    log_file = get_data_dir() / "io_agent.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
