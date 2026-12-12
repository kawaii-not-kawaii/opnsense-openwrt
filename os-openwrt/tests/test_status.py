"""openwrt.py status (issue #6): Overview tab data from the fake AP."""

import copy
import json
from unittest import mock

import fake_ap
from fake_ap import STATUS_ACL, STATUS_UCI_WIRELESS, WIFI_KEY
from support import DEVICE_UUID, PASSWORD
from test_cli import CliTestCase


class StatusTest(CliTestCase):

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(fake_ap.UCI, {
            "wireless": copy.deepcopy(STATUS_UCI_WIRELESS)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ap.users["opnsense"]["acl"] = copy.deepcopy(STATUS_ACL)

    def status(self):
        rc, out = self.run_cli("status", DEVICE_UUID)
        self.assertEqual(rc, 0, out)
        self.assertNotIn(WIFI_KEY, json.dumps(out))
        return out

    def test_full_status(self):
        out = self.status()
        self.assertEqual(out["board"]["model"], "GL.iNet GL-MT6000")
        self.assertEqual(out["board"]["hostname"], "ap-living")
        self.assertEqual(out["board"]["firmware"], "25.12.0 r32540-6c8a7f2b1e")
        self.assertEqual(out["board"]["target"], "mediatek/filogic")
        self.assertTrue(out["board"]["kernel"])
        self.assertEqual(out["system"]["uptime_s"], 86400)
        self.assertEqual(out["system"]["load"], [0.02, 0.03, 0.01])
        self.assertEqual(out["system"]["memory"],
                         {"total": 1048576000, "available": 830000000})
        r0, r1 = out["radios"]
        self.assertEqual(
            r0, {"section": "radio0", "band": "2g", "channel": "6",
                 "channel_live": 6, "width": "HE20", "txpower_live": 17,
                 "country": "JP", "enabled": True, "up": True,
                 "interfaces": ["phy0-ap0"], "clients": 1})
        self.assertEqual(r1["channel"], "auto")
        self.assertEqual(r1["channel_live"], 36)
        self.assertEqual(r1["clients"], 2)
        n0, n1, n2 = out["networks"]
        self.assertEqual(n0, {"section": "default_radio0", "ssid": "Home",
                              "radio": "radio0", "band": "2g",
                              "encryption": "psk2", "hidden": False,
                              "enabled": True, "ifname": "phy0-ap0",
                              "clients": 1})
        self.assertTrue(n1["hidden"])
        self.assertEqual(n1["clients"], 2)
        self.assertFalse(n2["enabled"])
        self.assertIsNone(n2["ifname"])
        self.assertIsNone(n2["clients"])

    def test_radio_down(self):
        self.ap.wireless_status = {
            "radio0": {"up": False, "pending": False, "autostart": True,
                       "disabled": False, "interfaces": []},
            "radio1": fake_ap.STATUS_NETWORK_WIRELESS["radio1"]}
        out = self.status()
        r0 = out["radios"][0]
        self.assertFalse(r0["up"])
        self.assertEqual(r0["interfaces"], [])
        self.assertIsNone(r0["channel_live"])
        self.assertIsNone(r0["txpower_live"])
        self.assertEqual(r0["clients"], 0)
        self.assertIsNone(out["networks"][0]["ifname"])
        self.assertIsNone(out["networks"][0]["clients"])
        self.assertEqual(out["radios"][1]["clients"], 2)

    def test_hostapd_denied(self):
        acl = copy.deepcopy(STATUS_ACL)
        del acl["ubus"]["hostapd.*"]
        self.ap.users["opnsense"]["acl"] = acl
        out = self.status()
        self.assertEqual(out["radios"][0]["channel_live"], 6)
        for radio in out["radios"]:
            self.assertIsNone(radio["clients"])
        for net in out["networks"][:2]:
            self.assertIsNone(net["clients"])
            self.assertTrue(net["ifname"])

    def test_key_never_in_output(self):
        rc, out = self.run_cli("status", DEVICE_UUID)
        self.assertEqual(rc, 0)
        text = json.dumps(out)
        self.assertNotIn(WIFI_KEY, text)
        self.assertNotIn('"key"', text)
        self.assertNotIn(PASSWORD, text)
        for stdout, stderr in self.outputs:
            self.assertNotIn(WIFI_KEY, stdout + stderr)

    def test_fallback_and_legacy_netifd_agree(self):
        out = self.status()     # OpenWrt 25.12: through luci-rpc
        self.assertEqual(len(self.ap.calls("luci-rpc",
                                           "getWirelessDevices")), 1)
        self.assertEqual([r["clients"] for r in out["radios"]], [1, 2])
        self.assertTrue(all(r["up"] for r in out["radios"]))
        self.ap.requests.clear()
        self.ap.netifd = "legacy"
        legacy = self.status()
        self.assertEqual(self.ap.calls("luci-rpc", "getWirelessDevices"), [])
        for data in (out, legacy):
            data["system"].pop("uptime_s")
        self.assertEqual(legacy, out)

    def test_unreachable(self):
        self.write_device(port=fake_ap_closed_port())
        self.assertError("UNREACHABLE", "status", DEVICE_UUID)

    def test_cert_changed(self):
        self.ap.set_cert(self.certs.b_crt, self.certs.b_key)
        self.assertError("CERT_CHANGED", "status", DEVICE_UUID)


def fake_ap_closed_port():
    import support
    return support.closed_port()
