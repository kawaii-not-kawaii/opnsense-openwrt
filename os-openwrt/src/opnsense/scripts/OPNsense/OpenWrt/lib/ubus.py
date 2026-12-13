"""ubus JSON-RPC client for rpcd behind uhttpd-mod-ubus (SPEC section 4).

Wire format (uhttpd ubus.c, "legacy" mode used for POST /ubus):
  request  {"jsonrpc": "2.0", "id": N, "method": "call",
            "params": [session, object, method, args]}
  success  {"jsonrpc": "2.0", "id": N, "result": [status]}
           {"jsonrpc": "2.0", "id": N, "result": [status, {data}]}
           status is a ubus status code: 0 ok, 6 permission denied, ...
  refusal  {"jsonrpc": "2.0", "id": N, "error": {"code": C, "message": M}}
           -32002 "Access denied": uhttpd asked rpcd "session access" for
           (session, object, method) and got no "yes". That covers both an
           unknown/expired session and an ACL that lacks the call, so one
           re-login tells them apart.
           -32000 "Object not found", -32003 "ubus request timed out", ...

The leaf certificate is pinned by SHA-256 (urllib3 assert_fingerprint, no CA
or hostname checks). There is no unpinned fallback.

Secrets (passwords, session tokens) never go into exception messages.
"""

import datetime
import hashlib
import json
import os
import socket
import ssl

import urllib3
from urllib3.exceptions import (HTTPError as Urllib3HTTPError,
                                SSLError as Urllib3SSLError)

from .config import normalize_fingerprint
from .errors import (ACL_DENIED, AUTH_FAILED, CERT_CHANGED, INVALID,
                     UBUS_ERROR, UNREACHABLE, OpenWrtError)

NULL_SESSION = "0" * 32
SESSION_TIMEOUT = 300
CONNECT_TIMEOUT = 5.0
READ_TIMEOUT = 15.0

# ubus status codes (libubus ubusmsg.h, enum ubus_msg_status)
UBUS_STATUS = {
    0: "OK",
    1: "INVALID_COMMAND",
    2: "INVALID_ARGUMENT",
    3: "METHOD_NOT_FOUND",
    4: "NOT_FOUND",
    5: "NO_DATA",
    6: "PERMISSION_DENIED",
    7: "TIMEOUT",
    8: "NOT_SUPPORTED",
    9: "UNKNOWN_ERROR",
    10: "CONNECTION_FAILED",
    11: "NO_MEMORY",
    12: "PARSE_ERROR",
    13: "SYSTEM_ERROR",
}
UBUS_STATUS_OK = 0
UBUS_STATUS_INVALID_ARGUMENT = 2
UBUS_STATUS_PERMISSION_DENIED = 6

# JSON-RPC error codes from uhttpd ubus.c (json_errors[])
JSONRPC_SESSION_NOT_FOUND = -32001
JSONRPC_ACCESS_DENIED = -32002


