"""Radios and Networks tabs (issues #9, #10, SPEC 7.1, 7.2) against the fake AP."""

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import support
from support import DEVICE_UUID, PASSWORD
import fake_ap
from fake_ap import STATUS_UCI_WIRELESS, WIFI_KEY, WIRELESS_ACL

from lib import changelog, config, errors, wireless  # noqa: E402

NEW_KEY = "another-wifi-key-77"
FAST = {"timeout": 1.0, "verify_window": 0.6, "poll": 0.05, "settle": 0.3}
BSS_OPTIONS = ["wpa_disable_eapol_key_retries=1", "ap_isolate=0"]


def wireless_uci():
    uci = copy.deepcopy(STATUS_UCI_WIRELESS)
    # options the plugin never shows or touches
    uci["default_radio0"]["hostapd_bss_options"] = list(BSS_OPTIONS)
    uci["default_radio0"]["ieee80211r"] = "1"
    uci["sta_radio0"] = {".type": "wifi-iface", ".name": "sta_radio0",
                         ".index": 5, "device": "radio0", "mode": "sta",
                         "ssid": "Upstream", "encryption": "psk2",
                         "key": WIFI_KEY, "network": "wwan"}
    return uci


class WirelessTestCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.certs = support.Certs()

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()

    def setUp(self):
        patcher = mock.patch.dict(fake_ap.UCI, {"wireless": wireless_uci()})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ap = fake_ap.FakeAP(
            self.certs.a_crt, self.certs.a_key,
            users={"opnsense": {"password": PASSWORD,
                                "acl": copy.deepcopy(WIRELESS_ACL)}}).start()
        self.addCleanup(self.ap.stop)
        self.dir = tempfile.mkdtemp(prefix="openwrt-wireless-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.rundir = os.path.join(self.dir, "run")
        os.makedirs(self.rundir, mode=0o700)
        self.config = os.path.join(self.dir, "config.xml")
        self.logfile = os.path.join(self.dir, "openwrt.log")
        support.write_config(self.config, [
            {"uuid": DEVICE_UUID, "enabled": "1", "name": "Living room",
             "host": "127.0.0.1", "port": self.ap.port,
             "username": "opnsense", "password": PASSWORD,
             "cert_sha256": self.certs.a_sha}])
        self.device = config.load_device(DEVICE_UUID, self.config)
        self.log = []

    def logger(self, name, action, details, result):
        self.log.append(changelog.line(name, action, details, result))

    def collect(self):
        from lib.ubus import client_for
        with client_for(self.device, self.rundir) as client:
            return wireless.collect(client)

    def radio(self, section, form):
        return wireless.set_radio(self.device, section, form, self.rundir,
                                  logger=self.logger, **FAST)

    def network(self, section, form):
        return wireless.set_network(self.device, section, form, self.rundir,
                                    logger=self.logger, **FAST)

    def value(self, section, option):
        return self.ap.committed_value("wireless", section, option)

    def writes(self):
        return [c for m in ("set", "delete", "apply")
                for c in self.ap.calls("uci", m)]

    def assertInvalid(self, func, section, form, fields):
        with self.assertRaises(errors.OpenWrtError) as ctx:
            func(section, form)
        exc = ctx.exception
        self.assertEqual(exc.code, errors.INVALID)
        out = exc.as_dict()
        self.assertEqual(sorted(out["fields"]), sorted(fields), out)
        self.assertEqual(self.writes(), [], "nothing may be sent")
        for text in (json.dumps(out),) + tuple(self.log):
            self.assertNotIn(WIFI_KEY, text)
            self.assertNotIn(NEW_KEY, text)
        return out

    def assertNoLeak(self, *texts):
        for text in texts + tuple(self.log):
            self.assertNotIn(WIFI_KEY, text)
            self.assertNotIn(NEW_KEY, text)
            self.assertNotIn(PASSWORD, text)


class GetWirelessTest(WirelessTestCase):

    def test_shape(self):
        out = self.collect()
        self.assertNoLeak(json.dumps(out))
        self.assertNotIn('"key"', json.dumps(out))
        self.assertEqual(out["encryptions"], ["psk2", "psk-mixed", "sae",
                                              "sae-mixed", "owe", "none"])
        r0, r1 = out["radios"]
        self.assertEqual(
            {k: v for k, v in r1.items() if k != "choices"},
            {"section": "radio1", "band": "5g", "enabled": True,
             "channel": "auto", "htmode": "HE80", "txpower": "20",
             "country": "JP", "ifname": "phy1-ap0", "up": True,
             "note": None})
        channels = [c["value"] for c in r1["choices"]["channels"]]
        self.assertEqual(channels[0], "auto")
        self.assertEqual(r1["choices"]["channels"][1],
                         {"value": "36", "mhz": 5180})
        self.assertIn("100", channels)
        for restricted in ("120", "124", "128", "149", "165"):
            self.assertNotIn(restricted, channels)
        self.assertNotIn("1", channels)     # the 6 GHz entry
        self.assertEqual(r1["choices"]["htmodes"][-1], "HE160")
        self.assertEqual(r1["choices"]["txpowers"][-1],
                         {"value": "23", "dbm": 23, "mw": 200})
        self.assertEqual(r1["choices"]["countries"][2],
                         {"code": "JP", "name": "Japan"})
        channels0 = [c["value"] for c in r0["choices"]["channels"]]
        self.assertEqual(channels0, ["auto"] + [str(c) for c in range(1, 14)])
        self.assertIsNone(r0["txpower"])

        n0, n1, n2 = out["networks"]       # sta_radio0 is not listed
        self.assertEqual(n0, {"section": "default_radio0", "ssid": "Home",
                              "device": "radio0", "band": "2g",
                              "encryption": "psk2", "hidden": False,
                              "enabled": True, "has_key": True})
        self.assertTrue(n1["hidden"])
        self.assertEqual((n2["section"], n2["has_key"], n2["enabled"]),
                         ("guest_radio1", False, False))

    def test_radio_down_has_no_choices(self):
        self.ap.wireless_status = {
            "radio0": {"up": False, "pending": False, "interfaces": []},
            "radio1": fake_ap.STATUS_NETWORK_WIRELESS["radio1"]}
        r0 = self.collect()["radios"][0]
        self.assertEqual(r0["channel"], "6")
        self.assertIsNone(r0["ifname"])
        self.assertEqual(r0["choices"], {"channels": [], "htmodes": [],
                                         "txpowers": [], "countries": []})
        self.assertTrue(r0["note"])
        # only Enabled can change; a new channel is refused
        self.assertInvalid(self.radio, "radio0", {"channel": "11"},
                           ["channel"])
        result = self.radio("radio0", {"enabled": False, "channel": "6"})
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual(self.value("radio0", "disabled"), "1")

    def test_lists_denied_give_empty_choices(self):
        acl = copy.deepcopy(WIRELESS_ACL)
        acl["ubus"]["iwinfo"] = ["info"]
        self.ap.users["opnsense"]["acl"] = acl
        r1 = self.collect()["radios"][1]
        self.assertEqual(r1["choices"]["channels"], [])
        self.assertEqual(r1["choices"]["htmodes"][-1], "HE160")


    def test_fallback_and_legacy_netifd_agree(self):
        out = self.collect()        # OpenWrt 25.12: through luci-rpc
        self.assertEqual(len(self.ap.calls("luci-rpc",
                                           "getWirelessDevices")), 1)
        self.assertEqual([r["ifname"] for r in out["radios"]],
                         ["phy0-ap0", "phy1-ap0"])
        self.assertNoLeak(json.dumps(out))
        self.ap.requests.clear()
        self.ap.netifd = "legacy"
        self.assertEqual(self.collect(), out)
        self.assertEqual(self.ap.calls("luci-rpc", "getWirelessDevices"), [])


class SetRadioTest(WirelessTestCase):

    def test_invalid_values_refused_before_any_write(self):
        out = self.assertInvalid(self.radio, "radio1", {
            "channel": "120", "htmode": "EHT320", "txpower": "30",
            "country": "XX"}, ["channel", "htmode", "txpower", "country"])
        self.assertIn("channel", out["message"])
        self.assertInvalid(self.radio, "radio1", {"channel": "1"},
                           ["channel"])     # 6 GHz channel number
        self.assertInvalid(self.radio, "radio1", {"country": ""},
                           ["country"])
        self.assertInvalid(self.radio, "radio1", {"enabled": "maybe"},
                           ["enabled"])
        self.assertInvalid(self.radio, "radio1", {"channel": ["36"]},
                           ["channel"])
        self.assertInvalid(self.radio, "radio1", {"bogus": 1, "path": "x"},
                           ["bogus", "path"])

    def test_valid_change_confirmed(self):
        result = self.radio("radio1", {"enabled": True, "channel": 44,
                                       "htmode": "HE160", "txpower": "17",
                                       "country": "jp"})
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual(self.ap.confirms, 1)
        self.assertEqual(self.ap.calls("uci", "set"), [
            {"config": "wireless", "section": "radio1",
             "values": {"channel": "44", "htmode": "HE160",
                        "txpower": "17"}}])
        self.assertEqual(self.value("radio1", "channel"), "44")
        self.assertEqual(self.value("radio1", "txpower"), "17")
        self.assertEqual(self.value("radio1", "country"), "JP")
        self.assertIn("device=Living room action=set "
                      "wireless.radio1.channel auto->44 result=ok", self.log)

    def test_driver_default_and_enable(self):
        self.radio("radio1", {"txpower": ""})
        self.assertIsNone(self.value("radio1", "txpower"))
        self.radio("radio0", {"enabled": False})
        self.assertEqual(self.value("radio0", "disabled"), "1")
        self.radio("radio0", {"enabled": True})
        self.assertIsNone(self.value("radio0", "disabled"))

    def test_unchanged_sends_nothing(self):
        result = self.radio("radio1", {"enabled": True, "channel": "auto",
                                       "txpower": 20, "country": "JP"})
        self.assertEqual(result, {"status": "unchanged", "changed": []})
        self.assertEqual(self.writes(), [])

    def test_section_checks(self):
        for bad in ("radio1;", "radio-1", "", "@wifi-device[0]", None):
            self.assertInvalid(self.radio, bad, {"channel": "44"},
                               ["section"])
        self.assertEqual(self.ap.requests, [])
        self.assertInvalid(self.radio, "default_radio0", {"channel": "44"},
                           ["section"])
        self.assertInvalid(self.radio, "radio9", {"channel": "44"},
                           ["section"])


class SetNetworkTest(WirelessTestCase):

    def test_save_without_key_keeps_key_and_other_options(self):
        result = self.network("default_radio0", {
            "enabled": True, "ssid": "Home Sweet Home", "encryption": "sae",
            "hidden": True})
        self.assertEqual(result["status"], "confirmed")
        sets = self.ap.calls("uci", "set")
        self.assertEqual(sets, [{"config": "wireless",
                                 "section": "default_radio0",
                                 "values": {"ssid": "Home Sweet Home",
                                            "encryption": "sae",
                                            "hidden": "1"}}])
        self.assertEqual(self.ap.calls("uci", "delete"), [])
        self.assertEqual(self.value("default_radio0", "key"), WIFI_KEY)
        self.assertEqual(self.value("default_radio0", "hostapd_bss_options"),
                         BSS_OPTIONS)
        self.assertEqual(self.value("default_radio0", "ieee80211r"), "1")
        self.assertEqual(self.value("default_radio0", "network"), "lan")
        self.assertNoLeak(json.dumps(result))

    def test_blank_key_is_kept(self):
        result = self.network("default_radio0", {"key": "", "ssid": "Home"})
        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(self.writes(), [])

    def test_new_key_validated_and_masked(self):
        self.assertInvalid(self.network, "default_radio0", {"key": "short"},
                           ["key"])
        self.assertInvalid(self.network, "default_radio0",
                           {"key": "x" * 64}, ["key"])
        self.assertInvalid(self.network, "default_radio0",
                           {"key": "café-café-café"}, ["key"])
        result = self.network("default_radio0", {"key": NEW_KEY})
        self.assertEqual(result["changed"], [
            {"config": "wireless", "section": "default_radio0",
             "option": "key", "old": "********", "new": "********"}])
        self.assertEqual(self.value("default_radio0", "key"), NEW_KEY)
        self.assertIn("device=Living room action=set "
                      "wireless.default_radio0.key changed result=ok",
                      self.log)
        self.assertNoLeak(json.dumps(result))

    def test_encryption_list_enforced(self):
        for bad in ("wep-open", "wpa2", "psk2+ccmp", "", 2):
            self.assertInvalid(self.network, "default_radio0",
                               {"encryption": bad}, ["encryption"])

    def test_key_required_when_switching_from_open(self):
        self.assertInvalid(self.network, "guest_radio1",
                           {"encryption": "psk2"}, ["key"])
        self.assertInvalid(self.network, "guest_radio1",
                           {"encryption": "none", "key": NEW_KEY}, ["key"])
        self.network("guest_radio1", {"encryption": "sae-mixed",
                                      "key": NEW_KEY, "enabled": True})
        self.assertEqual(self.value("guest_radio1", "encryption"),
                         "sae-mixed")
        self.assertEqual(self.value("guest_radio1", "key"), NEW_KEY)
        self.assertIsNone(self.value("guest_radio1", "disabled"))

    def test_switch_to_open_leaves_key_alone(self):
        self.network("default_radio1", {"encryption": "owe"})
        self.assertEqual(self.value("default_radio1", "encryption"), "owe")
        self.assertEqual(self.value("default_radio1", "key"), WIFI_KEY)
        # and back to PSK asks for a key again
        with self.assertRaises(wireless.InvalidFields) as ctx:
            self.network("default_radio1", {"encryption": "psk2"})
        self.assertEqual(list(ctx.exception.fields), ["key"])
        self.assertEqual(len(self.ap.calls("uci", "apply")), 1)

    def test_current_value_outside_list_is_accepted(self):
        fake_ap.UCI["wireless"]["default_radio1"]["encryption"] = "psk2+ccmp"
        result = self.network("default_radio1", {"encryption": "psk2+ccmp",
                                                 "hidden": False})
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual(self.ap.calls("uci", "delete"), [
            {"config": "wireless", "section": "default_radio1",
             "options": ["hidden"]}])

    def test_ssid_rules(self):
        self.assertInvalid(self.network, "default_radio0", {"ssid": ""},
                           ["ssid"])
        self.assertInvalid(self.network, "default_radio0",
                           {"ssid": "é" * 17}, ["ssid"])   # 34 bytes
        self.assertInvalid(self.network, "default_radio0",
                           {"ssid": "a\nb"}, ["ssid"])
        self.network("default_radio0", {"ssid": "é" * 16})
        self.assertEqual(self.value("default_radio0", "ssid"), "é" * 16)

    def test_section_checks(self):
        self.assertInvalid(self.network, "sta_radio0", {"ssid": "x"},
                           ["section"])
        self.assertInvalid(self.network, "radio0", {"ssid": "x"},
                           ["section"])
        self.assertInvalid(self.network, "a.b", {"ssid": "x"}, ["section"])
        self.assertInvalid(self.network, "default_radio0",
                           {"device": "radio1"}, ["device"])


class WirelessCliTest(WirelessTestCase):

    def cli(self, *args):
        env = dict(os.environ, OPENWRT_CONFIG=self.config,
                   OPENWRT_RUNDIR=self.rundir, OPENWRT_LOGFILE=self.logfile,
                   PYTHONIOENCODING="utf-8")
        proc = subprocess.run([sys.executable, support.OPENWRT_PY] +
                              list(args), capture_output=True, text=True,
                              env=env, timeout=120)
        self.assertEqual(proc.stderr, "")
        self.assertNoLeak(proc.stdout)
        return proc.returncode, json.loads(proc.stdout)

    def form_file(self, data):
        path = os.path.join(self.rundir, "form-test")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.chmod(path, 0o600)
        return path

    def test_get_wireless(self):
        code, out = self.cli("get-wireless", DEVICE_UUID)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out["radios"]), 2)
        self.assertNotIn('"key"', json.dumps(out))

    def test_set_network(self):
        path = self.form_file({"ssid": "Home", "key": NEW_KEY})
        code, out = self.cli("set-network", DEVICE_UUID, "default_radio0",
                             path)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["status"], "confirmed")
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.value("default_radio0", "key"), NEW_KEY)
        with open(self.logfile, encoding="utf-8") as fh:
            log = fh.read()
        self.assertIn("wireless.default_radio0.key changed result=ok", log)
        self.assertNoLeak(log)

    def test_invalid_has_fields_and_file_is_deleted(self):
        path = self.form_file({"channel": "165"})
        code, out = self.cli("set-radio", DEVICE_UUID, "radio1", path)
        self.assertEqual(code, 1)
        self.assertEqual(out["error"], "INVALID")
        self.assertEqual(list(out["fields"]), ["channel"])
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.writes(), [])

    def test_bad_section_deletes_file_and_sends_nothing(self):
        path = self.form_file({"key": NEW_KEY})
        code, out = self.cli("set-network", DEVICE_UUID, "x;y", path)
        self.assertEqual((code, out["error"]), (1, "INVALID"))
        self.assertEqual(out["fields"], {"section": "invalid section name"})
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.ap.requests, [])


if __name__ == "__main__":
    unittest.main()
