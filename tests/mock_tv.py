#!/usr/bin/env python3
"""
Mock Samsung TV - a sandbox that stands in for the real QA65S95HXULXL.
Standard library only.

  py tests\\mock_tv.py            start it (prints everything the "TV" does)
  py tv_remote.py --mock mute     drive it from another terminal

Recorded from the real TV on 18 Nov 2026 and copied here:
  - GET /api/v2/ device info on 8001 (http) and 8002 (https, self-signed)
  - GET /api/v2/applications/<id>: 200 with app JSON, or 404 JSON
  - ws://:8001 channel: "ms.channel.unauthorized", then close 1005 "notack"
  - wss://:8002 with a paired token: "ms.channel.connect" (client list, no
    data.token), then a ping (payload 0x00) every 6 s and nothing else
  - "ed.installedApp.get" gets no reply; keys get no reply

Assumed, NOT yet checked on the real TV (fix here when checked):
  - deny on the Allow prompt answers like 8001 does (unauthorized + close)
  - an unpaired client in standby gets no answer (the prompt can't show)
  - a paired client can connect in standby and KEY_POWER wakes the TV
  - "ed.apps.launch" gets no reply
  - volume starts at 20; vol+/vol- unmute
"""
import base64
import hashlib
import json
import os
import random
import socket
import ssl
import struct
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
CHANNEL = "/api/v2/channels/samsung.remote.control"
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

# Fake on purpose: with the real MAC, "on" against the mock would wake the real TV.
MOCK_MAC = "02:00:00:00:00:01"
MOCK_ID = "uuid:00000000-0000-4000-8000-00000000mock"

# id -> (name, version), as the real TV reports them. Spotify's old id is a 404 there.
APPS = {
    "111299001912": ("YouTube", "2.1.527"),
    "3201907018807": ("Netflix", "90.25.23030"),
    "3201910019365": ("Prime Video", "5.3.23"),
    "3201807016597": ("Apple TV", "17.0.0"),
}


