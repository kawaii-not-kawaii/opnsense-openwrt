"""lib/ubus.py and lib/config.py against the fake AP."""

import copy
import os
import shutil
import stat
import sys
import tempfile
import unittest

import support
from support import DEVICE_UUID, PASSWORD
import fake_ap

from lib import config, errors, ubus  # noqa: E402


class UbusTestCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.certs = support.Certs()

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()

    def setUp(self):
        self.ap = fake_ap.FakeAP(self.certs.a_crt, self.certs.a_key).start()
        self.addCleanup(self.ap.stop)
        self.rundir = tempfile.mkdtemp(prefix="openwrt-run-")
        self.addCleanup(shutil.rmtree, self.rundir, True)

    def client(self, password=PASSWORD, fingerprint=None, port=None,
               store=True, **kw):
        c = ubus.UbusClient(
            "127.0.0.1", port or self.ap.port,
            fingerprint or self.certs.a_sha, "opnsense", password,
            store=ubus.SessionStore(self.rundir, DEVICE_UUID)
            if store else None, **kw)
        self.addCleanup(c.close)
        return c

    def assertCode(self, code, func, *args, **kw):
        with self.assertRaises(errors.OpenWrtError) as ctx:
            func(*args, **kw)
        self.assertEqual(ctx.exception.code, code, ctx.exception.message)
        return ctx.exception

    # -- pinning ------------------------------------------------------

    def test_pinned_cert_accepted(self):
        board = self.client().call("system", "board")
        self.assertEqual(board["release"]["version"], "25.12.0")
        self.assertEqual(board["board_name"], "glinet,gl-mt6000")

    def test_pin_accepts_colon_and_uppercase_form(self):
        fp = ":".join(self.certs.a_sha[i:i + 2]
                      for i in range(0, 64, 2)).upper()
        self.assertIn("model", self.client(fingerprint=fp)
                      .call("system", "board"))

    def test_switched_cert_is_cert_changed(self):
        self.client().call("system", "board")
        self.ap.set_cert(self.certs.b_crt, self.certs.b_key)
        before = len(self.ap.requests)
        # Next run (new connection, cached session) sees the new cert.
        self.assertCode(errors.CERT_CHANGED, self.client().call,
                        "system", "board")
        self.assertEqual(len(self.ap.requests), before,
                         "no request may be sent over an unpinned link")

    def test_wrong_pin_never_sends_password(self):
        c = self.client(fingerprint=self.certs.b_sha, store=False)
        self.assertCode(errors.CERT_CHANGED, c.call, "system", "board")
        self.assertEqual(self.ap.requests, [])

    def test_missing_pin_refused(self):
        self.assertCode(errors.INVALID, ubus.UbusClient, "127.0.0.1",
                        self.ap.port, "", "opnsense", PASSWORD)

    # -- sessions -----------------------------------------------------

    def test_expired_session_relogin_once(self):
        c = self.client()
        c.call("system", "board")
        self.assertEqual(self.ap.logins, 1)
        self.ap.expire_sessions()
        self.assertIn("model", c.call("system", "board"))
        self.assertEqual(self.ap.logins, 2)

    def test_session_cache_reused_across_clients(self):
        self.client().call("system", "board")
        self.client().call("system", "board")
        self.assertEqual(self.ap.logins, 1)

    def test_cached_session_expired_relogin(self):
        self.client().call("system", "board")
        self.ap.expire_sessions()
        self.client().call("system", "board")
        self.assertEqual(self.ap.logins, 2)
        cached = ubus.SessionStore(self.rundir, DEVICE_UUID).load(
            "127.0.0.1", self.ap.port, "opnsense")
        self.assertEqual(cached, self.ap.issued[-1])

    def test_cache_not_used_for_other_host(self):
        store = ubus.SessionStore(self.rundir, DEVICE_UUID)
        store.save("192.0.2.1", 443, "opnsense", "deadbeef")
        self.assertIsNone(store.load("127.0.0.1", self.ap.port, "opnsense"))

    def test_session_expiring_by_timeout(self):
        self.ap.session_timeout = 1
        c = self.client()
        c.call("system", "board")
        self.ap.sessions[self.ap.issued[0]]["expires"] = 0
        c.call("system", "board")
        self.assertEqual(self.ap.logins, 2)

    @unittest.skipIf(sys.platform == "win32", "POSIX modes only")
    def test_session_file_mode(self):
        os.environ["OPENWRT_RUNDIR"] = os.path.join(self.rundir, "sub")
        self.addCleanup(os.environ.pop, "OPENWRT_RUNDIR")
        rundir = config.ensure_rundir()
        self.assertEqual(stat.S_IMODE(os.stat(rundir).st_mode), 0o700)
        c = ubus.UbusClient("127.0.0.1", self.ap.port, self.certs.a_sha,
                            "opnsense", PASSWORD,
                            store=ubus.SessionStore(rundir, DEVICE_UUID))
        self.addCleanup(c.close)
        c.call("system", "board")
        path = os.path.join(rundir, DEVICE_UUID + ".session")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_logout_destroys_session(self):
        # The plugin's own ACL lacks session.destroy (its sessions simply
        # expire); a login allowed to destroy its session does so here.
        c = ubus.UbusClient("127.0.0.1", self.ap.port, self.certs.a_sha,
                            "root", "root-pass",
                            store=ubus.SessionStore(self.rundir, DEVICE_UUID))
        self.addCleanup(c.close)
        c.call("system", "board")
        c.logout()
        self.assertEqual(self.ap.sessions, {})
        self.assertFalse(os.path.exists(
            os.path.join(self.rundir, DEVICE_UUID + ".session")))

    # -- errors -------------------------------------------------------

    def test_wrong_password_auth_failed(self):
        exc = self.assertCode(errors.AUTH_FAILED,
                              self.client(password="wrong").call,
                              "system", "board")
        self.assertNotIn("wrong", exc.message)
        self.assertEqual(self.ap.failed_logins, 1)

    def test_denied_call_acl_denied_without_relogin(self):
        c = self.client()
        self.assertCode(errors.ACL_DENIED, c.call, "iwinfo", "devices")
        self.assertEqual(self.ap.logins, 1)

    def test_denied_call_with_cached_session_relogins_once(self):
        self.client().call("system", "board")
        self.assertCode(errors.ACL_DENIED, self.client().call,
                        "iwinfo", "devices")
        self.assertEqual(self.ap.logins, 2)

    def test_uci_config_outside_acl_acl_denied(self):
        c = self.client()
        self.assertEqual(c.call("uci", "get", {"config": "system"})
                         ["values"]["cfg01e48a"]["hostname"], "ap-living")
        self.assertCode(errors.ACL_DENIED, c.call, "uci", "get",
                        {"config": "network"})

    def test_uci_get_missing_section_ubus_error(self):
        exc = self.assertCode(errors.UBUS_ERROR, self.client().call, "uci",
                              "get", {"config": "wireless",
                                      "section": "nope"})
        self.assertIn("NOT_FOUND", exc.message)

    def test_unknown_object_ubus_error(self):
        exc = self.assertCode(errors.UBUS_ERROR, self.client().call,
                              "nosuch", "thing")
        self.assertIn("Object not found", exc.message)

    def test_closed_port_unreachable(self):
        c = self.client(port=support.closed_port())
        self.assertCode(errors.UNREACHABLE, c.call, "system", "board")

    def test_read_timeout_unreachable(self):
        self.ap.delay = 2
        c = self.client(read_timeout=0.3)
        self.assertCode(errors.UNREACHABLE, c.call, "system", "board")

    def test_messages_hold_no_secrets(self):
        c = self.client()
        c.call("system", "board")
        self.ap.expire_sessions()
        for call in (lambda: c.call("iwinfo", "devices"),
                     lambda: self.client(password="x" + PASSWORD,
                                         store=False).call("system",
                                                           "board")):
            with self.assertRaises(errors.OpenWrtError) as ctx:
                call()
            text = str(ctx.exception) + repr(ctx.exception)
            self.assertNotIn(PASSWORD, text)
            for token in self.ap.issued:
                self.assertNotIn(token, text)
        self.assertNotIn(PASSWORD, repr(c))

    # -- probe --------------------------------------------------------

    def test_probe_cert(self):
        info = ubus.probe_cert("127.0.0.1", self.ap.port)
        self.assertEqual(info["sha256"], self.certs.a_sha)
        self.assertIn("CN=OpenWrt", info["subject"])
        self.assertIn("O=OpenWrta", info["subject"])
        self.assertRegex(info["not_after"],
                         r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.ap.set_cert(self.certs.b_crt, self.certs.b_key)
        self.assertEqual(ubus.probe_cert("127.0.0.1", self.ap.port)
                         ["sha256"], self.certs.b_sha)

    def test_probe_closed_port_unreachable(self):
        self.assertCode(errors.UNREACHABLE, ubus.probe_cert, "127.0.0.1",
                        support.closed_port())


class WirelessStatusTestCase(UbusTestCase):
    """ubus.wireless_status: network.wireless status, else luci-rpc."""

    def calls(self, obj, method):
        return len(self.ap.calls(obj, method))

    def test_25_12_rejects_the_session_argument(self):
        exc = self.assertCode(errors.UBUS_ERROR, self.client().call,
                              "network.wireless", "status")
        self.assertEqual(exc.ubus_status, 2)

    def test_25_12_falls_back_to_luci_rpc(self):
        data = ubus.wireless_status(self.client())
        self.assertEqual(sorted(data), ["radio0", "radio1"])
        radio = data["radio1"]
        self.assertTrue(radio["up"])
        self.assertEqual([i["ifname"] for i in radio["interfaces"]],
                         ["phy1-ap0"])
        self.assertIn("iwinfo", radio)          # luci-rpc's extra data
        self.assertEqual(self.calls("network.wireless", "status"), 1)
        self.assertEqual(self.calls("luci-rpc", "getWirelessDevices"), 1)

    def test_legacy_netifd_answers_directly(self):
        self.ap.netifd = "legacy"
        data = ubus.wireless_status(self.client())
        self.assertTrue(data["radio0"]["up"])
        self.assertNotIn("iwinfo", data["radio0"])
        self.assertEqual(self.calls("luci-rpc", "getWirelessDevices"), 0)

    def test_acl_without_luci_rpc_gives_none(self):
        acl = copy.deepcopy(fake_ap.OPNSENSE_ACL)
        del acl["ubus"]["luci-rpc"]             # an ACL older than v3
        self.ap.users["opnsense"]["acl"] = acl
        self.assertIsNone(ubus.wireless_status(self.client()))

    def test_both_denied_gives_none(self):
        acl = copy.deepcopy(fake_ap.OPNSENSE_ACL)
        del acl["ubus"]["luci-rpc"]
        del acl["ubus"]["network.wireless"]
        self.ap.users["opnsense"]["acl"] = acl
        self.assertIsNone(ubus.wireless_status(self.client()))
        self.ap.netifd = "legacy"
        self.assertIsNone(ubus.wireless_status(self.client()))
        self.assertEqual(self.calls("luci-rpc", "getWirelessDevices"), 0)

    def test_unreachable_is_raised(self):
        c = self.client(port=support.closed_port())
        self.assertCode(errors.UNREACHABLE, ubus.wireless_status, c)


class ConfigTestCase(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="openwrt-conf-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "config.xml")
        support.write_config(self.path, [
            {"uuid": DEVICE_UUID, "enabled": "1", "name": "Living room",
             "host": "ap1.lan", "port": "8443", "username": "opnsense",
             "password": " p<&>w ", "cert_sha256": "AB" * 32},
            {"uuid": "00000000-0000-4000-8000-000000000001", "name": "x",
             "host": "ap2.lan", "port": "", "username": "",
             "password": "", "cert_sha256": ""},
        ])

    def test_load_device(self):
        dev = config.load_device(DEVICE_UUID, self.path)
        self.assertEqual((dev.name, dev.host, dev.port, dev.username),
                         ("Living room", "ap1.lan", 8443, "opnsense"))
        self.assertEqual(dev.password, " p<&>w ")
        self.assertEqual(dev.cert_sha256, "ab" * 32)
        self.assertTrue(dev.enabled)
        self.assertNotIn("p<&>w", repr(dev))

    def test_defaults(self):
        dev = config.load_device("00000000-0000-4000-8000-000000000001",
                                 self.path)
        self.assertEqual((dev.port, dev.username, dev.cert_sha256),
                         (443, "opnsense", None))

    def test_unknown_and_malformed_uuid(self):
        for uuid in ("11111111-2222-4333-8444-555555555555", "../x",
                     "x' or '1'='1"):
            with self.assertRaises(errors.OpenWrtError) as ctx:
                config.load_device(uuid, self.path)
            self.assertEqual(ctx.exception.code, errors.INVALID)


if __name__ == "__main__":
    unittest.main()
