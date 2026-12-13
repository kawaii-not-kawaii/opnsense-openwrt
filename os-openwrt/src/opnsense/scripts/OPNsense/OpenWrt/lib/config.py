"""Device records from config.xml and the backend's runtime directory.

The backend reads config.xml directly because the model never returns the
stored password (UpdateOnlyTextField, SPEC section 3).

Environment overrides (for tests):
  OPENWRT_CONFIG   path of config.xml       (default /conf/config.xml)
  OPENWRT_RUNDIR   runtime directory        (default /var/run/openwrt)
"""

import os
import re
import xml.etree.ElementTree as ET

from .errors import INVALID, OpenWrtError

DEFAULT_CONFIG = "/conf/config.xml"
DEFAULT_RUNDIR = "/var/run/openwrt"
DEVICES_PATH = "./OPNsense/openwrt/devices/device"

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                      r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def config_path():
    return os.environ.get("OPENWRT_CONFIG") or DEFAULT_CONFIG


def rundir():
    return os.environ.get("OPENWRT_RUNDIR") or DEFAULT_RUNDIR


def ensure_rundir():
    """Create the runtime directory (mode 0700) and return its path."""
    path = rundir()
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def valid_uuid(value):
    return bool(_UUID_RE.match(value or ""))


def normalize_fingerprint(value):
    """Return a SHA-256 fingerprint as 64 lowercase hex chars, or None."""
    fp = (value or "").strip().replace(":", "").lower()
    return fp if _SHA256_RE.match(fp) else None


class Device:
    """One device record. The password is kept out of repr()."""

    __slots__ = ("uuid", "enabled", "name", "host", "port", "username",
                 "password", "cert_sha256")

    def __init__(self, uuid, enabled, name, host, port, username, password,
                 cert_sha256):
        self.uuid = uuid
        self.enabled = enabled
        self.name = name
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.cert_sha256 = cert_sha256

    def __repr__(self):
        return "Device(uuid=%r, name=%r, host=%r, port=%r)" % (
            self.uuid, self.name, self.host, self.port)


def _text(node, tag, default=""):
    child = node.find(tag)
    if child is None or child.text is None:
        return default
    return child.text.strip()


def load_device(uuid, path=None):
    """Read one device record; raise OpenWrtError(INVALID) if unusable."""
    if not valid_uuid(uuid):
        raise OpenWrtError(INVALID, "invalid access point id")
    path = path or config_path()
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise OpenWrtError(INVALID, "cannot read configuration: %s"
                           % type(exc).__name__)
    node = None
    for candidate in root.iterfind(DEVICES_PATH):
        if candidate.get("uuid", "").lower() == uuid.lower():
            node = candidate
            break
    if node is None:
        raise OpenWrtError(INVALID, "unknown access point %s" % uuid)

    port_text = _text(node, "port") or "443"
    try:
        port = int(port_text)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise OpenWrtError(INVALID, "access point %s has an invalid port" % uuid)
    host = _text(node, "host")
    if not host:
        raise OpenWrtError(INVALID, "access point %s has no host" % uuid)

    return Device(
        uuid=node.get("uuid"),
        enabled=_text(node, "enabled", "1") == "1",
        name=_text(node, "name"),
        host=host,
        port=port,
        username=_text(node, "username") or "opnsense",
        # Passwords may legitimately start or end with spaces: no strip().
        password=(node.find("password").text or "")
        if node.find("password") is not None else "",
        cert_sha256=normalize_fingerprint(_text(node, "cert_sha256")),
    )
