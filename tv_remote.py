#!/usr/bin/env python3
"""
Samsung TV Remote  (Tizen TVs, 2016+)
-------------------------------------
Control your Samsung TV over Wi-Fi from your PC, or from your phone's browser.
Python 3.8+, standard library only - nothing to pip install.

  python tv_remote.py                 interactive mode (type commands)
  python tv_remote.py vol+ 5          one-shot command
  python tv_remote.py serve           phone remote at http://<your-PC-IP>:8080
  python tv_remote.py --ip 192.168.1.20 ...   use a different TV

First run: the TV shows an "Allow" prompt - accept it with the TV remote.
The pairing token is saved in tv_config.json next to this script.
"""
import argparse
import atexit
import base64
import json
import os
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "tv_config.json")
DEFAULT_IP = "192.168.1.5"
REMOTE_NAME = "PC Remote"  # shown on the TV's Allow prompt

KEYS = {
    "power": "KEY_POWER", "off": "KEY_POWER",
    "vol+": "KEY_VOLUP", "volup": "KEY_VOLUP",
    "vol-": "KEY_VOLDOWN", "voldown": "KEY_VOLDOWN",
    "mute": "KEY_MUTE",
    "ch+": "KEY_CHUP", "ch-": "KEY_CHDOWN",
    "up": "KEY_UP", "down": "KEY_DOWN", "left": "KEY_LEFT", "right": "KEY_RIGHT",
    "ok": "KEY_ENTER", "enter": "KEY_ENTER",
    "back": "KEY_RETURN", "home": "KEY_HOME", "source": "KEY_SOURCE",
    "menu": "KEY_MENU", "guide": "KEY_GUIDE",
    "play": "KEY_PLAY", "pause": "KEY_PAUSE", "stop": "KEY_STOP",
    "ff": "KEY_FF", "rew": "KEY_REWIND",
    "hdmi1": "KEY_HDMI1", "hdmi2": "KEY_HDMI2", "hdmi3": "KEY_HDMI3", "hdmi4": "KEY_HDMI4",
}
APPS = {
    "netflix": "3201907018807",
    "youtube": "111299001912",
    "prime": "3201910019365",
    "spotify": "3201606009684",
    "appletv": "3201807016597",
}

HELP = """Commands:
  on                      wake the TV from standby (Wake-on-LAN)
  power | off             power button
  vol+ [n] | vol- [n]     volume up/down (optional repeat count)
  mute | ch+ | ch-
  up down left right ok back home source menu
  play pause stop ff rew
  hdmi1 .. hdmi4
  netflix youtube prime spotify appletv
  apps                    list installed apps with their IDs
  app <id>                open any app by ID
  KEY_XXXX [n]            send any raw Samsung key code
  info                    TV details
  help | quit"""

_no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ------------------------------------------------------------------ config
def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def http_json(url, timeout=3):
    with _no_proxy.open(url, timeout=timeout) as r:
        return json.loads(r.read())


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# ------------------------------------------------------------------ minimal WebSocket client
class WebSocket:
    def __init__(self, host, port, path, secure, timeout=10):
        sock = socket.create_connection((host, port), timeout=timeout)
        if secure:
            # The TV uses a self-signed certificate; this is a LAN-only connection.
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            sock = ctx.wrap_socket(sock, server_hostname=host)
        self.sock = sock
        self.buf = b""
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("TV closed the connection during handshake")
            resp += chunk
        head, self.buf = resp.split(b"\r\n\r\n", 1)
        status = head.split(b"\r\n")[0].decode(errors="ignore")
        if " 101 " not in status + " ":
            raise ConnectionError(f"WebSocket handshake failed: {status}")

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("Connection closed by TV")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, payload, opcode=0x1):
        data = payload.encode() if isinstance(payload, str) else payload
        n = len(data)
        header = bytes([0x80 | opcode])
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(header + mask + masked)

    def recv(self, timeout=None):
        deadline = None if timeout is None else time.time() + timeout
        while True:
            if deadline is not None:
                left = deadline - time.time()
                if left <= 0:
                    raise socket.timeout("timed out")
                self.sock.settimeout(left)
            else:
                self.sock.settimeout(None)
            b1, b2 = self._read(2)
            opcode, n = b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b2 & 0x80 else None
            data = self._read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:
                raise ConnectionError("TV closed the connection")
            if opcode == 0x9:  # ping
                self.send(data, 0xA)
                continue
            if opcode in (0x0, 0x1, 0x2):
                return data.decode(errors="ignore")

    def close(self):
        try:
            self.send(b"", 0x8)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ------------------------------------------------------------------ TV
