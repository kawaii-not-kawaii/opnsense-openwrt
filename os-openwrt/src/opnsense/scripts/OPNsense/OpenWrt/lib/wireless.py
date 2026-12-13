"""Radios and networks: read with allowed values, validate, write (SPEC 7.1, 7.2).

get-wireless joins the `wireless` UCI config, `network.wireless status`
(or its luci-rpc stand-in, ubus.wireless_status)
(radio section -> its first interface) and the radio's `iwinfo` lists
(freqlist, info.htmodes, txpowerlist, countrylist). A radio without an
interface up has no iwinfo device: it shows its UCI values with empty
choice lists and a note.

set-radio / set-network validate a form against the AP's live values and
lists (read again at save time), map the fields to UCI options and hand
the result to apply.apply_changes (SPEC 6). Only fields present in the
form are considered, and only options whose value changes are sent; a
field equal to the AP's current value is always accepted (it is not sent),
so a current value outside the lists (for example an encryption such as
"psk2+ccmp" set in LuCI) never blocks saving another field.

Wi-Fi keys:
- get-wireless reports only has_key, never the key;
- set-network sends `key` only when the form holds a new, non-empty one;
  a blank or missing key keeps the current key (the option is not sent);
- a key is required when switching from none/owe to a PSK/SAE mode, and
  whenever the section has no key yet;
- switching to none/owe leaves the key option alone: hostapd.sh ignores
  it for those modes, and the plugin never deletes a secret the user did
  not ask to remove. Switching back to PSK/SAE asks for a new key anyway.
Other options of a section (hostapd_bss_options, network, roaming, ...)
are never read into the output or written.
"""

import re

from . import apply
from .errors import ACL_DENIED, INVALID, UBUS_ERROR, OpenWrtError
from .ubus import client_for, wireless_status

ENCRYPTIONS = ["psk2", "psk-mixed", "sae", "sae-mixed", "owe", "none"]
KEYED = ("psk", "psk2", "psk-mixed", "sae", "sae-mixed")
NO_IFACE_NOTE = ("radio has no interface up: choices are shown when it is "
                 "up; only Enabled can be changed")
RADIO_FIELDS = ("enabled", "channel", "htmode", "txpower", "country")
NETWORK_FIELDS = ("enabled", "ssid", "encryption", "key", "hidden")

_SECTION_RE = re.compile(r"^[A-Za-z0-9_]+$")
_HWMODE_BAND = {"11g": "2g", "11b": "2g", "11a": "5g"}
# frequency ranges (MHz) per UCI band: 5 and 6 GHz channel numbers overlap
_BAND_MHZ = {"2g": (2400, 2500), "5g": (4900, 5935), "6g": (5935, 7125),
             "60g": (57000, 71000)}


class InvalidFields(OpenWrtError):
    """INVALID with a message per form field."""

    def __init__(self, fields):
        self.fields = dict(fields)
        super().__init__(INVALID, "; ".join(
            "%s: %s" % (k, v) for k, v in sorted(self.fields.items())))

    def as_dict(self):
        out = super().as_dict()
        out["fields"] = dict(self.fields)
        return out


def _flag(value):
    if value is None:
        return False
    return str(value).lower() in ("1", "true", "on", "yes", "enabled")


def _optional(client, obj, method, args=None):
    try:
        return client.call(obj, method, args)
    except OpenWrtError as exc:
        if exc.code in (ACL_DENIED, UBUS_ERROR):
            return None
        raise


def _results(data):
    rows = data.get("results") if isinstance(data, dict) else None
    return [r for r in rows if isinstance(r, dict)] \
        if isinstance(rows, list) else []


def _read(client):
    """(sections by name, wifi-devices, wifi-ifaces, live status)."""
    data = client.call("uci", "get", {"config": "wireless"})
    values = data.get("values") if isinstance(data, dict) else None
    if not isinstance(values, dict):
        raise OpenWrtError(UBUS_ERROR, "uci get wireless: malformed answer")
    items = sorted((s for s in values.values() if isinstance(s, dict)),
                   key=lambda s: s.get(".index", 0))
    devices = [s for s in items if s.get(".type") == "wifi-device"]
    ifaces = [s for s in items if s.get(".type") == "wifi-iface"]
    live = wireless_status(client)
    return ({s.get(".name"): s for s in items}, devices, ifaces,
            live if isinstance(live, dict) else {})


def _band(dev):
    return dev.get("band") or _HWMODE_BAND.get(dev.get("hwmode"))


def _ifname(live, name):
    state = live.get(name)
    if not isinstance(state, dict):
        return None
    for entry in state.get("interfaces") or []:
        if isinstance(entry, dict) and entry.get("ifname"):
            return entry["ifname"]
    return None


