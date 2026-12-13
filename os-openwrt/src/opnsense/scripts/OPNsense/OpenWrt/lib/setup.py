"""Adding a device: restricted rpcd login on the AP (SPEC section 5).

A stock OpenWrt root session over HTTP ubus may not write
/usr/share/rpcd/acl.d/ or the rpcd config (LuCI's ACL files grant root
nothing more), so setup() does steps 3.1-3.4 over SSH as root and only the
verification over ubus:

  first  re-check the HTTPS certificate and the SSH host key against the
         fingerprints the user confirmed; a difference stops here, before
         the root password is sent anywhere
  3.1-3.4 one POSIX sh script (build_script) run by `ssh root@ap /bin/sh -s`:
         write the shipped ACL; create or update the rpcd `login` section
         for opnsense with a hash made on this router (`openssl passwd
         -6`); add the ACL to /etc/sysupgrade.conf; `/etc/init.d/rpcd
         reload`
  3.5    log in as opnsense over ubus and call "system board"

Step 3.6 (saving username, password and fingerprints) is the API
controller's job: it stores the result through the model so OPNsense's
config locking and history apply.

rpcd facts this relies on (openwrt/rpcd, session.c):
- rpc_login_test_permission() only looks at options of type UCI_TYPE_LIST
  for `read` / `write`, so both must be uci lists (`uci add_list`).
- rpc_login_test_password() crypt()s the password against the stored hash,
  so a `$6$` (SHA-512 crypt) hash from openssl works with musl.
- `reload` sends SIGHUP and rpcd re-executes itself, so the first login
  right after it can fail (verify_login retries).

The root password reaches the backend only as a file in the runtime
directory; read_secret_file() reads and deletes it before anything else,
and ssh.run_script() hands it to ssh through SSH_ASKPASS.
"""

import json
import os
import re
import secrets
import shutil
import stat
import string
import subprocess
import time

from . import ssh, ubus
from .config import normalize_fingerprint
from .errors import (AUTH_FAILED, CERT_CHANGED, INVALID, UBUS_ERROR,
                     UNREACHABLE, OpenWrtError)

ACL_FILE = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "acl", "opnsense.json")
AP_ACL_PATH = "/usr/share/rpcd/acl.d/opnsense.json"
USERNAME = "opnsense"
ACL_GROUP = "opnsense"
PASSWORD_LENGTH = 32
PASSWORD_ALPHABET = string.ascii_letters + string.digits
HASH_RE = re.compile(r"^\$6\$[./0-9A-Za-z]{1,16}\$[./0-9A-Za-z]{86}$")
ACL_HEREDOC_END = "OPNSENSE_ACL_EOF"
RESULT_RE = re.compile(r"^OPENWRT-SETUP-OK login=(created|updated) "
                       r"sysupgrade=(added|present)$", re.M)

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


# -- the script run on the AP (steps 3.1-3.4) -------------------------

# busybox ash on OpenWrt. Idempotent: a re-run replaces the password and
# leaves exactly one login section for opnsense (extra ones, e.g. from an
# earlier manual setup, are deleted). Prints one result line at the end.
SCRIPT_TEMPLATE = r"""set -e
umask 022
ACL=@ACL_PATH@
HASH='@HASH@'

# 3.1 the shipped ACL
mkdir -p /usr/share/rpcd/acl.d
cat > "$ACL.new" <<'@END@'
@ACL@@END@
chmod 0644 "$ACL.new"
mv -f "$ACL.new" "$ACL"

# 3.2 rpcd login section; read/write must be lists (rpcd ignores options)
SECS=$(uci -X show rpcd | sed -n "s/^rpcd\.\([^.]*\)\.username='@USER@'$/\1/p")
SEC=$(echo "$SECS" | sed -n 1p)
for extra in $(echo "$SECS" | sed 1d); do uci delete "rpcd.$extra"; done
if [ -n "$SEC" ]; then LOGIN=updated; else SEC=$(uci add rpcd login); LOGIN=created; fi
uci set "rpcd.$SEC.username=@USER@"
uci set "rpcd.$SEC.password=$HASH"
uci -q delete "rpcd.$SEC.read" || true
uci -q delete "rpcd.$SEC.write" || true
uci add_list "rpcd.$SEC.read=@GROUP@"
uci add_list "rpcd.$SEC.write=@GROUP@"
uci commit rpcd

# 3.3 keep the ACL across firmware upgrades
touch /etc/sysupgrade.conf
if grep -qxF "$ACL" /etc/sysupgrade.conf; then
    SYSUPGRADE=present
else
    if [ -s /etc/sysupgrade.conf ] && [ -n "$(tail -c 1 /etc/sysupgrade.conf)" ]; then
        echo >> /etc/sysupgrade.conf
    fi
    echo "$ACL" >> /etc/sysupgrade.conf
    SYSUPGRADE=added
fi

# 3.4 reload rpcd
/etc/init.d/rpcd reload

echo "OPENWRT-SETUP-OK login=$LOGIN sysupgrade=$SYSUPGRADE"
"""


