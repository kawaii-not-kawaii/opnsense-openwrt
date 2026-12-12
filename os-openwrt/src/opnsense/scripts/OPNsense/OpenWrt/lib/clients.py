"""Connected clients of one AP (SPEC section 8).

Per AP interface, `hostapd.<ifname> get_clients` gives the stations, signal
and byte counters; `iwinfo assoclist` adds link rates, channel width, the
Wi-Fi generation and the connection time. The router supplies names and
addresses (DHCP leases, ARP, NDP) through a small adapter that runs configctl.

Choices:
- hostapd refused by the ACL raises ACL_DENIED (the AP needs a new setup);
  any other failure of one interface (object missing, radio down) skips that
  interface.
- iwinfo missing or refused for an interface leaves its fields null.
- Router lookups are best effort: a failure only leaves names and IPs empty.
- MACs are lower case (hostapd) while iwinfo uses upper case: all joins use
  the lower-case form.
- Usage (bytes/s) is not computed here; the browser diffs byte counters.
"""

import ipaddress
import json
import os
import re
import subprocess
import time

from .errors import ACL_DENIED, UBUS_ERROR, OpenWrtError
from .ubus import wireless_status

CONFIGCTL = "/usr/local/sbin/configctl"
CONFIGCTL_TIMEOUT = 5.0
# Tests (and the VM) point this at a directory of canned configctl output.
FIXTURES_ENV = "OPENWRT_ROUTER_FIXTURES"
_FIXTURE_FILES = {
    ("dnsmasq", "list", "leases"): "leases.json",
    ("interface", "list", "arp", "json"): "arp.json",
    ("interface", "list", "ndp"): "ndp.txt",
}
_MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
_HWMODE_BAND = {"11g": "2g", "11b": "2g", "11a": "5g"}


# -- router adapter -------------------------------------------------------

