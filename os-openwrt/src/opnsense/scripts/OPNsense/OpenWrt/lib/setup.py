"""Adding a device: restricted rpcd login on the AP (SPEC section 5).

setup() runs steps 3.1-3.5 with a root session that exists only for them:

  3.1 file write /usr/share/rpcd/acl.d/opnsense.json (the shipped ACL)
  3.2 random password, hashed with `openssl passwd -6` on this router;
      create or update the rpcd `login` section with username opnsense
      (uci add/set/delete on config rpcd, commit)
  3.3 append the ACL path to /etc/sysupgrade.conf if missing
  3.4 file exec /etc/init.d/rpcd reload, destroy the root session
  3.5 log in as opnsense and call "system board"

Step 3.6 (saving username, password and fingerprint) is the API
controller's job: it stores the result through the model so OPNsense's
config locking and history apply.

rpcd facts this relies on (openwrt/rpcd, session.c):
- rpc_login_test_permission() only looks at options of type UCI_TYPE_LIST
  for `read` / `write`, so both must be uci lists (as in rpcd's default
  root login: `list read '*'`); uci set with a JSON array makes a list.
- rpc_login_test_password() crypt()s the password against the stored hash,
  so a `$6$` (SHA-512 crypt) hash from openssl works with musl.
- ACL objects are matched with fnmatch() (uh_foreach_matching_acl), so the
  ACL's "hostapd.*" covers every hostapd.<ifname> object.
- `reload` sends SIGHUP: rpcd freezes its sessions, re-executes itself and
  thaws them (main.c), so the reply to the exec call may be lost.

The root password reaches the backend only as a file in the runtime
directory; read_secret_file() reads and deletes it before anything else.
"""

import json
import os
import secrets
import shutil
import stat
import string
import subprocess
import time

from . import ubus
from .config import normalize_fingerprint
from .errors import (AUTH_FAILED, CERT_CHANGED, INVALID, UBUS_ERROR,
                     UNREACHABLE, OpenWrtError)

ACL_FILE = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "acl", "opnsense.json")
AP_ACL_PATH = "/usr/share/rpcd/acl.d/opnsense.json"
AP_SYSUPGRADE_CONF = "/etc/sysupgrade.conf"
RPCD_INIT = "/etc/init.d/rpcd"
USERNAME = "opnsense"
ACL_GROUP = "opnsense"
PASSWORD_LENGTH = 32
PASSWORD_ALPHABET = string.ascii_letters + string.digits

UBUS_STATUS_NOT_FOUND = 4

# Login attempts after the rpcd reload (it re-executes itself).
VERIFY_ATTEMPTS = 10
VERIFY_DELAY = 1.0


# -- the root password file -------------------------------------------

def read_secret_file(path, rundir):
    """Read and delete a secret file that must sit directly in rundir.

    A path outside rundir is refused and left alone. A file inside rundir
    is deleted whatever else is wrong with it.
    """
    if not path or not os.path.isabs(path):
        raise OpenWrtError(INVALID, "password file must be an absolute path")
    real_dir = os.path.realpath(rundir)
    parent = os.path.realpath(os.path.dirname(path))
    if parent != real_dir or os.path.basename(path) in ("", ".", ".."):
        raise OpenWrtError(INVALID, "password file must be in %s" % rundir)
    try:
        try:
            st = os.lstat(path)
        except OSError:
            raise OpenWrtError(INVALID, "password file not found") from None
        if not stat.S_ISREG(st.st_mode):
            raise OpenWrtError(INVALID, "password file is not a regular file")
        if os.name == "posix":
            if st.st_uid != os.geteuid():
                raise OpenWrtError(INVALID, "password file has the wrong "
                                   "owner")
            if st.st_mode & 0o077:
                raise OpenWrtError(INVALID, "password file must be mode 0600")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags)
            try:
                raw = b""
                while True:
                    chunk = os.read(fd, 4096)
                    if not chunk:
                        break
                    raw += chunk
                    if len(raw) > 4096:
                        raise OpenWrtError(INVALID, "password file too large")
            finally:
                os.close(fd)
        except OSError:
            raise OpenWrtError(INVALID, "cannot read password file") from None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    try:
        secret = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise OpenWrtError(INVALID, "password file is not UTF-8") from None
    # A password field cannot hold a line break; tolerate `echo pw > file`.
    if secret.endswith("\r\n"):
        secret = secret[:-2]
    elif secret.endswith("\n"):
        secret = secret[:-1]
    if not secret:
        raise OpenWrtError(INVALID, "root password is empty")
    return secret