def _choices(client, ifname, band):
    """Allowed values of one radio from iwinfo on its interface."""
    out = {"channels": [], "htmodes": [], "txpowers": [], "countries": []}
    if not ifname:
        return out
    dev = {"device": ifname}
    lo, hi = _BAND_MHZ.get(band, (0, 10 ** 6))
    seen = set()
    for row in _results(_optional(client, "iwinfo", "freqlist", dev)):
        channel, mhz = row.get("channel"), row.get("mhz")
        if row.get("restricted") or not isinstance(channel, int) \
                or isinstance(channel, bool):
            continue
        if isinstance(mhz, int) and not lo <= mhz < hi:
            continue
        if channel not in seen:
            seen.add(channel)
            out["channels"].append({"value": str(channel), "mhz": mhz})
    if out["channels"]:
        out["channels"].insert(0, {"value": "auto", "mhz": None})
    info = _optional(client, "iwinfo", "info", dev)
    modes = info.get("htmodes") if isinstance(info, dict) else None
    if isinstance(modes, list):
        out["htmodes"] = [m for m in modes if isinstance(m, str) and m]
    seen = set()
    for row in _results(_optional(client, "iwinfo", "txpowerlist", dev)):
        dbm = row.get("dbm")
        if isinstance(dbm, int) and not isinstance(dbm, bool) \
                and dbm not in seen:
            seen.add(dbm)
            out["txpowers"].append({"value": str(dbm), "dbm": dbm,
                                    "mw": row.get("mw")})
    seen = set()
    for row in _results(_optional(client, "iwinfo", "countrylist", dev)):
        code = row.get("code")
        if isinstance(code, str) and code and code not in seen:
            seen.add(code)
            out["countries"].append({"code": code,
                                     "name": row.get("country") or code})
    return out


def _radio(client, dev, live):
    name = dev.get(".name")
    band = _band(dev)
    ifname = _ifname(live, name)
    state = live.get(name) if isinstance(live.get(name), dict) else {}
    return {
        "section": name, "band": band,
        "enabled": not _flag(dev.get("disabled")),
        "channel": dev.get("channel"), "htmode": dev.get("htmode"),
        "txpower": dev.get("txpower"), "country": dev.get("country"),
        "ifname": ifname, "up": bool(state.get("up")),
        "choices": _choices(client, ifname, band),
        "note": None if ifname else NO_IFACE_NOTE,
    }


def _is_ap(iface):
    return iface.get("mode", "ap") == "ap"


def _network(iface, bands):
    # Fields copied by name: the key and every other option stay out.
    radio = iface.get("device")
    return {
        "section": iface.get(".name"), "ssid": iface.get("ssid"),
        "device": radio, "band": bands.get(radio),
        "encryption": iface.get("encryption"),
        "hidden": _flag(iface.get("hidden")),
        "enabled": not _flag(iface.get("disabled")),
        "has_key": bool(iface.get("key")),
    }


def collect(client):
    """get-wireless: radios with allowed values, AP networks, encryptions."""
    _by_name, devices, ifaces, live = _read(client)
    radios = [_radio(client, dev, live) for dev in devices]
    bands = {r["section"]: r["band"] for r in radios}
    networks = [_network(i, bands) for i in ifaces if _is_ap(i)]
    return {"radios": radios, "networks": networks,
            "encryptions": list(ENCRYPTIONS)}


# -- validation ---------------------------------------------------------------

def check_section(section):
    if not isinstance(section, str) or not _SECTION_RE.match(section):
        raise InvalidFields({"section": "invalid section name"})
    return section


def _form(data, allowed):
    if not isinstance(data, dict):
        raise OpenWrtError(INVALID, "the form must be a JSON object")
    unknown = sorted(k for k in data if k not in allowed)
    if unknown:
        raise InvalidFields({k[:32]: "unknown field" for k in unknown})
    return data


