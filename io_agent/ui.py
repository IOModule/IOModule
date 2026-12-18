"""Sleek cross-platform Tkinter UI for IO Agent, anchored near the clock.

Features:
- Anchors automatically near the system clock (top-right on macOS, bottom-right
  on Windows 10/11, Linux Mint LMDE, and Raspberry Pi OS)
- Live list of all online (and saved) IO devices with Online Date & Time
- Left-click on any device name -> floating System Resource Popup right near
  the clicked name (CPU, RAM, Disk, Temp, IP, Uptime + quick File Share buttons)
- Right-click (or Ctrl+Click on macOS) on any device name -> quick actions menu:
  System Resources, Open File Sharing (Web & SMB), Direct Message, Broadcast to ALL
- Notification popups near the clock with inline Quick Reply box (individual or ALL)
- Dedicated Messages & Broadcast tab with reply box for any single device or ALL devices
"""

from __future__ import annotations

import argparse
import platform
import time
import tkinter as tk
import webbrowser
from tkinter import messagebox, simpledialog, ttk
from typing import Any, Dict, List, Optional

from .config import get_data_dir
from .ipc import IPCClient
from .metrics import format_duration
from .version import APP_AUTHOR, APP_NAME, APP_TITLE, GITHUB_URL, RELEASE_DATE, __version__

# Dark Slate + Emerald palette
BG_MAIN = "#0F172A"
BG_CARD = "#1E293B"
BG_CARD_HOVER = "#273549"
BG_INPUT = "#0B1220"
BORDER = "#334155"
TEXT_PRIMARY = "#F8FAFC"
TEXT_SECONDARY = "#94A3B8"
TEXT_MUTED = "#64748B"
ACCENT_GREEN = "#10B981"
ACCENT_AMBER = "#F59E0B"
ACCENT_RED = "#EF4444"
ACCENT_BLUE = "#38BDF8"


def _font_family() -> str:
    sys_name = platform.system()
    if sys_name == "Darwin":
        return "Helvetica Neue"
    if sys_name == "Windows":
        return "Segoe UI"
    return "DejaVu Sans"


def _macos_set_accessory_app() -> None:
    """Keep the background Tk helper out of the macOS Dock (accessory policy)."""
    if platform.system() != "Darwin":
        return
    try:
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory  # type: ignore

        NSApplication.sharedApplication().setActivationPolicy_(
            NSApplicationActivationPolicyAccessory
        )
    except Exception:
        pass


def _macos_activate_app() -> None:
    """Bring the Tk helper window to front and trigger Cocoa redraw on macOS."""
    if platform.system() != "Darwin":
        return
    try:
        from AppKit import NSApplication  # type: ignore

        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    except Exception:
        pass


def _macos_float_visible_windows() -> None:
    """Elevate visible macOS toast windows to NSFloatingWindowLevel above active apps."""
    if platform.system() != "Darwin":
        return
    try:
        from AppKit import NSApplication, NSFloatingWindowLevel  # type: ignore

        for win in NSApplication.sharedApplication().windows():
            if win.isVisible():
                win.setLevel_(NSFloatingWindowLevel)
                win.orderFrontRegardless()
    except Exception:
        pass


def _position_near_clock(win: tk.Toplevel | tk.Tk, width: int, height: int, offset_y: int = 0) -> None:
    """Position a window cleanly near the OS clock (top-right on Mac, bottom-right elsewhere)."""
    win.update_idletasks()
    sw = win.winfo_screenwidth()
    sh = win.winfo_screenheight()
    margin_x = 14
    x = max(8, sw - width - margin_x)
    if platform.system() == "Darwin":
        y = 36 + offset_y
    else:
        y = max(24, sh - height - 56 - offset_y)
    win.geometry(f"{width}x{height}+{x}+{y}")


