"""System tab actions (SPEC section 7.3): hostname, reboot, Wi-Fi restart.

Each action writes its SPEC section 10 line. The hostname goes through
apply.apply_changes, which logs the old and new value itself.
"""

import re

from . import apply, changelog
from .errors import INVALID, OpenWrtError

# RFC 1123 label: 1-63 letters, digits or hyphens, no hyphen at either end.
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def valid_hostname(value):
    return isinstance(value, str) and bool(_HOSTNAME_RE.fullmatch(value))


def set_hostname(device, hostname, rundir, **kw):
    if not valid_hostname(hostname):
        raise OpenWrtError(INVALID, "invalid hostname: 1-63 letters, digits "
                           "or hyphens, not starting or ending with a hyphen")
    return apply.apply_changes(
        device, [("system", "@system[0]", "hostname", hostname)], rundir,
        **kw)


def _run(device, rundir, action, calls):
    from . import ubus
    try:
        with ubus.client_for(device, rundir) as client:
            for obj, method in calls:
                client.call(obj, method, {})
    except Exception as exc:
        changelog.log(device.name, action, "", changelog.result_of(exc))
        raise
    changelog.log(device.name, action, "", "ok")
    return {"status": "ok"}


def reboot(device, rundir):
    return _run(device, rundir, "reboot", [("system", "reboot")])


def wifi_restart(device, rundir):
    return _run(device, rundir, "wifi-restart",
                [("network.wireless", "down"), ("network.wireless", "up")])
