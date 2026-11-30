"""Короткие звуки «готово» / «ошибка» с регулировкой громкости (генерируются на лету, без файлов)."""
import io
import math
import struct
import sys
import threading
import wave

RATE = 44100


def _tone(parts, volume: float) -> bytes:
    """parts: [(частота Гц, длительность с), ...]; volume 0..1."""
    frames = bytearray()
    amp = 32767 * max(0.0, min(1.0, volume)) * 0.6
    for freq, dur in parts:
        n = int(RATE * dur)
        fade = max(1, int(RATE * 0.008))
        for i in range(n):
            env = min(1.0, i / fade, (n - i) / fade)
            v = 0.0 if freq <= 0 else math.sin(2 * math.pi * freq * i / RATE)
            v += 0.25 * math.sin(4 * math.pi * freq * i / RATE) if freq > 0 else 0
            frames += struct.pack("<h", int(amp * env * v / 1.25))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(frames))
    return buf.getvalue()


SOUNDS = {
    "ok": [(880, 0.07), (0, 0.025), (1320, 0.09)],
    "error": [(330, 0.12), (0, 0.04), (247, 0.18)],
}


def play(kind: str, volume_percent: int, enabled: bool = True):
    if not enabled or volume_percent <= 0 or sys.platform != "win32":
        return
    data = _tone(SOUNDS.get(kind, SOUNDS["ok"]), volume_percent / 100)

    def run():
        try:
            import winsound
            winsound.PlaySound(data, winsound.SND_MEMORY)
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()