class ResourcePopover(tk.Toplevel):
    """Floating compact system-resource popup placed right near the clicked device name."""

    def __init__(
        self,
        master: tk.Misc,
        device: Dict[str, Any],
        anchor_x: int,
        anchor_y: int,
        on_web_share,
        on_smb_share,
        on_message,
    ) -> None:
        super().__init__(master)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg=BORDER)

        font = _font_family()
        inner = tk.Frame(self, bg=BG_MAIN, padx=14, pady=12)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        dev_name = str(device.get("device_name") or "Device")
        is_online = bool(device.get("is_online"))
        res = device.get("resources") or {}

        # Header
        hdr = tk.Frame(inner, bg=BG_MAIN)
        hdr.pack(fill="x", pady=(0, 8))
        dot_color = ACCENT_GREEN if is_online else TEXT_MUTED
        tk.Label(hdr, text="●", fg=dot_color, bg=BG_MAIN, font=(font, 11, "bold")).pack(side="left")
        tk.Label(
            hdr,
            text=f" {dev_name}",
            fg=TEXT_PRIMARY,
            bg=BG_MAIN,
            font=(font, 11, "bold"),
        ).pack(side="left")
        close_btn = tk.Label(
            hdr, text="✕", fg=TEXT_SECONDARY, bg=BG_MAIN, font=(font, 10, "bold"), cursor="hand2"
        )
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", lambda _e: self.destroy())

        # Meta lines
        meta_lines = [
            f"OS: {device.get('os_name', 'Unknown')} ({device.get('arch', '')})",
            f"IP: {device.get('local_ip', 'N/A')}  •  Share Port: {device.get('file_share_port', '-')}",
            f"Online Since: {device.get('online_since_str', 'N/A')}",
            f"System Uptime: {res.get('uptime_str', 'N/A')}",
        ]
        for line in meta_lines:
            tk.Label(
                inner,
                text=line,
                fg=TEXT_SECONDARY,
                bg=BG_MAIN,
                font=(font, 8),
                anchor="w",
            ).pack(fill="x")

        tk.Frame(inner, bg=BORDER, height=1).pack(fill="x", pady=8)

        # Resource bars
        cpu_pct = float(res.get("cpu_percent") or 0.0)
        ram_pct = float(res.get("ram_percent") or 0.0)
        ram_used = float(res.get("ram_used_gb") or 0.0)
        ram_tot = float(res.get("ram_total_gb") or 0.0)
        disk_pct = float(res.get("disk_percent") or 0.0)
        disk_used = float(res.get("disk_used_gb") or 0.0)
        disk_tot = float(res.get("disk_total_gb") or 0.0)
        temp_c = float(res.get("cpu_temp_c") if res.get("cpu_temp_c") is not None else -1.0)

        self._add_bar(inner, font, f"CPU ({res.get('cpu_cores', '?')} cores)", f"{cpu_pct:.1f}%", cpu_pct)
        self._add_bar(inner, font, "RAM", f"{ram_used:.2f}/{ram_tot:.2f} GB ({ram_pct:.0f}%)", ram_pct)
        self._add_bar(inner, font, "Disk", f"{disk_used:.1f}/{disk_tot:.1f} GB ({disk_pct:.0f}%)", disk_pct)

        extras = []
        if temp_c >= 0:
            extras.append(f"Temp: {temp_c:.1f}°C")
        if res.get("load_avg"):
            extras.append(f"Load: {res['load_avg']}")
        if extras:
            tk.Label(
                inner,
                text="  •  ".join(extras),
                fg=ACCENT_AMBER if temp_c >= 70 else TEXT_SECONDARY,
                bg=BG_MAIN,
                font=(font, 8),
                anchor="w",
            ).pack(fill="x", pady=(4, 0))

        # Action buttons
        btn_row = tk.Frame(inner, bg=BG_MAIN)
        btn_row.pack(fill="x", pady=(10, 0))

        self._mini_btn(
            btn_row,
            "📁 Web Share",
            ACCENT_GREEN,
            "#042F2E",
            lambda: (on_web_share(device), self.destroy()),
        ).pack(side="left", padx=(0, 6))
        self._mini_btn(
            btn_row,
            "🗂 SMB",
            BG_CARD,
            TEXT_PRIMARY,
            lambda: (on_smb_share(device), self.destroy()),
        ).pack(side="left", padx=(0, 6))
        self._mini_btn(
            btn_row,
            "💬 Message",
            ACCENT_BLUE,
            "#082F49",
            lambda: (on_message(device), self.destroy()),
        ).pack(side="left")

        # Smart placement near the clicked device name (stay within screen bounds)
        self.update_idletasks()
        pw = max(310, self.winfo_reqwidth())
        ph = self.winfo_reqheight()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()

        # Prefer opening to the left of the panel if near right screen edge
        x = anchor_x - pw - 12 if (anchor_x + pw + 20 > sw) else anchor_x + 12
        x = max(10, min(x, sw - pw - 10))
        y = max(28, min(anchor_y - 20, sh - ph - 48))
        self.geometry(f"{pw}x{ph}+{x}+{y}")

        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<FocusOut>", lambda _e: self.after(150, self._close_if_unfocused))
        self.focus_force()

    def _close_if_unfocused(self) -> None:
        try:
            focused = self.focus_get()
            if focused is None or focused.winfo_toplevel() != self:
                self.destroy()
        except Exception:
            pass

    def _add_bar(self, parent: tk.Widget, font: str, label: str, val_text: str, pct: float) -> None:
        row = tk.Frame(parent, bg=BG_MAIN)
        row.pack(fill="x", pady=(4, 2))
        tk.Label(row, text=label, fg=TEXT_PRIMARY, bg=BG_MAIN, font=(font, 8, "bold")).pack(side="left")
        tk.Label(row, text=val_text, fg=TEXT_SECONDARY, bg=BG_MAIN, font=(font, 8)).pack(side="right")

        track = tk.Canvas(parent, height=7, bg=BG_CARD, highlightthickness=0)
        track.pack(fill="x", pady=(0, 3))
        fill_color = ACCENT_RED if pct >= 85 else (ACCENT_AMBER if pct >= 65 else ACCENT_GREEN)
        track.update_idletasks()
        w = max(260, track.winfo_width())
        fill_w = max(2, int(w * max(0.0, min(100.0, pct)) / 100.0))
        track.create_rectangle(0, 0, fill_w, 7, fill=fill_color, width=0)

    def _mini_btn(self, parent, text, bg, fg, cmd) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg=fg,
            activebackground=bg,
            activeforeground=fg,
            relief="flat",
            bd=0,
            padx=8,
            pady=4,
            font=(_font_family(), 8, "bold"),
            cursor="hand2",
        )