def build_script(acl_text, password_hash):
    """The setup script for the AP, with the ACL and the password hash.

    The hash is not the password, but the script is still never logged.
    """
    if not HASH_RE.match(password_hash or ""):
        raise OpenWrtError(INVALID, "unexpected password hash format")
    if not acl_text.endswith("\n"):
        acl_text += "\n"
    if ACL_HEREDOC_END in acl_text.splitlines():
        raise OpenWrtError(INVALID, "ACL file contains the here-document "
                           "delimiter")
    script = SCRIPT_TEMPLATE
    for placeholder, value in (("@ACL_PATH@", AP_ACL_PATH),
                               ("@USER@", USERNAME), ("@GROUP@", ACL_GROUP),
                               ("@END@", ACL_HEREDOC_END),
                               ("@HASH@", password_hash)):
        script = script.replace(placeholder, value)
    # last, so nothing inside the ACL is taken for a placeholder
    return script.replace("@ACL@", acl_text)


def check_script_result(output, where):
    """The script's result line, or UBUS_ERROR if it did not finish."""
    match = RESULT_RE.search((output or "").replace("\r\n", "\n"))
    if match is None:
        raise OpenWrtError(UBUS_ERROR, "setup script on %s did not report "
                           "success" % where)
    return {"login": match.group(1), "sysupgrade": match.group(2)}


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


def setup(device, root_password, cert_sha256, hostkey_sha256, rundir,
          ssh_port=22):
    """Run steps 3.1-3.5 on device; return the JSON result for the caller.

    cert_sha256 and hostkey_sha256 are the fingerprints the user confirmed.
    Both are checked again before the root password goes anywhere: the
    host key by a fresh scan and again by ssh itself (StrictHostKeyChecking
    against only that key), the certificate by a probe, and every ubus
    connection afterwards is pinned to it.
    """
    pin = normalize_fingerprint(cert_sha256)
    if pin is None:
        raise OpenWrtError(INVALID, "no confirmed certificate fingerprint: "
                           "probe the access point and confirm it first")
    hostkey = ssh.normalize_hostkey_fingerprint(hostkey_sha256)
    if hostkey is None:
        raise OpenWrtError(INVALID, "no confirmed SSH host key fingerprint: "
                           "probe the access point and confirm it first")
    if not isinstance(ssh_port, int) or not 1 <= ssh_port <= 65535:
        raise OpenWrtError(INVALID, "invalid SSH port")
    acl_text = load_acl()

    if ubus.probe_cert(device.host, device.port)["sha256"] != pin:
        raise OpenWrtError(CERT_CHANGED, "certificate of %s:%s is not the "
                           "confirmed one; probe it again"
                           % (device.host, device.port))
    key = ssh.find_confirmed_key(device.host, ssh_port, hostkey)

    password = generate_password()
    script = build_script(acl_text, hash_password(password))
    where = "%s:%s" % (device.host, ssh_port)
    output = ssh.run_script(device.host, ssh_port, key, root_password,
                            script, rundir)
    check_script_result(output, where)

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
        "ssh_hostkey_sha256": hostkey,
        "board": {
            "hostname": str(board.get("hostname", ""))[:64],
            "model": str(board.get("model", ""))[:128],
            "release": str(release.get("description", ""))[:128]
            if isinstance(release, dict) else "",
        },
        "password": password,
    }


def probe(host, https_port, ssh_port):
    """The HTTPS certificate and the SSH host keys, for the user to confirm."""
    info = ubus.probe_cert(host, https_port)
    info["ssh_port"] = ssh_port
    info["ssh_hostkeys"] = ssh.probe_host_keys(host, ssh_port)
    return info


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