class SamsungTV:
    def __init__(self, cfg, log=print):
        self.cfg = cfg
        self.ws = None
        self.lock = threading.RLock()
        self.log = log

    @property
    def ip(self):
        return self.cfg["ip"]

    def device_info(self):
        return http_json(f"http://{self.ip}:8001/api/v2/").get("device", {})

    def _remember_mac(self):
        if self.cfg.get("mac"):
            return
        try:
            mac = self.device_info().get("wifiMac")
        except Exception:
            return
        if mac:
            self.cfg["mac"] = mac
            save_config(self.cfg)

    def connect(self):
        name = base64.b64encode(REMOTE_NAME.encode()).decode()
        path = f"/api/v2/channels/samsung.remote.control?name={name}"
        if self.cfg.get("token"):
            path += f"&token={self.cfg['token']}"
        try:
            ws = WebSocket(self.ip, 8002, path, secure=True)
        except (OSError, ssl.SSLError, ConnectionError):
            ws = WebSocket(self.ip, 8001, path, secure=False)  # older TVs

        if not self.cfg.get("token"):
            self.log("Look at your TV and choose 'Allow' (waiting up to 30 s)...")
        deadline = time.time() + 30
        try:
            while True:
                msg = json.loads(ws.recv(timeout=max(1, deadline - time.time())))
                event = msg.get("event")
                if event == "ms.channel.connect":
                    token = (msg.get("data") or {}).get("token")
                    if token and token != self.cfg.get("token"):
                        self.cfg["token"] = token
                        save_config(self.cfg)
                    break
                if event == "ms.channel.unauthorized":
                    raise PermissionError(
                        "The TV refused the connection. On the TV go to Settings > General > "
                        "External Device Manager > Device Connection Manager, allow 'PC Remote', "
                        "then try again."
                    )
                if time.time() > deadline:
                    raise TimeoutError
        except (socket.timeout, TimeoutError):
            ws.close()
            raise TimeoutError("No answer from the TV. Did you press 'Allow' on the TV?")
        self.ws = ws
        self._remember_mac()

    def _send(self, obj):
        with self.lock:
            for attempt in (1, 2):
                try:
                    if self.ws is None:
                        self.connect()
                    self.ws.send(json.dumps(obj))
                    return
                except (OSError, ConnectionError):
                    if self.ws:
                        self.ws.close()
                    self.ws = None
                    if attempt == 2:
                        raise

    def key(self, code, times=1):
        for i in range(times):
            self._send({"method": "ms.remote.control", "params": {
                "Cmd": "Click", "DataOfCmd": code, "Option": "false",
                "TypeOfRemote": "SendRemoteKey"}})
            if i < times - 1:
                time.sleep(0.15)

    def launch(self, app_id):
        self._send({"method": "ms.channel.emit", "params": {
            "event": "ed.apps.launch", "to": "host",
            "data": {"appId": app_id, "action_type": "DEEP_LINK"}}})

    def installed_apps(self):
        with self.lock:
            self._send({"method": "ms.channel.emit", "params": {
                "event": "ed.installedApp.get", "to": "host"}})
            deadline = time.time() + 6
            while time.time() < deadline:
                try:
                    msg = json.loads(self.ws.recv(timeout=max(0.5, deadline - time.time())))
                except socket.timeout:
                    break
                if msg.get("event") == "ed.installedApp.get":
                    return (msg.get("data") or {}).get("data", [])
        return []

    def wake(self):
        mac = self.cfg.get("mac")
        if not mac:
            raise RuntimeError("TV's MAC address isn't known yet. Run any command once while "
                               "the TV is on, then 'on' will work.")
        hexmac = mac.replace(":", "").replace("-", "")
        packet = b"\xff" * 6 + bytes.fromhex(hexmac) * 16
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        subnet_bcast = ".".join(self.ip.split(".")[:3] + ["255"])
        for _ in range(3):
            for target in ("255.255.255.255", subnet_bcast):
                for port in (9, 7):
                    try:
                        s.sendto(packet, (target, port))
                    except OSError:
                        pass
            time.sleep(0.1)
        s.close()