def _text(value):
    """A form value as a string (numbers allowed), or None for blank."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value.strip() or None
    raise ValueError


def _bool(value):
    if isinstance(value, bool):
        return value
    if value in (0, 1, "0", "1"):
        return str(value) == "1"
    raise ValueError


def _flag_change(changes, section, option, current, on):
    """Set a 0/1 option to on; off deletes it (the OpenWrt default)."""
    if _flag(current) == on:
        return
    changes.append(("wireless", section, option, "1" if on else None))


def _lookup(client, section, typ):
    by_name, _devices, _ifaces, live = _read(client)
    sec = by_name.get(section)
    if sec is None or sec.get(".type") != typ:
        raise InvalidFields({"section": "no %s section %s" % (typ, section)})
    return sec, live


def plan_radio(client, section, data):
    """Validate a radio form; return the UCI changes (may be empty)."""
    check_section(section)
    data = _form(data, RADIO_FIELDS)
    dev, live = _lookup(client, section, "wifi-device")
    choices = _choices(client, _ifname(live, section), _band(dev))
    errors, changes = {}, []

    if "enabled" in data:
        try:
            on = _bool(data["enabled"])
            _flag_change(changes, section, "disabled", dev.get("disabled"),
                         not on)
        except ValueError:
            errors["enabled"] = "must be true or false"

    lists = {
        "channel": ([c["value"] for c in choices["channels"]],
                    "not a channel this radio allows"),
        "htmode": (choices["htmodes"], "not a width this radio supports"),
        "txpower": ([t["value"] for t in choices["txpowers"]],
                    "not a power level this radio supports"),
        "country": ([c["code"] for c in choices["countries"]],
                    "not a country code this radio knows"),
    }
    for field, (allowed, message) in lists.items():
        if field not in data:
            continue
        try:
            value = _text(data[field])
        except ValueError:
            errors[field] = "must be a string"
            continue
        if field == "country" and value is not None:
            value = value.upper()
        current = dev.get(field)
        if value == current:
            continue
        if value is None:
            if field != "txpower":      # blank txpower: driver default
                errors[field] = "required"
                continue
        elif value not in allowed:
            errors[field] = message if allowed else \
                "no choices: the radio has no interface up"
            continue
        changes.append(("wireless", section, field, value))
    if errors:
        raise InvalidFields(errors)
    return changes


def _keyed(encryption):
    return (encryption or "none").split("+")[0] in KEYED


def plan_network(client, section, data):
    """Validate a network form; return the UCI changes (may be empty)."""
    check_section(section)
    data = _form(data, NETWORK_FIELDS)
    iface, _live = _lookup(client, section, "wifi-iface")
    if not _is_ap(iface):
        raise InvalidFields({"section": "%s is not an access point network"
                             % section})
    errors, changes = {}, []

    if "enabled" in data:
        try:
            _flag_change(changes, section, "disabled", iface.get("disabled"),
                         not _bool(data["enabled"]))
        except ValueError:
            errors["enabled"] = "must be true or false"
    if "hidden" in data:
        try:
            _flag_change(changes, section, "hidden", iface.get("hidden"),
                         _bool(data["hidden"]))
        except ValueError:
            errors["hidden"] = "must be true or false"

    if "ssid" in data:
        ssid = data["ssid"]
        if not isinstance(ssid, str):
            errors["ssid"] = "must be a string"
        elif ssid != iface.get("ssid"):
            size = len(ssid.encode("utf-8"))
            if not 1 <= size <= 32:
                errors["ssid"] = "must be 1 to 32 bytes"
            elif re.search(r"[\x00-\x1f\x7f]", ssid):
                errors["ssid"] = "must not contain control characters"
            else:
                changes.append(("wireless", section, "ssid", ssid))

    current_enc = iface.get("encryption") or "none"
    encryption = current_enc
    if "encryption" in data:
        value = data["encryption"]
        if not isinstance(value, str):
            errors["encryption"] = "must be a string"
        elif value != current_enc:
            if value not in ENCRYPTIONS:
                errors["encryption"] = "must be one of %s" \
                    % ", ".join(ENCRYPTIONS)
            else:
                encryption = value
                changes.append(("wireless", section, "encryption", value))

    key = data.get("key")
    if key is not None and not isinstance(key, str):
        errors["key"] = "must be a string"
    elif "encryption" not in errors:
        if key:     # a typed key; never echoed in messages
            if not _keyed(encryption):
                errors["key"] = "no password is used with encryption %s" \
                    % encryption
            elif not 8 <= len(key) <= 63:
                errors["key"] = "must be 8 to 63 characters"
            elif not all(32 <= ord(c) <= 126 for c in key):
                errors["key"] = "only printable ASCII characters"
            else:
                changes.append(("wireless", section, "key", key))
        elif _keyed(encryption) and (not _keyed(current_enc)
                                     or not iface.get("key")):
            errors["key"] = "required for encryption %s" % encryption
    if errors:
        raise InvalidFields(errors)
    return changes


# -- writes -------------------------------------------------------------------

def _save(planner, device, section, data, rundir, **apply_kw):
    check_section(section)
    with client_for(device, rundir) as client:
        changes = planner(client, section, data)
    if not changes:
        return {"status": "unchanged", "changed": []}
    return apply.apply_changes(device, changes, rundir, **apply_kw)


def set_radio(device, section, data, rundir, **apply_kw):
    return _save(plan_radio, device, section, data, rundir, **apply_kw)


def set_network(device, section, data, rundir, **apply_kw):
    return _save(plan_network, device, section, data, rundir, **apply_kw)
