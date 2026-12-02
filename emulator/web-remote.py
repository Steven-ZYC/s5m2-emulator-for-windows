#!/usr/bin/env python3
"""Browser remote control for the s5m2 emulator window (Windows launcher: web-remote.cmd).

    py -3 web-remote.py [--qmp-port 4444] [--http-port 8765] [--lan] [--no-browser]

Serves http://127.0.0.1:8765 (or every interface with --lan, so a phone on the
same Wi-Fi can drive the camera) and turns the page's buttons into QMP
``input-send-event`` key events, which the board model maps to the camera's
d-pad, MENU/SET, RETURN, QUICK, playback, shutter and mode dial (see
``s5m2_camera_keys`` / ``s5m2_mode_dial`` in emulator/qemu/s5m2.c).

The emulator must run with QMP enabled; ``run.cmd`` does that by default
(``-qmp tcp:127.0.0.1:4444``).  Start the emulator first, then this script.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))

# Camera control -> QMP qcode. Keep in sync with the model's key tables.
TAP_KEYS = {
    "up": "up", "down": "down", "left": "left", "right": "right",
    "menu": "ret",          # MENU/SET
    "quick": "tab",
    "return": "esc",
    "playback": "backspace",
}
HOLD_KEYS = {
    "half": "spc",          # shutter half press
    "full": "f",            # shutter full press
}
MODE_KEYS = {"video": "v", "p": "p", "a": "a", "s": "s", "m": "m"}
DRIVE_KEYS = {"1": "1", "2": "2"}
# Button name on the page (or raw qcode) -> QMP qcode
NAME_TO_QCODE = {}
for _table in (TAP_KEYS, HOLD_KEYS, MODE_KEYS, DRIVE_KEYS):
    NAME_TO_QCODE.update(_table)
NAME_TO_QCODE.update({v: v for v in NAME_TO_QCODE.values()})
ALLOWED_KEYS = set(NAME_TO_QCODE)

PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<title>S5M2 模拟器遥控</title>
<style>
  :root { --bg:#0b0d10; --card:#151a21; --line:#2a323d; --txt:#e8edf3; --dim:#8b97a5;
          --cyan:#19b8e6; --amber:#f5b942; --red:#ef5350; }
  * { box-sizing:border-box; -webkit-tap-highlight-color:transparent; }
  body { margin:0; background:var(--bg); color:var(--txt);
         font:16px/1.4 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
         touch-action:manipulation; user-select:none; -webkit-user-select:none; }
  header { display:flex; align-items:center; gap:10px; padding:12px 16px; border-bottom:1px solid var(--line); }
  header h1 { font-size:17px; margin:0; font-weight:600; }
  #status { margin-left:auto; font-size:13px; color:var(--dim); }
  #status.ok { color:#4cd97b; } #status.bad { color:var(--red); }
  main { max-width:520px; margin:0 auto; padding:14px 14px 28px; display:grid; gap:14px; }
  section { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:12px; }
  section h2 { font-size:12px; letter-spacing:.12em; color:var(--dim); margin:0 0 10px; font-weight:600; }
  .dpad { display:grid; grid-template-columns:repeat(3,1fr); grid-template-rows:repeat(3,1fr);
          gap:8px; width:min(300px,84vw); aspect-ratio:1; margin:0 auto; }
  button { border:1px solid var(--line); background:#1f2630; color:var(--txt); border-radius:12px;
           font:600 15px/1 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
           padding:14px 10px; cursor:pointer; transition:transform .05s, background .05s; }
  button:active, button.down { background:#2b3542; transform:scale(.96); }
  button:disabled { opacity:.45; }
  .dpad button { font-size:22px; }
  .dpad .center { background:var(--cyan); color:#06222c; border-color:transparent; font-size:14px; }
  .row { display:grid; gap:8px; }
  .row.c2 { grid-template-columns:1fr 1fr; } .row.c3 { grid-template-columns:repeat(3,1fr); }
  .row.c5 { grid-template-columns:repeat(5,1fr); }
  .pill { font-size:14px; }
  .pill.on { background:var(--cyan); color:#06222c; border-color:transparent; }
  .ret { background:#2a1f1f; border-color:#4a2a2a; }
  .shutter { display:grid; grid-template-columns:1fr 1.6fr; gap:10px; align-items:stretch; }
  .shutter button { padding:22px 10px; font-size:15px; }
  #half { background:#3a2d12; border-color:#6b4d16; }
  #full { background:#4a1515; border-color:#8a2424; font-size:16px; }
  .hint { color:var(--dim); font-size:12px; margin-top:8px; }
  #log { font-size:12px; color:var(--dim); min-height:1em; margin-top:4px; word-break:break-all; }
</style></head>
<body>
<header><h1>S5M2 遥控</h1><span id="status">连接中…</span></header>
<main>
  <section>
    <h2>方向 / 菜单</h2>
    <div class="dpad">
      <span></span><button data-tap="up">▲</button><span></span>
      <button data-tap="left">◀</button><button class="center" data-tap="menu">MENU<br>SET</button><button data-tap="right">▶</button>
      <span></span><button data-tap="down">▼</button><span></span>
    </div>
    <div class="row c3" style="margin-top:10px">
      <button class="ret" data-tap="return">RETURN</button>
      <button data-tap="quick">QUICK</button>
      <button data-tap="playback">▶ 回放</button>
    </div>
    <div class="row c5" style="margin-top:8px">
      <button data-repeat="up">▲▲</button><button data-repeat="left">◀◀</button><span></span>
      <button data-repeat="right">▶▶</button><button data-repeat="down">▼▼</button>
    </div>
    <div class="hint">双箭头 = 连发 5 格，用于快速滚动。长按方向键可持续移动。</div>
  </section>

  <section>
    <h2>快门（按住）</h2>
    <div class="shutter">
      <button id="half" data-hold="half">半按<br>对焦</button>
      <button id="full" data-hold="full">FULL　拍摄</button>
    </div>
  </section>

  <section>
    <h2>模式拨盘</h2>
    <div class="row c5">
      <button class="pill" data-mode="video">录像</button><button class="pill" data-mode="p">P</button>
      <button class="pill" data-mode="a">A</button><button class="pill" data-mode="s">S</button>
      <button class="pill" data-mode="m">M</button>
    </div>
    <div class="row c2" style="margin-top:8px">
      <button class="pill" data-drive="1">驱动 1</button><button class="pill" data-drive="2">驱动 2</button>
    </div>
  </section>

  <section>
    <h2>快捷键（电脑上也可直接在 QEMU 窗口按）</h2>
    <div class="hint">方向键 = 拨盘　Enter = MENU/SET　Esc = RETURN　Tab = QUICK　空格 = 半按　F = 快门<br>
      Backspace = 回放　V/P/A/S/M = 模式拨盘　鼠标左键 = MENU/SET　右键 = RETURN　滚轮 = 拨盘</div>
    <div id="log"></div>
  </section>
</main>
<script>
(() => {
  const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
  const log = m => { $('#log').textContent = m; };
  let ok = false;
  async function status() {
    try { const r = await fetch('/api/status'); const j = await r.json(); ok = j.qmp;
      const el = $('#status'); el.textContent = ok ? '已连接 QEMU' : '未连接：请先启动 run.cmd --camera-ui';
      el.className = ok ? 'ok' : 'bad'; } catch (e) { ok = false; $('#status').textContent = '服务离线'; $('#status').className = 'bad'; }
    setTimeout(status, 2000);
  }
  async function post(url, body) {
    try { const r = await fetch(url, {method:'POST', headers:{'content-type':'application/json'}, body:JSON.stringify(body||{})});
      const j = await r.json(); if (j.error) log('错误: ' + j.error); else log(j.note || ''); return j; }
    catch (e) { log('请求失败: ' + e); }
  }
  // Tap: press for ~100 ms, or hold while the finger stays down.
  function press(qcode, ms) { return post('/api/tap', {qcode, ms}); }
  $$('[data-tap]').forEach(b => {
    let timer = null, long = false;
    const q = b.dataset.tap;
    const start = e => { e.preventDefault(); b.classList.add('down'); long = false;
      timer = setTimeout(() => { long = true; post('/api/down', {qcode:q}); }, 350); };
    const end = e => { e.preventDefault(); b.classList.remove('down'); clearTimeout(timer);
      if (long) post('/api/up', {qcode:q}); else press(q); };
    b.addEventListener('pointerdown', start); b.addEventListener('pointerup', end);
    b.addEventListener('pointerleave', end); b.addEventListener('pointercancel', end);
  });
  $$('[data-repeat]').forEach(b => b.addEventListener('click', async () => {
    for (let i = 0; i < 5; i++) { await press(b.dataset.repeat, 60); await new Promise(r => setTimeout(r, 90)); }
  }));
  $$('[data-hold]').forEach(b => {
    const q = b.dataset.hold;
    b.addEventListener('pointerdown', e => { e.preventDefault(); b.classList.add('down'); post('/api/down', {qcode:q}); });
    const up = e => { e.preventDefault(); b.classList.remove('down'); post('/api/up', {qcode:q}); };
    b.addEventListener('pointerup', up); b.addEventListener('pointerleave', up); b.addEventListener('pointercancel', up);
  });
  $$('[data-mode]').forEach(b => b.addEventListener('click', async () => {
    $$('[data-mode]').forEach(x => x.classList.remove('on')); b.classList.add('on'); await press(b.dataset.mode); }));
  $$('[data-drive]').forEach(b => b.addEventListener('click', async () => {
    $$('[data-drive]').forEach(x => x.classList.remove('on')); b.classList.add('on'); await press(b.dataset.drive); }));
  // Keyboard on the page itself, for use on a PC.
  const KEYS = {ArrowUp:'up', ArrowDown:'down', ArrowLeft:'left', ArrowRight:'right', Enter:'menu', Escape:'return',
                Tab:'quick', ' ':'half', f:'full', Backspace:'playback', v:'video', p:'p', a:'a', s:'s', m:'m'};
  addEventListener('keydown', e => { if (e.repeat) return; const k = KEYS[e.key]; if (!k) return; e.preventDefault();
    if (k === 'half' || k === 'full') post('/api/down', {qcode: k === 'half' ? 'spc' : 'f'}); else press(k); });
  addEventListener('keyup', e => { const k = KEYS[e.key]; if (k === 'half' || k === 'full') post('/api/up', {qcode: k === 'half' ? 'spc' : 'f'}); });
  document.addEventListener('contextmenu', e => e.preventDefault());
  status();
})();
</script>
</body></html>
"""