class MockTV:
    # shortcut: ports are fixed because tv_remote.py hardcodes 8001/8002,
    # make both configurable if two mocks ever need to run at once
    def __init__(self, host="127.0.0.1", allow=True, ping_interval=6.0, log=None):
        self.host = host
        self.allow = allow              # what "the viewer" answers on the Allow prompt
        self.ping_interval = ping_interval
        self.log = log or (lambda msg: None)
        self.power = "on"
        self.volume = 20
        self.muted = False
        self.app = None                 # id of the app on screen
        self.tokens = set()             # paired devices
        self.keys = []                  # every key code received, in order
        self.prompts = 0                # how many times the Allow prompt was shown
        self.pongs = 0
        self.clients = set()
        self._servers = []
        self._wol = None

    # ---------------------------------------------------------- lifecycle
    def start(self):
        for port, secure in ((8001, False), (8002, True)):
            httpd = _Server((self.host, port), _Handler)
            httpd.tv, httpd.secure = self, secure
            if secure:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(os.path.join(HERE, "mock_cert.pem"),
                                    os.path.join(HERE, "mock_key.pem"))
                # handshake in the handler thread, so one bad client can't stall accept()
                httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True,
                                               do_handshake_on_connect=False)
            threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05},
                             daemon=True).start()
            self._servers.append(httpd)
        try:  # Wake-on-LAN listener
            self._wol = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._wol.bind(("", 9))
            threading.Thread(target=self._wol_loop, daemon=True).start()
        except OSError as e:
            self._wol = None
            self.log(f"Wake-on-LAN listener off (UDP 9: {e})")
        return self

    def stop(self):
        self.drop_clients()
        for httpd in self._servers:
            httpd.shutdown()
            httpd.server_close()
        self._servers = []
        if self._wol:
            self._wol.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    def drop_clients(self):
        """Cut every remote connection, as when the TV sleeps or Wi-Fi blips."""
        for c in list(self.clients):
            c.drop()

    # ---------------------------------------------------------- behaviour
    def press(self, key):
        self.keys.append(key)
        if key == "KEY_POWER":
            self.power = "standby" if self.power == "on" else "on"
        elif self.power != "on":
            return self.log(f"{key} ignored (standby)")
        elif key == "KEY_MUTE":
            self.muted = not self.muted
        elif key in ("KEY_VOLUP", "KEY_VOLDOWN"):
            self.volume = max(0, min(100, self.volume + (1 if key == "KEY_VOLUP" else -1)))
            self.muted = False
        self.log(f"{key:<12} -> {self.status()}")

    def launch(self, app_id):
        if app_id not in APPS:
            return self.log(f"launch {app_id}: not installed, ignored")
        if self.power == "on":
            self.app = app_id
        self.log(f"launch {APPS[app_id][0]} -> {self.status()}")

    def status(self):
        app = APPS[self.app][0] if self.app else "none"
        return (f"power={self.power} volume={self.volume}"
                f"{' (muted)' if self.muted else ''} app={app}")

    def device_json(self, port):
        scheme = "https" if port == 8002 else "http"
        device = {
            "EdgeBlendingSupport": "false", "EdgeBlendingSupportGroup": "0",
            "FrameTVSupport": "false", "GamePadSupport": "true", "ImeSyncedSupport": "true",
            "Language": "en_GB", "OS": "Tizen", "PowerState": self.power,
            "TokenAuthSupport": "true", "VoiceSupport": "true", "WallScreenRatio": "-1",
            "WallService": "false", "countryCode": "IN", "description": "Samsung DTV RCR",
            "developerIP": "0.0.0.0", "developerMode": "0", "duid": MOCK_ID,
            "firmwareVersion": "Unknown", "id": MOCK_ID, "ip": self.host,
            "model": "26_RSM_QD_ATA", "modelName": "QA65S95HXULXL",
            "mouseWheelSupport": "false",
            "name": "65&quot; OLED",  # the real TV sends the HTML entity literally
            "networkType": "wireless", "resolution": "3840x2160",
            "smartHubAgreement": "true", "ssid": "02:00:00:00:00:02",
            "type": "Samsung SmartTV", "udn": MOCK_ID, "wifiMac": MOCK_MAC,
        }
        return {
            "device": device, "id": MOCK_ID,
            "isSupport": json.dumps({
                "DMP_DRM_PLAYREADY": "false", "DMP_DRM_WIDEVINE": "false",
                "DMP_available": "true", "EDEN_available": "true", "FrameTVSupport": "false",
                "ImeSyncedSupport": "true", "TokenAuthSupport": "true",
                "remote_available": "true", "remote_fourDirections": "true",
                "remote_touchPad": "true", "remote_voiceControl": "true"}) + "\n",
            "name": device["name"], "remote": "1.0", "type": "Samsung SmartTV",
            "uri": f"{scheme}://{self.host}:{port}/api/v2/", "version": "2.0.25",
        }

    def _wol_loop(self):
        magic = b"\xff" * 6 + bytes.fromhex(MOCK_MAC.replace(":", "")) * 16
        while True:
            try:
                data, _ = self._wol.recvfrom(1024)
            except OSError:
                return  # socket closed by stop()
            if data == magic and self.power != "on":
                self.power = "on"
                self.log(f"Wake-on-LAN  -> {self.status()}")


