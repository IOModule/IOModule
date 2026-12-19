"""System tray / menu bar controller placing 'IO' near the clock.

Runs on the main thread (required by macOS Cocoa and recommended on Windows/Linux)
and coordinates with the separate Tkinter UI process over authenticated localhost
IPC so notifications and the IO dashboard open instantaneously with zero GUI
thread conflicts across all supported operating systems.
"""

from __future__ import annotations

import logging
import os
import platform
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from .agent import IOAgent, setup_logging
from .commands import open_local_folder
from .config import IOConfig, get_data_dir
from .icons import create_io_icon
from .version import APP_NAME

def _has_gui_display() -> bool:
    system = platform.system()
    if system in ("Windows", "Darwin"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _is_xembed_wm() -> bool:
    """Detect lightweight XEmbed-only Linux window managers (IceWM, Fluxbox, JWM, antiX)."""
    if platform.system() != "Linux":
        return False
    desktop = (
        os.environ.get("XDG_CURRENT_DESKTOP", "")
        + " "
        + os.environ.get("DESKTOP_SESSION", "")
    ).lower()
    if any(wm in desktop for wm in ("icewm", "fluxbox", "jwm", "antix", "openbox")):
        return True
    if os.path.exists(os.path.expanduser("~/.desktop-session/startup")):
        return True
    try:
        out = subprocess.check_output(["pgrep", "-x", "icewm"], stderr=subprocess.DEVNULL)
        if out.strip():
            return True
    except Exception:
        pass
    return False


def _patch_pystray_gtk() -> None:
    """Fix pystray GTK StatusIcon embedding on IceWM/antiX (blank icon + dbus finalize)."""
    try:
        import gi  # type: ignore

        gi.require_version("Gtk", "3.0")
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf  # type: ignore
        import pystray._gtk as pgtk_icon  # type: ignore
        import pystray._util.gtk as pgtk  # type: ignore

        if getattr(pgtk_icon.Icon, "_io_patched", False):
            return

        orig_init = pgtk_icon.Icon.__init__
        orig_finalize = pgtk.GtkIcon._finalize

        def _patched_init(self, *args, **kwargs):
            orig_init(self, *args, **kwargs)
            self._status_icon.set_visible(False)
            if self.icon:
                self._remove_fs_icon()
                self._update_fs_icon()
                pb = GdkPixbuf.Pixbuf.new_from_file(self._icon_path)
                self._status_icon.set_from_pixbuf(pb)

        @pgtk.mainloop
        def _patched_update_icon(self):
            self._remove_fs_icon()
            self._update_fs_icon()
            pb = GdkPixbuf.Pixbuf.new_from_file(self._icon_path)
            self._status_icon.set_from_pixbuf(pb)

        def _patched_finalize(self):
            try:
                orig_finalize(self)
            except Exception:
                self._remove_fs_icon()

        pgtk_icon.Icon.__init__ = _patched_init
        pgtk_icon.Icon._update_icon = _patched_update_icon
        pgtk.GtkIcon._finalize = _patched_finalize
        pgtk_icon.Icon._io_patched = True
    except Exception:
        pass


def _patch_pystray_appindicator() -> None:
    """Fix pystray AppIndicator icon rendering on strict SNI trays (wf-panel-pi, Cinnamon, Waybar).

    Stock pystray writes an extensionless temp file (/tmp/tmpXXXX) and leaves
    IconThemePath empty. Strict StatusNotifierItem hosts like Raspberry Pi OS
    wf-panel-pi resolve icons exclusively through Gtk.IconTheme using
    IconThemePath + <IconName>.png, which makes stock pystray icons invisible.
    """
    try:
        import pystray._appindicator as pai  # type: ignore
        import pystray._util.gtk as pgtk  # type: ignore

        if getattr(pai.Icon, "_io_patched", False):
            return

        icon_dir = get_data_dir() / "tray_icons"
        hicolor_dir = icon_dir / "hicolor"
        hicolor_apps = hicolor_dir / "64x64" / "apps"
        hicolor_apps.mkdir(parents=True, exist_ok=True)
        index_theme = hicolor_dir / "index.theme"
        if not index_theme.exists():
            index_theme.write_text(
                "[Icon Theme]\n"
                "Name=hicolor\n"
                "Comment=IO Agent Tray Icons\n"
                "Directories=64x64/apps\n\n"
                "[64x64/apps]\n"
                "Size=64\n"
                "Context=Applications\n"
                "Type=Scalable\n"
                "MinSize=16\n"
                "MaxSize=256\n",
                encoding="utf-8",
            )
        # Clean up stale icons from any previous crashed runs of older PIDs
        for folder in (icon_dir, hicolor_apps):
            for old_file in folder.glob("io-agent-*.png"):
                try:
                    old_file.unlink()
                except Exception:
                    pass

        orig_finalize = pai.Icon._finalize

        def _write_themed_icon(self) -> None:
            if not self.icon:
                return
            hicolor_apps.mkdir(parents=True, exist_ok=True)
            seq = getattr(self, "_io_icon_seq", 0) + 1
            self._io_icon_seq = seq
            name = f"io-agent-{os.getpid()}-{seq}"
            flat_path = icon_dir / f"{name}.png"
            themed_path = hicolor_apps / f"{name}.png"
            tmp_flat = icon_dir / f".{name}.tmp"
            tmp_themed = hicolor_apps / f".{name}.tmp"
            # Write both flat (IconThemePath/<name>.png) and hicolor themed
            # (IconThemePath/hicolor/64x64/apps/<name>.png) so Gtk.IconTheme.has_icon()
            # returns True on wf-panel-pi, Waybar, Cinnamon, XFCE, GNOME, and KDE.
            self.icon.save(str(tmp_themed), "PNG")
            os.replace(str(tmp_themed), str(themed_path))
            self.icon.save(str(tmp_flat), "PNG")
            os.replace(str(tmp_flat), str(flat_path))
            try:
                os.utime(str(hicolor_dir), None)
                os.utime(str(icon_dir), None)
            except Exception:
                pass

            history = getattr(self, "_io_icon_history", [])
            history.append((flat_path, themed_path))
            # Keep last 2 icon pairs briefly so async D-Bus tray hosts never race a deleted file
            while len(history) > 2:
                stale_flat, stale_themed = history.pop(0)
                for stale in (stale_flat, stale_themed):
                    try:
                        stale.unlink(missing_ok=True)
                    except Exception:
                        pass
            self._io_icon_history = history
            self._io_icon_dir = str(icon_dir)
            self._io_icon_name = name
            self._icon_path = str(themed_path)

        def _apply_indicator_icon(self) -> None:
            if not getattr(self, "_io_icon_name", None) and self.icon:
                _write_themed_icon(self)
            tdir = getattr(self, "_io_icon_dir", None)
            tname = getattr(self, "_io_icon_name", None)
            if tdir and tname:
                self._appindicator.set_icon_theme_path(tdir)
                if hasattr(self._appindicator, "set_icon_full"):
                    self._appindicator.set_icon_full(tname, self.title or APP_NAME)
                else:
                    self._appindicator.set_icon(tname)

        @pgtk.mainloop
        def _patched_show(self) -> None:
            _apply_indicator_icon(self)
            self._appindicator.set_menu(
                self._menu_handle or self._create_default_menu()
            )
            self._appindicator.set_title(self.title)
            self._appindicator.set_status(pai.AppIndicator.IndicatorStatus.ACTIVE)

        @pgtk.mainloop
        def _patched_update_icon(self) -> None:
            _write_themed_icon(self)
            _apply_indicator_icon(self)

        def _patched_remove_fs_icon(self) -> None:
            # Managed by _write_themed_icon rotation and _finalize
            return

        def _patched_finalize(self) -> None:
            for pair in getattr(self, "_io_icon_history", []):
                for p in pair:
                    try:
                        p.unlink(missing_ok=True)
                    except Exception:
                        pass
            self._io_icon_history = []
            try:
                orig_finalize(self)
            except Exception:
                pass

        pai.Icon._update_fs_icon = _write_themed_icon
        pai.Icon._remove_fs_icon = _patched_remove_fs_icon
        pai.Icon._show = _patched_show
        pai.Icon._update_icon = _patched_update_icon
        pai.Icon._finalize = _patched_finalize
        pai.Icon._io_patched = True
    except Exception:
        pass


pystray = None
_PYSTRAY_IMPORT_ERROR: Optional[str] = None
if _has_gui_display():
    if _is_xembed_wm() and not os.environ.get("PYSTRAY_BACKEND"):
        os.environ["PYSTRAY_BACKEND"] = "gtk"
    try:
        import pystray as _pystray  # type: ignore

        pystray = _pystray
        if getattr(pystray.Icon, "__module__", "") == "pystray._gtk":
            _patch_pystray_gtk()
        elif getattr(pystray.Icon, "__module__", "") == "pystray._appindicator":
            _patch_pystray_appindicator()
    except Exception as exc:
        _PYSTRAY_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"
        pystray = None

logger = logging.getLogger("io_agent.tray")


class IOTrayRunner:
    """Hosts the IOAgent daemon, color-changing 'IO' tray icon, and UI helper process."""

    def __init__(self, config: Optional[IOConfig] = None, headless: bool = False) -> None:
        self.config = config or IOConfig.load()
        self.headless = headless or (not _has_gui_display()) or (pystray is None)
        self.agent = IOAgent(
            config=self.config,
            on_state_change=self._on_agent_state_change,
            on_quit_requested=self.quit,
        )
        self._icon = None
        self._ui_proc: Optional[subprocess.Popen] = None
        self._ui_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._pulse_flag = False
        self._ui_signal_file = get_data_dir() / "ui_show.signal"

    def _spawn_ui_process(self, start_visible: bool = False, initial_tab: str = "devices") -> None:
        if self.headless or not self.agent.ipc_server:
            return
        with self._ui_lock:
            if self._ui_proc is not None and self._ui_proc.poll() is None:
                if start_visible:
                    self._signal_ui_show(initial_tab)
                return

            # Launch io_agent.ui as a sibling process using the same Python interpreter
            repo_root = str(Path(__file__).resolve().parent.parent)
            cmd = [
                sys.executable,
                "-m",
                "io_agent.ui",
                "--ipc-port",
                str(self.agent.ipc_server.port),
                "--ipc-token",
                self.agent.ipc_server.token,
                "--tab",
                initial_tab,
            ]
            if start_visible:
                cmd.append("--show")

            env = os.environ.copy()
            existing_py = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_py}" if existing_py else repo_root

            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                self._ui_proc = subprocess.Popen(
                    cmd,
                    env=env,
                    cwd=repo_root,
                    creationflags=creationflags,
                )
            except Exception as exc:
                logger.warning("Could not start IO UI process: %s", exc)

    def _signal_ui_show(self, tab: str = "devices") -> None:
        """Ask the running UI helper process to raise the panel near the clock."""
        try:
            self._ui_signal_file.write_text(f"{tab}:{time.time()}", encoding="utf-8")
        except Exception:
            pass

    def open_ui(self, tab: str = "devices") -> None:
        self.agent.clear_unread()
        if self._ui_proc is None or self._ui_proc.poll() is not None:
            self._spawn_ui_process(start_visible=True, initial_tab=tab)
        else:
            self._signal_ui_show(tab)

    def _update_tray_visuals(self) -> None:
        if self._icon is None:
            return
        state = self.agent.get_tray_state()
        snap = self.agent.get_snapshot(consume_toasts=False)
        unread = snap["unread_count"]
        online_count = snap["online_count"]

        icon_state = state
        if state == "alert":
            icon_state = "alert" if self._pulse_flag else "alert_alt"

        img = create_io_icon(state=icon_state, size=64, unread_dot=(unread > 0))
        suffix = f" ({unread} new)" if unread > 0 else f" ({online_count} online)"
        new_title = f"{APP_NAME} - {self.config.device_name}{suffix}"

        def _apply() -> None:
            if self._icon is None:
                return
            if img is not None:
                try:
                    self._icon.icon = img
                except Exception:
                    pass
            try:
                self._icon.title = new_title
            except Exception:
                pass

        if platform.system() == "Darwin":
            # AppKit NSStatusBarButton.setImage_ MUST run on the Cocoa main thread
            try:
                from PyObjCTools import AppHelper  # type: ignore

                AppHelper.callAfter(_apply)
                return
            except Exception:
                pass
        _apply()

    def _on_agent_state_change(self) -> None:
        self._update_tray_visuals()
        # Ensure UI helper is alive when a new toast arrives so popup appears near the clock
        if not self.headless and (self._ui_proc is None or self._ui_proc.poll() is not None):
            self._spawn_ui_process(start_visible=False)

    def _pulse_loop(self) -> None:
        """Gently alternate alert badge color while unread notifications exist."""
        while not self._stop_event.is_set():
            if self.agent.get_tray_state() == "alert":
                self._pulse_flag = not self._pulse_flag
                self._update_tray_visuals()
            self._stop_event.wait(1.0)

    def open_about(self) -> None:
        if self._ui_proc is None or self._ui_proc.poll() is not None:
            self._spawn_ui_process(start_visible=False, initial_tab="about")
        else:
            self._signal_ui_show("about")

    def _build_menu(self):
        assert pystray is not None

        def _online_label(_item) -> str:
            snap = self.agent.get_snapshot(consume_toasts=False)
            status = "Firebase OK" if snap["firebase_connected"] else "Connecting..."
            return f"IO • {snap['online_count']} Online ({status})"

        def _has_unread(_item) -> bool:
            return self.agent.unread_count > 0

        return pystray.Menu(
            pystray.MenuItem(
                "Open IO Panel",
                lambda _icon, _item: self.open_ui("devices"),
                default=True,
            ),
            pystray.MenuItem(
                "Broadcast Message...",
                lambda _icon, _item: self.open_ui("messages"),
            ),
            pystray.MenuItem(
                "Clear Alert Color",
                lambda _icon, _item: self.agent.clear_unread(),
                enabled=_has_unread,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(_online_label, None, enabled=False),
            pystray.MenuItem(
                "Open My Shared Folder",
                lambda _icon, _item: open_local_folder(self.config.file_share_dir),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "About IO",
                lambda _icon, _item: self.open_about(),
            ),
            pystray.MenuItem(
                "Quit IO",
                lambda _icon, _item: self.quit(),
            ),
        )

    def quit(self) -> None:
        self._stop_event.set()
        if self._ui_proc is not None and self._ui_proc.poll() is None:
            try:
                self._ui_proc.terminate()
            except Exception:
                pass
        self.agent.stop()
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass

    def run(self, open_panel_on_start: bool = False) -> None:
        setup_logging()
        self.agent.start()

        def _handle_sig(_signum, _frame) -> None:
            self.quit()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _handle_sig)
            except Exception:
                pass

        if self.headless:
            reason = (
                f" (pystray unavailable: {_PYSTRAY_IMPORT_ERROR})"
                if _PYSTRAY_IMPORT_ERROR
                else ""
            )
            logger.info(
                "IO Agent '%s' running in headless mode%s (File Share port %s).",
                self.config.device_name,
                reason,
                self.agent.active_file_share_port,
            )
            try:
                while not self._stop_event.is_set():
                    self._stop_event.wait(1.0)
            finally:
                self.agent.stop()
            return

        backend_mod = getattr(pystray.Icon, "__module__", "unknown")
        logger.info(
            "IO Agent '%s' starting GUI tray via %s (File Share port %s).",
            self.config.device_name,
            backend_mod,
            self.agent.active_file_share_port,
        )

        # Start the background UI helper process so toasts & panel open near the clock instantly
        self._spawn_ui_process(start_visible=open_panel_on_start, initial_tab="devices")

        threading.Thread(target=self._pulse_loop, name="IOTrayPulse", daemon=True).start()

        initial_img = create_io_icon("online", size=64, unread_dot=False)
        self._icon = pystray.Icon(
            name=APP_NAME,
            icon=initial_img,
            title=f"{APP_NAME} - {self.config.device_name}",
            menu=self._build_menu(),
        )
        # Blocks on main thread (required for macOS menu bar & Windows tray)
        self._icon.run()