class Qmp:
    """Single-connection QMP client; reconnects whenever the emulator restarts."""

    def __init__(self, port):
        self.port = port
        self.lock = threading.Lock()
        self.sock = None
        self.buf = b""

    def _recv_line(self):
        while b"\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("qmp closed")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return line

    def _connect(self):
        self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        self.sock.settimeout(3)
        self.buf = b""
        self._recv_line()                       # greeting
        self.cmd("qmp_capabilities")

    def cmd(self, execute, **arguments):
        msg = {"execute": execute}
        if arguments:
            msg["arguments"] = arguments
        self.sock.sendall((json.dumps(msg) + "\r\n").encode())
        while True:
            line = self._recv_line()
            if not line.strip():
                continue
            reply = json.loads(line)
            if "error" in reply:
                raise RuntimeError(reply["error"].get("desc", str(reply["error"])))
            if "return" in reply:
                return reply["return"]               # skip asynchronous events

    def execute(self, execute, **arguments):
        with self.lock:
            try:
                if self.sock is None:
                    self._connect()
                return self.cmd(execute, **arguments)
            except (OSError, ConnectionError, RuntimeError):
                self.sock = None
                self._connect()                      # retry once (fresh emulator)
                return self.cmd(execute, **arguments)

    def alive(self):
        try:
            self.execute("query-status")
            return True
        except Exception:
            return False


