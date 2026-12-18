"""Cross-platform notification sound synthesis and playback for IO Agent."""

from __future__ import annotations

import math
import platform
import shutil
import struct
import subprocess
import threading
import wave
from pathlib import Path

from .config import get_data_dir


def ensure_chime_wav(target_path: Path | None = None) -> Path:
    """Generate a pleasant dual-tone chime WAV file using Python stdlib only."""
    wav_path = target_path or (get_data_dir() / "io_notify.wav")
    if wav_path.exists() and wav_path.stat().st_size > 1000:
        return wav_path

    wav_path.parent.mkdir(parents=True, exist_ok=True)
    sample_rate = 22050
    notes = [
        (659.25, 0.11),  # E5
        (880.00, 0.18),  # A5
    ]
    samples = bytearray()
    for freq, dur in notes:
        count = int(sample_rate * dur)
        for i in range(count):
            t = i / sample_rate
            # Smooth attack/decay envelope so there are no clicks
            attack = min(1.0, i / (sample_rate * 0.015))
            decay = max(0.0, 1.0 - (i / count) ** 1.6)
            env = attack * decay
            val = (
                0.55 * math.sin(2.0 * math.pi * freq * t)
                + 0.20 * math.sin(2.0 * math.pi * (freq * 2.0) * t)
            )
            sample = int(max(-1.0, min(1.0, val * env)) * 28000)
            samples.extend(struct.pack("<h", sample))

    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(samples))
    return wav_path


def play_notification_sound(enabled: bool = True) -> None:
    """Play the IO chime sound asynchronously across Windows, macOS, Linux/RPi."""
    if not enabled:
        return

    def _play() -> None:
        try:
            wav_path = ensure_chime_wav()
            system = platform.system()
            if system == "Windows":
                import winsound  # type: ignore

                winsound.PlaySound(
                    str(wav_path),
                    winsound.SND_FILENAME | winsound.SND_ASYNC,
                )
                return
            if system == "Darwin":
                if shutil.which("afplay"):
                    subprocess.Popen(
                        ["afplay", str(wav_path)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
            # Linux Mint LMDE / Raspberry Pi OS
            for player in ("paplay", "pw-play", "aplay"):
                if shutil.which(player):
                    subprocess.Popen(
                        [player, str(wav_path)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
            # Last-resort terminal bell
            print("\a", end="", flush=True)
        except Exception:
            pass

    threading.Thread(target=_play, daemon=True).start()
