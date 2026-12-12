"""Devices list data: state, model, firmware and client count per device
(SPEC sections 4.3, 11 and 12).

Every device record is listed. Disabled records and records without a login
or pinned certificate are answered without contacting the AP; the others are
polled concurrently (at most MAX_WORKERS at a time, PER_DEVICE_BUDGET seconds
each). A failure on one AP only sets that device's status.
"""

import time
from concurrent.futures import ThreadPoolExecutor, wait
import xml.etree.ElementTree as ET

from . import config, ubus, updates
from .errors import (ACL_DENIED, INTERNAL, INVALID, UBUS_ERROR, UNREACHABLE,
                     OpenWrtError)

MAX_WORKERS = 4
PER_DEVICE_BUDGET = 6.0
CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 4.0

ONLINE = "online"
DISABLED = "disabled"
NOT_SET_UP = "not-set-up"


def _row(name="", host="", enabled=False, status=INVALID):
    return {"name": name, "host": host, "enabled": enabled, "status": status,
            "model": None, "firmware": None, "clients": None, "update": None}


def list_devices(path=None):
    """[(uuid, Device or None, node name)] for every record, config order.

    A record config.load_device rejects (bad port, no host) is listed with
    Device None so the grid still shows it.
    """
    path = path or config.config_path()
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise OpenWrtError(INVALID, "cannot read configuration: %s"
                           % type(exc).__name__)
    out = []
    for node in root.iterfind(config.DEVICES_PATH):
        uuid = node.get("uuid", "")
        name_node = node.find("name")
        name = (name_node.text or "").strip() if name_node is not None else ""
        try:
            device = config.load_device(uuid, path)
        except OpenWrtError:
            device = None
        out.append((uuid, device, name))
    return out


def update_summary(entry):
    """Short form of one updates.json entry, or None when never checked."""
    if not isinstance(entry, dict):
        return None
    error = entry.get("error")
    release = entry.get("release") or {}
    image = entry.get("image") or {}
    packages = entry.get("packages") or {}
    pkg_updates = packages.get("updates")
    return {
        "release": release.get("status"),
        "latest": release.get("latest"),
        "latest_stable": release.get("latest_stable"),
        "image": image.get("status"),
        "extra": len(image["extra"]) if isinstance(image.get("extra"), list)
        and image.get("status") == "custom" else None,
        "packages": len(pkg_updates) if isinstance(pkg_updates, list)
        and packages.get("status") == "ok" else None,
        "checked": entry.get("checked"),
        "error": error.get("error") if isinstance(error, dict) else None,
        "message": error.get("message") if isinstance(error, dict) else None,
    }


def wireless_interfaces(status):
    """AP interface names from a "network.wireless status" answer (or
    luci-rpc getWirelessDevices, same shape)."""
    names = []
    if not isinstance(status, dict):
        return names
    for radio in status.values():
        if not isinstance(radio, dict):
            continue
        for iface in radio.get("interfaces") or []:
            if not isinstance(iface, dict):
                continue
            ifname = iface.get("ifname")
            mode = (iface.get("config") or {}).get("mode", "ap")
            if isinstance(ifname, str) and ifname and mode == "ap" \
                    and ifname not in names:
                names.append(ifname)
    return names


def count_clients(client, deadline):
    """Associated stations over all AP interfaces, or None if unknown.

    A missing object or a denied call (the login predates the ACL that
    covers wireless) leaves the count unknown instead of failing the row.
    """
    try:
        status = ubus.wireless_status(client)
        if status is None:
            return None
        names = wireless_interfaces(status)
        total = 0
        for ifname in names:
            if time.monotonic() > deadline:
                return None
            data = client.call("hostapd." + ifname, "get_clients")
            clients = data.get("clients") if isinstance(data, dict) else None
            if not isinstance(clients, dict):
                return None
            total += len(clients)
        return total
    except OpenWrtError as exc:
        if exc.code in (ACL_DENIED, UBUS_ERROR):
            return None
        raise


def poll(device, rundir):
    """Status fields of one enabled, set-up device."""
    deadline = time.monotonic() + PER_DEVICE_BUDGET
    with ubus.UbusClient(device.host, device.port, device.cert_sha256,
                         device.username, device.password,
                         store=ubus.SessionStore(rundir, device.uuid),
                         connect_timeout=CONNECT_TIMEOUT,
                         read_timeout=READ_TIMEOUT) as client:
        board = client.call("system", "board")
        if not isinstance(board, dict):
            raise OpenWrtError(UBUS_ERROR, "unexpected board data")
        release = board.get("release")
        return {"status": ONLINE,
                "model": board.get("model") or None,
                "firmware": release.get("version")
                if isinstance(release, dict) else None,
                "clients": count_clients(client, deadline)}


def _poll_safe(device, rundir):
    try:
        return poll(device, rundir)
    except OpenWrtError as exc:
        return {"status": exc.code}
    except Exception:  # noqa: BLE001  one device never breaks the list
        return {"status": INTERNAL}


def overview(path=None, rundir=None, results=None, now=None):
    """The devices/overview document."""
    rundir = rundir or config.ensure_rundir()
    records = list_devices(path)
    cached = results if results is not None else updates.read_results()
    cached = (cached or {}).get("devices") or {}

    rows, todo = {}, {}
    for uuid, device, name in records:
        if device is None:
            rows[uuid] = _row(name, "", False, INVALID)
            continue
        row = _row(device.name, device.host, device.enabled)
        rows[uuid] = row
        if not device.enabled:
            row["status"] = DISABLED
        elif not device.password or device.cert_sha256 is None:
            row["status"] = NOT_SET_UP
        else:
            todo[uuid] = device
        row["update"] = update_summary(cached.get(uuid))

    if todo:
        # Bounded wait so a hung worker cannot stall the whole page.
        waves = -(-len(todo) // MAX_WORKERS)
        limit = waves * (PER_DEVICE_BUDGET + 2.0)
        pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
        futures = {pool.submit(_poll_safe, dev, rundir): uuid
                   for uuid, dev in todo.items()}
        done, _pending = wait(futures, timeout=limit)
        for future, uuid in futures.items():
            rows[uuid].update(future.result() if future in done
                              else {"status": UNREACHABLE})
        pool.shutdown(wait=False, cancel_futures=True)

    stamp = time.time() if now is None else now
    return {"devices": rows,
            "checked": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))}