def send_key(qmp, qcode, down):
    qmp.execute("input-send-event", events=[{
        "type": "key", "data": {"down": bool(down), "key": {"type": "qcode", "data": qcode}}}])
    return qcode


class Handler(BaseHTTPRequestHandler):
    qmp = None
    html = PAGE.encode("utf-8")

    def log_message(self, fmt, *args):          # keep the console quiet
        pass

    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(self.html)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(self.html)
        elif self.path == "/api/status":
            self._json({"qmp": self.qmp.alive()})
        elif self.path == "/api/screendump":
            self._screendump()
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json({"error": "bad json"}, 400)
        if self.path == "/api/screendump":
            return self._screendump()
        name = str(body.get("qcode", "")).strip()
        qcode = NAME_TO_QCODE.get(name)
        if not qcode:
            return self._json({"error": f"unknown key {name!r}"}, 400)
        try:
            if self.path == "/api/tap":
                ms = max(40, min(int(body.get("ms", 100)), 3000))
                send_key(self.qmp, qcode, True)
                time.sleep(ms / 1000.0)
                send_key(self.qmp, qcode, False)
                return self._json({"note": f"按下 {qcode} {ms} ms"})
            if self.path == "/api/down":
                send_key(self.qmp, qcode, True)
                return self._json({"note": f"按住 {qcode}"})
            if self.path == "/api/up":
                send_key(self.qmp, qcode, False)
                return self._json({"note": f"松开 {qcode}"})
        except Exception as exc:                   # emulator not running / QMP down
            return self._json({"error": f"QMP 失败: {exc}"}, 502)
        if self.path == "/api/screendump":
            return self._screendump()
        return self._json({"error": "not found"}, 404)

    def _screendump(self):
        """CRC of the current screen via QMP screendump (diagnostics / latency tests)."""
        # QEMU on Windows cannot open non-ASCII paths, so avoid %TEMP% under a
        # Chinese user profile and use the always-ASCII Public folder instead.
        base = os.environ.get("PUBLIC") or tempfile.gettempdir()
        path = os.path.join(base, "s5m2-remote-screen.ppm")
        try:
            self.qmp.execute("screendump", filename=path)
            with open(path, "rb") as f:
                data = f.read()
            return self._json({"crc": zlib.crc32(data) & 0xffffffff, "bytes": len(data)})
        except Exception as exc:
            return self._json({"error": f"screendump 失败: {exc}"}, 502)