# ------------------------------------------------------------------ commands
def run_command(tv, text):
    parts = text.strip().split()
    if not parts:
        return ""
    cmd = parts[0].lower()
    count = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
    count = max(1, min(count, 50))

    if cmd in ("help", "?"):
        return HELP
    if cmd in ("on", "wake"):
        tv.wake()
        return "Wake signal sent. The TV should turn on in a few seconds."
    if cmd == "info":
        d = tv.device_info()
        return (f"{d.get('name')} | model {d.get('modelName')} | power {d.get('PowerState')} | "
                f"MAC {d.get('wifiMac')} | IP {tv.ip}")
    if cmd == "apps":
        apps = tv.installed_apps()
        if not apps:
            return "The TV didn't return an app list."
        return "\n".join(f"  {a.get('name'):<28} {a.get('appId')}" for a in apps)
    if cmd == "app" and len(parts) > 1:
        tv.launch(parts[1])
        return f"Opening app {parts[1]}"
    if cmd in APPS:
        tv.launch(APPS[cmd])
        return f"Opening {cmd.title()}"
    if cmd in KEYS:
        tv.key(KEYS[cmd], count)
        return f"{cmd}" + (f" x{count}" if count > 1 else "")
    if cmd.upper().startswith("KEY_"):
        tv.key(cmd.upper(), count)
        return f"{cmd.upper()}" + (f" x{count}" if count > 1 else "")
    return f"Unknown command '{cmd}'. Type 'help'."


# ------------------------------------------------------------------ phone web remote
PAGE = r"""<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,user-scalable=no">
<title>TV Remote</title><style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;font-family:system-ui,sans-serif;background:#111;color:#eee;display:flex;justify-content:center}
.wrap{width:100%;max-width:380px;padding:16px}
h1{font-size:16px;font-weight:600;margin:4px 0 14px;color:#aaa;text-align:center}
.row{display:grid;gap:10px;margin-bottom:10px}
.c2{grid-template-columns:1fr 1fr}.c3{grid-template-columns:repeat(3,1fr)}.c4{grid-template-columns:repeat(4,1fr)}
button{border:0;border-radius:14px;padding:16px 0;font-size:16px;background:#262626;color:#eee}
button:active{background:#3a3a3a;transform:scale(.97)}
.pw{background:#5a1d1d}.on{background:#1d4a2a}.ok{background:#2b3f66;border-radius:50%;aspect-ratio:1}
.pad{grid-template-columns:repeat(3,1fr);align-items:center}
.app{font-size:14px}.nf{background:#5c0d10}.yt{background:#4d1010}.pv{background:#0f3550}
#st{font-size:13px;color:#888;text-align:center;min-height:18px;margin-top:6px}
</style></head><body><div class="wrap">
<h1>Samsung TV &middot; __IP__</h1>
<div class="row c2"><button class="on" data-c="on">On</button><button class="pw" data-c="power">Power</button></div>
<div class="row c3"><button data-c="vol+">Vol +</button><button data-c="mute">Mute</button><button data-c="ch+">Ch +</button></div>
<div class="row c3"><button data-c="vol-">Vol &minus;</button><button data-c="source">Source</button><button data-c="ch-">Ch &minus;</button></div>
<div class="row pad"><span></span><button data-c="up">&#9650;</button><span></span>
<button data-c="left">&#9664;</button><button class="ok" data-c="ok">OK</button><button data-c="right">&#9654;</button>
<span></span><button data-c="down">&#9660;</button><span></span></div>
<div class="row c3"><button data-c="back">Back</button><button data-c="home">Home</button><button data-c="menu">Menu</button></div>
<div class="row c4"><button data-c="rew">&#9194;</button><button data-c="play">&#9654;</button><button data-c="pause">&#10074;&#10074;</button><button data-c="ff">&#9193;</button></div>
<div class="row c2"><button data-c="hdmi1">HDMI 1</button><button data-c="hdmi2">HDMI 2</button></div>
<div class="row c3"><button class="app nf" data-c="netflix">Netflix</button><button class="app yt" data-c="youtube">YouTube</button><button class="app pv" data-c="prime">Prime</button></div>
<div id="st"></div></div>
<script>
const st=document.getElementById('st');
document.querySelectorAll('button[data-c]').forEach(b=>b.addEventListener('click',async()=>{
  st.textContent='...';
  try{const r=await fetch('/cmd',{method:'POST',body:b.dataset.c});const j=await r.json();
      st.textContent=j.msg;st.style.color=j.ok?'#888':'#e66';
      if(navigator.vibrate)navigator.vibrate(15);}
  catch(e){st.textContent='PC not reachable';st.style.color='#e66'}
}));
</script></body></html>"""


