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
    open_local_folder,
    open_smb_file_share,
    open_web_file_share,
)
from .config import IOConfig, get_data_dir
from .fileshare import FileShareServer
from .firebase_client import FirestoreClient, FirestoreError
from .firebase_config import (
    COLLECTION_DEVICES,
    COLLECTION_EVENTS,
    COLLECTION_MESSAGES,
)
from .ipc import IPCServer
from .metrics import collect_system_resources, detect_platform_label, get_local_ip
from .ntfy import publish_ntfy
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
        ntfy_publisher: Optional[Callable[..., bool]] = None,
    ) -> None:
        self.config = config or IOConfig.load()
        self.firestore = firestore or FirestoreClient()
        self.on_state_change = on_state_change
        self.on_show_ui = on_show_ui
        self.on_quit_requested = on_quit_requested
        self.ntfy_publisher = ntfy_publisher or publish_ntfy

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
        self._known_online_ids: Dict[str, bool] = {}
        self._known_online_since: Dict[str, int] = {}
        self._initial_sync_done: bool = False
        self._last_msg_ts: int = 0
        self._last_devices_fetch_ts: float = 0.0
        self._ui_active_until: float = 0.0
        self._last_cleanup_ts: float = 0.0
        self._self_online_notified: bool = False
        self._self_offline_notified: bool = False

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

    def _ntfy_active(self) -> bool:
        return bool(
            getattr(self.config, "ntfy_enabled", False)
            and (getattr(self.config, "ntfy_topic", "") or "").strip()
        )

    def _send_ntfy(
        self,
        title: str,
        message: str,
        tags: str = "computer",
        priority: str = "default",
        timeout: float = 6.0,
    ) -> bool:
        if not self._ntfy_active():
            return False
        try:
            return bool(
                self.ntfy_publisher(
                    topic=str(self.config.ntfy_topic).strip(),
                    message=message,
                    title=title,
                    tags=tags,
                    priority=priority,
                    server=str(getattr(self.config, "ntfy_server", "https://ntfy.sh") or "https://ntfy.sh"),
                    timeout=timeout,
                )
            )
        except Exception as exc:
            logger.warning("ntfy publish error: %s", exc)
            return False

    def _build_self_payload(self, online: bool = True) -> Dict[str, Any]:
        now = int(time.time())
        resources = collect_system_resources()
        payload: Dict[str, Any] = {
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
            "ntfy_watcher": self._ntfy_active(),
            "resources": resources,
        }
        if online and self._self_online_notified:
            payload["ntfy_notified_state"] = "online"
            payload["ntfy_notified_since"] = self.started_ts
        return payload

    def publish_heartbeat(self) -> bool:
        """Push current device online status, online date/time, and resources to Firestore."""
        if not self._self_online_notified and self._ntfy_active():
            local_ip = get_local_ip()
            sent = self._send_ntfy(
                title=f"{self.config.device_name} is Online",
                message=f"{self.platform_info['os_name']} ({local_ip}) • {self.started_str}",
                tags="green_circle,computer",
                priority="default",
                timeout=5.0,
            )
            if sent:
                self._self_online_notified = True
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
        if not self._self_offline_notified and self._ntfy_active():
            sent = self._send_ntfy(
                title=f"{self.config.device_name} went Offline",
                message=f"Graceful shutdown at {_fmt_time(now)} (online since {self.started_str})",
                tags="red_circle,computer",
                priority="default",
                timeout=4.0,
            )
            if sent:
                self._self_offline_notified = True
        offline_payload: Dict[str, Any] = {
            "online": False,
            "last_seen_ts": now,
            "last_seen_str": _fmt_time(now),
        }
        if self._self_offline_notified:
            offline_payload["ntfy_notified_state"] = "offline"
            offline_payload["ntfy_notified_last_seen"] = now
        self.firestore.set_document(
            COLLECTION_DEVICES,
            self.config.device_id,
            offline_payload,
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
        """Auto-delete messages and events older than config.retention_days."""
        days = int(getattr(self.config, "retention_days", 0) or 0)
        if days <= 0:
            return {"deleted": 0}
        cutoff = int(time.time()) - (days * 86400)
        deleted_total = 0
        for col in (COLLECTION_MESSAGES, COLLECTION_EVENTS):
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
        """Incrementally fetch latest devices and NEW messages from Firestore."""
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
            else:
                # Avoid missing same-second messages while still returning 0 docs when quiet
                msg_cursor = (
                    max(0, self._last_msg_ts - 1)
                    if (now - self._last_msg_ts) < 3
                    else self._last_msg_ts
                )
                raw_messages = self.firestore.query_since(
                    COLLECTION_MESSAGES, "timestamp", msg_cursor, limit=50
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

            # Deterministic leader election among online ntfy-capable agents prevents duplicate alerts
            online_watchers = sorted(
                str(d["device_id"])
                for d in processed_devices
                if d.get("is_online") and d.get("ntfy_watcher")
            )
            is_ntfy_leader = self._ntfy_active() and (
                (not online_watchers) or (online_watchers[0] == self.config.device_id)
            )

            for doc in processed_devices:
                dev_id = str(doc["device_id"])
                last_seen = int(doc.get("last_seen_ts") or 0)
                online_since = int(doc.get("online_since_ts") or 0)
                is_online = bool(doc["is_online"])

                # Detect presence transitions (including fast reboots and sudden power/battery loss)
                if self._initial_sync_done and dev_id != self.config.device_id:
                    prev = self._known_online_ids.get(dev_id)
                    prev_since = self._known_online_since.get(dev_id, 0)
                    dev_name = str(doc.get("device_name") or dev_id)
                    restarted_session = (
                        prev is True and is_online and online_since > 0 and online_since > prev_since
                    )
                    came_online = (prev is False and is_online) or restarted_session or (prev is None and is_online)
                    went_offline = prev is True and not is_online

                    if (prev is False and is_online) or restarted_session:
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
                        sound_needed = True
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
                        sound_needed = True

                    if came_online and is_ntfy_leader:
                        already_notified_online = (
                            doc.get("ntfy_notified_state") == "online"
                            and int(doc.get("ntfy_notified_since") or 0) == online_since
                        )
                        if not already_notified_online:
                            os_name = str(doc.get("os_name") or "Device")
                            local_ip = str(doc.get("local_ip") or "")
                            since_str = str(doc.get("online_since_str") or _fmt_time(now))
                            ip_part = f" ({local_ip})" if local_ip else ""
                            sent = self._send_ntfy(
                                title=f"{dev_name} is Online",
                                message=f"{os_name}{ip_part} • {since_str}",
                                tags="green_circle,computer",
                                priority="default",
                                timeout=5.0,
                            )
                            if sent:
                                try:
                                    self.firestore.set_document(
                                        COLLECTION_DEVICES,
                                        dev_id,
                                        {
                                            "ntfy_notified_state": "online",
                                            "ntfy_notified_since": online_since,
                                        },
                                        merge=True,
                                    )
                                except FirestoreError:
                                    pass

                    elif went_offline and is_ntfy_leader:
                        already_notified_offline = (
                            doc.get("ntfy_notified_state") == "offline"
                            and int(doc.get("ntfy_notified_last_seen") or 0) == last_seen
                        )
                        if not already_notified_offline:
                            was_unclean = bool(doc.get("online", False))
                            resources = doc.get("resources") if isinstance(doc.get("resources"), dict) else {}
                            uptime_str = str(resources.get("uptime_str") or "")
                            last_seen_str = str(doc.get("last_seen_str") or _fmt_time(last_seen or now))
                            reason = "no heartbeat (power/network lost)" if was_unclean else "disconnected"
                            uptime_part = f" • Uptime: {uptime_str}" if uptime_str else ""
                            sent = self._send_ntfy(
                                title=f"{dev_name} went Offline",
                                message=f"Last seen: {last_seen_str}{uptime_part} • {reason}",
                                tags="red_circle,warning" if was_unclean else "red_circle,computer",
                                priority="high" if was_unclean else "default",
                                timeout=5.0,
                            )
                            if sent:
                                try:
                                    self.firestore.set_document(
                                        COLLECTION_DEVICES,
                                        dev_id,
                                        {
                                            "online": False,
                                            "ntfy_notified_state": "offline",
                                            "ntfy_notified_last_seen": last_seen,
                                        },
                                        merge=True,
                                    )
                                except FirestoreError:
                                    pass
                                if was_unclean:
                                    try:
                                        self.firestore.add_document(
                                            COLLECTION_EVENTS,
                                            {
                                                "device_id": dev_id,
                                                "device_name": dev_name,
                                                "event_type": "device_offline",
                                                "detail": f"{dev_name} went offline (last seen {last_seen_str})",
                                                "timestamp": now,
                                                "time_str": _fmt_time(now),
                                            },
                                        )
                                    except FirestoreError:
                                        pass

                self._known_online_ids[dev_id] = is_online
                if online_since > 0:
                    self._known_online_since[dev_id] = online_since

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
                "ntfy_enabled": bool(getattr(self.config, "ntfy_enabled", False)),
                "ntfy_topic": str(getattr(self.config, "ntfy_topic", "") or ""),
                "ntfy_server": str(getattr(self.config, "ntfy_server", "https://ntfy.sh") or "https://ntfy.sh"),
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
        if path == "/toggle_ntfy":
            self.config.ntfy_enabled = not bool(getattr(self.config, "ntfy_enabled", True))
            self.config.save()
            threading.Thread(target=self.publish_heartbeat, daemon=True).start()
            return {"ok": True, "ntfy_enabled": self.config.ntfy_enabled}
        if path == "/set_ntfy":
            topic = str(body.get("ntfy_topic") or "").strip()
            server = str(body.get("ntfy_server") or self.config.ntfy_server or "https://ntfy.sh").strip()
            enabled = bool(body.get("ntfy_enabled", bool(topic)))
            self.config.ntfy_topic = topic
            self.config.ntfy_server = server
            self.config.ntfy_enabled = enabled
            self.config.save()
            threading.Thread(target=self.publish_heartbeat, daemon=True).start()
            return {
                "ok": True,
                "ntfy_enabled": self.config.ntfy_enabled,
                "ntfy_topic": self.config.ntfy_topic,
                "ntfy_server": self.config.ntfy_server,
            }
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
