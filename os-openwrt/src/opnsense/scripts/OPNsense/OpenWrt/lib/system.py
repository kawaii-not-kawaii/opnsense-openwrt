"""System tab actions (SPEC section 7.3): hostname, reboot, Wi-Fi restart.

Each action writes its SPEC section 10 line. The hostname goes through
apply.apply_changes, which logs the old and new value itself.

Restart Wi-Fi runs `/sbin/wifi up` through rpcd `file exec`. The ACL grants
exec of the string "/sbin/wifi up" only: rpcd first checks the bare path
(not granted), then "path arg1 arg2 ..." (file.c rpc_file_exec_run), so
these exact arguments are the only ones allowed. OpenWrt's `/sbin/wifi up`
(the same as no argument) runs `network.wireless down`, `network reload`,
then `network.wireless up`, a full restart in one call. (`wifi reload` only runs
`network reload`, which reconfigures changed radios and is no restart.)
The ubus route, `network.wireless down`/`up`, cannot be used: on OpenWrt
25.12 the object rejects the `ubus_rpc_session` argument uhttpd adds to
every call over HTTPS; the script calls it from the AP's own shell.
The AP is reached over its wired address, so the call returns while the
radios restart; like reboot, it gets the client's usual timeouts and no
special waiting.
"""

import re

from . import apply, changelog
from .errors import INVALID, UBUS_ERROR, OpenWrtError

WIFI_COMMAND = "/sbin/wifi"
WIFI_PARAMS = ["up"]       # the ACL allows exactly "/sbin/wifi up"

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
            for obj, method, args in calls:
                data = client.call(obj, method, args)
                code = data.get("code") if isinstance(data, dict) else None
                if (obj, method) == ("file", "exec") and code != 0:
                    raise OpenWrtError(UBUS_ERROR, "%s exited with code %s"
                                       % (args.get("command"), code))
    except Exception as exc:
        changelog.log(device.name, action, "", changelog.result_of(exc))
        raise
    changelog.log(device.name, action, "", "ok")
    return {"status": "ok"}


def reboot(device, rundir):
    return _run(device, rundir, "reboot", [("system", "reboot", {})])


def wifi_restart(device, rundir):
    return _run(device, rundir, "wifi-restart",
                [("file", "exec", {"command": WIFI_COMMAND,
                                     "params": list(WIFI_PARAMS)})])