def run_configctl(args, timeout=CONFIGCTL_TIMEOUT):
    """Output of `configctl <args>` as text, or None on any failure."""
    fixtures = os.environ.get(FIXTURES_ENV)
    if fixtures:
        name = _FIXTURE_FILES.get(tuple(args))
        try:
            with open(os.path.join(fixtures, name), "r",
                      encoding="utf-8") as fh:
                return fh.read()
        except (OSError, TypeError):
            return None
    try:
        proc = subprocess.run([CONFIGCTL] + list(args), capture_output=True,
                              text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _json(text):
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def norm_mac(value):
    """Lower-case MAC, or None when value is not a MAC address."""
    if not isinstance(value, str):
        return None
    mac = value.strip().lower().replace("-", ":")
    return mac if _MAC_RE.match(mac) else None


def _address(value):
    """ipaddress object without scope id, or None."""
    if not isinstance(value, str):
        return None
    try:
        return ipaddress.ip_address(value.strip().split("%")[0])
    except ValueError:
        return None


def _global_v6(addr):
    return (addr is not None and addr.version == 6 and not addr.is_link_local
            and not addr.is_multicast and not addr.is_loopback
            and not addr.is_unspecified)


def _hostname(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    return None if value in ("", "*", "-") else value


class Names:
    """MAC -> {"hostname", "ipv4", "ipv6": set} from the router's tables."""

    def __init__(self):
        self.by_mac = {}

    def _entry(self, mac):
        return self.by_mac.setdefault(
            mac, {"hostname": None, "ipv4": None, "arp4": None,
                  "arp_name": None, "ipv6": set()})

    def add_leases(self, data):
        records = data.get("records") if isinstance(data, dict) else None
        for rec in records if isinstance(records, list) else []:
            mac = norm_mac(rec.get("hwaddr")) if isinstance(rec, dict) else None
            addr = _address(rec.get("address")) if mac else None
            if addr is None:
                continue
            entry = self._entry(mac)
            if entry["hostname"] is None:
                entry["hostname"] = _hostname(rec.get("hostname"))
            if addr.version == 4:
                entry["ipv4"] = entry["ipv4"] or str(addr)
            elif _global_v6(addr):
                entry["ipv6"].add(str(addr))

    def add_arp(self, data):
        for rec in data if isinstance(data, list) else []:
            if not isinstance(rec, dict) or rec.get("expired"):
                continue
            mac = norm_mac(rec.get("mac"))
            addr = _address(rec.get("ip"))
            if mac is None or addr is None or addr.version != 4:
                continue
            entry = self._entry(mac)
            entry["arp4"] = entry["arp4"] or str(addr)
            entry["arp_name"] = entry["arp_name"] or _hostname(
                rec.get("hostname"))

    def add_ndp(self, text):
        """Table "ip mac intf manufacturer", header line first."""
        for line in (text or "").splitlines()[1:]:
            parts = line.split()
            if len(parts) < 2:
                continue
            addr, mac = _address(parts[0]), norm_mac(parts[1])
            if mac and _global_v6(addr):
                self._entry(mac)["ipv6"].add(str(addr))

    def lookup(self, mac):
        entry = self.by_mac.get(mac)
        if entry is None:
            return None, None, []
        return (entry["hostname"] or entry["arp_name"],
                entry["ipv4"] or entry["arp4"], sorted(entry["ipv6"]))


def router_names(runner=None):
    runner = runner or run_configctl
    names = Names()
    names.add_leases(_json(runner(["dnsmasq", "list", "leases"])))
    names.add_arp(_json(runner(["interface", "list", "arp", "json"])))
    names.add_ndp(runner(["interface", "list", "ndp"]))
    return names


# -- AP side --------------------------------------------------------------

def _optional(client, obj, method, args=None):
    """Data of the call, or None when the AP refuses or lacks it."""
    try:
        return client.call(obj, method, args)
    except OpenWrtError as exc:
        if exc.code in (ACL_DENIED, UBUS_ERROR):
            return None
        raise


def _sections(uci):
    values = uci.get("values") if isinstance(uci, dict) else None
    if not isinstance(values, dict):
        return {}, {}
    devices, ifaces = {}, {}
    for sec in values.values():
        if isinstance(sec, dict):
            if sec.get(".type") == "wifi-device":
                devices[sec.get(".name")] = sec
            elif sec.get(".type") == "wifi-iface":
                ifaces[sec.get(".name")] = sec
    return devices, ifaces


def _band_from_freq(freq):
    if not isinstance(freq, int):
        return None
    if 2400 <= freq < 2500:
        return "2g"
    if 5000 <= freq < 5925:
        return "5g"
    if 5925 <= freq <= 7125:
        return "6g"
    return None


def ap_interfaces(client):
    """[{"ifname", "ssid", "radio", "band"}] for every AP interface."""
    live = wireless_status(client)
    live = live if isinstance(live, dict) else {}
    devices, ifaces = _sections(_optional(client, "uci", "get",
                                          {"config": "wireless"}))
    result = []
    for radio, state in live.items():
        if not isinstance(state, dict):
            continue
        dev = devices.get(radio, {})
        band = dev.get("band") or _HWMODE_BAND.get(dev.get("hwmode"))
        for entry in state.get("interfaces") or []:
            if not isinstance(entry, dict) or not entry.get("ifname"):
                continue
            conf = ifaces.get(entry.get("section"), {})
            live_conf = entry.get("config") or {}
            mode = conf.get("mode") or live_conf.get("mode") or "ap"
            if mode != "ap":
                continue
            result.append({"ifname": entry["ifname"],
                           "ssid": conf.get("ssid") or live_conf.get("ssid"),
                           "radio": radio, "band": band})
    return result


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) \
        else None


def _mbit(kbit):
    """kbit/s -> Mbit/s, one decimal."""
    return round(kbit / 1000.0, 1) if isinstance(kbit, (int, float)) \
        and not isinstance(kbit, bool) else None


def _standard(*sides):
    for flag, name in (("eht", "EHT"), ("he", "HE"), ("vht", "VHT"),
                       ("ht", "HT")):
        if any(isinstance(s, dict) and s.get(flag) for s in sides):
            return name
    return "legacy" if any(isinstance(s, dict) for s in sides) else None


def _assoc_by_mac(client, ifname):
    """{mac: assoclist entry} or None when iwinfo cannot be asked."""
    data = _optional(client, "iwinfo", "assoclist", {"device": ifname})
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return None
    out = {}
    for rec in results:
        mac = norm_mac(rec.get("mac")) if isinstance(rec, dict) else None
        if mac:
            out[mac] = rec
    return out


def _client(mac, iface, freq, host, assoc, names):
    bytes_ = host.get("bytes") if isinstance(host.get("bytes"), dict) else {}
    tx = assoc.get("tx") if isinstance(assoc.get("tx"), dict) else None
    rx = assoc.get("rx") if isinstance(assoc.get("rx"), dict) else None
    signal = _int(host.get("signal"))
    if signal is None:
        signal = _int(assoc.get("signal"))
    width = None
    for side in (tx, rx):
        if side and _int(side.get("mhz")):
            width = side["mhz"]
            break
    hostname, ipv4, ipv6 = names.lookup(mac)
    return {"mac": mac, "hostname": hostname, "ipv4": ipv4, "ipv6": ipv6,
            "ssid": iface["ssid"],
            "band": iface["band"] or _band_from_freq(freq),
            "radio": iface["radio"], "ifname": iface["ifname"],
            "signal": signal,
            "rate_down_mbps": _mbit(tx.get("rate")) if tx else None,
            "rate_up_mbps": _mbit(rx.get("rate")) if rx else None,
            "width_mhz": width,
            "standard": _standard(tx, rx),
            "connected_s": _int(assoc.get("connected_time")),
            # AP view: tx goes to the client (down), rx comes from it (up)
            "bytes_down": _int(bytes_.get("tx")),
            "bytes_up": _int(bytes_.get("rx"))}


def collect(client, runner=None):
    """Return {"sampled_ms", "clients"} for an open UbusClient."""
    sampled = []     # (iface, freq, {mac: hostapd record}, assoc or None)
    for iface in ap_interfaces(client):
        try:
            data = client.call("hostapd." + iface["ifname"], "get_clients")
        except OpenWrtError as exc:
            if exc.code == UBUS_ERROR:      # radio down, object missing
                continue
            raise                           # ACL_DENIED, UNREACHABLE, ...
        stations = data.get("clients") if isinstance(data, dict) else None
        if not isinstance(stations, dict):
            continue
        records = {}
        for key, rec in stations.items():
            mac = norm_mac(key)
            if mac and isinstance(rec, dict):
                records[mac] = rec
        assoc = _assoc_by_mac(client, iface["ifname"]) if records else {}
        sampled.append((iface, data.get("freq"), records, assoc))
    sampled_ms = int(time.time() * 1000)

    names = router_names(runner)
    clients = []
    for iface, freq, records, assoc in sampled:
        for mac, host in sorted(records.items()):
            clients.append(_client(
                mac, iface, freq, host,
                {} if assoc is None else assoc.get(mac, {}), names))
    return {"sampled_ms": sampled_ms, "clients": clients}

