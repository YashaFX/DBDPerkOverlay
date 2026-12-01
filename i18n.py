"""Локализация: L("по-русски", "in English").
Испанский и португальский берутся из i18n_data.TR по английской строке. Строки с подстановками
(f"...{x}...") ищутся по шаблону, где {} — подставленная часть."""
import re

LANGS = [("ru", "Русский", "RU"), ("en", "English", "EN"), ("es", "Español", "ES"), ("pt", "Português", "PT")]
CODES = [c for c, _, _ in LANGS]
LANG = "ru"
_TPL = None


def set_lang(lang: str):
    global LANG
    LANG = lang if lang in CODES else "en"


def _templates():
    global _TPL
    if _TPL is None:
        from i18n_data import TR
        _TPL = []
        for key in TR:
            if "{}" in key:
                rx = re.escape(key).replace(r"\{\}", "(.+?)")
                _TPL.append((re.compile(rx, re.S), key))
    return _TPL


def translate(en: str, lang: str) -> str:
    from i18n_data import TR
    idx = 0 if lang == "es" else 1
    t = TR.get(en)
    if t:
        return t[idx]
    for rx, key in _templates():
        m = rx.fullmatch(en)
        if m:
            try:
                return TR[key][idx].format(*m.groups())
            except (IndexError, KeyError, ValueError):
                break
    return en


def L(ru: str, en: str) -> str:
    if LANG == "ru":
        return ru
    if LANG == "en":
        return en
    return translate(en, LANG)