class SessionStore:
    """Session token cache: one file per device, mode 0600.

    The file records host, port and username with the token, so a token is
    never offered to a different AP or for a different login.
    """

    def __init__(self, directory, uuid):
        self.path = os.path.join(directory, "%s.session" % uuid)

    def load(self, host, port, username):
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        if (data.get("host"), data.get("port"), data.get("username")) != \
                (host, port, username):
            return None
        token = data.get("session")
        return token if isinstance(token, str) and token else None

    def save(self, host, port, username, token):
        tmp = "%s.%d.tmp" % (self.path, os.getpid())
        payload = json.dumps({"host": host, "port": port,
                              "username": username, "session": token})
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, payload.encode("utf-8"))
            finally:
                os.close(fd)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except OSError:
            # The session still works for this run; caching is best effort.
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def clear(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass


class UbusClient:
    """Calls ubus methods on one AP with a pinned certificate."""

    def __init__(self, host, port, cert_sha256, username, password,
                 store=None, connect_timeout=CONNECT_TIMEOUT,
                 read_timeout=READ_TIMEOUT):
        fingerprint = normalize_fingerprint(cert_sha256)
        if fingerprint is None:
            # Never talk to an AP without a pin.
            raise OpenWrtError(INVALID, "no pinned certificate for %s:%s"
                               % (host, port))
        self.host = host
        self.port = int(port)
        self.username = username
        self._password = password
        self._store = store
        self._session = None
        self._id = 0
        self._pool = urllib3.HTTPSConnectionPool(
            host, self.port,
            cert_reqs=ssl.CERT_NONE,
            assert_hostname=False,
            assert_fingerprint=fingerprint,
            timeout=urllib3.Timeout(connect=connect_timeout,
                                    read=read_timeout),
            retries=False,
            maxsize=1,
        )

    def __repr__(self):
        return "UbusClient(host=%r, port=%r, username=%r)" % (
            self.host, self.port, self.username)

    def close(self):
        self._pool.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- transport ----------------------------------------------------

    def _where(self):
        return "%s:%s" % (self.host, self.port)

    def _post(self, params):
        """POST one JSON-RPC call; return the decoded response object."""
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id,
                           "method": "call", "params": params})
        try:
            resp = self._pool.urlopen(
                "POST", "/ubus", body=body.encode("utf-8"),
                headers={"Content-Type": "application/json",
                         "Accept": "application/json"},
                retries=False, redirect=False, preload_content=True)
        except Urllib3SSLError as exc:
            if "fingerprints did not match" in str(exc).lower():
                raise OpenWrtError(
                    CERT_CHANGED, "certificate of %s does not match the "
                    "pinned fingerprint" % self._where()) from None
            raise OpenWrtError(UNREACHABLE, "TLS handshake with %s failed"
                               % self._where()) from None
        except (Urllib3HTTPError, OSError) as exc:
            raise OpenWrtError(UNREACHABLE, "%s not reachable (%s)"
                               % (self._where(), type(exc).__name__)) \
                from None
        if resp.status != 200:
            raise OpenWrtError(UBUS_ERROR, "%s answered HTTP %d"
                               % (self._where(), resp.status))
        try:
            data = json.loads(resp.data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise OpenWrtError(UBUS_ERROR, "%s sent an invalid JSON-RPC "
                               "response" % self._where()) from None
        if not isinstance(data, dict):
            raise OpenWrtError(UBUS_ERROR, "%s sent an invalid JSON-RPC "
                               "response" % self._where())
        return data

    @staticmethod
    def _rpc_error(data):
        err = data.get("error")
        if err is None:
            return None
        if isinstance(err, dict):
            return err.get("code"), str(err.get("message", ""))
        return None, str(err)

    def _result(self, data, obj, method):
        """Return (status, payload) from a "result" array."""
        result = data.get("result")
        if not isinstance(result, list) or not result \
                or not isinstance(result[0], int):
            raise OpenWrtError(UBUS_ERROR, "%s %s: malformed result"
                               % (obj, method))
        payload = result[1] if len(result) > 1 else {}
        return result[0], payload

    # -- sessions -----------------------------------------------------

    def login(self):
        """Open a new session; return its token (also cached)."""
        data = self._post([NULL_SESSION, "session", "login",
                           {"username": self.username,
                            "password": self._password,
                            "timeout": SESSION_TIMEOUT}])
        rpc_err = self._rpc_error(data)
        if rpc_err is not None:
            code, msg = rpc_err
            if code == JSONRPC_ACCESS_DENIED:
                raise OpenWrtError(AUTH_FAILED, "login to %s refused: "
                                   "session login not allowed"
                                   % self._where())
            raise OpenWrtError(UBUS_ERROR, "session login on %s: %s (%s)"
                               % (self._where(), msg, code))
        status, payload = self._result(data, "session", "login")
        if status == UBUS_STATUS_PERMISSION_DENIED:
            raise OpenWrtError(AUTH_FAILED, "login to %s as %s rejected"
                               % (self._where(), self.username))
        if status != UBUS_STATUS_OK:
            raise OpenWrtError(UBUS_ERROR, "session login on %s: status %d "
                               "(%s)" % (self._where(), status,
                                         UBUS_STATUS.get(status, "?")))
        token = payload.get("ubus_rpc_session") \
            if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise OpenWrtError(UBUS_ERROR, "session login on %s returned "
                               "no session" % self._where())
        self._session = token
        if self._store is not None:
            self._store.save(self.host, self.port, self.username, token)
        return token

    def _current_session(self):
        """Return (token, fresh) using the in-memory or cached token."""
        if self._session is None and self._store is not None:
            self._session = self._store.load(self.host, self.port,
                                             self.username)
            if self._session is not None:
                return self._session, False
        if self._session is None:
            return self.login(), True
        return self._session, False

    def logout(self):
        """Destroy the current session on the AP and forget it."""
        if self._session is not None:
            try:
                self._post([self._session, "session", "destroy", {}])
            except OpenWrtError:
                pass
        self._session = None
        if self._store is not None:
            self._store.clear()

    # -- calls --------------------------------------------------------

    def call(self, obj, method, args=None):
        """Call obj.method(args) and return the result data (a dict).

        A refused call with a cached session means the session expired:
        log in once more and retry. Refused again with that fresh session,
        the ACL is missing the call (ACL_DENIED). The retry is safe for
        writes too: uhttpd refuses before the call reaches the object.
        """
        args = {} if args is None else args
        session, fresh = self._current_session()
        while True:
            data = self._post([session, obj, method, args])
            rpc_err = self._rpc_error(data)
            if rpc_err is None:
                break
            code, msg = rpc_err
            if code in (JSONRPC_ACCESS_DENIED, JSONRPC_SESSION_NOT_FOUND):
                if not fresh:
                    session, fresh = self.login(), True
                    continue
                raise OpenWrtError(ACL_DENIED, "%s %s refused by %s"
                                   % (obj, method, self._where()))
            raise OpenWrtError(UBUS_ERROR, "%s %s on %s: %s (%s)"
                               % (obj, method, self._where(), msg, code))
        status, payload = self._result(data, obj, method)
        if status == UBUS_STATUS_PERMISSION_DENIED:
            err = OpenWrtError(ACL_DENIED, "%s %s: permission denied on %s"
                               % (obj, method, self._where()))
            # rpcd also answers 6 for uci revert/commit/apply while another
            # session's apply waits for confirmation (lib/apply.py).
            err.ubus_status = status
            raise err
        if status != UBUS_STATUS_OK:
            err = OpenWrtError(UBUS_ERROR, "%s %s on %s: status %d (%s)"
                               % (obj, method, self._where(), status,
                                  UBUS_STATUS.get(status, "?")))
            err.ubus_status = status  # e.g. 4 NOT_FOUND for a missing file
            raise err
        return payload


def wireless_status(client):
    """Per-radio wireless state, as `network.wireless status` answers it.

    On OpenWrt 25.12 netifd's `network.wireless` is a ucode object that
    rejects arguments it does not declare, and uhttpd adds
    `ubus_rpc_session` to every call over HTTPS, so the call fails with
    status 2 (INVALID_ARGUMENT). `luci-rpc getWirelessDevices` gives the
    same per-radio shape (plus iwinfo data) and accepts the extra argument;
    it is asked only then, so an older netifd keeps its one call.

    Returns the dict, or None when the calls are refused (ACL_DENIED,
    UBUS_ERROR). Other errors (UNREACHABLE, AUTH_FAILED, ...) propagate.
    The answer holds the Wi-Fi key of every interface: callers copy fields
    by name and never pass it on.
    """
    try:
        try:
            return client.call("network.wireless", "status")
        except OpenWrtError as exc:
            if exc.code != UBUS_ERROR or getattr(exc, "ubus_status", None) \
                    != UBUS_STATUS_INVALID_ARGUMENT:
                raise
        return client.call("luci-rpc", "getWirelessDevices")
    except OpenWrtError as exc:
        if exc.code in (ACL_DENIED, UBUS_ERROR):
            return None
        raise


def client_for(device, rundir):
    """UbusClient for a config.Device, with its session cache."""
    return UbusClient(device.host, device.port, device.cert_sha256,
                      device.username, device.password,
                      store=SessionStore(rundir, device.uuid))


# -- certificate probe (setup, "trust new certificate") ---------------

def probe_cert(host, port, timeout=CONNECT_TIMEOUT, read_timeout=READ_TIMEOUT):
    """Connect without verification and describe the leaf certificate.

    Returns {"sha256": 64 hex chars, "subject": "CN=..., O=...",
             "not_after": "YYYY-MM-DDTHH:MM:SSZ"}.
    """
    where = "%s:%s" % (host, port)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) \
                as sock:
            sock.settimeout(read_timeout)
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True)
    except ssl.SSLError:
        raise OpenWrtError(UNREACHABLE, "TLS handshake with %s failed"
                           % where) from None
    except (OSError, ValueError) as exc:
        raise OpenWrtError(UNREACHABLE, "%s not reachable (%s)"
                           % (where, type(exc).__name__)) from None
    if not der:
        raise OpenWrtError(UNREACHABLE, "%s sent no certificate" % where)
    info = {"sha256": hashlib.sha256(der).hexdigest(),
            "subject": "", "not_after": ""}
    try:
        subject, not_after = _parse_cert(der)
        info["subject"] = subject
        info["not_after"] = not_after
    except (ValueError, IndexError):
        pass
    return info