def serve(tv, port):
    page = PAGE.replace("__IP__", tv.ip).encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _reply(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._reply(200, page, "text/html; charset=utf-8")
            else:
                self._reply(404, b"not found", "text/plain")

        def do_POST(self):
            if self.path != "/cmd":
                return self._reply(404, b"not found", "text/plain")
            n = int(self.headers.get("Content-Length") or 0)
            text = self.rfile.read(min(n, 200)).decode(errors="ignore")
            try:
                out = {"ok": True, "msg": run_command(tv, text)}
            except Exception as e:
                out = {"ok": False, "msg": str(e)}
            self._reply(200, json.dumps(out).encode(), "application/json")

    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Phone remote running. On your phone (same Wi-Fi) open:\n\n"
          f"    http://{local_ip()}:{port}\n\nPress Ctrl+C to stop.")
    httpd.serve_forever()


# ------------------------------------------------------------------ main
def open_tv(ip=None, mock=False, log=print):
    """The TV from the saved config. mock=True means the mock TV (py tests/mock_tv.py)."""
    global CONFIG_PATH
    if mock:
        # separate config file: switching ip would otherwise wipe the real TV's token
        CONFIG_PATH = os.path.join(HERE, "tv_config.mock.json")
        ip = "127.0.0.1"
    cfg = load_config()
    if ip and ip != cfg.get("ip"):
        cfg = {"ip": ip}
    cfg.setdefault("ip", DEFAULT_IP)
    save_config(cfg)
    return SamsungTV(cfg, log)


def main():
    ap = argparse.ArgumentParser(description="Samsung TV remote over Wi-Fi")
    ap.add_argument("--ip", help=f"TV IP address (default: saved or {DEFAULT_IP})")
    ap.add_argument("--port", type=int, default=8080, help="port for 'serve' (default 8080)")
    ap.add_argument("--mock", action="store_true",
                    help="talk to the mock TV (py tests/mock_tv.py); the real TV's config is untouched")
    ap.add_argument("command", nargs="*", help="command to run, or 'serve'")
    args = ap.parse_args()

    tv = open_tv(args.ip, args.mock)
    atexit.register(lambda: tv.ws and tv.ws.close())

    if args.command and args.command[0] == "serve":
        try:
            tv.connect()  # pair up front so the Allow prompt appears now
        except Exception as e:
            print(f"Note: couldn't connect yet ({e}). Buttons will retry.")
        return serve(tv, args.port)

    if args.command:
        try:
            print(run_command(tv, " ".join(args.command)))
        except Exception as e:
            sys.exit(f"Error: {e}")
        return

    print(f"Samsung TV remote - {tv.ip}. Type 'help' for commands, 'quit' to exit.")
    while True:
        try:
            line = input("tv> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if line.lower() in ("quit", "exit", "q"):
            break
        try:
            out = run_command(tv, line)
            if out:
                print(out)
        except Exception as e:
            print(f"Error: {e}")


if __name__ == "__main__":
    main()
