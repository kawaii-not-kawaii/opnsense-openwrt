"""SSH for the one-time setup (SPEC section 5).

probe_host_keys() lists the AP's SSH host keys with their SHA-256
fingerprints (`ssh-keygen -l` format) for the user to confirm.
run_script() runs a shell script as root on the AP with the system OpenSSH
client, trusting only the confirmed host key.

How the root password reaches ssh: through SSH_ASKPASS. run_script()
writes it to a mode 0600 file in a private 0700 directory under the
runtime directory, next to a two-line askpass script that cats it, and sets
SSH_ASKPASS_REQUIRE=force (OpenSSH >= 8.4) so ssh asks that program even
without a terminal or DISPLAY. The password is never in argv or in an
environment value, and the directory is removed when ssh ends.

Host key: a temporary known_hosts holds exactly the confirmed key under a
HostKeyAlias, with StrictHostKeyChecking=yes and no global file. If the AP
presents another key, ssh stops at key exchange, before authentication, so
the password is never sent to it.

Environment overrides (for tests): OPENWRT_SSH and OPENWRT_SSH_KEYSCAN, a
JSON list giving the command to run instead of ssh / ssh-keyscan.
"""

import base64
import binascii
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile

from .errors import (AUTH_FAILED, HOSTKEY_CHANGED, INVALID, UBUS_ERROR,
                     UNREACHABLE, OpenWrtError)

# OPNsense installs OpenSSH from ports; plain FreeBSD has it in base.
SSH_CANDIDATES = ("/usr/local/bin/ssh", "/usr/bin/ssh")
KEYSCAN_CANDIDATES = ("/usr/local/bin/ssh-keyscan", "/usr/bin/ssh-keyscan")

# key type in known_hosts -> host key algorithms that use it
KEY_TYPES = {
    "ssh-ed25519": "ssh-ed25519",
    "ecdsa-sha2-nistp256": "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384": "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521": "ecdsa-sha2-nistp521",
    "ssh-rsa": "rsa-sha2-512,rsa-sha2-256",
}
HOST_KEY_ALIAS = "openwrt-setup"
SCAN_TIMEOUT = 5
CONNECT_TIMEOUT = 8
RUN_TIMEOUT = 120

FINGERPRINT_RE = re.compile(r"^SHA256:[A-Za-z0-9+/]{43}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:-]*$")
_SECRETISH = re.compile(r"\$[0-9a-z]+\$\S*")


def normalize_hostkey_fingerprint(value):
    """Return "SHA256:<43 base64 chars>" or None."""
    fp = (value or "").strip()
    return fp if FINGERPRINT_RE.match(fp) else None


def fingerprint(blob):
    """SHA-256 fingerprint of a key blob, as `ssh-keygen -l` prints it."""
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii")
    return "SHA256:" + digest.rstrip("=")


def _check_host(host, port):
    if not _HOST_RE.match(host or ""):
        raise OpenWrtError(INVALID, "invalid host")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise OpenWrtError(INVALID, "invalid SSH port")


def _command(env_name, candidates):
    override = os.environ.get(env_name)
    if override:
        try:
            cmd = json.loads(override)
        except ValueError:
            cmd = None
        if not isinstance(cmd, list) or not cmd or \
                not all(isinstance(c, str) for c in cmd):
            raise OpenWrtError(INVALID, "%s must be a JSON list" % env_name)
        return cmd
    for candidate in candidates:
        if os.access(candidate, os.X_OK):
            return [candidate]
    raise OpenWrtError(INVALID, "%s command not found"
                       % os.path.basename(candidates[0]))


def parse_keys(text):
    """Parse ssh-keyscan output into [{"type", "key", "sha256"}].

    Lines with an unknown type or a blob that does not name its own type
    are skipped; duplicates are dropped.
    """
    keys = []
    seen = set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[0].startswith("#"):
            continue
        ktype, b64 = parts[1], parts[2]
        if ktype not in KEY_TYPES:
            continue
        try:
            blob = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            continue
        name = ktype.encode("ascii")
        if blob[:4] != len(name).to_bytes(4, "big") or \
                blob[4:4 + len(name)] != name:
            continue
        fp = fingerprint(blob)
        if fp in seen:
            continue
        seen.add(fp)
        keys.append({"type": ktype, "key": b64, "sha256": fp})
    return keys


def scan_host_keys(host, port):
    """The AP's host keys with fingerprints (UNREACHABLE if none)."""
    _check_host(host, port)
    cmd = _command("OPENWRT_SSH_KEYSCAN", KEYSCAN_CANDIDATES) + [
        "-q", "-T", str(SCAN_TIMEOUT), "-p", str(port),
        "-t", "ed25519,ecdsa,rsa", host]
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=SCAN_TIMEOUT * 6)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OpenWrtError(UNREACHABLE, "SSH host key scan of %s:%s failed "
                           "(%s)" % (host, port, type(exc).__name__)) \
            from None
    keys = parse_keys(proc.stdout.decode("utf-8", "replace"))
    if not keys:
        raise OpenWrtError(UNREACHABLE, "no SSH host key from %s:%s (is SSH "
                           "enabled on the access point?)" % (host, port))
    return keys