# Minimal DER reader: enough of X.509 for subject and notAfter. The stdlib
# only decodes certificates it has verified.

_OID_NAMES = {
    "2.5.4.3": "CN", "2.5.4.6": "C", "2.5.4.7": "L", "2.5.4.8": "ST",
    "2.5.4.10": "O", "2.5.4.11": "OU", "2.5.4.5": "serialNumber",
    "1.2.840.113549.1.9.1": "emailAddress",
}


def _der_item(data, pos):
    """Return (tag, content_start, content_end) of the item at pos."""
    tag = data[pos]
    length = data[pos + 1]
    pos += 2
    if length & 0x80:
        n = length & 0x7F
        if n == 0 or n > 4:
            raise ValueError("unsupported DER length")
        length = int.from_bytes(data[pos:pos + n], "big")
        pos += n
    end = pos + length
    if end > len(data):
        raise ValueError("truncated DER")
    return tag, pos, end


def _der_children(data, start, end):
    items = []
    pos = start
    while pos < end:
        item = _der_item(data, pos)
        items.append(item)
        pos = item[2]
    return items


def _oid(raw):
    first = raw[0]
    parts = [str(min(first // 40, 2)), str(first - 40 * min(first // 40, 2))]
    value = 0
    for byte in raw[1:]:
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            parts.append(str(value))
            value = 0
    return ".".join(parts)


def _der_string(tag, raw):
    if tag == 0x1E:  # BMPString
        return raw.decode("utf-16-be", "replace")
    if tag == 0x0C:  # UTF8String
        return raw.decode("utf-8", "replace")
    return raw.decode("latin-1")


def _der_time(tag, raw):
    text = raw.decode("ascii")
    if tag == 0x17:  # UTCTime YYMMDDHHMMSSZ
        year = int(text[0:2])
        year += 2000 if year < 50 else 1900
        rest = text[2:]
    elif tag == 0x18:  # GeneralizedTime YYYYMMDDHHMMSSZ
        year = int(text[0:4])
        rest = text[4:]
    else:
        raise ValueError("not a time")
    stamp = datetime.datetime(year, int(rest[0:2]), int(rest[2:4]),
                              int(rest[4:6]), int(rest[6:8]),
                              int(rest[8:10]))
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_cert(der):
    _, cstart, cend = _der_item(der, 0)               # Certificate
    _, tstart, tend = _der_children(der, cstart, cend)[0]  # TBSCertificate
    fields = _der_children(der, tstart, tend)
    if fields[0][0] == 0xA0:                          # [0] version
        fields = fields[1:]
    # serialNumber, signature, issuer, validity, subject
    _, vstart, vend = fields[3]
    validity = _der_children(der, vstart, vend)
    tag, start, end = validity[1]
    not_after = _der_time(tag, der[start:end])

    names = []
    _, sstart, send = fields[4]
    for _, rstart, rend in _der_children(der, sstart, send):    # SET
        for _, astart, aend in _der_children(der, rstart, rend):  # SEQ
            (otag, ostart, oend), (vtag, vs, ve) = \
                _der_children(der, astart, aend)[:2]
            oid = _oid(der[ostart:oend])
            names.append("%s=%s" % (_OID_NAMES.get(oid, oid),
                                    _der_string(vtag, der[vs:ve])))
    return ", ".join(names), not_after