def lan_addresses():
    out = []
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("10.255.255.255", 1))     # never sends; just picks an interface
        out.append(probe.getsockname()[0])
        probe.close()
    except OSError:
        pass
    return out


def say(*parts):
    """print() that survives a missing/redirected console (e.g. started from a service)."""
    try:
        print(*parts, flush=True)
    except (OSError, ValueError):
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--qmp-port", type=int, default=int(os.environ.get("S5M2_QMP_PORT", "4444")))
    ap.add_argument("--http-port", type=int, default=int(os.environ.get("S5M2_REMOTE_PORT", "8765")))
    ap.add_argument("--lan", action="store_true", help="also listen on LAN so a phone can connect")
    ap.add_argument("--no-launch", action="store_true",
                    help="do not start run.cmd --camera-ui when the emulator is not running")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()

    Handler.qmp = Qmp(a.qmp_port)
    if not a.no_launch and not Handler.qmp.alive():
        run_cmd = os.path.join(HERE, "run.cmd")
        if not os.path.isfile(run_cmd):
            sys.exit(f"web-remote: {run_cmd} not found")
        say("web-remote: emulator not running, starting run.cmd --camera-ui ...")
        subprocess.Popen(["cmd", "/d", "/c", run_cmd, "--camera-ui"], cwd=HERE,
                        creationflags=subprocess.CREATE_NEW_CONSOLE)
        for _ in range(60):                     # the emulator opens QMP within seconds
            time.sleep(1)
            if Handler.qmp.alive():
                break
    bind = "0.0.0.0" if a.lan else "127.0.0.1"
    try:
        httpd = ThreadingHTTPServer((bind, a.http_port), Handler)
    except OSError as exc:
        sys.exit(f"web-remote: cannot listen on {bind}:{a.http_port}: {exc}")
    url = f"http://127.0.0.1:{a.http_port}/"
    say(f"web-remote: page     {url}")
    if a.lan:
        for ip in lan_addresses():
            say(f"web-remote: phone    http://{ip}:{a.http_port}/  (same Wi-Fi)")
    say(f"web-remote: QMP      127.0.0.1:{a.qmp_port}  "
          f"({'connected' if Handler.qmp.alive() else 'waiting for run.cmd --camera-ui'})")
    say("web-remote: Ctrl+C to stop")
    if not a.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