class _Server(ThreadingHTTPServer):
    # On Windows the default (True) lets two mocks share a port, and clients then reach
    # either one at random. False makes the second mock fail to start instead.
    allow_reuse_address = False


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    @property
    def tv(self):
        return self.server.tv

    # ---------------------------------------------------------- REST
    def do_GET(self):
        url = urlparse(self.path)
        if url.path == CHANNEL and self.headers.get("Upgrade", "").lower() == "websocket":
            return self._websocket(parse_qs(url.query))
        if url.path == "/api/v2/":
            return self._json(200, self.tv.device_json(self.server.server_port))
        if url.path.startswith("/api/v2/applications/"):
            app_id = url.path.rsplit("/", 1)[1]
            if app_id not in APPS:
                return self._json(404, {"code": 404, "message": "Not found error.",
                                        "status": 404})
            name, version = APPS[app_id]
            on_screen = self.tv.app == app_id
            return self._json(200, {"id": app_id, "name": name, "running": on_screen,
                                    "version": version, "visible": on_screen})
        code = 401 if url.path == "/" else 404
        self._reply(code, f"<html><body>{code}</body></html>".encode(), "text/html")

    def _json(self, code, obj):
        self._reply(code, json.dumps(obj, separators=(",", ":")).encode() + b"\n",
                    "application/json; charset=utf-8")

    def _reply(self, code, body, ctype):
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---------------------------------------------------------- WebSocket
    def _websocket(self, query):
        self.close_connection = True
        self.buf = b""
        self.dropped = threading.Event()
        self.next_ping = None  # set once the client is authorized
        accept = base64.b64encode(hashlib.sha1(
            (self.headers["Sec-WebSocket-Key"] + WS_GUID).encode()).digest()).decode()
        self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        tv = self.tv
        if not self.server.secure:
            return self._refuse()

        name = query.get("name", [""])[0].replace(" ", "+")  # parse_qs turns base64 "+" into " "
        token = query.get("token", [None])[0]
        attributes = {"name": name}
        if token:
            attributes["token"] = token
        new_token = None
        authorized = token in tv.tokens
        if not authorized and tv.power == "on":  # the Allow prompt needs the screen on
            tv.prompts += 1
            try:
                who = base64.b64decode(name + "==").decode(errors="ignore")
            except ValueError:
                who = name
            tv.log(f"Allow prompt for '{who}' -> {'Allow' if tv.allow else 'Deny'}")
            if not tv.allow:
                return self._refuse()
            new_token = str(random.randint(10000000, 99999999))
            tv.tokens.add(new_token)
            authorized = True

        tv.clients.add(self)
        # short read timeout: one thread per client both reads and pings, and notices drop()
        self.connection.settimeout(0.02)
        try:
            if authorized:
                cid = str(uuid.uuid4())
                data = {"clients": [{"attributes": attributes,
                                     "connectTime": int(time.time() * 1000),
                                     "deviceName": name, "id": cid, "isHost": False}],
                        "id": cid}
                if new_token:
                    data["token"] = new_token
                self._send({"data": data, "event": "ms.channel.connect"})
                self.next_ping = time.time() + tv.ping_interval
            while True:
                opcode, payload = self._read_frame()
                if opcode == 0x8:
                    self._frame(payload[:2], 0x8)
                    return
                if opcode == 0x9:
                    self._frame(payload, 0xA)
                elif opcode == 0xA:
                    tv.pongs += 1
                elif opcode == 0x1 and authorized:
                    self._on_message(payload)
        except (OSError, ValueError):
            pass  # client went away or sent garbage
        finally:
            tv.clients.discard(self)

    def _on_message(self, payload):
        msg = json.loads(payload)
        params = msg.get("params") or {}
        if msg.get("method") == "ms.remote.control":
            if params.get("TypeOfRemote") == "SendRemoteKey" and params.get("Cmd") == "Click":
                self.tv.press(params.get("DataOfCmd"))
        elif msg.get("method") == "ms.channel.emit" and params.get("event") == "ed.apps.launch":
            self.tv.launch((params.get("data") or {}).get("appId"))
        # anything else, including ed.installedApp.get: the real TV says nothing

    def _refuse(self):
        try:
            self._send({"event": "ms.channel.unauthorized"})
            time.sleep(0.25)
            self._frame(struct.pack(">H", 1005) + b"notack", 0x8)
        except OSError:
            pass

    def drop(self):
        self.dropped.set()  # the client's own thread sees this and hangs up

    def _send(self, obj):
        self._frame(json.dumps(obj, separators=(",", ":")).encode(), 0x1)

    def _frame(self, data, opcode):
        n = len(data)
        size = bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n)
        self.wfile.write(bytes([0x80 | opcode]) + size + data)

    def _exact(self, n):
        # reads the socket directly (not rfile): a timeout would poison the buffered reader
        while len(self.buf) < n:
            if self.dropped.is_set():
                raise ConnectionError("dropped by the TV")
            if self.next_ping and time.time() >= self.next_ping:
                self._frame(b"\x00", 0x9)
                self.next_ping += self.tv.ping_interval
            try:
                chunk = self.connection.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                raise ConnectionError("client closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _read_frame(self):
        b1, b2 = self._exact(2)
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._exact(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._exact(8))[0]
        if not b2 & 0x80:
            raise ConnectionError("client frames must be masked")
        mask = self._exact(4)
        return b1 & 0x0F, bytes(b ^ mask[i % 4] for i, b in enumerate(self._exact(n)))


if __name__ == "__main__":
    tv = MockTV(log=lambda msg: print(f"[mock TV] {msg}", flush=True)).start()
    print("Mock Samsung TV running on 127.0.0.1 (8001 http/ws, 8002 https/wss).\n"
          "In another terminal:  py tv_remote.py --mock        (or --mock serve)\n"
          f"State: {tv.status()}\nCtrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        tv.stop()
