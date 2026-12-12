"""openwrt.py clients (issue #7): AP data joined with router-side names."""

import copy
import json
import os
import unittest
from unittest import mock

import fake_ap
from fake_ap import STATUS_ACL, STATUS_UCI_WIRELESS, assoc_record, host_record
from support import DEVICE_UUID
from test_cli import CliTestCase

from lib import clients as lib_clients

M1 = "aa:bb:cc:00:00:01"    # 5 GHz, lease + NDP
M2 = "aa:bb:cc:00:00:02"    # 5 GHz, IPv6 only, no lease name
M3 = "aa:bb:cc:00:00:03"    # 2.4 GHz, ARP only
M4 = "aa:bb:cc:00:00:04"    # nothing known (randomised MAC)

LEASES = {"records": [
    {"expire": 0, "hwaddr": M1.upper(), "iaid": "", "address": "192.0.2.10",
     "hostname": "laptop", "client_id": "", "if": "ix1"},
    {"expire": 0, "hwaddr": M1, "iaid": "1", "address": "2001:db8::10",
     "hostname": "laptop", "client_id": "", "if": "ix1"},
    {"expire": 0, "hwaddr": "", "iaid": "2", "address": "2001:db8::99",
     "hostname": "duid-only", "client_id": "", "if": "ix1"},
    {"expire": 0, "hwaddr": M3, "address": "192.0.2.30", "hostname": "*"},
]}
ARP = [
    {"mac": M3, "ip": "198.51.100.30", "intf": "ix1", "expired": False,
     "hostname": "arp-name", "manufacturer": ""},
    {"mac": M1, "ip": "198.51.100.77", "intf": "ix1", "expired": False,
     "hostname": "other"},
    {"mac": M4, "ip": "198.51.100.4", "intf": "ix1", "expired": True,
     "hostname": ""},
]
NDP = """\
IPv6 address MAC address Interface Manufacturer
2001:db8::10 AA:BB:CC:00:00:01 ix1 Example
2001:db8::2 aa:bb:cc:00:00:02 ix1 Example
fe80::1%ix1 aa:bb:cc:00:00:02 ix1 Example
fe80::2 aa:bb:cc:00:00:01 ix1 Example
"""


def runner_for(leases=LEASES, arp=ARP, ndp=NDP):
    out = {("dnsmasq", "list", "leases"): json.dumps(leases),
           ("interface", "list", "arp", "json"): json.dumps(arp),
           ("interface", "list", "ndp"): ndp}
    return lambda args: out.get(tuple(args))


class JoinTest(unittest.TestCase):

    def lookup(self, mac, **kw):
        return lib_clients.router_names(runner_for(**kw)).lookup(mac)

    def test_lease_wins_and_ndp_adds_global_v6(self):
        self.assertEqual(self.lookup(M1), (
            "laptop", "192.0.2.10", ["2001:db8::10"]))

    def test_ipv6_only(self):
        self.assertEqual(self.lookup(M2), (None, None, ["2001:db8::2"]))

    def test_star_hostname_falls_back_to_arp(self):
        self.assertEqual(self.lookup(M3), ("arp-name", "192.0.2.30", []))

    def test_arp_only_and_expired_arp_ignored(self):
        self.assertEqual(self.lookup(M3, leases={"records": []})[1],
                         "198.51.100.30")
        self.assertEqual(self.lookup(M4), (None, None, []))

    def test_mac_case_and_garbage(self):
        self.assertEqual(lib_clients.norm_mac("88:49:2D:AA:BB:CC"),
                         "88:49:2d:aa:bb:cc")
        self.assertIsNone(lib_clients.norm_mac("duid-0001"))
        self.assertIsNone(lib_clients.norm_mac(None))

    def test_router_failure_is_empty(self):
        names = lib_clients.router_names(lambda _args: None)
        self.assertEqual(names.lookup(M1), (None, None, []))
        names = lib_clients.router_names(lambda _args: "not json")
        self.assertEqual(names.lookup(M1), (None, None, []))

    def test_conversions(self):
        self.assertEqual(lib_clients._mbit(270800), 270.8)
        self.assertEqual(lib_clients._mbit(6000), 6.0)
        self.assertIsNone(lib_clients._mbit(None))
        self.assertEqual(lib_clients._standard({"he": True, "vht": True}),
                         "HE")
        self.assertEqual(lib_clients._standard({"vht": True}), "VHT")
        self.assertEqual(lib_clients._standard({"ht": True}), "HT")
        self.assertEqual(lib_clients._standard({"ht": False}), "legacy")
        self.assertIsNone(lib_clients._standard(None, None))