# -- password and hash ------------------------------------------------

def generate_password():
    return "".join(secrets.choice(PASSWORD_ALPHABET)
                   for _ in range(PASSWORD_LENGTH))


def _openssl():
    found = shutil.which("openssl")
    if found:
        return found
    for candidate in ("/usr/bin/openssl", "/usr/local/bin/openssl"):
        if os.access(candidate, os.X_OK):
            return candidate
    raise OpenWrtError(INVALID, "openssl command not found")


def hash_password(password):
    """SHA-512 crypt hash via `openssl passwd -6 -stdin` (never argv)."""
    if "\n" in password or "\r" in password:
        raise OpenWrtError(INVALID, "password contains a line break")
    try:
        proc = subprocess.run([_openssl(), "passwd", "-6", "-stdin"],
                              input=password + "\n", capture_output=True,
                              text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OpenWrtError(INVALID, "openssl passwd failed (%s)"
                           % type(exc).__name__) from None
    digest = proc.stdout.strip()
    if proc.returncode != 0 or not digest.startswith("$6$") \
            or len(digest.split("$")) != 4:
        raise OpenWrtError(INVALID, "openssl passwd -6 failed")
    return digest


def load_acl():
    """The shipped ACL file as text (validated as JSON with our group)."""
    try:
        with open(ACL_FILE, "r", encoding="utf-8") as fh:
            text = fh.read()
        if ACL_GROUP not in json.loads(text):
            raise ValueError("group missing")
    except (OSError, ValueError):
        raise OpenWrtError(INVALID, "shipped ACL file %s is missing or "
                           "invalid" % ACL_FILE) from None
    return text


# -- steps ------------------------------------------------------------

def write_acl(root, acl_text):
    root.call("file", "write", {"path": AP_ACL_PATH, "data": acl_text,
                                "mode": 0o644})


def set_login(root, password_hash):
    """Create or update the one rpcd login section for USERNAME.

    Returns the section name. Extra sections with the same username (left
    by an earlier manual setup) are deleted so exactly one remains.
    """
    values = {"username": USERNAME, "password": password_hash,
              "read": [ACL_GROUP], "write": [ACL_GROUP]}
    data = root.call("uci", "get", {"config": "rpcd"})
    sections = data.get("values", {}) if isinstance(data, dict) else {}
    ours = sorted((s for s in sections.values()
                   if isinstance(s, dict) and s.get(".type") == "login"
                   and s.get("username") == USERNAME),
                  key=lambda s: s.get(".index", 0))
    if ours:
        name = ours[0][".name"]
        root.call("uci", "set", {"config": "rpcd", "section": name,
                                 "values": values})
        for extra in ours[1:]:
            root.call("uci", "delete", {"config": "rpcd",
                                        "section": extra[".name"]})
    else:
        added = root.call("uci", "add", {"config": "rpcd", "type": "login",
                                         "values": values})
        name = added.get("section") if isinstance(added, dict) else None
        if not name:
            raise OpenWrtError(UBUS_ERROR, "uci add on rpcd returned no "
                               "section")
    root.call("uci", "commit", {"config": "rpcd"})
    return name


def ensure_sysupgrade_entry(root):
    """Append AP_ACL_PATH to /etc/sysupgrade.conf unless it is listed.

    Returns True if the line was added.
    """
    try:
        data = root.call("file", "read", {"path": AP_SYSUPGRADE_CONF})
        content = data.get("data", "") if isinstance(data, dict) else ""
    except OpenWrtError as exc:
        if getattr(exc, "ubus_status", None) != UBUS_STATUS_NOT_FOUND:
            raise
        content = ""
    if AP_ACL_PATH in (ln.strip() for ln in content.splitlines()):
        return False
    prefix = "\n" if content and not content.endswith("\n") else ""
    root.call("file", "write", {"path": AP_SYSUPGRADE_CONF,
                                "data": prefix + AP_ACL_PATH + "\n",
                                "append": True})
    return True


def reload_rpcd(root):
    """Run `/etc/init.d/rpcd reload`.

    rpcd re-executes itself on the resulting SIGHUP, so the reply can get
    lost (uhttpd timeout or a dropped connection): that is not an error,
    the verification login decides.
    """
    try:
        result = root.call("file", "exec", {"command": RPCD_INIT,
                                            "params": ["reload"]})
    except OpenWrtError as exc:
        if exc.code in (UNREACHABLE, UBUS_ERROR):
            return
        raise
    code = result.get("code", 0) if isinstance(result, dict) else 0
    if code != 0:
        raise OpenWrtError(UBUS_ERROR, "%s reload exited with code %s"
                           % (RPCD_INIT, code))


def verify_login(client, attempts=None, delay=None):
    """Log in as the new user (retrying while rpcd restarts); return board."""
    attempts = VERIFY_ATTEMPTS if attempts is None else attempts
    delay = VERIFY_DELAY if delay is None else delay
    for attempt in range(1, attempts + 1):
        try:
            client.login()
            break
        except OpenWrtError as exc:
            if attempt == attempts or exc.code not in (UNREACHABLE,
                                                       AUTH_FAILED,
                                                       UBUS_ERROR):
                raise
            time.sleep(delay)
    return client.call("system", "board")


def setup(device, root_password, cert_sha256, rundir):
    """Run steps 3.1-3.5 on device; return the JSON result for the caller.

    cert_sha256 is the fingerprint the user confirmed. Every connection is
    pinned to it, so the root password never goes over an unverified link.
    """
    pin = normalize_fingerprint(cert_sha256)
    if pin is None:
        raise OpenWrtError(INVALID, "no confirmed certificate fingerprint: "
                           "probe the certificate and confirm it first")
    acl_text = load_acl()
    password = generate_password()
    password_hash = hash_password(password)

    root = ubus.UbusClient(device.host, device.port, pin, "root",
                           root_password, store=None)
    try:
        try:
            root.login()
        except OpenWrtError as exc:
            if exc.code == AUTH_FAILED:
                raise OpenWrtError(AUTH_FAILED, "root login to %s:%s "
                                   "rejected: check the root password"
                                   % (device.host, device.port)) from None
            raise
        write_acl(root, acl_text)
        set_login(root, password_hash)
        ensure_sysupgrade_entry(root)
        reload_rpcd(root)
    finally:
        root.logout()
        root.close()

    store = ubus.SessionStore(rundir, device.uuid)
    store.clear()
    with ubus.UbusClient(device.host, device.port, pin, USERNAME, password,
                         store=store) as client:
        board = verify_login(client)

    release = board.get("release", {}) if isinstance(board, dict) else {}
    # "password" goes last: configd logs the first 100 characters of a
    # detached action's output (the API runs this one attached).
    return {
        "status": "ok",
        "username": USERNAME,
        "cert_sha256": pin,
        "board": {
            "hostname": str(board.get("hostname", ""))[:64],
            "model": str(board.get("model", ""))[:128],
            "release": str(release.get("description", ""))[:128]
            if isinstance(release, dict) else "",
        },
        "password": password,
    }


def trust_cert(device, cert_sha256):
    """Probe again; succeed only if the AP still shows cert_sha256.

    No login is attempted: until the user has trusted the new certificate,
    sending the stored rpcd password could hand it to an impostor.
    """
    wanted = normalize_fingerprint(cert_sha256)
    if wanted is None:
        raise OpenWrtError(INVALID, "invalid certificate fingerprint")
    info = ubus.probe_cert(device.host, device.port)
    if info["sha256"] != wanted:
        raise OpenWrtError(CERT_CHANGED, "certificate of %s:%s changed "
                           "again since it was shown; probe it again"
                           % (device.host, device.port))
    return {"status": "ok", "cert_sha256": wanted,
            "previous_sha256": device.cert_sha256 or "",
            "subject": info.get("subject", ""),
            "not_after": info.get("not_after", "")}
