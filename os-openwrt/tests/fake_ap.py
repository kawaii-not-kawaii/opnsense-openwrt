"""A fake OpenWrt AP: HTTPS server imitating uhttpd-mod-ubus + rpcd.

Response shapes follow uhttpd ubus.c (POST /ubus is its "legacy" mode) and
rpcd session.c:

- every call answers HTTP 200 with a JSON-RPC envelope;
- before a call reaches an object, uhttpd asks rpcd "session access"; an
  unknown or expired session, or an ACL without the call, gives
  {"error": {"code": -32002, "message": "Access denied"}};
- an unknown object gives -32000 "Object not found" (checked first);
- a call that ran gives "result": [status] or [status, {data}];
- session login with a wrong password gives "result": [6]
  (UBUS_STATUS_PERMISSION_DENIED); rpcd's uci plugin answers [6] for a
  config outside the session's "uci" ACL.

The null session 000...0 may only call session.access / session.login
(rpcd's "unauthenticated" ACL group).

Certificates are made at test time with the openssl command line; private
keys live only in a temporary directory.
"""

import json
import os
import secrets
import shutil
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NULL_SESSION = "0" * 32

BOARD = {
    "kernel": "6.12.58",
    "hostname": "ap-living",
    "system": "ARMv8 Processor rev 4",
    "model": "GL.iNet GL-MT6000",
    "board_name": "glinet,gl-mt6000",
    "rootfs_type": "squashfs",
    "release": {
        "distribution": "OpenWrt",
        "version": "25.12.0",
        "revision": "r32540-6c8a7f2b1e",
        "target": "mediatek/filogic",
        "description": "OpenWrt 25.12.0 r32540-6c8a7f2b1e",
        "builddate": "1764979200",
    },
}

UCI = {
    "system": {
        "cfg01e48a": {".anonymous": True, ".type": "system",
                      ".name": "cfg01e48a", ".index": 0,
                      "hostname": "ap-living", "timezone": "UTC",
                      "zonename": "UTC", "log_size": "128"},
    },
    "wireless": {
        "radio0": {".anonymous": False, ".type": "wifi-device",
                   ".name": "radio0", ".index": 0, "type": "mac80211",
                   "path": "platform/soc/18000000.wifi", "band": "2g",
                   "channel": "1", "htmode": "HE20", "country": "DE",
                   "cell_density": "0"},
        "radio1": {".anonymous": False, ".type": "wifi-device",
                   ".name": "radio1", ".index": 1, "type": "mac80211",
                   "path": "platform/soc/18000000.wifi+1", "band": "5g",
                   "channel": "36", "htmode": "HE80", "country": "DE",
                   "cell_density": "0"},
        "default_radio0": {".anonymous": False, ".type": "wifi-iface",
                           ".name": "default_radio0", ".index": 2,
                           "device": "radio0", "network": "lan",
                           "mode": "ap", "ssid": "Home",
                           "encryption": "sae-mixed",
                           "key": "wifi-key-not-for-logs"},
    },
    "network": {
        "lan": {".anonymous": False, ".type": "interface", ".name": "lan",
                ".index": 0, "proto": "dhcp"},
    },
}

# ACL of the plugin's restricted login (SPEC 4.4, the parts used here)
OPNSENSE_ACL = {
    "ubus": {
        "session": ["access"],
        "system": ["board", "info"],
        "uci": ["get", "changes"],
    },
    "uci": ["wireless", "system"],
}

# Objects that exist on the fake AP: object -> methods
OBJECTS = {
    "session": ["create", "list", "grant", "revoke", "access", "set", "get",
                "unset", "destroy", "login"],
    "system": ["board", "info", "reboot"],
    "uci": ["configs", "get", "state", "set", "changes", "revert", "apply",
            "confirm", "rollback"],
    "iwinfo": ["devices", "info", "assoclist", "freqlist"],
    "file": ["read", "write", "exec"],
}


