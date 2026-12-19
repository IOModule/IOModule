"""Dynamic color-changing 'IO' tray icon generator.

Generates crisp rounded 'IO' badges near the system clock whose color
automatically changes to indicate agent status:
- online  : Emerald Green (#10B981) — online and calm
- alert   : Bright Coral/Amber (#F97316 / #EF4444) — new message / event!
- activity: Electric Blue (#3B82F6) — syncing / command active
- offline : Slate Gray (#64748B) — disconnected / connecting
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Tuple

try:
    from PIL import Image, ImageDraw  # type: ignore
except ImportError:
    Image = None
    ImageDraw = None


STATE_COLORS: Dict[str, Tuple[str, str, str]] = {
    # state: (background_hex, border_hex, text_hex)
    "online": ("#10B981", "#059669", "#FFFFFF"),
    "alert": ("#EF4444", "#B91C1C", "#FFFFFF"),
    "alert_alt": ("#F59E0B", "#D97706", "#0F172A"),
    "activity": ("#3B82F6", "#1D4ED8", "#FFFFFF"),
    "offline": ("#64748B", "#475569", "#FFFFFF"),
}


def get_icon_theme_name(state: str = "online", unread_dot: bool = False) -> str:
    """Return the stable freedesktop icon-theme name for a given IO badge state."""
    safe_state = state.replace("_", "-") if state in STATE_COLORS else "online"
    return f"io-agent-{safe_state}-dot" if unread_dot else f"io-agent-{safe_state}"


def create_io_icon(state: str = "online", size: int = 64, unread_dot: bool = False):
    """Draw a high-contrast 'IO' badge icon using pure Pillow vector primitives.

    Drawing the letters 'I' and 'O' geometrically ensures crisp rendering on
    every OS (Windows, macOS Retina, Mint LMDE, Raspberry Pi) without depending
    on system TrueType font paths.
    """
    if Image is None or ImageDraw is None:
        return None

    bg, border, fg = STATE_COLORS.get(state, STATE_COLORS["online"])
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = max(2, size // 16)
    radius = max(6, size // 4)
    # Outer rounded badge
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=bg,
        outline=border,
        width=max(2, size // 24),
    )

    # Geometric 'I' on the left
    stroke = max(3, int(size * 0.11))
    top_y = int(size * 0.27)
    bot_y = int(size * 0.73)
    i_x = int(size * 0.26)
    draw.rounded_rectangle(
        [i_x - stroke // 2, top_y, i_x + stroke // 2, bot_y],
        radius=stroke // 2,
        fill=fg,
    )

    # Geometric 'O' on the right
    o_left = int(size * 0.42)
    o_right = int(size * 0.80)
    draw.ellipse(
        [o_left, top_y, o_right, bot_y],
        outline=fg,
        width=stroke,
    )

    # Optional bright notification dot in top-right corner
    if unread_dot:
        dot_r = max(4, size // 7)
        cx = size - pad - dot_r + 1
        cy = pad + dot_r - 1
        draw.ellipse(
            [cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r],
            fill="#FACC15",
            outline="#1E293B",
            width=max(1, size // 32),
        )

    img.info["io_theme_name"] = get_icon_theme_name(state=state, unread_dot=unread_dot)
    return img


def ensure_linux_icon_theme() -> Path:
    """Install all IO state icons into ~/.local/share/icons/hicolor for Linux panels.

    Panels like Raspberry Pi OS wf-panel-pi (set_taskbar_icon), Cinnamon, XFCE,
    and GNOME resolve named tray icons through Gtk.IconTheme.get_default(), which
    always includes ~/.local/share/icons in its default search path.
    """
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    icons_root = xdg_data / "icons"
    hicolor_dir = icons_root / "hicolor"
    hicolor_apps = hicolor_dir / "64x64" / "apps"
    hicolor_apps.mkdir(parents=True, exist_ok=True)

    index_theme = hicolor_dir / "index.theme"
    if not index_theme.exists():
        index_theme.write_text(
            "[Icon Theme]\n"
            "Name=hicolor\n"
            "Comment=User hicolor icon theme\n"
            "Directories=64x64/apps\n\n"
            "[64x64/apps]\n"
            "Size=64\n"
            "Context=Applications\n"
            "Type=Scalable\n"
            "MinSize=16\n"
            "MaxSize=256\n",
            encoding="utf-8",
        )

    if Image is not None:
        for state in STATE_COLORS:
            for dot in (False, True):
                name = get_icon_theme_name(state=state, unread_dot=dot)
                themed_path = hicolor_apps / f"{name}.png"
                flat_path = icons_root / f"{name}.png"
                img = create_io_icon(state=state, size=64, unread_dot=dot)
                if img is None:
                    continue
                for target in (themed_path, flat_path):
                    tmp = target.parent / f".{name}.tmp"
                    img.save(str(tmp), "PNG")
                    os.replace(str(tmp), str(target))

    try:
        os.utime(str(hicolor_apps), None)
        os.utime(str(hicolor_dir), None)
        os.utime(str(icons_root), None)
    except Exception:
        pass

    # Refresh GTK icon cache if one exists in ~/.local/share/icons/hicolor
    if platform.system() == "Linux" and (hicolor_dir / "icon-theme.cache").exists():
        updater = shutil.which("gtk-update-icon-cache")
        if updater:
            try:
                subprocess.run(
                    [updater, "-f", "-q", str(hicolor_dir)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            except Exception:
                pass

    return icons_root
