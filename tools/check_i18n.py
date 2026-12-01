"""Проверка переводов: какие английские строки из app.py ещё не переведены в i18n_data.py.
Запуск: python tools/check_i18n.py"""
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def english_strings(path=os.path.join(ROOT, "app.py")):
    src = open(path, encoding="utf-8").read()
    out, seen = [], set()
    calls = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "L"]
    for n in sorted(calls, key=lambda n: n.lineno):
        a = n.args[1]
        if isinstance(a, ast.Constant):
            s = a.value
        elif isinstance(a, ast.JoinedStr):
            s = "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in a.values)
        else:
            print(f"app.py:{n.lineno}: английская строка собирается выражением — её нельзя перевести")
            continue
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


if __name__ == "__main__":
    from i18n_data import TR
    miss = [s for s in english_strings() if s not in TR]
    bad = [k for k, v in TR.items() if any(t.count("{}") != k.count("{}") for t in v)]
    for s in miss:
        print("нет перевода:", repr(s))
    for s in bad:
        print("не совпадает число {}:", repr(s))
    print(f"строк: {len(english_strings())}, без перевода: {len(miss)}, ошибок: {len(bad)}")