class NotificationToast(tk.Toplevel):
    """Floating notification popup near the clock with inline Quick Reply box."""

    def __init__(
        self,
        master: tk.Misc,
        toast: Dict[str, Any],
        slot_index: int,
        on_reply,
        on_open_panel,
        on_close,
    ) -> None:
        super().__init__(master)
        self.toast = toast
        self.on_reply = on_reply
        self.on_close = on_close
        self._typing = False
        self._closed = False

        self.overrideredirect(True)
        self.attributes("-topmost", True)
        accent = ACCENT_RED if toast.get("kind") == "command" else (
            ACCENT_AMBER if toast.get("is_broadcast") else ACCENT_GREEN
        )
        self.configure(bg=accent)

        font = _font_family()
        card = tk.Frame(self, bg=BG_MAIN, padx=12, pady=10)
        card.pack(fill="both", expand=True, padx=(4, 1), pady=1)

        # Header
        hdr = tk.Frame(card, bg=BG_MAIN)
        hdr.pack(fill="x")
        tk.Label(
            hdr, text="IO", bg=accent, fg="#042F2E" if accent != ACCENT_RED else "#FFFFFF",
            font=(font, 8, "bold"), padx=5, pady=1,
        ).pack(side="left", padx=(0, 6))
        tk.Label(
            hdr,
            text=str(toast.get("title") or "IO Notification"),
            fg=TEXT_PRIMARY,
            bg=BG_MAIN,
            font=(font, 9, "bold"),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        close_lbl = tk.Label(
            hdr, text="✕", fg=TEXT_SECONDARY, bg=BG_MAIN, font=(font, 9, "bold"), cursor="hand2"
        )
        close_lbl.pack(side="right")
        close_lbl.bind("<Button-1>", lambda _e: self.dismiss())

        # Body
        body_lbl = tk.Label(
            card,
            text=str(toast.get("body") or ""),
            fg=TEXT_SECONDARY,
            bg=BG_MAIN,
            font=(font, 9),
            wraplength=310,
            justify="left",
            anchor="w",
        )
        body_lbl.pack(fill="x", pady=(6, 4))
        body_lbl.bind("<Button-1>", lambda _e: (on_open_panel(), self.dismiss()))

        tk.Label(
            card,
            text=str(toast.get("time_str") or ""),
            fg=TEXT_MUTED,
            bg=BG_MAIN,
            font=(font, 7),
            anchor="w",
        ).pack(fill="x")

        # Quick Reply Box (Individual or ALL Devices)
        if toast.get("can_reply", True):
            self._reply_mode = tk.StringVar(
                value="ALL" if toast.get("is_broadcast") else "DIRECT"
            )
            mode_row = tk.Frame(card, bg=BG_MAIN)
            mode_row.pack(fill="x", pady=(6, 2))
            sender_short = str(toast.get("from_device_name") or "Sender")[:16]
            tk.Radiobutton(
                mode_row,
                text=f"Reply {sender_short}",
                variable=self._reply_mode,
                value="DIRECT",
                bg=BG_MAIN,
                fg=TEXT_SECONDARY,
                selectcolor=BG_CARD,
                activebackground=BG_MAIN,
                activeforeground=TEXT_PRIMARY,
                font=(font, 8),
            ).pack(side="left", padx=(0, 8))
            tk.Radiobutton(
                mode_row,
                text="Reply ALL",
                variable=self._reply_mode,
                value="ALL",
                bg=BG_MAIN,
                fg=TEXT_SECONDARY,
                selectcolor=BG_CARD,
                activebackground=BG_MAIN,
                activeforeground=TEXT_PRIMARY,
                font=(font, 8),
            ).pack(side="left")

            reply_row = tk.Frame(card, bg=BG_MAIN)
            reply_row.pack(fill="x", pady=(2, 0))
            self.entry = tk.Entry(
                reply_row,
                bg=BG_INPUT,
                fg=TEXT_PRIMARY,
                insertbackground=TEXT_PRIMARY,
                insertwidth=2,
                relief="flat",
                bd=0,
                highlightthickness=1,
                highlightbackground=BORDER,
                highlightcolor=ACCENT_GREEN,
                font=(font, 10),
            )
            self.entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 6))
            self.entry.bind("<Button-1>", lambda _e: (_macos_activate_app(), setattr(self, "_typing", True), self.entry.focus_force()))
            self.entry.bind("<FocusIn>", lambda _e: setattr(self, "_typing", True))
            self.entry.bind("<Return>", lambda _e: self._send_reply())

            tk.Button(
                reply_row,
                text="Send",
                command=self._send_reply,
                bg=ACCENT_GREEN,
                fg="#042F2E",
                relief="flat",
                padx=10,
                pady=3,
                font=(font, 8, "bold"),
                cursor="hand2",
            ).pack(side="right")

        self.update_idletasks()
        w = 350
        h = self.winfo_reqheight()
        _position_near_clock(self, w, h, offset_y=slot_index * (h + 10))
        if platform.system() == "Darwin":
            self.update()
            _macos_float_visible_windows()
        self.after(12000, self._auto_dismiss)

    def _send_reply(self) -> None:
        text = self.entry.get().strip()
        if not text:
            return
        if self._reply_mode.get() == "ALL":
            to_id = "ALL"
            to_name = "ALL Devices"
        else:
            to_id = str(self.toast.get("from_device_id") or "ALL")
            to_name = str(self.toast.get("from_device_name") or "ALL Devices")
        self.on_reply(text, to_id, to_name)
        self.dismiss()

    def _auto_dismiss(self) -> None:
        if self._closed:
            return
        if self._typing:
            # User is typing a reply — wait longer
            self.after(15000, self._auto_dismiss)
            return
        self.dismiss()

    def dismiss(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.destroy()
        except Exception:
            pass
        self.on_close(self)


class AboutDialog(tk.Toplevel):
    """Sleek dark-themed About IO dialog attributing work to nelhorr with version & date."""

    def __init__(self, master: tk.Misc, snapshot: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(master)
        snap = snapshot or {}
        author = str(snap.get("author") or APP_AUTHOR)
        version = str(snap.get("version") or __version__)
        rel_date = str(snap.get("release_date") or RELEASE_DATE)
        title = str(snap.get("app_title") or APP_TITLE)
        repo_url = str(snap.get("github_url") or GITHUB_URL)

        self.title(f"About {APP_NAME}")
        self.configure(bg=BG_MAIN)
        self.resizable(False, False)
        self.attributes("-topmost", True)

        f = _font_family()
        wrap = tk.Frame(self, bg=BG_MAIN, padx=20, pady=18)
        wrap.pack(fill="both", expand=True)

        # Header badge + title
        hdr = tk.Frame(wrap, bg=BG_MAIN)
        hdr.pack(fill="x", pady=(0, 12))
        tk.Label(
            hdr,
            text=APP_NAME,
            bg=ACCENT_GREEN,
            fg="#042F2E",
            font=(f, 15, "bold"),
            padx=12,
            pady=4,
        ).pack(side="left", padx=(0, 12))

        tcol = tk.Frame(hdr, bg=BG_MAIN)
        tcol.pack(side="left", fill="x", expand=True)
        tk.Label(
            tcol,
            text=title,
            fg=TEXT_PRIMARY,
            bg=BG_MAIN,
            font=(f, 12, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            tcol,
            text=f"Version {version}  •  {rel_date}",
            fg=ACCENT_BLUE,
            bg=BG_MAIN,
            font=(f, 9),
            anchor="w",
        ).pack(fill="x")

        # Details card
        card = tk.Frame(wrap, bg=BG_CARD, padx=14, pady=12, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="x", pady=(0, 12))

        rows = [
            ("Author", author),
            ("Version", f"v{version}"),
            ("Release Date", rel_date),
            ("Platforms", "Windows 10/11 • macOS Intel/ARM • RPi Zero W/2W/4/5 • Mint LMDE"),
        ]
        for label, value in rows:
            r = tk.Frame(card, bg=BG_CARD)
            r.pack(fill="x", pady=2)
            tk.Label(
                r,
                text=f"{label}:",
                fg=TEXT_SECONDARY,
                bg=BG_CARD,
                font=(f, 9, "bold"),
                width=12,
                anchor="w",
            ).pack(side="left")
            tk.Label(
                r,
                text=value,
                fg=TEXT_PRIMARY,
                bg=BG_CARD,
                font=(f, 9),
                anchor="w",
                wraplength=230,
                justify="left",
            ).pack(side="left", fill="x", expand=True)

        # Clickable GitHub link
        link = tk.Label(
            wrap,
            text=repo_url,
            fg=ACCENT_BLUE,
            bg=BG_MAIN,
            font=(f, 9, "underline"),
            cursor="hand2",
        )
        link.pack(pady=(0, 12))
        link.bind("<Button-1>", lambda _e: webbrowser.open(repo_url))

        tk.Button(
            wrap,
            text="Close",
            command=self.destroy,
            bg=ACCENT_GREEN,
            fg="#042F2E",
            relief="flat",
            padx=18,
            pady=5,
            font=(f, 9, "bold"),
            cursor="hand2",
        ).pack()

        self.update_idletasks()
        w = max(370, self.winfo_reqwidth())
        h = self.winfo_reqheight()
        _position_near_clock(self, w, h, offset_y=20)
        self.bind("<Escape>", lambda _e: self.destroy())
        self.focus_force()


class IOAppUI:
    """Main IO Agent dashboard window + notification toast manager."""

    def __init__(
        self,
        ipc: IPCClient,
        start_visible: bool = False,
        initial_tab: str = "devices",
    ) -> None:
        self.ipc = ipc
        self.font = _font_family()
        self._signal_file = get_data_dir() / "ui_show.signal"
        try:
            self._last_signal_mtime = (
                self._signal_file.stat().st_mtime if self._signal_file.exists() else 0.0
            )
        except Exception:
            self._last_signal_mtime = 0.0
        self._active_popover: Optional[ResourcePopover] = None
        self._active_about: Optional[AboutDialog] = None
        self._active_toasts: List[NotificationToast] = []
        self._snapshot: Dict[str, Any] = {}
        self._ipc_failures = 0
        self._show_offline = False
        self._current_tab = initial_tab
        self._target_map: Dict[str, tuple] = {}

        self.root = tk.Tk()
        _macos_set_accessory_app()
        # Withdraw immediately BEFORE building widgets/geometry so macOS Tk 9 Aqua
        # never flashes or leaves a blank ghost window on startup.
        if (not start_visible) or initial_tab == "about":
            self.root.withdraw()

        self.root.title("IO — Multi-Platform Agent")
        self.root.configure(bg=BG_MAIN)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_panel)

        self._build_ui()

        if initial_tab == "about":
            self.root.after(100, self.show_about)
        elif start_visible:
            self.show_panel(initial_tab)

        self._poll_ipc()

    def _build_ui(self) -> None:
        f = self.font

        # Top header bar
        header = tk.Frame(self.root, bg=BG_CARD, padx=14, pady=10)
        header.pack(fill="x")

        self.badge_lbl = tk.Label(
            header,
            text="IO",
            bg=ACCENT_GREEN,
            fg="#042F2E",
            font=(f, 11, "bold"),
            padx=8,
            pady=2,
        )
        self.badge_lbl.pack(side="left", padx=(0, 10))

        title_col = tk.Frame(header, bg=BG_CARD)
        title_col.pack(side="left", fill="x", expand=True)
        self.device_title_lbl = tk.Label(
            title_col,
            text="IO Agent",
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            font=(f, 11, "bold"),
            anchor="w",
        )
        self.device_title_lbl.pack(fill="x")
        self.status_lbl = tk.Label(
            title_col,
            text="Connecting to Firebase...",
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
            font=(f, 8),
            anchor="w",
        )
        self.status_lbl.pack(fill="x")

        # Header quick icon buttons
        self.sound_btn = tk.Button(
            header,
            text="🔊",
            command=self._toggle_sound,
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=6,
            pady=2,
            cursor="hand2",
        )
        self.sound_btn.pack(side="right", padx=(4, 0))

        tk.Button(
            header,
            text="↻",
            command=self._force_refresh,
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=6,
            pady=2,
            cursor="hand2",
        ).pack(side="right", padx=(4, 0))

        tk.Button(
            header,
            text="✎",
            command=self._rename_self,
            bg=BG_MAIN,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=6,
            pady=2,
            cursor="hand2",
        ).pack(side="right", padx=(4, 0))

        tk.Button(
            header,
            text="ℹ",
            command=self.show_about,
            bg=BG_MAIN,
            fg=ACCENT_BLUE,
            relief="flat",
            padx=7,
            pady=2,
            cursor="hand2",
        ).pack(side="right", padx=(4, 0))

        # Tab bar
        tabs = tk.Frame(self.root, bg=BG_MAIN, padx=12, pady=8)
        tabs.pack(fill="x")

        self.tab_devices_btn = tk.Button(
            tabs,
            text="Devices (0)",
            command=lambda: self._switch_tab("devices"),
            bg=ACCENT_GREEN,
            fg="#042F2E",
            relief="flat",
            padx=12,
            pady=5,
            font=(f, 9, "bold"),
            cursor="hand2",
        )
        self.tab_devices_btn.pack(side="left", padx=(0, 6))

        self.tab_messages_btn = tk.Button(
            tabs,
            text="Messages & Broadcast",
            command=lambda: self._switch_tab("messages"),
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=5,
            font=(f, 9, "bold"),
            cursor="hand2",
        )
        self.tab_messages_btn.pack(side="left")

        tk.Button(
            tabs,
            text="📁 Shared",
            command=self._open_my_share,
            bg=BG_CARD,
            fg=ACCENT_BLUE,
            relief="flat",
            padx=8,
            pady=5,
            font=(f, 8, "bold"),
            cursor="hand2",
        ).pack(side="right")

        # Main content container
        self.content_wrap = tk.Frame(self.root, bg=BG_MAIN)
        self.content_wrap.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        self._build_devices_tab()
        self._build_messages_tab()
        self._switch_tab(self._current_tab)

    def _build_devices_tab(self) -> None:
        f = self.font
        self.devices_frame = tk.Frame(self.content_wrap, bg=BG_MAIN)

        # Toolbar
        bar = tk.Frame(self.devices_frame, bg=BG_MAIN)
        bar.pack(fill="x", pady=(0, 8))

        self.filter_btn = tk.Button(
            bar,
            text="Showing: Online Only",
            command=self._toggle_offline_filter,
            bg=BG_CARD,
            fg=TEXT_SECONDARY,
            relief="flat",
            padx=8,
            pady=3,
            font=(f, 8),
            cursor="hand2",
        )
        self.filter_btn.pack(side="left")

        tk.Button(
            bar,
            text="📢 Broadcast to ALL",
            command=self._open_broadcast_compose,
            bg=ACCENT_AMBER,
            fg="#0F172A",
            relief="flat",
            padx=10,
            pady=3,
            font=(f, 8, "bold"),
            cursor="hand2",
        ).pack(side="right")

        tk.Label(
            self.devices_frame,
            text="Left-click a device for System Resources  •  Right-click for Actions",
            fg=TEXT_MUTED,
            bg=BG_MAIN,
            font=(f, 8),
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        # Scrollable list of devices
        canvas_wrap = tk.Frame(self.devices_frame, bg=BG_MAIN)
        canvas_wrap.pack(fill="both", expand=True)

        self.dev_canvas = tk.Canvas(
            canvas_wrap, bg=BG_MAIN, highlightthickness=0, bd=0
        )
        scrollbar = ttk.Scrollbar(canvas_wrap, orient="vertical", command=self.dev_canvas.yview)
        self.dev_list_inner = tk.Frame(self.dev_canvas, bg=BG_MAIN)
        self.dev_list_inner.bind(
            "<Configure>",
            lambda _e: self.dev_canvas.configure(scrollregion=self.dev_canvas.bbox("all")),
        )
        self._dev_window_id = self.dev_canvas.create_window(
            (0, 0), window=self.dev_list_inner, anchor="nw"
        )
        self.dev_canvas.bind(
            "<Configure>",
            lambda e: self.dev_canvas.itemconfigure(self._dev_window_id, width=e.width),
        )
        self.dev_canvas.configure(yscrollcommand=scrollbar.set)
        self.dev_canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

    def _build_messages_tab(self) -> None:
        f = self.font
        self.messages_frame = tk.Frame(self.content_wrap, bg=BG_MAIN)

        # Messages top toolbar (auto-cleanup badge + manual Clear button)
        mbar = tk.Frame(self.messages_frame, bg=BG_MAIN)
        mbar.pack(fill="x", pady=(0, 6))
        self.retention_lbl = tk.Label(
            mbar,
            text="Auto-cleanup: 30 days",
            fg=TEXT_MUTED,
            bg=BG_MAIN,
            font=(f, 8),
            anchor="w",
        )
        self.retention_lbl.pack(side="left")

        tk.Button(
            mbar,
            text="🗑 Clear Messages",
            command=self._clear_all_messages,
            bg=BG_CARD,
            fg=ACCENT_RED,
            relief="flat",
            padx=8,
            pady=2,
            font=(f, 8, "bold"),
            cursor="hand2",
        ).pack(side="right")

        # Reply / Send composer — packed FIRST at bottom so tk.Text never squishes it
        comp = tk.Frame(self.messages_frame, bg=BG_CARD, padx=10, pady=10)
        comp.pack(side="bottom", fill="x", pady=(8, 0))

        to_row = tk.Frame(comp, bg=BG_CARD)
        to_row.pack(fill="x", pady=(0, 8))
        tk.Label(
            to_row, text="Send / Reply to:", fg=TEXT_SECONDARY, bg=BG_CARD, font=(f, 9, "bold")
        ).pack(side="left", padx=(0, 6))

        self.target_var = tk.StringVar(value="📢 ALL Devices (Broadcast)")
        self.target_combo = ttk.Combobox(
            to_row,
            textvariable=self.target_var,
            state="readonly",
            font=(f, 9),
        )
        self.target_combo.pack(side="left", fill="x", expand=True)

        input_row = tk.Frame(comp, bg=BG_CARD)
        input_row.pack(fill="x")
        self.msg_entry = tk.Entry(
            input_row,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            insertwidth=2,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT_GREEN,
            font=(f, 11),
        )
        self.msg_entry.pack(side="left", fill="x", expand=True, ipady=8, padx=(0, 8))
        self.msg_entry.bind("<Return>", lambda _e: self._send_composed_message())

        tk.Button(
            input_row,
            text="Send",
            command=self._send_composed_message,
            bg=ACCENT_GREEN,
            fg="#042F2E",
            relief="flat",
            padx=14,
            pady=7,
            font=(f, 9, "bold"),
            cursor="hand2",
        ).pack(side="right")

        # Messages feed (explicit small base height so it expands cleanly above composer)
        self.msg_text = tk.Text(
            self.messages_frame,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            font=(f, 9),
            relief="flat",
            wrap="word",
            state="disabled",
            height=10,
            padx=10,
            pady=8,
        )
        self.msg_text.pack(side="top", fill="both", expand=True)
        self.msg_text.tag_configure("meta", foreground=ACCENT_BLUE, font=(f, 8, "bold"))
        self.msg_text.tag_configure("bc_meta", foreground=ACCENT_AMBER, font=(f, 8, "bold"))
        self.msg_text.tag_configure("self_meta", foreground=ACCENT_GREEN, font=(f, 8, "bold"))
        self.msg_text.tag_configure("body", foreground=TEXT_PRIMARY, font=(f, 9))
        self.msg_text.tag_configure("time", foreground=TEXT_MUTED, font=(f, 7))

    def _switch_tab(self, tab: str) -> None:
        self._current_tab = tab
        if tab == "messages":
            self.devices_frame.pack_forget()
            self.messages_frame.pack(fill="both", expand=True)
            self.tab_messages_btn.configure(bg=ACCENT_GREEN, fg="#042F2E")
            self.tab_devices_btn.configure(bg=BG_CARD, fg=TEXT_PRIMARY)
            self.msg_entry.focus_set()
        else:
            self.messages_frame.pack_forget()
            self.devices_frame.pack(fill="both", expand=True)
            self.tab_devices_btn.configure(bg=ACCENT_GREEN, fg="#042F2E")
            self.tab_messages_btn.configure(bg=BG_CARD, fg=TEXT_PRIMARY)

    def show_panel(self, tab: Optional[str] = None) -> None:
        if tab:
            self._switch_tab(tab)
        _position_near_clock(self.root, 430, 580)
        self.root.deiconify()
        _macos_activate_app()
        self.root.lift()
        self.root.attributes("-topmost", True)
        if platform.system() == "Darwin":
            # Force macOS Tk 9 Aqua layer-backed view redraw after deiconify
            self.root.update_idletasks()
            _position_near_clock(self.root, 431, 580)
            self.root.update()
            _position_near_clock(self.root, 430, 580)
            self.root.update_idletasks()
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()
        try:
            self.ipc.post("/clear_unread")
        except Exception:
            pass

    def hide_panel(self) -> None:
        self._dismiss_popover()
        self.root.withdraw()

    def show_about(self) -> None:
        if self._active_about is not None:
            try:
                if self._active_about.winfo_exists():
                    self._active_about.lift()
                    self._active_about.focus_force()
                    return
            except Exception:
                pass
        self._active_about = AboutDialog(self.root, snapshot=self._snapshot)

    def _dismiss_popover(self) -> None:
        if self._active_popover is not None:
            try:
                self._active_popover.destroy()
            except Exception:
                pass
            self._active_popover = None

    def _toggle_offline_filter(self) -> None:
        self._show_offline = not self._show_offline
        self.filter_btn.configure(
            text="Showing: All Devices" if self._show_offline else "Showing: Online Only"
        )
        self._render_devices()

    def _toggle_sound(self) -> None:
        try:
            res = self.ipc.post("/toggle_sound")
            enabled = bool(res.get("sound_enabled", True))
            self.sound_btn.configure(text="🔊" if enabled else "🔇")
        except Exception:
            pass

    def _force_refresh(self) -> None:
        try:
            self.ipc.post("/refresh")
        except Exception:
            pass

    def _clear_all_messages(self) -> None:
        confirmed = messagebox.askyesno(
            "Clear All Messages",
            "Delete all stored messages from Firebase for all devices?",
            icon="warning",
            parent=self.root,
        )
        if not confirmed:
            return
        try:
            res = self.ipc.post("/clear_messages")
            if not res.get("ok"):
                messagebox.showerror("Clear Failed", str(res.get("error") or "Error"), parent=self.root)
        except Exception as exc:
            messagebox.showerror("Clear Error", str(exc), parent=self.root)

    def _open_my_share(self) -> None:
        try:
            self.ipc.post("/open_local_share")
        except Exception:
            pass

    def _rename_self(self) -> None:
        current = str(self._snapshot.get("device_name") or "")
        new_name = simpledialog.askstring(
            "Rename IO Device",
            "Enter a new Device Name for this machine:",
            initialvalue=current,
            parent=self.root,
        )
        if new_name and new_name.strip():
            try:
                self.ipc.post("/rename_device", {"device_name": new_name.strip()})
            except Exception as exc:
                messagebox.showerror("Rename Failed", str(exc), parent=self.root)

    def _open_broadcast_compose(self) -> None:
        self.target_var.set("📢 ALL Devices (Broadcast)")
        self._switch_tab("messages")

    def _open_direct_compose(self, device: Dict[str, Any]) -> None:
        dev_id = str(device.get("device_id") or "")
        for label, (tid, _tname) in self._target_map.items():
            if tid == dev_id:
                self.target_var.set(label)
                break
        self._switch_tab("messages")

    def _open_web_share(self, device: Dict[str, Any]) -> None:
        try:
            res = self.ipc.post(
                "/open_web_share",
                {
                    "ip": device.get("local_ip", ""),
                    "port": device.get("file_share_port", 8787),
                },
            )
            if not res.get("ok"):
                messagebox.showwarning("File Share", str(res.get("message") or "Could not open"), parent=self.root)
        except Exception as exc:
            messagebox.showerror("File Share Error", str(exc), parent=self.root)

    def _open_smb_share(self, device: Dict[str, Any]) -> None:
        try:
            res = self.ipc.post(
                "/open_smb_share",
                {
                    "ip": device.get("local_ip", ""),
                    "share_name": device.get("smb_share_name", ""),
                },
            )
            if not res.get("ok"):
                messagebox.showwarning("SMB Share", str(res.get("message") or "Could not open"), parent=self.root)
        except Exception as exc:
            messagebox.showerror("SMB Share Error", str(exc), parent=self.root)

    def _send_message(self, text: str, to_device_id: str, to_device_name: str) -> None:
        try:
            res = self.ipc.post(
                "/send_message",
                {
                    "text": text,
                    "to_device_id": to_device_id,
                    "to_device_name": to_device_name,
                },
            )
            if not res.get("ok"):
                messagebox.showerror("Send Failed", str(res.get("error") or "Error"), parent=self.root)
        except Exception as exc:
            messagebox.showerror("Send Error", str(exc), parent=self.root)

    def _send_composed_message(self) -> None:
        text = self.msg_entry.get().strip()
        if not text:
            return
        label = self.target_var.get()
        to_id, to_name = self._target_map.get(label, ("ALL", "ALL Devices"))
        self._send_message(text, to_id, to_name)
        self.msg_entry.delete(0, "end")

    def _show_resource_popover(self, device: Dict[str, Any], event: tk.Event) -> None:
        self._dismiss_popover()
        self._active_popover = ResourcePopover(
            self.root,
            device=device,
            anchor_x=event.x_root,
            anchor_y=event.y_root,
            on_web_share=self._open_web_share,
            on_smb_share=self._open_smb_share,
            on_message=self._open_direct_compose,
        )

    def _show_device_context_menu(self, device: Dict[str, Any], event: tk.Event) -> None:
        dev_id = str(device.get("device_id") or "")
        dev_name = str(device.get("device_name") or dev_id)

        menu = tk.Menu(
            self.root,
            tearoff=0,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            activebackground=ACCENT_GREEN,
            activeforeground="#042F2E",
            font=(self.font, 9),
        )
        menu.add_command(
            label="📊 System Resources",
            command=lambda: self._show_resource_popover(device, event),
        )
        menu.add_command(
            label=f"📁 Open File Sharing (Web) — {dev_name}",
            command=lambda: self._open_web_share(device),
        )
        menu.add_command(
            label=f"🗂 Open Network Share (SMB) — {dev_name}",
            command=lambda: self._open_smb_share(device),
        )
        menu.add_separator()
        menu.add_command(
            label=f"💬 Send Message to {dev_name}",
            command=lambda: self._open_direct_compose(device),
        )
        menu.add_command(
            label="📢 Broadcast Message to ALL Devices",
            command=self._open_broadcast_compose,
        )

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _render_devices(self) -> None:
        for child in self.dev_list_inner.winfo_children():
            child.destroy()

        devices: List[Dict[str, Any]] = self._snapshot.get("devices") or []
        visible = [d for d in devices if self._show_offline or d.get("is_online")]

        if not visible:
            msg = (
                "No devices found yet.\nMake sure Cloud Firestore is enabled in Firebase."
                if not self._snapshot.get("firebase_connected")
                else "No online devices right now."
            )
            tk.Label(
                self.dev_list_inner,
                text=msg,
                fg=TEXT_MUTED,
                bg=BG_MAIN,
                font=(self.font, 9),
                pady=30,
                justify="center",
            ).pack(fill="x")
            return

        now = int(time.time())
        f = self.font
        for dev in visible:
            is_online = bool(dev.get("is_online"))
            is_self = bool(dev.get("is_self"))
            dev_name = str(dev.get("device_name") or dev.get("device_id") or "Device")
            badge = str(dev.get("os_badge") or "OS")
            online_str = str(dev.get("online_since_str") or dev.get("last_seen_str") or "")
            online_ts = int(dev.get("online_since_ts") or now)
            res = dev.get("resources") or {}
            cpu = float(res.get("cpu_percent") or 0.0)
            ram = float(res.get("ram_percent") or 0.0)

            card = tk.Frame(
                self.dev_list_inner,
                bg=BG_CARD,
                padx=10,
                pady=8,
                cursor="hand2",
                highlightbackground=ACCENT_GREEN if is_self else BORDER,
                highlightthickness=1,
            )
            card.pack(fill="x", pady=(0, 6))

            top = tk.Frame(card, bg=BG_CARD)
            top.pack(fill="x")

            dot = tk.Label(
                top,
                text="●",
                fg=ACCENT_GREEN if is_online else TEXT_MUTED,
                bg=BG_CARD,
                font=(f, 10, "bold"),
            )
            dot.pack(side="left", padx=(0, 6))

            name_lbl = tk.Label(
                top,
                text=f"{dev_name}{' (You)' if is_self else ''}",
                fg=TEXT_PRIMARY,
                bg=BG_CARD,
                font=(f, 10, "bold"),
                anchor="w",
            )
            name_lbl.pack(side="left", fill="x", expand=True)

            os_pill = tk.Label(
                top,
                text=badge,
                bg=BG_MAIN,
                fg=ACCENT_BLUE,
                font=(f, 7, "bold"),
                padx=6,
                pady=1,
            )
            os_pill.pack(side="right")

            if is_online:
                dur = format_duration(max(0, now - online_ts))
                sub_text = f"Online: {online_str}  ({dur})  •  CPU {cpu:.0f}%  RAM {ram:.0f}%"
            else:
                sub_text = f"Offline  •  Last seen: {dev.get('last_seen_str', 'Unknown')}"

            sub_lbl = tk.Label(
                card,
                text=sub_text,
                fg=TEXT_SECONDARY if is_online else TEXT_MUTED,
                bg=BG_CARD,
                font=(f, 8),
                anchor="w",
            )
            sub_lbl.pack(fill="x", pady=(3, 0))

            # Bind left-click -> Resource Popup near name, right-click -> Preset Command Menu
            widgets = (card, top, dot, name_lbl, os_pill, sub_lbl)
            for w in widgets:
                w.bind("<Button-1>", lambda e, d=dev: self._show_resource_popover(d, e))
                w.bind("<Button-3>", lambda e, d=dev: self._show_device_context_menu(d, e))
                w.bind("<Button-2>", lambda e, d=dev: self._show_device_context_menu(d, e))
                w.bind("<Control-Button-1>", lambda e, d=dev: self._show_device_context_menu(d, e))

    def _render_messages(self) -> None:
        # Update recipient dropdown
        devices: List[Dict[str, Any]] = self._snapshot.get("devices") or []
        new_map: Dict[str, tuple] = {"📢 ALL Devices (Broadcast)": ("ALL", "ALL Devices")}
        for d in devices:
            did = str(d.get("device_id") or "")
            dname = str(d.get("device_name") or did)
            if did and not d.get("is_self"):
                status = "🟢" if d.get("is_online") else "⚪"
                new_map[f"{status} {dname}"] = (did, dname)
        self._target_map = new_map
        values = list(new_map.keys())
        self.target_combo["values"] = values
        if self.target_var.get() not in values:
            self.target_var.set(values[0])

        # Render message history
        msgs: List[Dict[str, Any]] = self._snapshot.get("messages") or []
        my_id = str(self._snapshot.get("device_id") or "")
        self.msg_text.configure(state="normal")
        self.msg_text.delete("1.0", "end")
        if not msgs:
            self.msg_text.insert("end", "No messages yet. Send a message or broadcast below!\n", "time")
        else:
            for m in msgs:
                frm = str(m.get("from_device_name") or "Device")
                to = str(m.get("to_device_name") or "ALL Devices")
                is_bc = str(m.get("to_device_id") or "ALL") == "ALL"
                is_mine = str(m.get("from_device_id") or "") == my_id
                tag = "self_meta" if is_mine else ("bc_meta" if is_bc else "meta")
                prefix = "📢 " if is_bc else "💬 "
                self.msg_text.insert("end", f"{prefix}{frm} → {to}  ", tag)
                self.msg_text.insert("end", f"{m.get('time_str', '')}\n", "time")
                self.msg_text.insert("end", f"{m.get('text', '')}\n\n", "body")
        self.msg_text.see("end")
        self.msg_text.configure(state="disabled")

    def _spawn_toast(self, toast: Dict[str, Any]) -> None:
        slot = len(self._active_toasts) % 4
        t = NotificationToast(
            self.root,
            toast=toast,
            slot_index=slot,
            on_reply=self._send_message,
            on_open_panel=lambda: self.show_panel("messages" if toast.get("kind") == "message" else "devices"),
            on_close=lambda inst: self._active_toasts.remove(inst) if inst in self._active_toasts else None,
        )
        self._active_toasts.append(t)

    def _check_show_signal(self) -> None:
        if not self._signal_file.exists():
            return
        try:
            mtime = self._signal_file.stat().st_mtime
            if mtime > self._last_signal_mtime:
                self._last_signal_mtime = mtime
                raw = self._signal_file.read_text(encoding="utf-8").strip()
                tab = raw.split(":", 1)[0] if ":" in raw else "devices"
                if tab == "about":
                    self.show_about()
                else:
                    self.show_panel(tab if tab in ("devices", "messages") else "devices")
        except Exception:
            pass

    def _poll_ipc(self) -> None:
        self._check_show_signal()
        try:
            is_visible = self.root.state() == "normal"
            endpoint = "/state?consume=1&active=1" if is_visible else "/state?consume=1"
            snap = self.ipc.get(endpoint)
            self._ipc_failures = 0
            prev_devs = self._snapshot.get("devices")
            prev_msgs = self._snapshot.get("messages")
            self._snapshot = snap

            ret_days = int(snap.get("retention_days") or 0)
            self.retention_lbl.configure(
                text=f"Auto-cleanup: {ret_days} days" if ret_days > 0 else "Auto-cleanup: Off"
            )

            # Update header
            dev_name = str(snap.get("device_name") or "IO Agent")
            online_cnt = int(snap.get("online_count") or 0)
            unread = int(snap.get("unread_count") or 0)
            connected = bool(snap.get("firebase_connected"))
            err = str(snap.get("last_error") or "")

            self.device_title_lbl.configure(text=dev_name)
            self.tab_devices_btn.configure(text=f"Devices ({online_cnt} online)")
            self.sound_btn.configure(text="🔊" if snap.get("sound_enabled", True) else "🔇")

            if unread > 0:
                self.badge_lbl.configure(bg=ACCENT_RED, fg="#FFFFFF")
                self.tab_messages_btn.configure(text=f"Messages ({unread} new)")
            elif connected:
                self.badge_lbl.configure(bg=ACCENT_GREEN, fg="#042F2E")
                self.tab_messages_btn.configure(text="Messages & Broadcast")
            else:
                self.badge_lbl.configure(bg=TEXT_MUTED, fg="#FFFFFF")

            if connected:
                self.status_lbl.configure(
                    text=f"● Firebase Connected  •  Share :{snap.get('file_share_port', 8787)}",
                    fg=ACCENT_GREEN,
                )
            else:
                short_err = (err[:52] + "...") if len(err) > 55 else err
                self.status_lbl.configure(
                    text=f"● Offline ({short_err or 'connecting...'})",
                    fg=ACCENT_AMBER,
                )

            if snap.get("devices") != prev_devs:
                self._render_devices()
            if snap.get("messages") != prev_msgs or snap.get("devices") != prev_devs:
                self._render_messages()

            for toast in snap.get("toasts") or []:
                self._spawn_toast(toast)

        except Exception:
            self._ipc_failures += 1
            if self._ipc_failures >= 15:
                self.root.destroy()
                return

        self.root.after(700, self._poll_ipc)

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="IO Agent UI Process")
    parser.add_argument("--ipc-port", type=int, default=0)
    parser.add_argument("--ipc-token", type=str, default="")
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--tab", type=str, default="devices")
    args = parser.parse_args()

    if args.ipc_port and args.ipc_token:
        ipc = IPCClient(args.ipc_port, args.ipc_token)
    else:
        ipc = IPCClient.from_disk()
        if ipc is None:
            raise SystemExit("IO Agent daemon is not running.")

    app = IOAppUI(ipc=ipc, start_visible=args.show, initial_tab=args.tab)
    app.run()


if __name__ == "__main__":
    main()