def probe_host_keys(host, port):
    """[{"type", "sha256"}] for the setup dialog."""
    return [{"type": k["type"], "sha256": k["sha256"]}
            for k in scan_host_keys(host, port)]


def find_confirmed_key(host, port, wanted):
    """Scan again; return the key whose fingerprint the user confirmed."""
    for key in scan_host_keys(host, port):
        if key["sha256"] == wanted:
            return key
    raise OpenWrtError(HOSTKEY_CHANGED, "SSH host key of %s:%s is not the "
                       "confirmed one; probe it again" % (host, port))


def _last_line(data):
    """Last non-empty stderr line, cleaned for an error message."""
    lines = [ln.strip() for ln in data.decode("utf-8", "replace")
             .splitlines() if ln.strip()]
    text = lines[-1] if lines else ""
    text = _SECRETISH.sub("[redacted]", text)
    return re.sub(r"[\x00-\x1f\x7f]", " ", text)[:200]


def _write_private(path, data, mode):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, mode)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.chmod(path, mode)


def run_script(host, port, key, password, script, workdir):
    """Run `script` with /bin/sh as root on host; return its stdout (text).

    key is the confirmed host key from find_confirmed_key().
    """
    _check_host(host, port)
    if key.get("type") not in KEY_TYPES:
        raise OpenWrtError(INVALID, "unsupported host key type")
    if "\n" in password or "\r" in password:
        raise OpenWrtError(INVALID, "root password contains a line break")
    ssh = _command("OPENWRT_SSH", SSH_CANDIDATES)
    tmp = tempfile.mkdtemp(prefix="ssh-", dir=workdir)
    try:
        os.chmod(tmp, 0o700)
        known_hosts = os.path.join(tmp, "known_hosts")
        pwfile = os.path.join(tmp, "pw")
        askpass = os.path.join(tmp, "askpass")
        _write_private(known_hosts, ("%s %s %s\n" % (
            HOST_KEY_ALIAS, key["type"], key["key"])).encode("ascii"), 0o600)
        _write_private(pwfile, password.encode("utf-8"), 0o600)
        _write_private(askpass, ("#!/bin/sh\nexec cat %s\n"
                                 % shlex.quote(pwfile)).encode("utf-8"),
                       0o700)
        options = {
            "BatchMode": "no",
            "PreferredAuthentications": "password,keyboard-interactive",
            "PubkeyAuthentication": "no",
            "NumberOfPasswordPrompts": "1",
            "ConnectTimeout": str(CONNECT_TIMEOUT),
            "UserKnownHostsFile": known_hosts,
            "GlobalKnownHostsFile": "/dev/null",
            "StrictHostKeyChecking": "yes",
            "HostKeyAlias": HOST_KEY_ALIAS,
            "HostKeyAlgorithms": KEY_TYPES[key["type"]],
            "CheckHostIP": "no",
            "UpdateHostKeys": "no",
            "VerifyHostKeyDNS": "no",
            "ControlMaster": "no",
            "ControlPath": "none",
            "ForwardAgent": "no",
            "ForwardX11": "no",
            "ClearAllForwardings": "yes",
            "LogLevel": "ERROR",
        }
        argv = list(ssh) + ["-F", "/dev/null", "-T"]
        for name, value in options.items():
            argv += ["-o", "%s=%s" % (name, value)]
        argv += ["-p", str(port), "-l", "root", host, "/bin/sh -s"]
        env = {k: v for k, v in os.environ.items()
               if k not in ("DISPLAY", "SSH_AUTH_SOCK", "SSH_ASKPASS",
                            "SSH_ASKPASS_REQUIRE")}
        env.update({"SSH_ASKPASS": askpass, "SSH_ASKPASS_REQUIRE": "force",
                    "HOME": tmp})
        try:
            proc = subprocess.run(argv, input=script.encode("utf-8"),
                                  capture_output=True, env=env,
                                  timeout=RUN_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise OpenWrtError(UNREACHABLE, "SSH session with %s:%s timed "
                               "out" % (host, port)) from None
        except OSError as exc:
            raise OpenWrtError(INVALID, "cannot run ssh (%s)"
                               % type(exc).__name__) from None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    where = "%s:%s" % (host, port)
    if proc.returncode == 255:
        err = proc.stderr.decode("utf-8", "replace")
        if "Host key verification failed" in err or \
                "IDENTIFICATION HAS CHANGED" in err or \
                "host key is known" in err:
            raise OpenWrtError(HOSTKEY_CHANGED, "SSH host key of %s is not "
                               "the confirmed one" % where)
        if "Permission denied" in err or "Too many authentication" in err:
            raise OpenWrtError(AUTH_FAILED, "SSH login as root to %s "
                               "rejected: check the root password" % where)
        raise OpenWrtError(UNREACHABLE, "SSH to %s failed: %s"
                           % (where, _last_line(proc.stderr)))
    if proc.returncode != 0:
        raise OpenWrtError(UBUS_ERROR, "setup script on %s failed (exit %d)"
                           ": %s" % (where, proc.returncode,
                                     _last_line(proc.stderr)))
    return proc.stdout.decode("utf-8", "replace")
