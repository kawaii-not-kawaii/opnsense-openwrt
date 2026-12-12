"""System tab actions and the change log (SPEC sections 7.3 and 10)."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import support
from support import DEVICE_UUID, PASSWORD
import fake_ap
import fake_ssh
from test_updates import ALL_URLS, fixture_text

from lib import changelog, config, system, updates  # noqa: E402
from lib.errors import INVALID, OpenWrtError  # noqa: E402

ROOT_PASSWORD = "R00t-only-for-setup!"
NEW_HOSTNAME = "ap-bedroom"


class HostnameValidationTestCase(unittest.TestCase):

    def test_valid_labels(self):
        for name in ("a", "ap-1", "AP", "0", "a-b-c", "x" * 63, "9lives"):
            self.assertTrue(system.valid_hostname(name), name)

    def test_invalid_labels(self):
        for name in ("", "-ap", "ap-", "a_b", "a.b", "a b", "x" * 64,
                     "ap\n", "äp", None, 5, "-"):
            self.assertFalse(system.valid_hostname(name), repr(name))

    def test_invalid_name_never_reaches_the_ap(self):
        with self.assertRaises(OpenWrtError) as ctx:
            system.set_hostname(None, "bad_name", "/nonexistent")
        self.assertEqual(ctx.exception.code, INVALID)


class SystemBase(unittest.TestCase):
    users = None    # None: the fake AP's default login with SYSTEM_ACL

    @classmethod
    def setUpClass(cls):
        cls.certs = support.Certs()

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()

    def setUp(self):
        users = self.users if self.users is not None else {
            "opnsense": {"password": PASSWORD, "acl": fake_ap.SYSTEM_ACL}}
        self.ap = fake_ap.FakeAP(self.certs.a_crt, self.certs.a_key,
                                 users=users).start()
        self.addCleanup(self.ap.stop)
        self.dir = tempfile.mkdtemp(prefix="openwrt-system-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.config = os.path.join(self.dir, "config.xml")
        self.rundir = os.path.join(self.dir, "run")
        os.makedirs(self.rundir, mode=0o700)
        self.logfile = os.path.join(self.dir, "openwrt.log")
        self.write_device(PASSWORD, self.certs.a_sha)

    def write_device(self, password, cert):
        support.write_config(self.config, [
            {"uuid": DEVICE_UUID, "enabled": "1", "name": "Living room",
             "host": "127.0.0.1", "port": self.ap.port,
             "username": "opnsense", "password": password,
             "cert_sha256": cert}])

    def cli(self, *args, **extra_env):
        env = dict(os.environ, OPENWRT_CONFIG=self.config,
                   OPENWRT_RUNDIR=self.rundir, OPENWRT_LOGFILE=self.logfile,
                   OPENWRT_UPDATES=os.path.join(self.dir, "updates.json"),
                   PYTHONIOENCODING="utf-8", **extra_env)
        proc = subprocess.run([sys.executable, support.OPENWRT_PY]
                              + list(args), capture_output=True, text=True,
                              env=env, timeout=120)
        self.assertEqual(proc.stderr, "")
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1)
        return proc.returncode, json.loads(lines[0])

    def log(self):
        try:
            with open(self.logfile, encoding="utf-8") as fh:
                return fh.read().splitlines()
        except OSError:
            return []


def assert_exec_limited(test, client):
    """Only "/sbin/wifi up" may run: rpcd checks the bare path, then the
    path with its arguments, against the ACL's "file" entries."""
    for command, params in (("/bin/sh", ["-c", "id"]),
                            ("/etc/init.d/rpcd", ["reload"]),
                            ("/sbin/wifi2", ["up"]),
                            ("/sbin/wifi", None),
                            ("/sbin/wifi", []),
                            ("/sbin/wifi", ["config"]),
                            ("/sbin/wifi", ["down"]),
                            ("/sbin/wifi", ["up", "radio0"])):
        args = {"command": command}
        if params is not None:
            args["params"] = params
        with test.assertRaises(OpenWrtError) as ctx:
            client.call("file", "exec", args)
        test.assertEqual(ctx.exception.code, "ACL_DENIED", args)
    test.assertEqual(client.call("file", "exec", {
        "command": "/sbin/wifi", "params": ["up"]}), {"code": 0})