def make_cert(directory, name="ap", cn="OpenWrt"):
    """Create a self-signed EC certificate; return (certfile, keyfile)."""
    openssl = shutil.which("openssl")
    if openssl is None:
        raise RuntimeError("openssl command not found")
    cert = os.path.join(directory, name + ".crt")
    key = os.path.join(directory, name + ".key")
    subprocess.run(
        [openssl, "req", "-x509", "-newkey", "ec",
         "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
         "-keyout", key, "-out", cert, "-days", "30",
         "-subj", "/C=ZZ/O=OpenWrt%s/CN=%s" % (name, cn)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cert, key


def cert_sha256(certfile):
    """SHA-256 of the certificate's DER form, as 64 lowercase hex chars."""
    import hashlib
    with open(certfile, "r", encoding="ascii") as fh:
        der = ssl.PEM_cert_to_DER_cert(fh.read())
    return hashlib.sha256(der).hexdigest()


class _Handler(BaseHTTPRequestHandler):
    server_version = "uhttpd"
    sys_version = ""

    def log_message(self, fmt, *args):  # keep test output quiet
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        ap = self.server.ap
        with ap.lock:
            ap.requests.append(raw)
        try:
            req = json.loads(raw.decode("utf-8"))
        except ValueError:
            return self._send({"jsonrpc": "2.0", "id": None,
                               "error": {"code": -32700,
                                         "message": "Parse error"}})
        if self.path.rstrip("/") != "/ubus":
            self.send_response(404)
            self.end_headers()
            return
        self._send(ap.handle(req))

    def _send(self, obj):
        delay = self.server.ap.delay
        if delay:
            time.sleep(delay)
        body = json.dumps(obj).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _TLSServer(ThreadingHTTPServer):
    daemon_threads = True

    def finish_request(self, request, client_address):
        # TLS handshake in the worker thread, with the current certificate.
        try:
            request = self.ap.ssl_context.wrap_socket(request,
                                                      server_side=True)
        except (ssl.SSLError, OSError):
            return
        try:
            super().finish_request(request, client_address)
        finally:
            request.close()

    def handle_error(self, request, client_address):
        pass


class FakeAP:
    """Run with `with FakeAP(cert, key) as ap: ...`; ap.port is the port."""

    def __init__(self, certfile, keyfile, users=None, session_timeout=None):
        self.users = users if users is not None else {
            "opnsense": {"password": "s3cret-rpcd-pass", "acl": OPNSENSE_ACL},
            "root": {"password": "root-pass", "acl": "*"},
        }
        self.session_timeout = session_timeout  # None: honour login timeout
        self.sessions = {}      # token -> {"user", "expires", "acl"}
        self.issued = []        # every token handed out (for leak checks)
        self.logins = 0         # successful logins
        self.failed_logins = 0
        self.requests = []
        self.delay = 0.0
        self.lock = threading.Lock()
        self.set_cert(certfile, keyfile)
        self.httpd = _TLSServer(("127.0.0.1", 0), _Handler)
        self.httpd.ap = self
        self.port = self.httpd.server_address[1]
        self._thread = None

    def set_cert(self, certfile, keyfile):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile, keyfile)
        self.ssl_context = ctx

    def start(self):
        self._thread = threading.Thread(target=self.httpd.serve_forever,
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    def expire_sessions(self):
        with self.lock:
            self.sessions.clear()

    # -- rpcd imitation -----------------------------------------------

    @staticmethod
    def _error(rid, code, message):
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": code, "message": message}}

    @staticmethod
    def _result(rid, status, data=None):
        result = [status] if data is None else [status, data]
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    def _session(self, token):
        with self.lock:
            ses = self.sessions.get(token)
            if ses is None:
                return None
            if ses["expires"] < time.monotonic():
                del self.sessions[token]
                return None
            ses["expires"] = time.monotonic() + ses["timeout"]
            return ses

    def _allowed(self, token, obj, method):
        if token == NULL_SESSION:
            return obj == "session" and method in ("access", "login")
        ses = self._session(token)
        if ses is None:
            return False
        if ses["acl"] == "*":
            return True
        for pattern, methods in ses["acl"].get("ubus", {}).items():
            if pattern == obj or (pattern.endswith("*")
                                  and obj.startswith(pattern[:-1])):
                if method in methods or "*" in methods:
                    return True
        return False

    def handle(self, req):
        rid = req.get("id")
        if req.get("method") != "call":
            return self._error(rid, -32601, "Method not found")
        params = req.get("params")
        if not isinstance(params, list) or len(params) != 4:
            return self._error(rid, -32700, "Parse error")
        token, obj, method, args = params
        if obj not in OBJECTS:
            return self._error(rid, -32000, "Object not found")
        if not self._allowed(token, obj, method):
            return self._error(rid, -32002, "Access denied")
        if method not in OBJECTS[obj]:
            return self._result(rid, 3)  # METHOD_NOT_FOUND
        handler = getattr(self, "_%s_%s" % (obj, method), None)
        if handler is None:
            return self._result(rid, 0)
        status, data = handler(token, args or {})
        return self._result(rid, status, data)

    def _session_login(self, _token, args):
        user = self.users.get(args.get("username"))
        if "username" not in args or "password" not in args:
            return 2, None
        if user is None or user["password"] != args["password"]:
            with self.lock:
                self.failed_logins += 1
            return 6, None
        timeout = self.session_timeout or int(args.get("timeout", 300))
        token = secrets.token_hex(16)
        with self.lock:
            self.sessions[token] = {"user": args["username"],
                                    "acl": user["acl"], "timeout": timeout,
                                    "expires": time.monotonic() + timeout}
            self.issued.append(token)
            self.logins += 1
        return 0, {"ubus_rpc_session": token, "timeout": timeout,
                   "expires": timeout, "acls": {},
                   "data": {"username": args["username"]}}

    def _session_destroy(self, token, _args):
        with self.lock:
            self.sessions.pop(token, None)
        return 0, None

    def _system_board(self, _token, _args):
        return 0, json.loads(json.dumps(BOARD))

    def _system_info(self, _token, _args):
        return 0, {"localtime": int(time.time()), "uptime": 86400,
                   "load": [1024, 2048, 512],
                   "memory": {"total": 1048576000, "free": 812000000,
                              "shared": 1000, "buffered": 0,
                              "available": 830000000, "cached": 50000000},
                   "root": {"total": 7000, "free": 6500, "used": 500,
                            "avail": 6500},
                   "tmp": {"total": 500000, "free": 499000, "used": 1000,
                           "avail": 499000},
                   "swap": {"total": 0, "free": 0}}

    def _uci_get(self, token, args):
        config = args.get("config")
        if not config:
            return 2, None
        ses = self._session(token)
        acl = ses["acl"] if ses else {}
        if acl != "*" and config not in acl.get("uci", []):
            return 6, None
        values = UCI.get(config)
        if values is None:
            return 4, None
        section = args.get("section")
        if section is None:
            return 0, {"values": json.loads(json.dumps(values))}
        if section not in values:
            return 4, None
        option = args.get("option")
        if option is None:
            return 0, {"values": dict(values[section])}
        if option not in values[section]:
            return 4, None
        return 0, {"value": values[section][option]}


if __name__ == "__main__":
    # Manual use: python fake_ap.py  -> serves until Ctrl-C.
    import tempfile
    tmp = tempfile.mkdtemp()
    crt, k = make_cert(tmp)
    with FakeAP(crt, k) as ap:
        print(json.dumps({"port": ap.port, "cert_sha256": cert_sha256(crt)}))
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    shutil.rmtree(tmp)
