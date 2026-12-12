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

Setup support (rpcd session.c, uci.c, file.c, main.c):
- logins are checked first against the fixed `users`, then against the
  `login` sections of the rpcd config as rpcd last loaded it; the fake only
  re-reads the committed config on `/etc/init.d/rpcd reload` (stricter than
  rpcd, which re-reads it at every login);
- a login section's `read` / `write` must be lists (rpcd ignores options of
  another type) and its password a crypt hash ($6$ checked with openssl);
- the session ACL is built from the JSON files written to
  /usr/share/rpcd/acl.d/, objects and methods matched with fnmatch;
- uci add/set/delete stage per session; commit makes them current;
- file read/write/exec work on an in-memory file table.

The null session 000...0 may only call session.access / session.login
(rpcd's "unauthenticated" ACL group).

Certificates are made at test time with the openssl command line; private
keys live only in a temporary directory.
"""

import copy
import fnmatch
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
    "uci": ["configs", "get", "state", "add", "set", "delete", "changes",
            "revert", "commit", "apply", "confirm", "rollback"],
    "iwinfo": ["devices", "info", "assoclist", "freqlist"],
    "file": ["read", "write", "exec"],
    "hostapd.phy0-ap0": ["get_clients", "get_status"],
}

ACL_DIR = "/usr/share/rpcd/acl.d/"

SYSUPGRADE_CONF = ("## This file contains files and directories that should\n"
                   "## be preserved during an upgrade.\n\n"
                   "# /etc/example.conf\n# /etc/openvpn/\n")

# rpcd's default config (package/system/rpcd/files/rpcd.config)
RPCD_CONFIG = {
    "cfg014ba1": {".anonymous": True, ".type": "rpcd", ".name": "cfg014ba1",
                  ".index": 0, "socket": "/var/run/ubus/ubus.sock",
                  "timeout": "30"},
    "cfg024ba1": {".anonymous": True, ".type": "login", ".name": "cfg024ba1",
                  ".index": 1, "username": "root", "password": "$p$root",
                  "read": ["*"], "write": ["*"]},
}


class _RpcError(Exception):
    """A JSON-RPC level error from a handler (e.g. -32003 timeout)."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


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
        # setup support
        self.files = {"/etc/sysupgrade.conf": SYSUPGRADE_CONF}
        self.file_modes = {}
        self.rpcd = copy.deepcopy(RPCD_CONFIG)       # committed config
        self.rpcd_loaded = copy.deepcopy(RPCD_CONFIG)  # what rpcd uses
        self.staged = {}         # token -> staged rpcd config
        self.reloads = 0
        self.reload_reply = "ok"  # "timeout": reply lost while rpcd restarts
        self.on_login = None      # callback(username) before each login
        self._hash_cache = {}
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
        # rpcd uh_foreach_matching_acl: fnmatch on object and function
        for pattern, methods in ses["acl"].get("ubus", {}).items():
            if fnmatch.fnmatchcase(obj, pattern):
                if any(fnmatch.fnmatchcase(method, m) for m in methods):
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
        handler = getattr(self, ("_%s_%s" % (obj, method))
                          .replace(".", "_").replace("-", "_"), None)
        if handler is None:
            return self._result(rid, 0)
        try:
            status, data = handler(token, args or {})
        except _RpcError as exc:
            return self._error(rid, exc.code, exc.message)
        return self._result(rid, status, data)

    def _session_login(self, _token, args):
        if "username" not in args or "password" not in args:
            return 2, None
        if self.on_login is not None:
            self.on_login(args["username"])
        acl = None
        user = self.users.get(args.get("username"))
        if user is not None:
            if user["password"] == args["password"]:
                acl = user["acl"]
        else:
            section = self._rpcd_login(args["username"], args["password"])
            if section is not None:
                acl = self._acl_for(section)
        if acl is None:
            with self.lock:
                self.failed_logins += 1
            return 6, None
        timeout = self.session_timeout or int(args.get("timeout", 300))
        token = secrets.token_hex(16)
        with self.lock:
            self.sessions[token] = {"user": args["username"],
                                    "acl": acl, "timeout": timeout,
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

    # -- rpcd logins from uci (session.c rpc_login_test_login) --------

    def _hash_ok(self, digest, password):
        if not digest:
            return True       # rpcd: no password set
        if not digest.startswith("$6$") or digest.count("$") != 3:
            return False      # $p$<user> (shadow) is not imitated
        key = (digest, password)
        if key not in self._hash_cache:
            salt = digest.split("$")[2]
            proc = subprocess.run(
                [shutil.which("openssl"), "passwd", "-6", "-salt", salt,
                 "-stdin"], input=password + "\n", capture_output=True,
                text=True, check=False)
            self._hash_cache[key] = proc.stdout.strip() == digest
        return self._hash_cache[key]

    def _rpcd_login(self, username, password):
        with self.lock:
            sections = sorted(self.rpcd_loaded.values(),
                              key=lambda s: s[".index"])
        for sec in sections:
            if sec[".type"] != "login" or sec.get("username") != username:
                continue
            pw = sec.get("password")
            if not isinstance(pw, str):
                continue
            if self._hash_ok(pw, password):
                return sec
        return None

    @staticmethod
    def _permitted(section, perm, group):
        """rpc_login_test_permission: only list options count."""
        values = section.get(perm)
        if isinstance(values, list):
            for pattern in values:
                if pattern.startswith("!") and \
                        fnmatch.fnmatchcase(group, pattern[1:].strip()):
                    return False
            for pattern in values:
                if pattern and not pattern.startswith("!") and \
                        fnmatch.fnmatchcase(group, pattern):
                    return True
        if perm == "read":
            return FakeAP._permitted(section, "write", group)
        return False

    def _acl_for(self, section):
        acl = {"ubus": {}, "uci": [], "file": {}}
        with self.lock:
            texts = [t for p, t in sorted(self.files.items())
                     if p.startswith(ACL_DIR) and p.endswith(".json")]
        for text in texts:
            try:
                groups = json.loads(text)
            except ValueError:
                continue
            for group, spec in groups.items():
                for perm in ("read", "write"):
                    scopes = spec.get(perm)
                    if not isinstance(scopes, dict) or \
                            not self._permitted(section, perm, group):
                        continue
                    for obj, methods in scopes.get("ubus", {}).items():
                        acl["ubus"].setdefault(obj, []).extend(methods)
                    for conf in scopes.get("uci", []):
                        acl["uci"].append(conf)
                    for path, ops in scopes.get("file", {}).items():
                        acl["file"].setdefault(path, []).extend(ops)
        return acl

    def _acl(self, token):
        ses = self._session(token)
        return ses["acl"] if ses else {}

    # -- uci on config rpcd (staged per session) -----------------------

    def _rpcd_view(self, token):
        with self.lock:
            return self.staged.get(token, self.rpcd)

    def _rpcd_stage(self, token):
        with self.lock:
            if token not in self.staged:
                self.staged[token] = copy.deepcopy(self.rpcd)
            return self.staged[token]

    @staticmethod
    def _apply_values(section, values):
        for key, value in values.items():
            if isinstance(value, list):
                section[key] = [str(v) for v in value]
            else:
                section[key] = str(value)

    def _uci_write_denied(self, token, config):
        acl = self._acl(token)
        return acl != "*" and config not in acl.get("uci", [])

    def _uci_add(self, token, args):
        if args.get("config") != "rpcd" or not args.get("type"):
            return 2, None
        if self._uci_write_denied(token, "rpcd"):
            return 6, None
        conf = self._rpcd_stage(token)
        with self.lock:
            index = max([s[".index"] for s in conf.values()] + [-1]) + 1
            name = args.get("name")
            while not name or name in conf:
                name = "cfg%06x" % secrets.randbelow(1 << 24)
            sec = {".anonymous": "name" not in args, ".type": args["type"],
                   ".name": name, ".index": index}
            self._apply_values(sec, args.get("values") or {})
            conf[name] = sec
        return 0, {"section": name}

    def _uci_set(self, token, args):
        if args.get("config") != "rpcd":
            return 0, None    # other configs: accepted, not imitated
        if self._uci_write_denied(token, "rpcd"):
            return 6, None
        conf = self._rpcd_stage(token)
        with self.lock:
            sec = conf.get(args.get("section"))
            if sec is None:
                return 4, None
            self._apply_values(sec, args.get("values") or {})
        return 0, None

    def _uci_delete(self, token, args):
        if args.get("config") != "rpcd":
            return 2, None
        if self._uci_write_denied(token, "rpcd"):
            return 6, None
        conf = self._rpcd_stage(token)
        with self.lock:
            if args.get("section") not in conf:
                return 4, None
            option = args.get("option")
            if option:
                conf[args["section"]].pop(option, None)
            else:
                del conf[args["section"]]
        return 0, None

    def _uci_commit(self, token, args):
        if not args.get("config"):
            return 2, None
        if self._uci_write_denied(token, args["config"]):
            return 6, None
        if args["config"] == "rpcd":
            with self.lock:
                staged = self.staged.pop(token, None)
                if staged is not None:
                    self.rpcd = staged
        return 0, None

    # -- file (file.c) --------------------------------------------------

    def _file_allowed(self, token, path, op):
        acl = self._acl(token)
        if acl == "*":
            return True
        return op in acl.get("file", {}).get(path, [])

    def _file_read(self, token, args):
        path = args.get("path")
        if not path:
            return 2, None
        if not self._file_allowed(token, path, "read"):
            return 6, None
        with self.lock:
            if path not in self.files:
                return 4, None
            return 0, {"data": self.files[path]}

    def _file_write(self, token, args):
        path = args.get("path")
        if not path or "data" not in args:
            return 2, None
        if not self._file_allowed(token, path, "write"):
            return 6, None
        with self.lock:
            if args.get("append"):
                self.files[path] = self.files.get(path, "") + args["data"]
            else:
                self.files[path] = args["data"]
            if path not in self.file_modes or not args.get("append"):
                self.file_modes[path] = args.get("mode", 0o666)
        return 0, None

    def _file_exec(self, token, args):
        if not self._file_allowed(token, args.get("command"), "exec"):
            return 6, None
        if args.get("command") == "/etc/init.d/rpcd" and \
                args.get("params") == ["reload"]:
            with self.lock:
                self.rpcd_loaded = copy.deepcopy(self.rpcd)
                self.reloads += 1
            if self.reload_reply == "timeout":
                raise _RpcError(-32003, "ubus request timed out")
            return 0, {"code": 0, "stdout": "", "stderr": ""}
        return 4, None

    def _hostapd_phy0_ap0_get_status(self, _token, _args):
        return 0, {"status": "ENABLED", "freq": 5180, "channel": 36}

    def login_sections(self, username="opnsense", loaded=False):
        """Committed (or loaded) rpcd login sections for username."""
        with self.lock:
            conf = self.rpcd_loaded if loaded else self.rpcd
            return [copy.deepcopy(s) for s in conf.values()
                    if s[".type"] == "login"
                    and s.get("username") == username]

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
        values = self._rpcd_view(token) if config == "rpcd" \
            else UCI.get(config)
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
