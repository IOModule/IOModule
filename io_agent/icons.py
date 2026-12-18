"""Dynamic color-changing 'IO' tray icon generator.

Generates crisp rounded 'IO' badges near the system clock whose color
automatically changes to indicate agent status:
- online  : Emerald Green (#10B981) — online and calm
- alert   : Bright Coral/Amber (#F97316 / #EF4444) — new message / event!
- activity: Electric Blue (#3B82F6) — syncing / command active
- offline : Slate Gray (#64748B) — disconnected / connecting
"""

from __future__ import annotations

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

    return img