class ClientsCliTest(CliTestCase):

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(fake_ap.UCI, {
            "wireless": copy.deepcopy(STATUS_UCI_WIRELESS)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ap.users["opnsense"]["acl"] = copy.deepcopy(STATUS_ACL)
        self.ap.host_clients = {
            "phy1-ap0": {M1: host_record(5000, 9000),
                         M2: host_record(10, 20, signal=-70)},
            "phy0-ap0": {M3: host_record(1, 2, signal=-80)}}
        self.ap.assoc = {
            "phy1-ap0": [assoc_record(M1.upper()),
                         assoc_record(M2.upper(), he=False, vht=True,
                                      mhz=80, tx_rate=866700)],
            "phy0-ap0": [assoc_record(M3.upper(), he=False, ht=True,
                                      mhz=20, tx_rate=72200)]}
        env = mock.patch.dict(os.environ, {
            lib_clients.FIXTURES_ENV: self.make_fixtures()})
        env.start()
        self.addCleanup(env.stop)

    def make_fixtures(self, leases=LEASES, arp=ARP, ndp=NDP):
        d = os.path.join(self.dir, "router")
        os.makedirs(d, exist_ok=True)
        for name, text in (("leases.json", json.dumps(leases)),
                           ("arp.json", json.dumps(arp)),
                           ("ndp.txt", ndp)):
            with open(os.path.join(d, name), "w", encoding="utf-8") as fh:
                fh.write(text)
        return d

    def clients(self):
        rc, out = self.run_cli("clients", DEVICE_UUID)
        self.assertEqual(rc, 0, out)
        return out, {c["mac"]: c for c in out["clients"]}

    def test_full_join(self):
        out, by = self.clients()
        self.assertIsInstance(out["sampled_ms"], int)
        self.assertEqual(set(by), {M1, M2, M3})
        c = by[M1]
        self.assertEqual(c, {
            "mac": M1, "hostname": "laptop", "ipv4": "192.0.2.10",
            "ipv6": ["2001:db8::10"], "ssid": "Home-5G", "band": "5g",
            "radio": "radio1", "ifname": "phy1-ap0", "signal": -62,
            "rate_down_mbps": 270.8, "rate_up_mbps": 6.0, "width_mhz": 40,
            "standard": "HE", "connected_s": 235,
            "bytes_down": 9000, "bytes_up": 5000})
        self.assertEqual(by[M2]["standard"], "VHT")
        self.assertEqual(by[M2]["width_mhz"], 80)
        self.assertEqual(by[M2]["rate_down_mbps"], 866.7)
        self.assertEqual(by[M2]["ipv6"], ["2001:db8::2"])
        self.assertIsNone(by[M2]["hostname"])
        self.assertIsNone(by[M2]["ipv4"])
        self.assertEqual(by[M3]["band"], "2g")
        self.assertEqual(by[M3]["ssid"], "Home")
        self.assertEqual(by[M3]["standard"], "HT")
        self.assertEqual(by[M3]["hostname"], "arp-name")

    def test_no_clients(self):
        self.ap.host_clients = {}
        self.ap.assoc = {}
        out, by = self.clients()
        self.assertEqual(out["clients"], [])

    def test_iwinfo_denied_gives_null_fields(self):
        acl = copy.deepcopy(STATUS_ACL)
        acl["ubus"]["iwinfo"] = ["devices", "info"]
        self.ap.users["opnsense"]["acl"] = acl
        _, by = self.clients()
        c = by[M1]
        for key in ("rate_down_mbps", "rate_up_mbps", "width_mhz",
                    "standard", "connected_s"):
            self.assertIsNone(c[key], key)
        self.assertEqual(c["signal"], -62)      # from hostapd
        self.assertEqual(c["bytes_down"], 9000)
        self.assertEqual(c["band"], "5g")

    def test_unlisted_in_iwinfo_gives_null_fields(self):
        self.ap.assoc = {}
        _, by = self.clients()
        self.assertIsNone(by[M1]["rate_down_mbps"])
        self.assertEqual(by[M1]["hostname"], "laptop")

    def test_hostapd_denied_is_an_error(self):
        acl = copy.deepcopy(STATUS_ACL)
        acl["ubus"]["hostapd.*"] = ["get_status"]
        self.ap.users["opnsense"]["acl"] = acl
        self.assertError("ACL_DENIED", "clients", DEVICE_UUID)

    def test_router_names_missing(self):
        with mock.patch.dict(os.environ, {
                lib_clients.FIXTURES_ENV: os.path.join(self.dir, "none")}):
            _, by = self.clients()
        self.assertIsNone(by[M1]["hostname"])
        self.assertEqual(by[M1]["ipv6"], [])
        self.assertEqual(by[M1]["signal"], -62)

    def test_mesh_interface_skipped(self):
        self.ap.wireless_status = copy.deepcopy(
            fake_ap.STATUS_NETWORK_WIRELESS)
        self.ap.wireless_status["radio1"]["interfaces"].append(
            {"section": "mesh0", "ifname": "phy1-mesh0",
             "config": {"mode": "mesh"}})
        _, by = self.clients()
        self.assertEqual(len(by), 3)

    def test_fallback_and_legacy_netifd_agree(self):
        out, by = self.clients()    # OpenWrt 25.12: through luci-rpc
        self.assertEqual(set(by), {M1, M2, M3})
        self.assertEqual(len(self.ap.calls("luci-rpc",
                                           "getWirelessDevices")), 1)
        self.assertNotIn(fake_ap.WIFI_KEY, json.dumps(out))
        self.ap.requests.clear()
        self.ap.netifd = "legacy"
        _, legacy = self.clients()
        self.assertEqual(self.ap.calls("luci-rpc", "getWirelessDevices"), [])
        self.assertEqual(legacy, by)

    def test_disabled_device(self):
        self.assertError("INVALID", "clients",
                         "0a0b0c0d-1111-4222-8333-444455556666")


if __name__ == "__main__":
    unittest.main()
