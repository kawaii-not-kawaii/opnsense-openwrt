"""Apply with rollback (SPEC section 6) against the fake AP."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import support
from support import DEVICE_UUID, PASSWORD
import fake_ap

from lib import apply, config, errors  # noqa: E402

WIFI_KEY = fake_ap.WIFI_KEY
NEW_KEY = "brand-new-wifi-key-42"

# Short timers: the fake AP's rollback timer really runs for `timeout`
# seconds, so the backend gets second-scale values instead of 60/45/2/15.
FAST = {"timeout": 1.0, "verify_window": 0.6, "poll": 0.05, "settle": 0.3}


class ApplyTestCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.certs = support.Certs()

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()

    def setUp(self):
        self.ap = fake_ap.FakeAP(
            self.certs.a_crt, self.certs.a_key,
            users={"opnsense": {"password": PASSWORD,
                                "acl": fake_ap.APPLY_ACL}}).start()
        self.addCleanup(self.ap.stop)
        self.dir = tempfile.mkdtemp(prefix="openwrt-apply-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.rundir = os.path.join(self.dir, "run")
        os.makedirs(self.rundir, mode=0o700)
        self.config = os.path.join(self.dir, "config.xml")
        support.write_config(self.config, [
            {"uuid": DEVICE_UUID, "enabled": "1", "name": "Living room",
             "host": "127.0.0.1", "port": self.ap.port,
             "username": "opnsense", "password": PASSWORD,
             "cert_sha256": self.certs.a_sha}])
        self.device = config.load_device(DEVICE_UUID, self.config)
        self.log = []

    def logger(self, name, action, details, result):
        from lib import changelog
        self.log.append(changelog.line(name, action, details, result))

    def run_apply(self, changes, **kw):
        args = dict(FAST)
        args.update(kw)
        return apply.apply_changes(self.device, changes, self.rundir,
                                   logger=self.logger, **args)

    def value(self, cfg, section, option):
        return self.ap.committed_value(cfg, section, option)

    def assertNoLeak(self, *texts):
        for text in texts + tuple(self.log):
            self.assertNotIn(WIFI_KEY, text)
            self.assertNotIn(NEW_KEY, text)
            self.assertNotIn(PASSWORD, text)
            for token in self.ap.issued:
                self.assertNotIn(token, text)

    # -- confirmed path ---------------------------------------------------

    def test_confirmed(self):
        result = self.run_apply([("wireless", "radio1", "channel", "44"),
                                 ("wireless", "radio1", "htmode", "HE80")])
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual(result["changed"], [
            {"config": "wireless", "section": "radio1", "option": "channel",
             "old": "36", "new": "44"}])
        self.assertEqual(self.value("wireless", "radio1", "channel"), "44")
        self.assertEqual(self.ap.confirms, 1)
        self.assertIsNone(self.ap.apply_pending)
        # only the changed option was sent, with rollback armed
        self.assertEqual(self.ap.calls("uci", "set"), [
            {"config": "wireless", "section": "radio1",
             "values": {"channel": "44"}}])
        apply_args = self.ap.calls("uci", "apply")
        self.assertEqual(len(apply_args), 1)
        self.assertTrue(apply_args[0]["rollback"])
        self.assertEqual(self.log, [
            "device=Living room action=set wireless.radio1.channel 36->44 "
            "result=ok",
            "device=Living room action=set 1 option(s) result=ok"])
        # the timer does not fire later
        time.sleep(FAST["timeout"] + 0.2)
        self.assertEqual(self.value("wireless", "radio1", "channel"), "44")
        self.assertEqual(self.ap.rollbacks, 0)

    def test_fresh_session_and_revert_first(self):
        self.run_apply([("system", "@system[0]", "hostname", "ap-2")])
        self.assertEqual(self.ap.logins, 1)
        reverts = self.ap.calls("uci", "revert")
        self.assertEqual(reverts[0], {"config": "system"})
        # the extended name was resolved to the real section
        self.assertEqual(self.ap.calls("uci", "set")[0]["section"],
                         "cfg01e48a")
        self.assertEqual(self.value("system", "cfg01e48a", "hostname"),
                         "ap-2")

    def test_unchanged_sends_nothing(self):
        result = self.run_apply([("wireless", "radio1", "channel", "36"),
                                 ("wireless", "radio1", "txpower", None)])
        self.assertEqual(result, {"status": "unchanged", "changed": []})
        self.assertEqual(self.ap.calls("uci", "set"), [])
        self.assertEqual(self.ap.calls("uci", "delete"), [])
        self.assertEqual(self.ap.calls("uci", "apply"), [])
        self.assertEqual(self.log, [])

    def test_delete_option(self):
        result = self.run_apply([("wireless", "radio0", "cell_density",
                                  None)])
        self.assertEqual(result["changed"][0]["new"], None)
        self.assertEqual(result["changed"][0]["old"], "0")
        self.assertIsNone(self.value("wireless", "radio0", "cell_density"))
        self.assertEqual(self.ap.calls("uci", "delete"), [
            {"config": "wireless", "section": "radio0",
             "options": ["cell_density"]}])
        self.assertIn("wireless.radio0.cell_density 0->(unset) result=ok",
                      self.log[0])

    def test_list_option(self):
        new = ["192.0.2.10", "192.0.2.11"]
        result = self.run_apply([("system", "cfg01e48a", "ntp_server",
                                  new)])
        self.assertEqual(result["changed"][0]["new"], new)
        self.assertEqual(self.value("system", "cfg01e48a", "ntp_server"),
                         new)
        self.assertEqual(self.ap.calls("uci", "set")[0]["values"],
                         {"ntp_server": new})
        # the same list again is unchanged
        self.assertEqual(self.run_apply([("system", "cfg01e48a",
                                          "ntp_server", new)])["status"],
                         "unchanged")

    # -- rollback ---------------------------------------------------------

    def test_unreachable_after_apply_rolls_back(self):
        self.ap.blackout_after_apply = FAST["timeout"] + 0.15
        with self.assertRaises(errors.OpenWrtError) as ctx:
            self.run_apply([("wireless", "radio1", "channel", "44"),
                            ("wireless", "default_radio0", "key", NEW_KEY)])
        self.assertEqual(ctx.exception.code, errors.ROLLED_BACK)
        self.assertEqual(self.value("wireless", "radio1", "channel"), "36")
        self.assertEqual(self.value("wireless", "default_radio0", "key"),
                         WIFI_KEY)
        self.assertEqual(self.ap.rollbacks, 1)
        self.assertEqual(self.ap.confirms, 0)
        self.assertEqual(self.log, [
            "device=Living room action=set wireless.radio1.channel 36->44 "
            "result=rolled-back",
            "device=Living room action=set wireless.default_radio0.key "
            "changed result=rolled-back",
            "device=Living room action=set 2 option(s) result=rolled-back"])
        # the final read used a new session, and the staging rpcd put back
        # into the apply session was reverted
        self.assertGreaterEqual(self.ap.logins, 2)
        self.assertEqual(self.ap.uci_staged.get(self.ap.issued[0], {}), {})
        self.assertNoLeak(ctx.exception.message)

    def test_answer_after_timer_fired_is_rolled_back(self):
        # The AP answers again only after rpcd's timer: confirm gets NO_DATA.
        self.ap.blackout_after_apply = FAST["timeout"] + 0.1
        with self.assertRaises(errors.OpenWrtError) as ctx:
            self.run_apply([("wireless", "radio1", "channel", "44")],
                           verify_window=FAST["timeout"] + 0.5)
        self.assertEqual(ctx.exception.code, errors.ROLLED_BACK)
        self.assertGreaterEqual(len(self.ap.calls("uci", "confirm")), 1)
        self.assertEqual(self.value("wireless", "radio1", "channel"), "36")

    def test_never_back_is_state_unknown(self):
        self.ap.blackout_after_apply = 30
        with self.assertRaises(errors.OpenWrtError) as ctx:
            self.run_apply([("wireless", "radio1", "channel", "44")])
        self.assertEqual(ctx.exception.code, errors.UNREACHABLE)
        self.assertIn("state unknown", ctx.exception.message)
        self.ap.blackout_until = 0

    # -- busy -------------------------------------------------------------

    def test_lock_prevents_concurrent_change(self):
        self.ap.blackout_after_apply = 0.3
        started = threading.Event()
        results = {}

        def first():
            started.set()
            results["first"] = self.run_apply(
                [("wireless", "radio1", "channel", "44")],
                verify_window=0.8)

        t = threading.Thread(target=first)
        t.start()
        started.wait()
        time.sleep(0.15)    # first holds the lock (waiting for the AP)
        with self.assertRaises(errors.OpenWrtError) as ctx:
            self.run_apply([("wireless", "radio1", "htmode", "HE40")])
        t.join()
        self.assertEqual(ctx.exception.code, errors.BUSY)
        self.assertIn("another change is in progress", ctx.exception.message)
        self.assertEqual(results["first"]["status"], "confirmed")
        self.assertEqual(len(self.ap.calls("uci", "apply")), 1)
        # free again afterwards
        self.assertEqual(self.run_apply(
            [("wireless", "radio1", "htmode", "HE40")])["status"],
            "confirmed")

    def test_pending_apply_of_other_session_is_busy(self):
        from lib import ubus
        c = ubus.UbusClient("127.0.0.1", self.ap.port, self.certs.a_sha,
                            "opnsense", PASSWORD)
        self.addCleanup(c.close)
        c.call("uci", "set", {"config": "wireless", "section": "radio0",
                              "values": {"channel": "11"}})
        c.call("uci", "apply", {"rollback": True, "timeout": 60})
        with self.assertRaises(errors.OpenWrtError) as ctx:
            self.run_apply([("wireless", "radio1", "channel", "44")])
        self.assertEqual(ctx.exception.code, errors.BUSY)
        self.assertEqual(self.ap.calls("uci", "set")[1:], [])
        c.call("uci", "confirm")

    def test_missing_write_acl_is_acl_denied(self):
        acl = json.loads(json.dumps(fake_ap.APPLY_ACL))
        acl["uci"] = ["system"]
        self.ap.users["opnsense"]["acl"] = acl
        with self.assertRaises(errors.OpenWrtError) as ctx:
            self.run_apply([("wireless", "radio1", "channel", "44")])
        self.assertEqual(ctx.exception.code, errors.ACL_DENIED)

    # -- secrets ----------------------------------------------------------

    def test_key_never_in_output_or_log(self):
        result = self.run_apply([("wireless", "default_radio0", "key",
                                  NEW_KEY)])
        self.assertEqual(self.value("wireless", "default_radio0", "key"),
                         NEW_KEY)
        self.assertEqual(result["changed"], [
            {"config": "wireless", "section": "default_radio0",
             "option": "key", "old": apply.MASK, "new": apply.MASK}])
        self.assertEqual(self.log[0], "device=Living room action=set "
                         "wireless.default_radio0.key changed result=ok")
        self.assertNoLeak(json.dumps(result))

    def test_secret_names(self):
        for name in ("key", "key1", "sae_password", "auth_secret",
                     "password", "wpa_psk"):
            self.assertTrue(apply.is_secret(name), name)
        for name in ("keyring", "ssid", "channel", "encryption",
                     "macfilter"):
            self.assertFalse(apply.is_secret(name), name)

    # -- input ------------------------------------------------------------

    def test_invalid_input(self):
        for changes in ([], [("wireless", "radio1", "channel")],
                        [("wireless", "radio1", "channel", "")],
                        [("wireless", "radio1;x", "channel", "1")],
                        [("wireless", "radio1", "chan nel", "1")],
                        [("wireless", "radio1", "channel", {"a": 1})],
                        [("wireless", "radio1", "channel", "1"),
                         ("wireless", "radio1", "channel", "2")]):
            with self.assertRaises(errors.OpenWrtError) as ctx:
                self.run_apply(changes)
            self.assertEqual(ctx.exception.code, errors.INVALID, changes)
        self.assertEqual(self.ap.requests, [])

    def test_unknown_section_is_invalid(self):
        with self.assertRaises(errors.OpenWrtError) as ctx:
            self.run_apply([("wireless", "radio9", "channel", "44")])
        self.assertEqual(ctx.exception.code, errors.INVALID)
        self.assertEqual(self.ap.calls("uci", "apply"), [])


class ApplyCliTestCase(unittest.TestCase):
    """openwrt.py apply <uuid> <changes-file>."""

    @classmethod
    def setUpClass(cls):
        cls.certs = support.Certs()

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()

    def setUp(self):
        self.ap = fake_ap.FakeAP(
            self.certs.a_crt, self.certs.a_key,
            users={"opnsense": {"password": PASSWORD,
                                "acl": fake_ap.APPLY_ACL}}).start()
        self.addCleanup(self.ap.stop)
        self.dir = tempfile.mkdtemp(prefix="openwrt-apply-cli-")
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

    def changes_file(self, data, directory=None):
        path = os.path.join(directory or self.rundir, "changes.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.chmod(path, 0o600)
        return path

    def cli(self, *args):
        env = dict(os.environ, OPENWRT_CONFIG=self.config,
                   OPENWRT_RUNDIR=self.rundir, OPENWRT_LOGFILE=self.logfile)
        proc = subprocess.run([sys.executable, support.OPENWRT_PY] +
                              list(args), capture_output=True, text=True,
                              env=env, timeout=60)
        return proc.returncode, json.loads(proc.stdout), proc.stdout + \
            proc.stderr

    def test_apply_cli(self):
        path = self.changes_file([["wireless", "default_radio0", "key",
                                   NEW_KEY],
                                  ["wireless", "radio1", "channel", "44"]])
        code, out, raw = self.cli("apply", DEVICE_UUID, path)
        self.assertEqual(code, 0, raw)
        self.assertEqual(out["status"], "confirmed")
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.ap.committed_value("wireless", "radio1",
                                                 "channel"), "44")
        with open(self.logfile, encoding="utf-8") as fh:
            log = fh.read()
        self.assertIn("wireless.radio1.channel 36->44 result=ok", log)
        self.assertIn("wireless.default_radio0.key changed result=ok", log)
        for text in (raw, log):
            self.assertNotIn(NEW_KEY, text)
            self.assertNotIn(WIFI_KEY, text)
            self.assertNotIn(PASSWORD, text)

    def test_file_outside_rundir_refused_and_kept(self):
        path = self.changes_file([["wireless", "radio1", "channel", "44"]],
                                 directory=self.dir)
        code, out, _raw = self.cli("apply", DEVICE_UUID, path)
        self.assertEqual(code, 1)
        self.assertEqual(out["error"], errors.INVALID)
        self.assertTrue(os.path.exists(path))
        self.assertEqual(self.ap.requests, [])

    def test_bad_json_deleted(self):
        path = os.path.join(self.rundir, "changes.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        code, out, _raw = self.cli("apply", DEVICE_UUID, path)
        self.assertEqual((code, out["error"]), (1, errors.INVALID))
        self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
