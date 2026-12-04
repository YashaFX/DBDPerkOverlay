"""
Ядро DBD Perk Layer: распознавание и сборка слоя.
Без зависимостей от Windows — можно тестировать на готовых скриншотах.

Все координаты заданы для эталона 2560x1440 (16:9) и масштабируются под
реальное разрешение. TAB-меню центрировано по экрану, HUD привязан к левому краю.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass

import cv2
import numpy as np

REF_W, REF_H = 2560, 1440

# ---------------------------------------------------------------- TAB-меню
TAB_PORTRAIT_X = 865          # центр аватарки в строке игрока
TAB_ROW_Y0 = 339              # центр перков первой строки
TAB_ROW_STEP = 151.67         # шаг между строками выживших
TAB_PERK_X = [993, 1065, 1138, 1210]   # центры 4 перков
TAB_PORTRAIT_DY = -26         # аватарка чуть выше линии перков
TAB_NAME_DY = -70             # строка с именем персонажа и ником — над перками
TAB_NAME_X0, TAB_NAME_X1 = 1000, 1820
TAB_PERK_SIZE = 64            # ромб перка (вершина-вершина)
TAB_PERK_BOX = 72             # вырезаем с запасом: чёрточки уровня торчат за ромб вправо-вверх
PORTRAIT_HALF = 28            # половина стороны шаблона лица

# ---------------------------------------------------------------- HUD слева
HUD_PORTRAIT_X = 170
HUD_SLOT_Y = [603, 720.5, 838, 956]    # центры 4 аватарок
HUD_SEARCH = (90, 520, 260, 1060)      # x0,y0,x1,y1 — где искать лица
HUD_SLOT_TOL = 45                      # допуск по Y вокруг слота
HUD_NAME_BOX = (240, 720, 20, 26)      # ник: x от/до, сдвиг вниз от центра аватарки, полувысота

# ---------------------------------------------------------------- макеты слоя
# Все величины — в эталонных пикселях 1440p относительно центра аватарки на HUD.
# size — размер ромба перка, gap — зазор между перками (может быть отрицательным),
# dx/dy — сдвиг: для ромба — центр группы, для строки — центр первого перка.
DEFAULT_STYLE = {
    "diamond": {"size": 52, "gap": 0, "dx": -115, "dy": 6},
    "row":     {"size": 44, "gap": 4, "dx": 95,  "dy": 55},
}
LAYOUT_NAMES = {"diamond": "Ромб слева от аватарки", "row": "Строка под ником"}
# Пределы ползунков в панели
STYLE_LIMITS = {"size": (24, 96), "gap": (-20, 40), "dx": (-250, 450), "dy": (-120, 120)}


def layout_slots(layout: str, st: dict):
    """Список (номер перка в TAB 0..3, (ox, oy)) В ПОРЯДКЕ ОТРИСОВКИ — последний поверх всех."""
    size, gap = st["size"], st["gap"]
    if layout == "diamond":
        o = (size + gap) / 2
        return [
            (1, (0, -o)),   # 2-й перк — сверху, самый нижний слой
            (2, (-o, 0)),   # 3-й перк — слева
            (0, (o, 0)),    # 1-й перк — справа
            (3, (0, o)),    # 4-й перк — снизу, поверх всех (видны чёрточки уровня у всех)
        ]
    step = size + gap
    return [(k, (k * step, 0)) for k in range(4)]


def merged_style(style: dict | None, layout: str) -> dict:
    st = dict(DEFAULT_STYLE[layout])
    if style and layout in style:
        st.update({k: float(v) for k, v in style[layout].items() if k in st})
    return st


RESOLUTIONS = ["Авто (по снимку экрана)", "1280x720", "1600x900", "1920x1080",
               "2560x1440", "3840x2160", "2560x1080", "3440x1440"]


def parse_resolution(text: str):
    try:
        w, h = text.lower().split("x")
        return int(w), int(h)
    except Exception:
        return None


def normalize_capture(img, resolution: str):
    """Если задано разрешение игры, а снимок другого размера — приводим к нему."""
    res = parse_resolution(resolution or "")
    if not res or img is None or (img.shape[1], img.shape[0]) == res:
        return img
    interp = cv2.INTER_AREA if res[0] < img.shape[1] else cv2.INTER_CUBIC
    return cv2.resize(img, res, interpolation=interp)


@dataclass
class Geometry:
    width: int
    height: int
    menu_scale: float = 1.0   # множитель на случай другого UI Scale в игре
    hud_scale: float = 1.0

    @property
    def s(self) -> float:
        return self.height / REF_H

    def tab(self, x: float, y: float) -> tuple[float, float]:
        """TAB-меню: масштаб от центра экрана."""
        k = self.s * self.menu_scale
        return (self.width / 2 + (x - REF_W / 2) * k,
                self.height / 2 + (y - REF_H / 2) * k)

    def tab_len(self, v: float) -> float:
        return v * self.s * self.menu_scale

    def hud(self, x: float, y: float) -> tuple[float, float]:
        """HUD игры привязан к ЛЕВОМУ НИЖНЕМУ углу: при уменьшении UI Scale он сжимается к нему."""
        k = self.s * self.hud_scale
        return (x * k, self.height - (REF_H - y) * k)

    def hud_len(self, v: float) -> float:
        return v * self.s * self.hud_scale


# ======================================================================
def _crop(img, cx, cy, half):
    cx, cy, half = int(round(cx)), int(round(cy)), int(round(half))
    return img[max(cy - half, 0):cy + half, max(cx - half, 0):cx + half].copy()


def diamond_mask(size: int, radius: float, feather: float = 1.0) -> np.ndarray:
    c = (size - 1) / 2
    yy, xx = np.mgrid[0:size, 0:size]
    d = np.abs(xx - c) + np.abs(yy - c)
    return np.clip((radius - d) / feather + 0.5, 0, 1).astype(np.float32)


def cut_perk(p_bgr: np.ndarray, diamond_px: float) -> np.ndarray:
    """Вырезает перк вместе с чёрточками уровня. Возвращает BGRA."""
    n = p_bgr.shape[0]
    c = (n - 1) / 2
    body = diamond_mask(n, diamond_px / 2 + 1.0)            # ромб + тёмная рамка
    hsv = cv2.cvtColor(p_bgr, cv2.COLOR_BGR2HSV)
    yy, xx = np.mgrid[0:n, 0:n]
    corner = (xx > c - n * 0.05) & (yy < c + n * 0.05)      # правый верхний угол
    marks = ((hsv[:, :, 1] < 80) & (hsv[:, :, 2] > 150) & corner & (body < 0.5)).astype(np.uint8)
    marks = cv2.morphologyEx(marks, cv2.MORPH_OPEN, np.ones((2, 1), np.uint8))   # убираем одиночный шум
    marks_a = cv2.GaussianBlur(cv2.dilate(marks, np.ones((2, 2), np.uint8)).astype(np.float32), (3, 3), 0.6)
    marks_a = np.clip(marks_a * 1.5, 0, 1)
    # тёмная обводка вокруг чёрточек, чтобы читались на любом фоне
    halo = cv2.GaussianBlur(cv2.dilate(marks, np.ones((5, 5), np.uint8)).astype(np.float32), (5, 5), 1.0)
    halo = np.clip(halo * 1.4, 0, 1) * 0.85

    out = np.zeros((n, n, 4), np.float32)
    col = p_bgr.astype(np.float32) / 255
    # 1) обводка (чёрная)  2) чёрточки (белые из исходника)  3) сам ромб
    a_h = halo * (1 - body)
    out[:, :, 3] = a_h
    m = marks_a[..., None]
    out[:, :, :3] = col * m + out[:, :, :3] * (1 - m)
    out[:, :, 3] = marks_a + out[:, :, 3] * (1 - marks_a)
    b = body[..., None]
    out[:, :, :3] = col * b + out[:, :, :3] * (1 - b)
    out[:, :, 3] = body + out[:, :, 3] * (1 - body)
    return (np.clip(out, 0, 1) * 255).astype(np.uint8)


def extract_tab(tab_bgr: np.ndarray, g: Geometry):
    """Возвращает список из 4 выживших: {'portrait': BGR, 'perks': [BGRA x4]}.
    Перки нормализуются к эталонному размеру TAB_PERK_BOX x TAB_PERK_BOX."""
    out = []
    box = int(round(g.tab_len(TAB_PERK_BOX)))
    for i in range(4):
        ry = TAB_ROW_Y0 + TAB_ROW_STEP * i
        px, py = g.tab(TAB_PORTRAIT_X, ry + TAB_PORTRAIT_DY)
        portrait = _crop(tab_bgr, px, py, g.tab_len(PORTRAIT_HALF))
        perks = []
        for x in TAB_PERK_X:
            cx, cy = g.tab(x, ry)
            p = _crop(tab_bgr, cx, cy + g.tab_len(1), box / 2)
            p = cv2.resize(p, (TAB_PERK_BOX, TAB_PERK_BOX),
                           interpolation=cv2.INTER_AREA if box > TAB_PERK_BOX else cv2.INTER_CUBIC)
            perk = cut_perk(p, TAB_PERK_SIZE)
            perks.append(None if perk_is_empty(p) else perk)
        nx0, ny0 = g.tab(TAB_NAME_X0, ry + TAB_NAME_DY - 24)
        nx1, ny1 = g.tab(TAB_NAME_X1, ry + TAB_NAME_DY + 24)
        name_img = tab_bgr[max(0, int(ny0)):int(ny1), max(0, int(nx0)):int(nx1)].copy()
        out.append({"portrait": portrait, "perks": perks, "self": False, "name_img": name_img})
    out[0]["self"] = first_row_is_self(tab_bgr, g)
    return out


def perk_is_empty(p_bgr) -> bool:
    """Пустой слот перка — тёмный ромб без иконки (у настоящих перков яркий фон и белый рисунок)."""
    n = p_bgr.shape[0]
    q = p_bgr[int(n * 0.3):int(n * 0.7), int(n * 0.3):int(n * 0.7)]
    hsv = cv2.cvtColor(q, cv2.COLOR_BGR2HSV)
    return hsv[:, :, 2].mean() < 120 and np.percentile(hsv[:, :, 2], 95) < 170


def _row_tint(tab_bgr, g, i):
    cx, cy = g.tab(TAB_PORTRAIT_X - 70, TAB_ROW_Y0 + TAB_ROW_STEP * i + TAB_PORTRAIT_DY)
    p = _crop(tab_bgr, cx, cy, g.tab_len(14))
    return p.reshape(-1, 3).mean(0) if p.size else np.zeros(3)


def first_row_is_self(tab_bgr, g) -> bool:
    """Своя строка в TAB подсвечена жёлтым (меньше синего, больше красного, чем у остальных).
    Если подсвечена первая строка — мы играем за выжившего и это наши перки."""
    t0 = _row_tint(tab_bgr, g, 0)
    rest = np.median([_row_tint(tab_bgr, g, i) for i in (1, 2, 3)], axis=0)
    return (rest[0] - t0[0]) > 12 and (t0[2] - rest[2]) > 8


def scale_icon(icon_bgra: np.ndarray, px: int) -> np.ndarray:
    """Уменьшает иконку и подтягивает резкость, чтобы чёрточки не размылись."""
    f = icon_bgra.astype(np.float32)
    rgb, a = f[:, :, :3], f[:, :, 3:4] / 255
    pm = np.concatenate([rgb * a, a * 255], axis=2)          # премультиплицированно — без грязных краёв
    small = cv2.resize(pm, (px, px), interpolation=cv2.INTER_AREA)
    blur = cv2.GaussianBlur(small, (0, 0), 0.8)
    small = np.clip(small + (small - blur) * 0.6, 0, 255)    # unsharp mask
    a2 = np.clip(small[:, :, 3:4] / 255, 0, 1)
    rgb2 = np.where(a2 > 1e-3, small[:, :, :3] / np.maximum(a2, 1e-3), 0)
    return np.concatenate([np.clip(rgb2, 0, 255) / 255, a2], axis=2).astype(np.float32)


def tab_looks_open(tab_bgr: np.ndarray, g: Geometry, hud_bgr: np.ndarray | None = None) -> bool:
    """Грубая проверка, что меню TAB действительно открыто:
    у перков сильно насыщенный фиолетовый/цветной фон и чёткие края."""
    hits = 0
    for i in range(4):
        cx, cy = g.tab(TAB_PERK_X[0], TAB_ROW_Y0 + TAB_ROW_STEP * i)
        p = _crop(tab_bgr, cx, cy, g.tab_len(20))
        if p.size == 0:
            continue
        hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
        if hsv[:, :, 1].mean() > 70 and cv2.Laplacian(p, cv2.CV_32F).var() > 150:
            hits += 1
    if hits < 3:
        return False
    if hud_bgr is not None and hud_bgr.shape == tab_bgr.shape:
        # кадр с меню должен заметно отличаться от кадра игры в области перков
        x0, y0 = g.tab(TAB_PERK_X[0] - 40, TAB_ROW_Y0 - 40)
        x1, y1 = g.tab(TAB_PERK_X[-1] + 40, TAB_ROW_Y0 + TAB_ROW_STEP * 3 + 40)
        sl = (slice(int(y0), int(y1)), slice(int(x0), int(x1)))
        diff = np.abs(tab_bgr[sl].astype(np.int16) - hud_bgr[sl].astype(np.int16)).mean()
        if diff < 12:
            return False
    return True


def match_portraits(hud_bgr: np.ndarray, survivors, g: Geometry, log=print, mults=None, tol_ref=None,
                    use_names=True, diag=None):
    """Сопоставляет 4 аватарки из TAB с 4 слотами HUD.
    Возвращает список: slot_index -> (survivor_index, score, (x, y) центра)."""
    x0, y0 = g.hud(HUD_SEARCH[0], HUD_SEARCH[1])
    x1, y1 = g.hud(HUD_SEARCH[2], HUD_SEARCH[3])
    x0, y0, x1, y1 = map(int, (x0, y0, x1, y1))
    region = hud_bgr[y0:y1, x0:x1]
    slots = [g.hud(HUD_PORTRAIT_X, y) for y in HUD_SLOT_Y]
    tol = g.hud_len(HUD_SLOT_TOL if tol_ref is None else tol_ref)

    ratio = g.hud_scale / g.menu_scale
    scales = (np.arange(0.85, 1.16, 0.03) if mults is None else np.asarray(mults)) * ratio
    score = np.full((4, 4), -1.0)
    where = [[None] * 4 for _ in range(4)]
    for i, sv in enumerate(survivors):
        tp = sv["portrait"]
        for s in scales:
            tt = cv2.resize(tp, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            if tt.shape[0] >= region.shape[0] or tt.shape[1] >= region.shape[1]:
                continue
            r = cv2.matchTemplate(region, tt, cv2.TM_CCOEFF_NORMED)
            hh, ww = tt.shape[:2]
            for j, (sx, sy) in enumerate(slots):
                # окно результатов, где центр шаблона ±tol от слота
                cy0 = int(sy - y0 - hh / 2 - tol); cy1 = int(sy - y0 - hh / 2 + tol)
                cx0 = int(sx - x0 - ww / 2 - tol); cx1 = int(sx - x0 - ww / 2 + tol)
                sub = r[max(cy0, 0):max(cy1, 0), max(cx0, 0):max(cx1, 0)]
                if sub.size == 0:
                    continue
                _, mv, _, ml = cv2.minMaxLoc(sub)
                if mv > score[i, j]:
                    score[i, j] = mv
                    where[i][j] = (x0 + max(cx0, 0) + ml[0] + ww / 2,
                                   y0 + max(cy0, 0) + ml[1] + hh / 2)

    # Своя строка (TAB 1, подсвечена) всегда в верхнем слоте HUD — это сразу снимает часть путаницы
    perms = [p for p in itertools.permutations(range(4))
             if not (survivors and survivors[0].get("self")) or p[0] == 0]

    # слот, где аватарку не узнать (на её месте значок крюка/смерти/побега), — решают ники
    name_w = [NAME_WEIGHT if score[:, j].max() >= PORTRAIT_SURE else NAME_WEIGHT_WEAK for j in range(4)]

    def total(p, names=None):
        t = sum(score[p[j], j] for j in range(4))
        if names is not None:
            t += sum(name_w[j] * names[p[j], j] for j in range(4))
        return t

    ranked = sorted(perms, key=total, reverse=True)
    best = ranked[0]
    names_used = None
    names_decided = False
    # Ники сверяем всегда (если OCR доступен): ник уникален, а аватарку на HUD часто закрывает
    # значок крюка/ранения/смерти, и у одинаковых персонажей аватарки совпадают.
    if use_names:
        names_used = name_matrix(hud_bgr, survivors, g)
        if names_used is not None:
            nbest = max(perms, key=lambda p: sum(names_used[p[j], j] for j in range(4)))
            confident = all(names_used[nbest[j], j] >= NAME_SURE and
                            names_used[nbest[j], j] - max([names_used[i, j] for i in range(4) if i != nbest[j]],
                                                          default=0) >= 0.2
                            for j in range(4) if not (survivors[nbest[j]].get("self")))
            if confident:
                best, names_decided = nbest, True
            else:
                best = max(perms, key=lambda p: total(p, names_used))
    if names_used is not None:
        for j, i in enumerate(best):
            if names_used[i, j] >= NAME_SURE:      # ник на HUD прочитан уверенно — пригодится для показа
                survivors[i]["hud_name"] = names_used.hud_names[j]
    if diag is not None:
        diag.update(slot_diagnostics(score, names_used, best, survivors))
        diag["names_decided"] = names_decided
        if names_used is not None:
            # в скольких слотах HUD прочитан ник, совпавший с ником из TAB (0 — похоже, в игре скрыты ники)
            diag["hud_names_seen"] = sum(1 for j in range(4) if float(names_used[:, j].max()) >= NAME_SURE)
    result = []
    for j in range(4):
        i = best[j]
        pos = where[i][j] or slots[j]
        # если совпадение слабое — ставим перки по штатной позиции слота
        if score[i, j] < 0.6:
            pos = slots[j]
        result.append((i, float(score[i, j]), pos))
    if log is None:
        return result
    log("Матрица совпадений (строка TAB x слот HUD):\n" +
        "\n".join("  TAB%d: " % (i + 1) + "  ".join("%.2f" % v for v in score[i]) for i in range(4)))
    if names_used is not None:
        log(("Расстановка по никам:\n" if names_decided else "Сверяю ники вместе с аватарками:\n") +
            "\n".join(f"  TAB{i + 1} «{survivors[i].get('name', '')}» → HUD{j + 1} «{names_used.hud_names[j]}»"
                      for j, i in enumerate(best)))
    elif use_names:
        log("Распознавание ников недоступно — расстановка только по аватаркам.")
    return result


NAME_WEIGHT = 0.35          # вес совпадения ников относительно совпадения аватарок
NAME_WEIGHT_WEAK = 1.0      # …в слоте, где аватарка не узнаётся
NAME_SURE = 0.8             # ник прочитан уверенно — расстановка по никам главнее аватарок
PORTRAIT_SURE = 0.8         # аватарка узнана уверенно (настоящие ~0.9–0.96, случайные совпадения с фоном — до ~0.7)


def slot_diagnostics(score, names, best, survivors):
    """Насколько можно доверять расстановке: по каждому слоту HUD — узнали ли аватарку или ник уверенно.
    hud_ready=False — на HUD не видно ни одной аватарки и ни одного ника (интерфейс матча ещё не загрузился)."""
    def judge(j, rivals):
        """Уверены ли, что в слоте j именно строка best[j], если соперничать могут только строки rivals."""
        i = best[j]
        if not rivals:
            return True, "forced"               # остальные строки уже точно стоят в других слотах
        s = float(score[i, j])
        others = max(float(score[k, j]) for k in rivals)
        port_ok = s >= PORTRAIT_SURE and s - others >= 0.06
        name_ok = False
        if names is not None:
            n = float(names[i, j])
            n_others = max(float(names[k, j]) for k in rivals)
            name_ok = n >= NAME_SURE and n - n_others >= 0.2
        if name_ok or port_ok:
            return True, "name" if name_ok else "portrait"
        return False, ("twin" if s >= PORTRAIT_SURE else "covered")   # twin — одинаковые персонажи

    reliable, why = [False] * 4, [""] * 4
    for j in range(4):
        if survivors[best[j]].get("self"):
            reliable[j], why[j] = True, "self"  # своя строка всегда в верхнем слоте
    # Исключение: строку, которая уже точно стоит в другом слоте, в соперники не берём.
    # Так одинаковые персонажи (например, вы и бот — оба Рипли) не дают ложного «не уверен».
    changed = True
    while changed:
        changed = False
        for j in range(4):
            if reliable[j]:
                continue
            locked = {best[k] for k in range(4) if reliable[k] and k != j}
            rivals = [k for k in range(4) if k != best[j] and k not in locked]
            ok, w = judge(j, rivals)
            why[j] = w
            if ok:
                reliable[j] = True
                changed = True
    ready = any(float(score[:, j].max()) >= PORTRAIT_SURE for j in range(4))
    if names is not None:
        ready = ready or any(float(names[:, j].max()) >= 0.6 for j in range(4))
    conf = sum(max(float(score[best[j], j]), float(names[best[j], j]) if names is not None else 0.0)
               for j in range(4))
    return {"reliable": reliable, "why": why, "hud_ready": ready, "confidence": conf,
            "quality": sum(reliable), "best": list(best)}


def tab_signature(survivors):
    """Отпечаток матча: ник + уменьшенные иконки перков каждой строки TAB.
    Посреди матча перки поменяться не могут, а ники уникальны — так отличаем «тот же матч» от новой катки,
    даже если все играют одними и теми же персонажами."""
    rows = []
    for sv in survivors:
        icons = []
        for p in sv["perks"]:
            if p is None:
                icons.append(None)
            else:
                a = p[:, :, 3:4].astype(np.float32) / 255
                gray = cv2.cvtColor((p[:, :, :3] * a).astype(np.uint8), cv2.COLOR_BGR2GRAY)
                icons.append(cv2.resize(gray, (16, 16), interpolation=cv2.INTER_AREA).astype(np.float32))
        rows.append({"name": sv.get("name") or "", "icons": icons})
    return rows


def _row_same(a, b) -> bool:
    for x, y in zip(a["icons"], b["icons"]):
        if (x is None) != (y is None):
            return False
        if x is not None and float(np.abs(x - y).mean()) > 18:
            return False
    if a["name"] and b["name"]:
        import ocr
        return ocr.similarity(a["name"], b["name"]) >= 0.7
    return True


def same_match(old_sig, new_sig) -> bool:
    """Тот же матч: у 3–4 строк совпадают и ник, и перки (строки TAB могут идти в другом порядке)."""
    if not old_sig or not new_sig:
        return False
    hits, used = 0, set()
    for r in new_sig:
        for k, o in enumerate(old_sig):
            if k not in used and _row_same(r, o):
                used.add(k)
                hits += 1
                break
    return hits >= 3


class _NameMatrix(np.ndarray):
    hud_names: list


def name_matrix(hud_bgr, survivors, g: Geometry):
    """Матрица похожести ников 4×4 (строка TAB × слот HUD) или None, если OCR недоступен."""
    import ocr
    if not ocr.available():
        return None
    hud_crops = []
    for y in HUD_SLOT_Y:
        x0, y0 = g.hud(HUD_NAME_BOX[0], y + HUD_NAME_BOX[2] - HUD_NAME_BOX[3])
        x1, y1 = g.hud(HUD_NAME_BOX[1], y + HUD_NAME_BOX[2] + HUD_NAME_BOX[3])
        hud_crops.append(hud_bgr[max(0, int(y0)):int(y1), max(0, int(x0)):int(x1)])
    tab_imgs = [ocr.prep_tab_name(sv.get("name_img")) for sv in survivors]
    texts = ocr.read_many(tab_imgs + [ocr.prep_hud_name_mask(cr) for cr in hud_crops])
    for sv, t in zip(survivors, texts[:4]):
        sv["name"] = t
    hud_texts = [[t] for t in texts[4:]]          # по несколько прочтений на слот HUD

    def sim_matrix():
        return np.array([[max(ocr.similarity(survivors[i]["name"], t) for t in hud_texts[j])
                          for j in range(4)] for i in range(4)])

    m = sim_matrix()
    # слот, где ник не похож ни на один из TAB, — пробуем другие обработки картинки
    retry = [j for j in range(4) if m[:, j].max() < 0.75]
    if retry:
        jobs = [(j, f) for j in retry for f in ocr.HUD_VARIANTS]
        again = ocr.read_many([f(hud_crops[j]) for j, f in jobs])
        for (j, _), t in zip(jobs, again):
            if t:
                hud_texts[j].append(t)
        m = sim_matrix()
    hud_names = []
    for j in range(4):
        i = int(m[:, j].argmax())
        hud_names.append(max(hud_texts[j], key=lambda t: ocr.similarity(survivors[i]["name"], t)))
    m = m.view(_NameMatrix)
    m.hud_names = hud_names
    return m


def render_layer(survivors, mapping, g: Geometry, layout: str, style: dict | None = None,
                 hide_self: bool = True) -> np.ndarray:
    """Собирает прозрачный BGRA-слой размером с экран."""
    st = merged_style(style, layout)
    layer = np.zeros((g.height, g.width, 4), np.float32)
    size = max(8, int(round(g.hud_len(st["size"]))))           # размер ромба
    icon_px = int(round(size * TAB_PERK_BOX / TAB_PERK_SIZE))   # с запасом под чёрточки
    icons = {}
    for slot, (i, sc, (px, py)) in enumerate(mapping):
        if hide_self and survivors[i].get("self"):
            continue
        ccx = px + g.hud_len(st["dx"])
        ccy = py + g.hud_len(st["dy"])
        for k, (ox, oy) in layout_slots(layout, st):
            if survivors[i]["perks"][k] is None:      # пустой слот — не рисуем
                continue
            key = (i, k)
            if key not in icons:
                icons[key] = scale_icon(survivors[i]["perks"][k], icon_px)
            cx, cy = ccx + g.hud_len(ox), ccy + g.hud_len(oy)
            x0, y0 = int(round(cx - icon_px / 2)), int(round(cy - icon_px / 2))
            _blit(layer, icons[key], x0, y0)
    return (np.clip(layer, 0, 1) * 255).astype(np.uint8)


def _blit(dst, src, x0, y0):
    h, w = src.shape[:2]
    H, W = dst.shape[:2]
    sx0, sy0 = max(0, -x0), max(0, -y0)
    dx0, dy0 = max(0, x0), max(0, y0)
    dx1, dy1 = min(W, x0 + w), min(H, y0 + h)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    s = src[sy0:sy0 + dy1 - dy0, sx0:sx0 + dx1 - dx0]
    d = dst[dy0:dy1, dx0:dx1]
    a = s[:, :, 3:4]
    d[:, :, :3] = s[:, :, :3] * a + d[:, :, :3] * (1 - a)   # premult-free "over"
    d[:, :, 3:4] = a + d[:, :, 3:4] * (1 - a)


def composite_preview(hud_bgr: np.ndarray, layer_bgra: np.ndarray) -> np.ndarray:
    a = layer_bgra[:, :, 3:4].astype(np.float32) / 255
    return (layer_bgra[:, :, :3] * a + hud_bgr * (1 - a)).astype(np.uint8)


SCALE_CANDIDATES = [1.0, 0.95, 0.9, 0.85, 0.8, 0.75, 0.7, 0.65, 0.6]


def _crop_exact(img, cx, cy, n):
    x0, y0 = int(round(cx - n / 2)), int(round(cy - n / 2))
    if x0 < 0 or y0 < 0 or x0 + n > img.shape[1] or y0 + n > img.shape[0]:
        return None
    return img[y0:y0 + n, x0:x0 + n]


def menu_scale_score(tab_bgr, k, edges=None):
    """Насколько хорошо контуры ромбов перков в TAB совпадают с ожидаемыми при масштабе k.
    Работает и для пустых слотов (у них тоже есть рамка-ромб)."""
    H, W = tab_bgr.shape[:2]
    g = Geometry(W, H, k, 1.0)
    ed = edges if edges is not None else cv2.Canny(cv2.cvtColor(tab_bgr, cv2.COLOR_BGR2GRAY), 40, 120)
    r = g.tab_len(TAB_PERK_SIZE) / 2
    n = int(2 * r) + 10
    c = (n - 1) / 2
    yy, xx = np.mgrid[0:n, 0:n]
    d = np.abs(xx - c) + np.abs(yy - c)
    ring = np.abs(d - r) <= 2.0
    off = (np.abs(d - (r - 6)) <= 1.5) | (np.abs(d - (r + 5)) <= 1.5)
    sc = []
    for i in range(4):
        for x in TAB_PERK_X:
            cx, cy = g.tab(x, TAB_ROW_Y0 + TAB_ROW_STEP * i)
            p = _crop_exact(ed, cx, cy, n)
            if p is not None:
                sc.append(p[ring].mean() / 255 - 0.5 * p[off].mean() / 255)
    return float(np.mean(sc)) if sc else 0.0


def detect_menu_scale(tab_bgr, candidates=SCALE_CANDIDATES):
    """Возвращает (масштаб, оценка, отрыв от второго места)."""
    ed = cv2.Canny(cv2.cvtColor(tab_bgr, cv2.COLOR_BGR2GRAY), 40, 120)
    scores = {k: menu_scale_score(tab_bgr, k, ed) for k in candidates}
    k = max(scores, key=scores.get)
    vals = sorted(scores.values())
    return k, scores[k], vals[-1] / max(vals[-2], 1e-3)


def tab_open_any(tab_bgr, hud_bgr=None, scales=SCALE_CANDIDATES):
    """Открыто ли меню TAB (при любом масштабе интерфейса)."""
    k, sc, ratio = detect_menu_scale(tab_bgr, scales)
    if sc < 0.13 or ratio < 1.3:
        return False
    if hud_bgr is not None and hud_bgr.shape == tab_bgr.shape:
        h, w = tab_bgr.shape[:2]
        g = Geometry(w, h, k, 1.0)
        x0, y0 = g.tab(TAB_PERK_X[0] - 40, TAB_ROW_Y0 - 40)
        x1, y1 = g.tab(TAB_PERK_X[-1] + 40, TAB_ROW_Y0 + TAB_ROW_STEP * 3 + 40)
        sl = (slice(int(y0), int(y1)), slice(int(x0), int(x1)))
        if np.abs(tab_bgr[sl].astype(np.int16) - hud_bgr[sl].astype(np.int16)).mean() < 12:
            return False
    return True


def tab_probably_open(tab_bgr) -> bool:
    """Мягкая проверка «похоже, меню TAB открыто, но уверенно распознать не вышло» —
    чтобы не оставить меню открытым в игре после неудачного снимка."""
    _, sc, ratio = detect_menu_scale(tab_bgr)
    return sc >= 0.10 and ratio >= 1.25


def detect_scales(hud_bgr, tab_bgr, candidates=SCALE_CANDIDATES, hint=None):
    """Масштаб меню — по ромбам перков; масштаб HUD — по тому, где лучше совпали аватарки."""
    h, w = hud_bgr.shape[:2]
    mk, msc, _ = detect_menu_scale(tab_bgr, candidates)
    sv = None

    def total(hk):
        nonlocal sv
        g = Geometry(w, h, mk, hk)
        if sv is None:
            sv = extract_tab(tab_bgr, g)
        res = match_portraits(hud_bgr, sv, g, log=None, mults=(0.95, 1.0, 1.05), tol_ref=16, use_names=False)
        return sum(sc for _, sc, _ in res) / 4

    order = list(candidates)
    scores = {}
    if hint and hint in order:      # прошлый удачный масштаб HUD — первым
        scores[hint] = total(hint)
        if scores[hint] >= 0.8:
            return mk, hint, scores[hint]
    for hk in order:
        if hk not in scores:
            scores[hk] = total(hk)
    best = max(order, key=lambda hk: scores[hk])
    # Аватарки почти не узнаются (у всех значки крюка/смерти/побега) — оценки случайные.
    # Тогда надёжнее прошлый масштаб HUD (или масштаб меню), если он не намного хуже лучшего.
    if scores[best] < 0.5:
        for fallback in (hint, mk):
            if fallback in scores and scores[fallback] >= scores[best] - 0.12:
                return mk, fallback, scores[fallback]
    return mk, best, scores[best]


def analyze(hud_bgr, tab_bgr, menu_scale=1.0, hud_scale=1.0, log=print, auto=False, hint=None, diag=None):
    """Тяжёлая часть (вырезка + сопоставление). Результат можно перерисовывать с любым стилем.
    auto=True — масштаб интерфейса определяется сам. diag — словарь, куда сложить оценку надёжности."""
    h, w = hud_bgr.shape[:2]
    if auto:
        menu_scale, hud_scale, sc = detect_scales(hud_bgr, tab_bgr, hint=hint)

        log(f"Масштаб интерфейса: меню {round(menu_scale * 100)}%, HUD {round(hud_scale * 100)}%  (уверенность {sc:.2f})")
    g = Geometry(w, h, menu_scale, hud_scale)
    survivors = extract_tab(tab_bgr, g)
    mapping = match_portraits(hud_bgr, survivors, g, log, diag=diag)
    if diag is not None:
        # перки в TAB есть хотя бы у одного тиммейта (иначе меню ещё не прогрузилось)
        diag["tab_loaded"] = any(p is not None for sv in survivors if not sv.get("self") for p in sv["perks"])
    for slot, (i, sc, _) in enumerate(mapping):
        log(f"  HUD слот {slot + 1} <- строка TAB {i + 1}  (совпадение {sc:.2f})")
    return g, survivors, mapping


def build_layer(hud_bgr, tab_bgr, layout="diamond", menu_scale=1.0, hud_scale=1.0, log=print, style=None):
    g, survivors, mapping = analyze(hud_bgr, tab_bgr, menu_scale, hud_scale, log)
    return render_layer(survivors, mapping, g, layout, style), survivors, mapping


def imwrite_unicode(path: str, img) -> None:
    """cv2.imwrite не любит кириллицу в путях на Windows."""
    ext = "." + path.rsplit(".", 1)[-1]
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        raise IOError("Не удалось закодировать " + path)
    buf.tofile(path)


def imread_unicode(path: str):
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
