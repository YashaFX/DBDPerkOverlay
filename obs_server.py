"""Перки для OBS через источник «Браузер».

Маленький веб-сервер только на этом компьютере (127.0.0.1). OBS открывает страницу, страница ждёт изменений
и сразу показывает новый слой: запись перков, вкл/выкл, смена вида — без файлов и без задержки.
Наружу (в сеть) сервер не виден, отдаёт только картинку с перками.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

DEFAULT_PORT = 47821

PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>DBD Perk Layer</title>
<style>
html,body{margin:0;padding:0;width:100%;height:100%;overflow:hidden;background:transparent}
img{position:absolute;left:0;top:0;width:100vw;height:100vh;display:none}
</style></head>
<body><img id="l" alt="">
<script>
let v = -1;
const img = document.getElementById("l");
async function loop() {
  for (;;) {
    try {
      const r = await fetch("/wait?v=" + v, {cache: "no-store"});
      const s = await r.json();
      if (s.v !== v) {
        v = s.v;
        if (s.empty) { img.style.display = "none"; }
        else {
          const n = new Image();
          n.onload = () => { img.src = n.src; img.style.display = "block"; };
          n.src = "/layer.png?v=" + v;
        }
      }
    } catch (e) {
      await new Promise(ok => setTimeout(ok, 1000));   // программу закрыли — ждём, пока запустят снова
    }
  }
}
loop();
</script></body></html>
"""


class _State:
    def __init__(self):
        self.cond = threading.Condition()
        self.version = 0
        self.png = None          # bytes или None (перков нет / скрыты)


class _Handler(BaseHTTPRequestHandler):
    state: _State = None

    def log_message(self, *args):    # без вывода в консоль
        pass

    def _send(self, code, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def do_GET(self):
        u = urlparse(self.path)
        st = self.state
        if u.path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif u.path == "/layer.png":
            with st.cond:
                png = st.png
            if png is None:
                self._send(404, b"", "text/plain")
            else:
                self._send(200, png, "image/png")
        elif u.path == "/wait":
            try:
                seen = int(parse_qs(u.query).get("v", ["-1"])[0])
            except ValueError:
                seen = -1
            with st.cond:
                if st.version == seen:
                    st.cond.wait(timeout=20)          # долгий опрос: ответим, как только что-то поменяется
                body = json.dumps({"v": st.version, "empty": st.png is None}).encode("utf-8")
            self._send(200, body, "application/json")
        else:
            self._send(404, b"", "text/plain")


class ObsServer:
    def __init__(self):
        self.state = _State()
        self.httpd = None
        self.port = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/" if self.port else ""

    def start(self, port=DEFAULT_PORT):
        """Запустить (если порт занят — пробуем следующие). Возвращает адрес или ""."""
        if self.httpd:
            return self.url
        handler = type("Handler", (_Handler,), {"state": self.state})
        for p in range(int(port), int(port) + 20):
            try:
                httpd = ThreadingHTTPServer(("127.0.0.1", p), handler)
            except OSError:
                continue
            httpd.daemon_threads = True
            self.httpd, self.port = httpd, p
            threading.Thread(target=httpd.serve_forever, name="obs-server", daemon=True).start()
            return self.url
        return ""

    def stop(self):
        if self.httpd:
            try:
                self.httpd.shutdown()
                self.httpd.server_close()
            except Exception:
                pass
        self.httpd = None
        self.port = None

    def set_png(self, png: bytes | None):
        with self.state.cond:
            self.state.png = png
            self.state.version += 1
            self.state.cond.notify_all()
