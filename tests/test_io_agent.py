"""Comprehensive unit and integration tests for IO Multi-Platform Agent."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from io_agent.agent import IOAgent
from io_agent.config import IOConfig
from io_agent.fileshare import FileShareServer, _safe_resolve
from io_agent.firebase_client import decode_document, encode_document
from io_agent.icons import create_io_icon
from io_agent.ipc import IPCClient, IPCServer
from io_agent.metrics import collect_system_resources, detect_platform_label, format_duration
from io_agent.ntfy import _ascii_header, format_ntfy_url
from io_agent.sound import ensure_chime_wav


class FakeFirestore:
    """In-memory mock of FirestoreClient for fast deterministic testing."""

    def __init__(self) -> None:
        self.collections: Dict[str, Dict[str, Dict[str, Any]]] = {}

    def set_document(
        self,
        collection: str,
        doc_id: str,
        data: Dict[str, Any],
        merge: bool = False,
    ) -> Dict[str, Any]:
        col = self.collections.setdefault(collection, {})
        if merge and doc_id in col:
            col[doc_id].update(data)
        else:
            col[doc_id] = dict(data)
        out = dict(col[doc_id])
        out["_doc_id"] = doc_id
        return out

    def add_document(
        self,
        collection: str,
        data: Dict[str, Any],
        doc_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        did = doc_id or f"auto_{len(self.collections.get(collection, {})) + 1}"
        return self.set_document(collection, did, data)

    def get_document(self, collection: str, doc_id: str) -> Optional[Dict[str, Any]]:
        doc = self.collections.get(collection, {}).get(doc_id)
        if doc is None:
            return None
        out = dict(doc)
        out["_doc_id"] = doc_id
        return out

    def list_documents(self, collection: str, page_size: int = 100) -> List[Dict[str, Any]]:
        out = []
        for did, doc in self.collections.get(collection, {}).items():
            item = dict(doc)
            item["_doc_id"] = did
            out.append(item)
        return out

    def query_since(
        self,
        collection: str,
        field: str,
        min_value: int,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        docs = [
            d for d in self.list_documents(collection)
            if int(d.get(field) or 0) > int(min_value)
        ]
        docs.sort(key=lambda d: int(d.get(field) or 0))
        return docs[:limit]

    def query_older_than(
        self,
        collection: str,
        field: str,
        max_value: int,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        docs = [
            d for d in self.list_documents(collection)
            if int(d.get(field) or 0) < int(max_value)
        ]
        docs.sort(key=lambda d: int(d.get(field) or 0))
        return docs[:limit]

    def delete_document(self, collection: str, doc_id: str) -> None:
        self.collections.get(collection, {}).pop(doc_id, None)


class TestIOModule(unittest.TestCase):
    def test_firestore_codec_roundtrip(self) -> None:
        sample = {
            "device_name": "Lab-PiZeroW",
            "online": True,
            "last_seen_ts": 1766000000,
            "resources": {
                "cpu_percent": 23.5,
                "ram_used_gb": 0.21,
                "tags": ["rpi", "armv6"],
                "nothing": None,
            },
        }
        encoded = encode_document(sample)
        decoded = decode_document(
            {"name": "projects/io-agent-8ecf5/databases/(default)/documents/io_devices/abc", **encoded}
        )
        self.assertEqual(decoded["_doc_id"], "abc")
        self.assertEqual(decoded["device_name"], "Lab-PiZeroW")
        self.assertIs(decoded["online"], True)
        self.assertEqual(decoded["last_seen_ts"], 1766000000)
        self.assertAlmostEqual(decoded["resources"]["cpu_percent"], 23.5)
        self.assertEqual(decoded["resources"]["tags"], ["rpi", "armv6"])
        self.assertIsNone(decoded["resources"]["nothing"])

    def test_config_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            share_dir = Path(tmp) / "share"
            cfg = IOConfig(
                device_id="dev123",
                device_name="Office-MacARM",
                file_share_dir=str(share_dir),
                sound_enabled=False,
            )
            cfg.save(cfg_path)
            loaded = IOConfig.load(cfg_path)
            self.assertEqual(loaded.device_id, "dev123")
            self.assertEqual(loaded.device_name, "Office-MacARM")
            self.assertFalse(loaded.sound_enabled)
            self.assertTrue(loaded.ntfy_enabled)
            self.assertEqual(loaded.ntfy_server, "https://ntfy.sh")
            self.assertEqual(loaded.ntfy_topic, "io-agent-nelhorr-20261219")
            self.assertTrue(share_dir.exists())

    def test_metrics_and_platform(self) -> None:
        plat = detect_platform_label()
        self.assertIn("os_name", plat)
        self.assertIn("os_badge", plat)
        self.assertIn("arch", plat)
        res = collect_system_resources()
        for key in ("cpu_percent", "ram_percent", "disk_percent", "uptime_str"):
            self.assertIn(key, res)
        self.assertEqual(format_duration(90061), "1d 1h 1m")

    def test_chime_wav_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wav = ensure_chime_wav(Path(tmp) / "test_chime.wav")
            self.assertTrue(wav.exists())
            self.assertGreater(wav.stat().st_size, 2000)

    def test_file_share_server_and_path_traversal_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "hello.txt").write_text("hello from IO!", encoding="utf-8")
            self.assertIsNone(_safe_resolve(root, "/../../etc/passwd"))
            self.assertEqual(_safe_resolve(root, "/hello.txt"), (root / "hello.txt").resolve())

            srv = FileShareServer(str(root), device_name="Test-IO", port=18787)
            port = srv.start()
            self.assertGreater(port, 0)
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as resp:
                    html_page = resp.read().decode("utf-8")
                    self.assertIn("Test-IO", html_page)
                    self.assertIn("hello.txt", html_page)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/hello.txt", timeout=3) as resp:
                    self.assertEqual(resp.read().decode("utf-8"), "hello from IO!")
            finally:
                srv.stop()

    def test_ipc_roundtrip_and_auth(self) -> None:
        def handler(path: str, body: Dict[str, Any]) -> Dict[str, Any]:
            return {"path": path, "echo": body}

        srv = IPCServer(handler)
        port = srv.start()
        try:
            client = IPCClient(port, srv.token)
            res = client.post("/ping", {"msg": "ok"})
            self.assertEqual(res["path"], "/ping")
            self.assertEqual(res["echo"]["msg"], "ok")

            # Wrong token must be rejected
            bad_client = IPCClient(port, "wrong-token")
            with self.assertRaises(Exception):
                bad_client.get("/ping")
        finally:
            srv.stop()

    def test_agent_presence_messaging_and_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["IO_AGENT_HOME"] = tmp
            fake_db = FakeFirestore()
            cfg = IOConfig(
                device_id="win11_dev",
                device_name="Workstation-Win11",
                file_share_enabled=False,
                sound_enabled=False,
                ntfy_enabled=False,
            )
            agent = IOAgent(config=cfg, firestore=fake_db)
            self.assertTrue(agent.publish_heartbeat())
            agent.sync_once()

            snap = agent.get_snapshot()
            self.assertTrue(snap["firebase_connected"])
            self.assertEqual(snap["online_count"], 1)
            self.assertEqual(snap["author"], "nelhorr")
            self.assertEqual(snap["version"], "1.0.4")
            self.assertEqual(snap["release_date"], "2026-12-19")
            self.assertEqual(snap["retention_days"], 30)
            self.assertEqual(agent.get_tray_state(), "online")

            # Simulate a peer Raspberry Pi Zero W coming online & sending a broadcast
            now = int(time.time())
            fake_db.set_document(
                "io_devices",
                "pi_zero_w",
                {
                    "device_id": "pi_zero_w",
                    "device_name": "LivingRoom-PiZeroW",
                    "os_name": "RPi Zero W",
                    "os_badge": "RPi",
                    "online": True,
                    "online_since_ts": now,
                    "online_since_str": "2026-12-18 11:45:00",
                    "last_seen_ts": now,
                    "last_seen_str": "2026-12-18 11:45:00",
                    "resources": {"cpu_percent": 18.0, "ram_percent": 42.0},
                },
            )
            fake_db.set_document(
                "io_messages",
                "msg_from_pi",
                {
                    "message_id": "msg_from_pi",
                    "from_device_id": "pi_zero_w",
                    "from_device_name": "LivingRoom-PiZeroW",
                    "to_device_id": "ALL",
                    "to_device_name": "ALL Devices",
                    "text": "Hello from Pi Zero W!",
                    "timestamp": now,
                    "time_str": "2026-12-18 11:45:01",
                },
            )

            agent.sync_once(force_devices=True)
            snap2 = agent.get_snapshot(consume_toasts=True)
            self.assertEqual(snap2["online_count"], 2)
            # Both new peer online + broadcast message should trigger alert state
            self.assertGreaterEqual(snap2["unread_count"], 2)
            self.assertEqual(agent.get_tray_state(), "alert")
            self.assertTrue(any("Hello from Pi Zero W!" in t["body"] for t in snap2["toasts"]))

            # Clearing unread restores calm green online color
            agent.clear_unread()
            self.assertEqual(agent.get_tray_state(), "online")

            # Simulate fast reboot of peer (newer online_since_ts while still within timeout)
            fake_db.set_document(
                "io_devices",
                "pi_zero_w",
                {
                    "device_id": "pi_zero_w",
                    "device_name": "LivingRoom-PiZeroW",
                    "os_name": "RPi Zero W",
                    "os_badge": "RPi",
                    "online": True,
                    "online_since_ts": now + 30,
                    "online_since_str": "2026-12-18 11:45:30",
                    "last_seen_ts": now + 30,
                    "last_seen_str": "2026-12-18 11:45:30",
                    "resources": {"cpu_percent": 12.0, "ram_percent": 39.0},
                },
            )
            agent.sync_once(force_devices=True)
            snap3 = agent.get_snapshot(consume_toasts=True)
            self.assertEqual(agent.get_tray_state(), "alert")
            self.assertTrue(any("LivingRoom-PiZeroW is Online" in t["title"] for t in snap3["toasts"]))
            agent.clear_unread()
            self.assertEqual(agent.get_tray_state(), "online")

            # Send a direct reply back to the Pi
            send_res = agent.send_message("Got it!", "pi_zero_w", "LivingRoom-PiZeroW")
            self.assertTrue(send_res["ok"])

            # Verify icon generation if Pillow is installed
            img = create_io_icon("alert", size=64, unread_dot=True)
            if img is not None:
                self.assertEqual(img.size, (64, 64))

    def test_auto_cleanup_and_clear_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["IO_AGENT_HOME"] = tmp
            fake_db = FakeFirestore()
            now = int(time.time())
            old_ts = now - (45 * 86400)  # 45 days old (expired for 30d retention)
            fresh_ts = now - 60

            fake_db.set_document("io_messages", "old_msg", {"message_id": "old_msg", "timestamp": old_ts, "text": "old"})
            fake_db.set_document("io_messages", "fresh_msg", {"message_id": "fresh_msg", "timestamp": fresh_ts, "text": "fresh"})
            fake_db.set_document("io_events", "old_evt", {"timestamp": old_ts, "detail": "old"})

            cfg = IOConfig(
                device_id="cleanup_dev",
                device_name="Cleanup-Node",
                file_share_enabled=False,
                sound_enabled=False,
                retention_days=30,
                ntfy_enabled=False,
            )
            agent = IOAgent(config=cfg, firestore=fake_db)
            stats = agent.cleanup_expired_data()
            self.assertEqual(stats["deleted"], 2)
            self.assertIsNone(fake_db.get_document("io_messages", "old_msg"))
            self.assertIsNotNone(fake_db.get_document("io_messages", "fresh_msg"))

            # Manual clear all messages
            res = agent.clear_all_messages()
            self.assertTrue(res["ok"])
            self.assertEqual(res["deleted"], 1)
            self.assertEqual(len(fake_db.list_documents("io_messages")), 0)

    def test_launcher_setup_does_not_import_tray(self) -> None:
        """Regression test: GTK/pystray must not be imported before --name is parsed."""
        import subprocess
        import sys

        repo_root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["IO_AGENT_HOME"] = tmp
            # Ensure io_launcher --name <X> --setup saves the exact name and never imports io_agent.tray
            code = (
                "import sys, runpy\n"
                "sys.argv = ['io_launcher.py', '--name', 'TestRPi4', '--setup']\n"
                "try:\n"
                "    runpy.run_path(sys.argv[0], run_name='__main__')\n"
                "except SystemExit as e:\n"
                "    assert e.code == 0, e.code\n"
                "assert 'io_agent.tray' not in sys.modules, 'io_agent.tray imported before --setup exit'\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", code],
                cwd=str(repo_root),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            cfg = IOConfig.load(Path(tmp) / "config.json")
            self.assertEqual(cfg.device_name, "TestRPi4")

    def test_launcher_crash_log_and_single_instance_guard(self) -> None:
        import io_launcher

        with tempfile.TemporaryDirectory() as tmp:
            old_home = os.environ.get("IO_AGENT_HOME")
            os.environ["IO_AGENT_HOME"] = tmp
            try:
                # 1. Crash log persists exception details
                try:
                    raise RuntimeError("boom-test-error")
                except RuntimeError as exc:
                    io_launcher._log_crash(exc)
                crash_text = (Path(tmp) / "crash.log").read_text(encoding="utf-8")
                self.assertIn("boom-test-error", crash_text)

                # 2. Single-instance guard detects live IPC server and raises ui_show.signal
                self.assertFalse(io_launcher._is_already_running(show_panel=False))
                srv = IPCServer(lambda path, body: {"device_id": "abc123"})
                srv.start()
                try:
                    self.assertTrue(io_launcher._is_already_running(show_panel=True))
                    sig = Path(tmp) / "ui_show.signal"
                    self.assertTrue(sig.exists())
                    self.assertTrue(sig.read_text(encoding="utf-8").startswith("devices:"))
                finally:
                    srv.stop()
            finally:
                if old_home is None:
                    os.environ.pop("IO_AGENT_HOME", None)
                else:
                    os.environ["IO_AGENT_HOME"] = old_home


    def test_ntfy_online_offline_and_dedup(self) -> None:
        self.assertEqual(
            format_ntfy_url("io-agent-nelhorr-20261219", "https://ntfy.sh/"),
            "https://ntfy.sh/io-agent-nelhorr-20261219",
        )
        self.assertEqual(format_ntfy_url(""), "")
        self.assertEqual(_ascii_header("pt35 • Online\n"), "pt35  Online")

        with tempfile.TemporaryDirectory() as tmp:
            old_home = os.environ.get("IO_AGENT_HOME")
            os.environ["IO_AGENT_HOME"] = tmp
            try:
                fake_db = FakeFirestore()
                sent_a: List[Dict[str, Any]] = []
                sent_b: List[Dict[str, Any]] = []

                def pub_a(**kwargs: Any) -> bool:
                    sent_a.append(kwargs)
                    return True

                def pub_b(**kwargs: Any) -> bool:
                    sent_b.append(kwargs)
                    return True

                # Agent A has lower device_id -> deterministic leader
                agent_a = IOAgent(
                    config=IOConfig(
                        device_id="aaa_leader",
                        device_name="MBP",
                        file_share_enabled=False,
                        sound_enabled=False,
                        ntfy_enabled=True,
                        ntfy_topic="io-agent-nelhorr-20261219",
                    ),
                    firestore=fake_db,
                    ntfy_publisher=pub_a,
                )
                agent_b = IOAgent(
                    config=IOConfig(
                        device_id="zzz_follower",
                        device_name="black",
                        file_share_enabled=False,
                        sound_enabled=False,
                        ntfy_enabled=True,
                        ntfy_topic="io-agent-nelhorr-20261219",
                    ),
                    firestore=fake_db,
                    ntfy_publisher=pub_b,
                )

                # Initial heartbeats -> each publishes its own online alert exactly once
                self.assertTrue(agent_a.publish_heartbeat())
                self.assertTrue(agent_b.publish_heartbeat())
                self.assertEqual(len(sent_a), 1)
                self.assertIn("MBP is Online", sent_a[0]["title"])
                self.assertEqual(len(sent_b), 1)
                self.assertIn("black is Online", sent_b[0]["title"])

                # Second heartbeat must NOT resend self online
                self.assertTrue(agent_a.publish_heartbeat())
                self.assertEqual(len(sent_a), 1)

                # Initial sync populates known devices without spamming
                agent_a.sync_once(force_devices=True)
                agent_b.sync_once(force_devices=True)
                self.assertEqual(len(sent_a), 1)
                self.assertEqual(len(sent_b), 1)

                # Simulate an older v1.0.3 peer (pt35) coming online (no self ntfy fields)
                now = int(time.time())
                fake_db.set_document(
                    "io_devices",
                    "pt35_id",
                    {
                        "device_id": "pt35_id",
                        "device_name": "pt35",
                        "os_name": "RPi 5 Model B 1.0",
                        "local_ip": "192.168.1.167",
                        "online": True,
                        "online_since_ts": now,
                        "online_since_str": "2026-12-19 23:15:00",
                        "last_seen_ts": now,
                        "last_seen_str": "2026-12-19 23:15:00",
                        "resources": {"uptime_str": "2h 23m"},
                    },
                )
                # Both A and B sync -> ONLY leader A should publish pt35 online
                agent_a.sync_once(force_devices=True)
                agent_b.sync_once(force_devices=True)
                self.assertEqual(len(sent_a), 2)
                self.assertIn("pt35 is Online", sent_a[1]["title"])
                self.assertEqual(len(sent_b), 1)

                # Simulate pt35 battery death (online still True in Firestore, last_seen > 150s ago)
                stale_ts = now - 200
                fake_db.set_document(
                    "io_devices",
                    "pt35_id",
                    {
                        "device_id": "pt35_id",
                        "device_name": "pt35",
                        "os_name": "RPi 5 Model B 1.0",
                        "local_ip": "192.168.1.167",
                        "online": True,
                        "online_since_ts": now - 8600,
                        "last_seen_ts": stale_ts,
                        "last_seen_str": "2026-12-19 22:29:49",
                        "resources": {"uptime_str": "2h 23m"},
                    },
                )
                agent_a.sync_once(force_devices=True)
                agent_b.sync_once(force_devices=True)
                self.assertEqual(len(sent_a), 3)
                self.assertIn("pt35 went Offline", sent_a[2]["title"])
                self.assertEqual(sent_a[2]["priority"], "high")
                self.assertIn("2h 23m", sent_a[2]["message"])
                self.assertEqual(len(sent_b), 1)
                # Verify Firestore was cleaned up to online=False (only standard fields) and event recorded
                pt35_doc = fake_db.get_document("io_devices", "pt35_id")
                self.assertIsNotNone(pt35_doc)
                self.assertFalse(pt35_doc["online"])
                self.assertNotIn("ntfy_notified_state", pt35_doc)
                mbp_doc = fake_db.get_document("io_devices", "aaa_leader")
                self.assertIsNotNone(mbp_doc)
                self.assertNotIn("ntfy_watcher", mbp_doc)
                self.assertTrue(
                    any(e.get("event_type") == "device_offline" and e.get("device_id") == "pt35_id"
                        for e in fake_db.list_documents("io_events"))
                )

                # Graceful shutdown of B -> B sends its own offline alert, A does NOT duplicate
                agent_b._mark_offline()
                self.assertEqual(len(sent_b), 2)
                self.assertIn("black went Offline", sent_b[1]["title"])
                agent_a.sync_once(force_devices=True)
                self.assertEqual(len(sent_a), 3)
            finally:
                if old_home is None:
                    os.environ.pop("IO_AGENT_HOME", None)
                else:
                    os.environ["IO_AGENT_HOME"] = old_home


if __name__ == "__main__":
    unittest.main()
