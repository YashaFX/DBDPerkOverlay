"""Отчёт для автора: один zip со всем, что нужно, чтобы разобраться в проблеме."""
import json
import os
import platform
import time
import urllib.parse
import zipfile


def make_report(base_dir, debug_dir, cfg, log_text, app_version, extra=None) -> str:
    out_dir = os.path.join(base_dir, "reports")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, time.strftime("DBDPerkLayer_report_%Y%m%d_%H%M%S.zip"))
    info = {
        "app_version": app_version,
        "windows": platform.platform(),
        "python": platform.python_version(),
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if extra:
        info.update(extra)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("info.json", json.dumps(info, ensure_ascii=False, indent=2))
        z.writestr("config.json", json.dumps(cfg, ensure_ascii=False, indent=2))
        z.writestr("log.txt", log_text)
        for fn in ("last_hud.png", "last_tab.png"):
            p = os.path.join(debug_dir, fn)
            if os.path.exists(p):
                z.write(p, fn)
        game = cfg.get("game_dir") or ""
        rlog = os.path.join(game, "ReShade.log")
        if game and os.path.exists(rlog):
            with open(rlog, "r", encoding="utf-8", errors="replace") as f:
                z.writestr("ReShade_log_tail.txt", "".join(f.readlines()[-400:]))
    return path


def issue_url(repo: str, title: str, body: str) -> str:
    q = urllib.parse.urlencode({"title": title, "body": body})
    return f"https://github.com/{repo}/issues/new?{q}"