class SystemActionsTestCase(SystemBase):

    def test_set_hostname_confirmed_through_apply(self):
        rc, out = self.cli("set-hostname", DEVICE_UUID, NEW_HOSTNAME)
        self.assertEqual((rc, out["status"]), (0, "confirmed"), out)
        self.assertEqual(out["changed"], [
            {"config": "system", "section": "cfg01e48a",
             "option": "hostname", "old": "ap-living",
             "new": NEW_HOSTNAME}])
        self.assertEqual(self.ap.committed_value(
            "system", "cfg01e48a", "hostname"), NEW_HOSTNAME)
        # went through the rollback timer and was confirmed
        apply_args = self.ap.calls("uci", "apply")
        self.assertEqual(len(apply_args), 1)
        self.assertTrue(apply_args[0]["rollback"])
        self.assertEqual(self.ap.confirms, 1)
        self.assertEqual(self.log(), [
            "device=Living room action=set system.cfg01e48a.hostname "
            "ap-living->%s result=ok" % NEW_HOSTNAME,
            "device=Living room action=set 1 option(s) result=ok"])

    def test_set_hostname_unchanged(self):
        rc, out = self.cli("set-hostname", DEVICE_UUID, "ap-living")
        self.assertEqual((rc, out["status"]), (0, "unchanged"), out)
        self.assertEqual(self.ap.calls("uci", "apply"), [])

    def test_set_hostname_invalid(self):
        for name in ("a_b", "x" * 64, "a.b"):
            rc, out = self.cli("set-hostname", DEVICE_UUID, name)
            self.assertEqual((rc, out["error"]), (1, "INVALID"), name)
        self.assertEqual(self.ap.requests, [])
        self.assertEqual(self.log(), [])
        # a leading hyphen is also a usage error, never an option
        rc, out = self.cli("set-hostname", DEVICE_UUID, "-ap")
        self.assertEqual((rc, out["error"]), (1, "INVALID"))

    def test_reboot(self):
        rc, out = self.cli("reboot", DEVICE_UUID)
        self.assertEqual((rc, out), (0, {"status": "ok"}))
        self.assertEqual(len(self.ap.calls("system", "reboot")), 1)
        self.assertEqual(self.log(),
                         ["device=Living room action=reboot result=ok"])

    def test_wifi_restart_runs_sbin_wifi(self):
        rc, out = self.cli("wifi-restart", DEVICE_UUID)
        self.assertEqual((rc, out), (0, {"status": "ok"}))
        self.assertEqual(self.ap.calls("file", "exec"),
                         [{"command": "/sbin/wifi", "params": ["up"]}])
        self.assertEqual(self.ap.wifi_runs, [["up"]])
        self.assertEqual([p for p in self._calls()
                          if p[1] == "network.wireless"], [])
        self.assertEqual(self.log(),
                         ["device=Living room action=wifi-restart "
                          "result=ok"])

    def test_wifi_restart_failing_script_is_an_error(self):
        self.ap.wifi_exit = 1
        rc, out = self.cli("wifi-restart", DEVICE_UUID)
        self.assertEqual((rc, out["error"]), (1, "UBUS_ERROR"))
        self.assertIn("/sbin/wifi", out["message"])
        self.assertEqual(self.log(),
                         ["device=Living room action=wifi-restart "
                          "result=error:UBUS_ERROR"])

    def test_exec_limited_to_sbin_wifi_up(self):
        from lib import ubus
        device = config.load_device(DEVICE_UUID, self.config)
        with ubus.client_for(device, self.rundir) as client:
            assert_exec_limited(self, client)
        self.assertEqual(self.ap.wifi_runs, [["up"]])
        self.assertEqual(self.ap.reloads, 0)

    def _calls(self):
        out = []
        for body in list(self.ap.requests):
            try:
                out.append(json.loads(body.decode("utf-8"))["params"])
            except (ValueError, KeyError):
                pass
        return out

    def test_failures_are_logged(self):
        self.write_device("wrong-password", self.certs.a_sha)
        for action in ("reboot", "wifi-restart"):
            rc, out = self.cli(action, DEVICE_UUID)
            self.assertEqual((rc, out["error"]), (1, "AUTH_FAILED"))
        self.assertEqual(self.log(), [
            "device=Living room action=reboot result=error:AUTH_FAILED",
            "device=Living room action=wifi-restart "
            "result=error:AUTH_FAILED"])
        self.assertNotIn("wrong-password", "".join(self.log()))

    def test_acl_denied_is_logged(self):
        self.ap.stop()
        # the apply ACL has neither system reboot nor network.wireless
        self.ap = fake_ap.FakeAP(self.certs.a_crt, self.certs.a_key, users={
            "opnsense": {"password": PASSWORD,
                         "acl": fake_ap.APPLY_ACL}}).start()
        self.addCleanup(self.ap.stop)
        self.write_device(PASSWORD, self.certs.a_sha)
        rc, out = self.cli("reboot", DEVICE_UUID)
        self.assertEqual((rc, out["error"]), (1, "ACL_DENIED"))
        self.assertEqual(self.log(),
                         ["device=Living room action=reboot "
                          "result=error:ACL_DENIED"])


