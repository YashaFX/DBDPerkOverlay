"""
Поиск папки Dead by Daylight и путей ReShade.

Пользователь может указать ЛЮБУЮ папку на пути от корня игры до Win64:
    ...\\Dead by Daylight
    ...\\Dead by Daylight\\DeadByDaylight\\Binaries\\Win64
    ...\\Win64\\reshade-shaders\\Shaders   (и т.п.)
— мы сами найдём папку с exe игры (там же лежат dxgi.dll и ReShade.ini).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

GAME_EXES = ["DeadByDaylight-Win64-Shipping.exe", "DeadByDaylight-EGS-Shipping.exe",
             "DeadByDaylight-WinGDK-Shipping.exe"]
BIN_SUBDIRS = ["Win64", "EGS", "WinGDK"]
RESHADE_DLLS = ["dxgi.dll", "d3d12.dll", "d3d11.dll", "opengl32.dll"]
GAME_FOLDER = "Dead by Daylight"


def _exists(p):
    try:
        return os.path.exists(p)
    except OSError:
        return False


def game_exe_in(d: str) -> str | None:
    for e in GAME_EXES:
        if _exists(os.path.join(d, e)):
            return e
    return None


def resolve_game_dir(path: str) -> str | None:
    """Из любой папки игры находит папку с DeadByDaylight-*-Shipping.exe."""
    if not path:
        return None
    p = os.path.normpath(path.strip().strip('"'))
    if os.path.isfile(p):
        p = os.path.dirname(p)
    # поднимаемся из reshade-shaders\Shaders и т.п.
    while os.path.basename(p).lower() in ("shaders", "textures", "reshade-shaders"):
        p = os.path.dirname(p)
    cands = [p]
    for sub in BIN_SUBDIRS:
        cands += [os.path.join(p, "DeadByDaylight", "Binaries", sub),
                  os.path.join(p, "Binaries", sub),
                  os.path.join(p, sub)]
    q = p
    for _ in range(4):
        q = os.path.dirname(q)
        if not q:
            break
        cands.append(q)
        for sub in BIN_SUBDIRS:
            cands.append(os.path.join(q, "DeadByDaylight", "Binaries", sub))
    for c in cands:
        if game_exe_in(c):
            return c
    return None


# ------------------------------------------------------------------ автопоиск
def _fixed_drives():
    if sys.platform != "win32":
        return []
    import ctypes
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    out = []
    for i in range(26):
        if mask & (1 << i):
            d = f"{chr(65 + i)}:\\"
            if ctypes.windll.kernel32.GetDriveTypeW(d) == 3:   # DRIVE_FIXED
                out.append(d)
    return out


def _steam_roots():
    roots = []
    if sys.platform == "win32":
        import winreg
        for hive, key, val in [(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                               (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                               (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath")]:
            try:
                with winreg.OpenKey(hive, key) as k:
                    roots.append(os.path.normpath(winreg.QueryValueEx(k, val)[0]))
            except OSError:
                pass
    libs = list(roots)
    for r in roots:
        vdf = os.path.join(r, "steamapps", "libraryfolders.vdf")
        try:
            with open(vdf, "r", encoding="utf-8", errors="replace") as f:
                for m in re.finditer(r'"path"\s+"([^"]+)"', f.read()):
                    libs.append(os.path.normpath(m.group(1).replace("\\\\", "\\")))
        except OSError:
            pass
    for d in _fixed_drives():
        libs += [os.path.join(d, "SteamLibrary"), os.path.join(d, "Steam"),
                 os.path.join(d, "Program Files (x86)", "Steam"), os.path.join(d, "Games", "Steam"),
                 os.path.join(d, "Games", "SteamLibrary")]
    seen, out = set(), []
    for l in libs:
        if l.lower() not in seen:
            seen.add(l.lower())
            out.append(l)
    return out


def find_game_installs() -> list[str]:
    """Все найденные папки с exe игры (Steam, Epic, Microsoft Store)."""
    roots = [os.path.join(l, "steamapps", "common", GAME_FOLDER) for l in _steam_roots()]
    for d in _fixed_drives():
        roots += [os.path.join(d, "Program Files", "Epic Games", "DeadByDaylight"),
                  os.path.join(d, "Epic Games", "DeadByDaylight"),
                  os.path.join(d, "XboxGames", GAME_FOLDER, "Content")]
    found = []
    for r in roots:
        if _exists(r):
            g = resolve_game_dir(r)
            if g and g not in found:
                found.append(g)
    # сначала те, где уже стоит ReShade
    found.sort(key=lambda g: not reshade_installed(g))
    return found


# ------------------------------------------------------------------ ReShade
def reshade_installed(game_dir: str) -> bool:
    return any(_exists(os.path.join(game_dir, d)) for d in RESHADE_DLLS) and (
        _exists(os.path.join(game_dir, "ReShade.ini")) or _exists(os.path.join(game_dir, "reshade-shaders")))


def _ini_paths(ini: str, key: str) -> list[str]:
    try:
        with open(ini, "r", encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                k, _, v = line.partition("=")
                if k.strip() == key:
                    return [x.strip() for x in v.split(",") if x.strip()]
    except OSError:
        pass
    return []


def reshade_dirs(game_dir: str) -> tuple[str, str]:
    """Куда класть .fx и .png — как настроено в ReShade.ini (EffectSearchPaths / TextureSearchPaths)."""
    ini = os.path.join(game_dir, "ReShade.ini")

    def first(key, default):
        for p in _ini_paths(ini, key):
            p = p.rstrip("*").rstrip("\\/")
            p = p if os.path.isabs(p) else os.path.normpath(os.path.join(game_dir, p))
            if _exists(p):
                return p
        return os.path.join(game_dir, "reshade-shaders", default)
    return first("EffectSearchPaths", "Shaders"), first("TextureSearchPaths", "Textures")


def game_running() -> bool:
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                             creationflags=0x08000000, timeout=5).stdout.lower()
        return any(e.lower() in out for e in GAME_EXES)
    except Exception:
        return False


# ------------------------------------------------------------------ пресеты ReShade
TECHNIQUE = "DBDPerkLayer@DBDPerkLayer.fx"


def _read_lines(p):
    with open(p, "r", encoding="utf-8-sig", errors="replace") as f:
        return f.read().splitlines()


def _top_value(lines, key):
    """Значение ключа в глобальной части пресета (до первой [секции])."""
    for ln in lines:
        s = ln.strip()
        if s.startswith("["):
            break
        k, sep, v = s.partition("=")
        if sep and k.strip() == key:
            return [x.strip() for x in v.split(",") if x.strip()]
    return None


def active_preset(game_dir: str) -> str | None:
    ini = os.path.join(game_dir, "ReShade.ini")
    for line in (_read_lines(ini) if _exists(ini) else []):
        k, sep, v = line.partition("=")
        if sep and k.strip() == "PresetPath" and v.strip():
            p = v.strip()
            return os.path.normpath(p if os.path.isabs(p) else os.path.join(game_dir, p))
    return None


def find_presets(game_dir: str) -> list[str]:
    """Все пресеты ReShade в папке игры (+ активный из ReShade.ini, даже если он лежит в другом месте)."""
    found = []
    act = active_preset(game_dir)
    if act and _exists(act):
        found.append(act)
    skip_dirs = {"reshade-shaders", "__pycache__"}
    base_depth = game_dir.rstrip("\\/").count(os.sep)
    for root, dirs, files in os.walk(game_dir):
        dirs[:] = [d for d in dirs if d.lower() not in skip_dirs]
        if root.count(os.sep) - base_depth >= 3:
            dirs[:] = []
        for fn in files:
            if not fn.lower().endswith(".ini") or fn.lower() == "reshade.ini":
                continue
            p = os.path.normpath(os.path.join(root, fn))
            if p in found:
                continue
            try:
                if _top_value(_read_lines(p), "Techniques") is not None:
                    found.append(p)
            except OSError:
                pass
    return found


def preset_has_effect(path: str) -> bool:
    try:
        t = _top_value(_read_lines(path), "Techniques") or []
    except OSError:
        return False
    return any(x.split("@")[0] == TECHNIQUE.split("@")[0] for x in t)


def enable_in_preset(path: str) -> str:
    """Включает эффект в пресете и ставит его последним. Возвращает 'added' / 'already'.
    Перед первой правкой сохраняет копию <пресет>.dbdperklayer.bak."""
    lines = _read_lines(path) if _exists(path) else []
    name = TECHNIQUE.split("@")[0]
    tech = _top_value(lines, "Techniques")
    sort = _top_value(lines, "TechniqueSorting")
    already = tech is not None and any(x.split("@")[0] == name for x in tech)
    sorted_last = sort is None or (sort and sort[-1].split("@")[0] == name)
    if already and sorted_last:
        return "already"

    new_tech = [x for x in (tech or []) if x.split("@")[0] != name] + [TECHNIQUE]
    new_sort = None if sort is None else [x for x in sort if x.split("@")[0] != name] + [TECHNIQUE]

    out, done_t, done_s, in_top = [], False, False, True
    for ln in lines:
        s = ln.strip()
        if s.startswith("[") and in_top:
            if not done_t:
                out.insert(0, "Techniques=" + ",".join(new_tech)); done_t = True
            in_top = False
        k, sep, _ = s.partition("=")
        if in_top and sep and k.strip() == "Techniques":
            out.append("Techniques=" + ",".join(new_tech)); done_t = True
            continue
        if in_top and sep and k.strip() == "TechniqueSorting" and new_sort is not None:
            out.append("TechniqueSorting=" + ",".join(new_sort)); done_s = True
            continue
        out.append(ln)
    if not done_t:
        out.insert(0, "Techniques=" + ",".join(new_tech))
    bak = path + ".dbdperklayer.bak"
    if _exists(path) and not _exists(bak):
        import shutil
        shutil.copyfile(path, bak)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    return "added"
