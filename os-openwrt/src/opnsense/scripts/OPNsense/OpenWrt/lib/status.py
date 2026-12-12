"""Device status for the Overview tab (SPEC sections 11 and 12).

Joins `system board`, `system info`, the `wireless` UCI config,
`network.wireless status` (or its luci-rpc stand-in, ubus.wireless_status),
`iwinfo info` and `hostapd.<ifname> get_clients`
into one JSON-ready dict. Fields are copied by name from the UCI sections,
never wholesale, so the Wi-Fi password ("key") and other secrets cannot
reach the output.
"""

from .errors import ACL_DENIED, UBUS_ERROR, OpenWrtError
from .ubus import wireless_status

LOAD_SCALE = 65536.0
_HWMODE_BAND = {"11g": "2g", "11b": "2g", "11a": "5g"}


def _flag(value, default=False):
    """UCI boolean option: "1", "true", "on", "yes", "enabled" are true."""
    if value is None:
        return default
    return str(value).lower() in ("1", "true", "on", "yes", "enabled")


def _num(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional(client, obj, method, args=None):
    """Call and return the data, or None when this one call is refused."""
    try:
        return client.call(obj, method, args)
    except OpenWrtError as exc:
        # An unreachable AP or lost login must still fail the whole status.
        if exc.code in (ACL_DENIED, UBUS_ERROR):
            return None
        raise


def _sections(uci):
    values = uci.get("values") if isinstance(uci, dict) else None
    if not isinstance(values, dict):
        return [], []
    items = sorted((s for s in values.values() if isinstance(s, dict)),
                   key=lambda s: s.get(".index", 0))
    devices = [s for s in items if s.get(".type") == "wifi-device"]
    ifaces = [s for s in items if s.get(".type") == "wifi-iface"]
    return devices, ifaces


def _board(board):
    release = board.get("release") or {}
    firmware = " ".join(p for p in (release.get("version"),
                                    release.get("revision")) if p)
    return {"model": board.get("model"), "hostname": board.get("hostname"),
            "firmware": firmware or None, "target": release.get("target"),
            "kernel": board.get("kernel")}


def _system(info):
    load = info.get("load") or []
    memory = info.get("memory") or {}
    available = memory.get("available", memory.get("free"))
    return {"uptime_s": info.get("uptime"),
            "load": [round(v / LOAD_SCALE, 2) for v in load[:3]
                     if isinstance(v, (int, float))],
            "memory": {"total": memory.get("total"), "available": available}}


def _client_count(client, ifname, cache):
    """Associated stations on ifname; None when hostapd cannot be asked."""
    if ifname not in cache:
        data = _optional(client, "hostapd." + ifname, "get_clients")
        stations = data.get("clients") if isinstance(data, dict) else None
        cache[ifname] = len(stations) if isinstance(stations, dict) else None
    return cache[ifname]


def collect(client):
    """Return the status dict for an open UbusClient."""
    board = client.call("system", "board")
    info = client.call("system", "info")
    devices, ifaces = _sections(client.call("uci", "get",
                                            {"config": "wireless"}))
    live = wireless_status(client)
    live = live if isinstance(live, dict) else {}

    counts = {}
    radios = []
    bands = {}
    ifnames = {}    # wifi-iface section -> kernel interface name
    for dev in devices:
        name = dev.get(".name")
        state = live.get(name) if isinstance(live.get(name), dict) else {}
        names = []
        for entry in state.get("interfaces") or []:
            if isinstance(entry, dict) and entry.get("ifname"):
                names.append(entry["ifname"])
                if entry.get("section"):
                    ifnames[entry["section"]] = entry["ifname"]
        band = dev.get("band") or _HWMODE_BAND.get(dev.get("hwmode"))
        bands[name] = band
        channel_live = txpower_live = None
        if names:
            iw = _optional(client, "iwinfo", "info", {"device": names[0]})
            if isinstance(iw, dict):
                channel_live = iw.get("channel")
                txpower_live = iw.get("txpower")
        per_if = [_client_count(client, n, counts) for n in names]
        if any(c is None for c in per_if):
            clients = None
        else:
            clients = sum(per_if)
        radios.append({
            "section": name, "band": band, "channel": dev.get("channel"),
            "channel_live": channel_live, "width": dev.get("htmode"),
            "txpower_live": txpower_live, "country": dev.get("country"),
            "enabled": not _flag(dev.get("disabled")),
            "up": bool(state.get("up")), "interfaces": names,
            "clients": clients})

    networks = []
    for iface in ifaces:
        section = iface.get(".name")
        radio = iface.get("device")
        ifname = ifnames.get(section)
        clients = None
        if ifname and iface.get("mode", "ap") == "ap":
            clients = _client_count(client, ifname, counts)
        networks.append({
            "section": section, "ssid": iface.get("ssid"), "radio": radio,
            "band": bands.get(radio), "encryption": iface.get("encryption"),
            "hidden": _flag(iface.get("hidden")),
            "enabled": not _flag(iface.get("disabled")),
            "ifname": ifname, "clients": clients})

    return {"board": _board(board), "system": _system(info),
            "radios": radios, "networks": networks}