class LogLinesTestCase(SystemBase):
    """One run of every action; no secret may reach the change log."""
    users = {}      # the opnsense login exists only after setup

    def setUp(self):
        super().setUp()
        self.sshd = fake_ssh.FakeSSHD(self.ap, ROOT_PASSWORD).start()
        self.addCleanup(self.sshd.stop)
        self.write_device("", "")
        fetcher = updates.Fetcher(os.path.join(self.rundir, "http-cache"))
        for url, name in ALL_URLS.items():
            fetcher.cache_put(url, fixture_text(name))

    def test_every_action_logs_and_no_secret_does(self):
        env = self.sshd.env()
        # setup
        pwfile = os.path.join(self.rundir, "setup-pw")
        with open(pwfile, "w", encoding="utf-8") as fh:
            fh.write(ROOT_PASSWORD)
        os.chmod(pwfile, 0o600)
        probe = self.cli("probe", "127.0.0.1", str(self.ap.port), "22",
                         **env)[1]
        hostkey = probe["ssh_hostkeys"][0]["sha256"]
        rc, setup_out = self.cli("setup", DEVICE_UUID, pwfile,
                                 self.certs.a_sha, hostkey, **env)
        self.assertEqual(rc, 0, setup_out)
        rpcd_password = setup_out["password"]
        self.write_device(rpcd_password, self.certs.a_sha)
        # trust-cert, set (hostname and a Wi-Fi key), reboot, wifi-restart,
        # update-check
        self.assertEqual(self.cli("trust-cert", DEVICE_UUID,
                                  self.certs.a_sha)[0], 0)
        changes = os.path.join(self.rundir, "changes.json")
        wifi_key = "n3w-wifi-key-for-the-test"
        with open(changes, "w", encoding="utf-8") as fh:
            json.dump([["system", "@system[0]", "hostname", NEW_HOSTNAME],
                       ["wireless", "default_radio0", "key", wifi_key]], fh)
        os.chmod(changes, 0o600)
        rc, out = self.cli("apply", DEVICE_UUID, changes)
        self.assertEqual((rc, out["status"]), (0, "confirmed"), out)
        self.assertEqual(self.cli("reboot", DEVICE_UUID)[0], 0)
        self.assertEqual(self.cli("wifi-restart", DEVICE_UUID)[0], 0)
        self.assertEqual(self.cli("check-updates", DEVICE_UUID)[0], 0)
        # the shipped ACL: "/sbin/wifi up" ran; nothing else may run
        self.assertEqual(self.ap.wifi_runs, [["up"]])
        self.assert_shipped_acl_limits_exec(rpcd_password)

        lines = self.log()
        actions = set()
        for text in lines:
            m = re.match(r"^device=Living room action=(\S+) .*"
                         r"result=(ok|rolled-back|error:[A-Z_]+)$", text)
            self.assertIsNotNone(m, text)
            actions.add(m.group(1))
        self.assertEqual(actions, {"setup", "trust-cert", "set", "reboot",
                                   "wifi-restart", "update-check"})
        self.assertTrue(any(
            "wireless.default_radio0.key changed" in t for t in lines))
        blob = "\n".join(lines)
        secrets = [ROOT_PASSWORD, rpcd_password, wifi_key,
                   fake_ap.UCI["wireless"]["default_radio0"]["key"]]
        secrets.extend(self.ap.issued)
        self.assertTrue(self.ap.issued)
        for secret in secrets:
            self.assertNotIn(secret, blob)
        self.assertEqual(changelog.line("n", "reboot", "", "ok"),
                         "device=n action=reboot result=ok")


    def assert_shipped_acl_limits_exec(self, rpcd_password):
        from lib import ubus
        self.write_device(rpcd_password, self.certs.a_sha)
        device = config.load_device(DEVICE_UUID, self.config)
        reloads = self.ap.reloads
        with ubus.client_for(device, self.rundir) as client:
            assert_exec_limited(self, client)
            with self.assertRaises(OpenWrtError) as ctx:
                client.call("network.wireless", "down", {})
            self.assertEqual(ctx.exception.code, "ACL_DENIED")
        self.assertEqual(self.ap.reloads, reloads)
        # the CLI's run, then assert_exec_limited's allowed one
        self.assertEqual(self.ap.wifi_runs, [["up"], ["up"]])


class SyslogWiringTestCase(unittest.TestCase):
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def read(self, *parts):
        with open(os.path.join(self.ROOT, *parts), encoding="utf-8") as fh:
            return fh.read()

    def test_filter_matches_the_program_name(self):
        conf = self.read("src", "opnsense", "service", "templates",
                         "OPNsense", "Syslog", "local", "openwrt.conf")
        self.assertIn("filter f_local_openwrt {", conf)
        self.assertIn('program("openwrt");', conf)
        self.assertIn('syslog.openlog("openwrt"', self.read(
            "src", "opnsense", "scripts", "OPNsense", "OpenWrt", "lib",
            "changelog.py"))

    def test_menu_log_file_entry(self):
        menu = self.read("src", "opnsense", "mvc", "app", "models",
                         "OPNsense", "OpenWrt", "Menu", "Menu.xml")
        self.assertIn('url="/ui/diagnostics/log/core/openwrt"', menu)

    def test_package_reloads_syslog(self):
        script = self.read(os.pardir, "tools", "build-pkg.sh")
        self.assertIn("configctl template reload OPNsense/Syslog", script)
        self.assertIn("configctl syslog restart", script)


if __name__ == "__main__":
    unittest.main()
