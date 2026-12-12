"""openwrt.py overview against fake APs (issue #5)."""

import copy
import json
import os
import shutil
import tempfile
import unittest

import support
from support import PASSWORD
import fake_ap
from lib import overview as ov  # noqa: E402

import subprocess
import sys

U_ONLINE = "11111111-1111-4111-8111-111111111111"
U_DOWN = "22222222-2222-4222-8222-222222222222"
U_CERT = "33333333-3333-4333-8333-333333333333"
U_AUTH = "44444444-4444-4444-8444-444444444444"
U_NEW = "55555555-5555-4555-8555-555555555555"
U_OFF = "66666666-6666-4666-8666-666666666666"
U_DENIED = "77777777-7777-4777-8777-777777777777"
U_BAD = "88888888-8888-4888-8888-888888888888"


class OverviewTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.certs = support.Certs()

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()

    def setUp(self):
        self.aps = []
        self.dir = tempfile.mkdtemp(prefix="openwrt-ov-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.config = os.path.join(self.dir, "config.xml")
        self.rundir = os.path.join(self.dir, "run")
        self.updates = os.path.join(self.dir, "updates.json")

    def ap(self, **kw):
        ap = fake_ap.FakeAP(self.certs.a_crt, self.certs.a_key, **kw).start()
        self.addCleanup(ap.stop)
        self.aps.append(ap)
        return ap

    def dev(self, uuid, ap, name, **kw):
        d = {"uuid": uuid, "enabled": "1", "name": name, "host": "127.0.0.1",
             "port": ap.port if ap else support.closed_port(),
             "username": "opnsense", "password": PASSWORD,
             "cert_sha256": self.certs.a_sha}
        d.update(kw)
        return d

    def run_overview(self, devices):
        support.write_config(self.config, devices)
        env = dict(os.environ, OPENWRT_CONFIG=self.config,
                   OPENWRT_RUNDIR=self.rundir, OPENWRT_UPDATES=self.updates,
                   PYTHONIOENCODING="utf-8")
        proc = subprocess.run([sys.executable, support.OPENWRT_PY, "overview"],
                              capture_output=True, text=True, env=env,
                              timeout=60)
        self.assertEqual(proc.stderr, "")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertNotIn(PASSWORD, proc.stdout)
        return json.loads(lines[0])

    def test_all_states(self):
        online = self.ap()
        cert = self.ap()
        cert.set_cert(self.certs.b_crt, self.certs.b_key)
        auth = self.ap()
        off = self.ap()
        data = self.run_overview([
            self.dev(U_ONLINE, online, "Online"),
            self.dev(U_DOWN, None, "Down"),
            self.dev(U_CERT, cert, "Changed"),
            self.dev(U_AUTH, auth, "Auth", password="wrong"),
            self.dev(U_NEW, None, "New", password="", cert_sha256=""),
            self.dev(U_OFF, off, "Off", enabled="0"),
        ])
        d = data["devices"]
        self.assertRegex(data["checked"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(d[U_ONLINE], {
            "name": "Online", "host": "127.0.0.1", "enabled": True,
            "status": "online", "model": "GL.iNet GL-MT6000",
            "firmware": fake_ap.BOARD["release"]["version"],
            "clients": 3, "update": None})
        self.assertEqual(d[U_DOWN]["status"], "UNREACHABLE")
        self.assertEqual(d[U_CERT]["status"], "CERT_CHANGED")
        self.assertEqual(d[U_AUTH]["status"], "AUTH_FAILED")
        self.assertEqual(d[U_NEW]["status"], "not-set-up")
        self.assertEqual(d[U_OFF]["status"], "disabled")
        self.assertFalse(d[U_OFF]["enabled"])
        for u in (U_DOWN, U_CERT, U_AUTH, U_NEW, U_OFF):
            self.assertIsNone(d[u]["model"])
            self.assertIsNone(d[u]["clients"])
        # no AP contact for the disabled or not-set-up records
        self.assertEqual(off.requests, [])
        self.assertEqual(len(d), 6)

    def test_hostapd_denied_gives_unknown_clients(self):
        acl = copy.deepcopy(fake_ap.OPNSENSE_ACL)
        del acl["ubus"]["hostapd.*"]
        ap = self.ap(users={"opnsense": {"password": PASSWORD, "acl": acl}})
        d = self.run_overview([self.dev(U_DENIED, ap, "Old ACL")])["devices"]
        self.assertEqual(d[U_DENIED]["status"], "online")
        self.assertIsNone(d[U_DENIED]["clients"])
        self.assertEqual(d[U_DENIED]["model"], "GL.iNet GL-MT6000")

    def test_no_wireless_object_access_gives_unknown_clients(self):
        acl = copy.deepcopy(fake_ap.OPNSENSE_ACL)
        del acl["ubus"]["network.wireless"]
        ap = self.ap(users={"opnsense": {"password": PASSWORD, "acl": acl}})
        d = self.run_overview([self.dev(U_DENIED, ap, "Old ACL")])["devices"]
        self.assertEqual(d[U_DENIED]["status"], "online")
        self.assertIsNone(d[U_DENIED]["clients"])

    def test_clients_through_fallback_and_legacy_netifd(self):
        new = self.ap()             # OpenWrt 25.12 netifd
        old = self.ap()
        old.netifd = "legacy"
        d = self.run_overview([self.dev(U_ONLINE, new, "New"),
                               self.dev(U_DOWN, old, "Old")])["devices"]
        self.assertEqual(d[U_ONLINE]["clients"], 3)
        self.assertEqual(d[U_DOWN]["clients"], 3)
        self.assertEqual(len(new.calls("luci-rpc", "getWirelessDevices")), 1)
        self.assertEqual(old.calls("luci-rpc", "getWirelessDevices"), [])
        self.assertNotIn(fake_ap.WIFI_KEY, json.dumps(d))

    def test_v2_acl_on_25_12_gives_unknown_clients(self):
        acl = copy.deepcopy(fake_ap.OPNSENSE_ACL)
        del acl["ubus"]["luci-rpc"]
        ap = self.ap(users={"opnsense": {"password": PASSWORD, "acl": acl}})
        d = self.run_overview([self.dev(U_DENIED, ap, "Old ACL")])["devices"]
        self.assertEqual(d[U_DENIED]["status"], "online")
        self.assertIsNone(d[U_DENIED]["clients"])

    def test_zero_clients_is_zero(self):
        ap = self.ap()
        ap.stations = {}
        d = self.run_overview([self.dev(U_ONLINE, ap, "Empty")])["devices"]
        self.assertEqual(d[U_ONLINE]["clients"], 0)

    def test_board_denied_is_acl_denied(self):
        acl = copy.deepcopy(fake_ap.OPNSENSE_ACL)
        acl["ubus"]["system"] = ["info"]
        ap = self.ap(users={"opnsense": {"password": PASSWORD, "acl": acl}})
        d = self.run_overview([self.dev(U_DENIED, ap, "x")])["devices"]
        self.assertEqual(d[U_DENIED]["status"], "ACL_DENIED")

    def test_invalid_record_is_listed(self):
        d = self.run_overview([self.dev(U_BAD, None, "Broken", host="")]
                              )["devices"]
        self.assertEqual(d[U_BAD]["status"], "INVALID")
        self.assertEqual(d[U_BAD]["name"], "Broken")

    def test_update_summary_from_cache(self):
        ap = self.ap()
        with open(self.updates, "w") as fh:
            json.dump({"checked": "2026-01-01T00:00:00Z", "devices": {
                U_ONLINE: {"name": "x", "checked": "2026-01-01T00:00:00Z",
                           "error": None,
                           "release": {"status": "update", "latest": "25.12.1"},
                           "image": {"status": "custom", "extra": ["foo"]},
                           "packages": {"status": "ok",
                                        "updates": [{"name": "a"}, {"name": "b"}]}},
                U_DOWN: {"name": "y", "checked": "2026-01-01T00:00:00Z",
                         "error": {"error": "UNREACHABLE", "message": "m"}}}}, fh)
        d = self.run_overview([self.dev(U_ONLINE, ap, "A"),
                               self.dev(U_DOWN, None, "B")])["devices"]
        self.assertEqual(d[U_ONLINE]["update"], {
            "release": "update", "latest": "25.12.1", "latest_stable": None,
            "image": "custom", "extra": 1, "packages": 2,
            "checked": "2026-01-01T00:00:00Z", "error": None,
            "message": None})
        self.assertEqual(d[U_DOWN]["update"]["message"], "m")
        self.assertEqual(d[U_DOWN]["update"]["error"], "UNREACHABLE")
        self.assertIsNone(d[U_DOWN]["update"]["release"])

    def test_concurrent_results_do_not_mix(self):
        devices, expect = [], {}
        for i in range(8):
            ap = self.ap()
            ap.delay = 0.05 * (8 - i)
            n = i + 1
            ap.stations = {"phy0-ap0": ["aa:00:00:00:00:%02x" % k
                                        for k in range(n)], "phy1-ap0": []}
            ap.board = copy.deepcopy(fake_ap.BOARD)
            ap.board["model"] = "Model %d" % i
            ap.board["release"]["version"] = "25.12.%d" % i
            uuid = "aaaaaaaa-0000-4000-8000-%012d" % i
            devices.append(self.dev(uuid, ap, "AP %d" % i))
            expect[uuid] = (i, n)
        d = self.run_overview(devices)["devices"]
        for uuid, (i, n) in expect.items():
            self.assertEqual(d[uuid]["name"], "AP %d" % i)
            self.assertEqual(d[uuid]["model"], "Model %d" % i)
            self.assertEqual(d[uuid]["firmware"], "25.12.%d" % i)
            self.assertEqual(d[uuid]["clients"], n)

    def test_wireless_interfaces(self):
        self.assertEqual(ov.wireless_interfaces(fake_ap.WIRELESS_STATUS),
                         ["phy0-ap0", "phy1-ap0"])
        self.assertEqual(ov.wireless_interfaces(None), [])
        self.assertEqual(ov.wireless_interfaces(
            {"r": {"interfaces": [{"section": "down"}]}}), [])


if __name__ == "__main__":
    unittest.main()
