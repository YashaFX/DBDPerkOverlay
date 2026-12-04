"""Автоскрытие перков после матча — по никам в HUD.

Пока идёт матч, внизу слева видны ники тиммейтов (и свой, если играешь за выжившего). Аватарки могут
смениться значками (крюк, смерть, побег), но ник остаётся. Раз в несколько секунд программа читает
ники в слотах HUD и сверяет с теми, что запомнила при записи перков.
• Хоть один ник на месте — матч идёт.
• Ни одного ника нет подряд N секунд — экран итогов/лобби: перки прячутся.
• Если игрок вышел и его заменил бот (ник сменился на имя персонажа), новый ник запоминается, пока
  остальные слоты на месте, — ложного срабатывания из-за этого нет.
• Если ники вернулись вскоре после скрытия (долго было открыто меню ESC и т.п.) — перки возвращаются.
Только снимок экрана и распознавание текста: игре ничего не нажимается и не отправляется.
"""
from __future__ import annotations

import time

import core
import ocr

SIM_OK = 0.75            # ник узнан (same_nick: 0…1)
RESTORE_SEC = 45         # сколько после автоскрытия ждать возвращения ников
LEARN_REPEATS = 2        # сколько раз подряд должен прочитаться новый ник, чтобы его запомнить
LEARN_EVERY = 10.0       # как часто (с) перечитывать слоты, где ник не совпал, пока матч идёт


def hud_name_crops(img, g: core.Geometry):
    crops = []
    for y in core.HUD_SLOT_Y:
        x0, y0 = g.hud(core.HUD_NAME_BOX[0], y + core.HUD_NAME_BOX[2] - core.HUD_NAME_BOX[3])
        x1, y1 = g.hud(core.HUD_NAME_BOX[1], y + core.HUD_NAME_BOX[2] + core.HUD_NAME_BOX[3])
        crops.append(img[max(0, int(y0)):int(y1), max(0, int(x0)):int(x1)])
    return crops


def _clean(t: str) -> str:
    return ocr.clean_nick(t or "")


def same_nick(a: str, b: str) -> float:
    """Строже, чем ocr.similarity: без бонуса за одинаковые цифры в конце — иначе боты разных персонажей
    с одинаковым номером («Эллен Рипли_01» и «Талита Лира_01») считались бы одним ником."""
    import difflib
    na, nb = ocr.normalize(a), ocr.normalize(b)
    if not na or not nb:
        return 0.0
    r = max(difflib.SequenceMatcher(None, na, nb).ratio(), ocr._partial(na, nb))
    da, db = ocr._digits(a), ocr._digits(b)
    if da and db and da != db:
        r -= 0.4
    return r


class MatchWatch:
    """Чистая логика без таймеров и окон: App раз в несколько секунд отдаёт снимок в tick()."""

    def __init__(self, survivors, mapping, g: core.Geometry, hide_after: float):
        self.g = g
        self.hide_after = float(hide_after)
        self.names = [set() for _ in range(4)]          # какие ники считаем «своими» для каждого слота
        for j, (i, _sc, _pos) in enumerate(mapping):
            sv = survivors[i]
            for t in (sv.get("name"), sv.get("hud_name")):
                t = _clean(t)
                if len(ocr.normalize(t)) >= 2:
                    self.names[j].add(t)
        self.active = any(self.names)
        self.last_ok = 0                                # с какого слота начинать (обычно — свой ник)
        self.absent_since = None
        self.hidden_at = None
        self.pending = [None] * 4                       # (текст, сколько раз подряд) — кандидат на «новый ник»
        self.last_learn = -1e9

    # ---------------------------------------------------------------- распознавание
    def _match(self, j, text) -> bool:
        t = _clean(text)
        return bool(t) and any(same_nick(n, t) >= SIM_OK for n in self.names[j])

    def _read(self, crop, variants):
        out = []
        for f in variants:
            t = ocr.read_line(f(crop))
            if t:
                out.append(t)
        return out

    def present_slots(self, img, full=False):
        """Слоты, где найден знакомый ник. full=False — до первого совпадения (обычно 1 вызов OCR)."""
        crops = hud_name_crops(img, self.g)
        order = [self.last_ok] + [j for j in range(4) if j != self.last_ok]
        found, unread = [], {}
        cheap = [ocr.HUD_VARIANTS[1]]                   # маска светлого текста — быстрый основной вариант
        for j in order:
            if not self.names[j] or crops[j].size == 0:
                continue
            texts = self._read(crops[j], cheap)
            if not any(self._match(j, t) for t in texts):
                texts += self._read(crops[j], [ocr.HUD_VARIANTS[0]])     # яркий фон — «цилиндр»
            if any(self._match(j, t) for t in texts):
                found.append(j)
                if not full:
                    break
            else:
                unread[j] = texts
        if found:
            self.last_ok = found[0]
        return found, unread

    def _learn(self, unread):
        """Игрок вышел — в его слоте имя персонажа-бота. Запоминаем, если читается одинаково несколько раз."""
        for j, texts in unread.items():
            t = next((_clean(x) for x in texts if len(ocr.normalize(_clean(x))) >= 3), "")
            if not t:
                self.pending[j] = None
                continue
            prev = self.pending[j]
            if prev and same_nick(prev[0], t) >= 0.85:
                self.pending[j] = (t, prev[1] + 1)
                if prev[1] + 1 >= LEARN_REPEATS:
                    self.names[j].add(t)
                    self.pending[j] = None
            else:
                self.pending[j] = (t, 1)

    # ---------------------------------------------------------------- решение
    def tick(self, img, visible: bool, now: float | None = None) -> str | None:
        """Вернёт "hide", "show" или None. visible — показаны ли сейчас перки."""
        if not self.active:
            return None
        now = time.monotonic() if now is None else now
        if not visible:
            if self.hidden_at is None or now - self.hidden_at > RESTORE_SEC:
                return None                            # скрыли вручную или давно — не вмешиваемся
            found, _ = self.present_slots(img, full=True)
            if len(found) >= 2 or (len(found) == 1 and sum(1 for n in self.names if n) == 1):
                self.hidden_at = None
                self.absent_since = None
                return "show"
            return None
        learn = now - self.last_learn >= LEARN_EVERY
        found, unread = self.present_slots(img, full=learn)
        if found:
            self.absent_since = None
            if learn:
                self.last_learn = now
                self._learn(unread)
            return None
        if self.absent_since is None:
            self.absent_since = now
        if now - self.absent_since >= self.hide_after:
            self.hidden_at = now
            self.absent_since = None
            return "hide"
        return None

    def manual_change(self):
        """Пользователь сам включил/выключил перки — автовозврат отменяется."""
        self.hidden_at = None
        self.absent_since = None
