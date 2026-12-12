"""Setup, trust-cert and the shipped ACL (SPEC sections 4.4 and 5)."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import support
from support import DEVICE_UUID
import fake_ap

from lib import errors, setup, ubus  # noqa: E402

ROOT_PASSWORD = "R00t-only-for-setup!"
ACL_PATH = "/usr/share/rpcd/acl.d/opnsense.json"
SPEC = os.path.join(os.path.dirname(os.path.dirname(support.HERE)), "docs",
                    "SPEC.md")


class SetupTestCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.certs = support.Certs()
        cls.outputs = []    # stdout, stderr and log text of every run

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()
        for text in cls.outputs:
            assert ROOT_PASSWORD not in text, "root password leaked"

    def setUp(self):
        self.ap = fake_ap.FakeAP(
            self.certs.a_crt, self.certs.a_key,
            users={"root": {"password": ROOT_PASSWORD, "acl": "*"}}).start()
        self.addCleanup(self.ap.stop)
        self.dir = tempfile.mkdtemp(prefix="openwrt-setup-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.config = os.path.join(self.dir, "config.xml")
        self.rundir = os.path.join(self.dir, "run")
        os.makedirs(self.rundir, mode=0o700)
        self.logfile = os.path.join(self.dir, "openwrt.log")
        self.write_device()

    def write_device(self, password="", cert=""):
        support.write_config(self.config, [
            {"uuid": DEVICE_UUID, "enabled": "1", "name": "Living room",
             "host": "127.0.0.1", "port": self.ap.port,
             "username": "opnsense", "password": password,
             "cert_sha256": cert}])

    def password_file(self, secret=ROOT_PASSWORD, directory=None):
        fd, path = tempfile.mkstemp(prefix="setup-", dir=directory
                                    or self.rundir)
        os.write(fd, secret.encode("utf-8"))
        os.close(fd)
        os.chmod(path, 0o600)
        return path

    def run_cli(self, *args):
        env = dict(os.environ, OPENWRT_CONFIG=self.config,
                   OPENWRT_RUNDIR=self.rundir, OPENWRT_LOGFILE=self.logfile,
                   PYTHONIOENCODING="utf-8")
        proc = subprocess.run([sys.executable, support.OPENWRT_PY]
                              + list(args), capture_output=True, text=True,
                              env=env, timeout=120)
        self.outputs.extend([proc.stdout, proc.stderr, self.log()])
        self.assertEqual(proc.stderr, "", "stderr must stay empty")
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1, "exactly one JSON document")
        return proc.returncode, json.loads(lines[0])

    def log(self):
        try:
            with open(self.logfile, encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return ""

    def run_setup(self, cert=None, pwfile=None):
        pwfile = pwfile or self.password_file()
        rc, out = self.run_cli("setup", DEVICE_UUID, pwfile,
                               self.certs.a_sha if cert is None else cert)
        self.assertFalse(os.path.exists(pwfile), "password file not deleted")
        return rc, out

    def assertError(self, code, rc, out):
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.get("error"), code, out)
        self.assertEqual(sorted(out), ["error", "message"])

    def client(self, password, username="opnsense"):
        c = ubus.UbusClient("127.0.0.1", self.ap.port, self.certs.a_sha,
                            username, password)
        self.addCleanup(c.close)
        return c

    # -- setup ----------------------------------------------------------

    def test_setup_creates_restricted_login(self):
        rc, out = self.run_setup()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["username"], "opnsense")
        self.assertEqual(out["cert_sha256"], self.certs.a_sha)
        self.assertEqual(out["board"]["model"], "GL.iNet GL-MT6000")
        self.assertRegex(out["password"], r"^[A-Za-z0-9]{32}$")
        self.assertEqual(list(out)[-1], "password")  # see setup.setup()

        # 3.1 the shipped ACL, readable by rpcd
        with open(setup.ACL_FILE, encoding="utf-8") as fh:
            self.assertEqual(self.ap.files[ACL_PATH], fh.read())
        self.assertEqual(self.ap.file_modes[ACL_PATH], 0o644)
        # 3.2 one login section, read/write as lists, a $6$ hash
        (login,) = self.ap.login_sections()
        self.assertEqual(login["read"], ["opnsense"])
        self.assertEqual(login["write"], ["opnsense"])
        self.assertTrue(login["password"].startswith("$6$"))
        self.assertNotIn(out["password"], json.dumps(self.ap.rpcd))
        # 3.3 sysupgrade.conf keeps the ACL across upgrades
        self.assertEqual(self.ap.files["/etc/sysupgrade.conf"]
                         .splitlines().count(ACL_PATH), 1)
        self.assertTrue(self.ap.files["/etc/sysupgrade.conf"]
                        .startswith(fake_ap.SYSUPGRADE_CONF))
        # 3.4 rpcd reloaded, root session gone
        self.assertEqual(self.ap.reloads, 1)
        self.assertNotIn("root", [s["user"]
                                  for s in self.ap.sessions.values()])
        # 3.5/3.6 the returned password works for the stored record
        self.write_device(password=out["password"], cert=out["cert_sha256"])
        rc, board = self.run_cli("board", DEVICE_UUID)
        self.assertEqual(rc, 0, board)
        # the ACL's "hostapd.*" covers per-interface objects
        self.assertEqual(self.client(out["password"])
                         .call("hostapd.phy0-ap0", "get_status")["channel"],
                         36)
        # and nothing outside the ACL
        with self.assertRaises(errors.OpenWrtError) as ctx:
            self.client(out["password"]).call("file", "exec", {
                "command": "/bin/sh", "params": ["-c", "id"]})
        self.assertEqual(ctx.exception.code, errors.ACL_DENIED)

        log = self.log()
        self.assertIn("device=Living room action=setup", log)
        self.assertIn("result=ok", log)
        self.assertNotIn(out["password"], log)

    def test_setup_twice_updates_the_same_login(self):
        rc, first = self.run_setup()
        self.assertEqual(rc, 0, first)
        name = self.ap.login_sections()[0][".name"]
        rc, second = self.run_setup()
        self.assertEqual(rc, 0, second)
        logins = self.ap.login_sections()
        self.assertEqual(len(logins), 1)
        self.assertEqual(logins[0][".name"], name)
        self.assertNotEqual(first["password"], second["password"])
        self.assertEqual(self.ap.files["/etc/sysupgrade.conf"]
                         .splitlines().count(ACL_PATH), 1)
        self.assertIn("model", self.client(second["password"])
                      .call("system", "board"))
        with self.assertRaises(errors.OpenWrtError) as ctx:
            self.client(first["password"]).login()
        self.assertEqual(ctx.exception.code, errors.AUTH_FAILED)

    def test_setup_merges_duplicate_logins(self):
        # e.g. left by the manual script with plain options
        for i, name in enumerate(("cfg05aaaa", "cfg06aaaa")):
            self.ap.rpcd[name] = {".anonymous": True, ".type": "login",
                                  ".name": name, ".index": 5 + i,
                                  "username": "opnsense",
                                  "password": "$6$x$y", "read": "opnsense"}
        rc, out = self.run_setup()
        self.assertEqual(rc, 0, out)
        (login,) = self.ap.login_sections()
        self.assertEqual(login[".name"], "cfg05aaaa")
        self.assertEqual(login["read"], ["opnsense"])

    def test_root_login_section_untouched(self):
        self.run_setup()
        (root,) = self.ap.login_sections("root")
        self.assertEqual(root, fake_ap.RPCD_CONFIG["cfg024ba1"])

    def test_sysupgrade_conf_missing_or_without_newline(self):
        del self.ap.files["/etc/sysupgrade.conf"]
        self.assertEqual(self.run_setup()[0], 0)
        self.assertEqual(self.ap.files["/etc/sysupgrade.conf"],
                         ACL_PATH + "\n")
        self.ap.files["/etc/sysupgrade.conf"] = "/etc/keep.me"
        self.assertEqual(self.run_setup()[0], 0)
        self.assertEqual(self.ap.files["/etc/sysupgrade.conf"],
                         "/etc/keep.me\n" + ACL_PATH + "\n")

    def test_reload_reply_lost_while_rpcd_restarts(self):
        self.ap.reload_reply = "timeout"
        rc, out = self.run_setup()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.ap.reloads, 1)

    def test_new_login_needs_the_reload(self):
        # The fake only reads the rpcd config on reload: proves the reload
        # happened before verification (and that verification is real).
        self.assertEqual(self.ap.login_sections(loaded=True), [])
        self.run_setup()
        self.assertEqual(len(self.ap.login_sections(loaded=True)), 1)

    # -- the root password file ---------------------------------------

    def test_password_file_deleted_before_connecting(self):
        pwfile = self.password_file()
        seen = []
        self.ap.on_login = lambda user: seen.append(
            (user, os.path.exists(pwfile)))
        self.assertEqual(self.run_setup(pwfile=pwfile)[0], 0)
        self.assertIn(("root", False), seen)
        self.assertNotIn(True, [exists for _, exists in seen])

    def test_password_file_outside_rundir_refused(self):
        outside = self.password_file(directory=self.dir)
        rc, out = self.run_cli("setup", DEVICE_UUID, outside,
                               self.certs.a_sha)
        self.assertError("INVALID", rc, out)
        self.assertTrue(os.path.exists(outside), "must not touch it")
        sneaky = os.path.join(self.rundir, "..", os.path.basename(outside))
        rc, out = self.run_cli("setup", DEVICE_UUID, sneaky,
                               self.certs.a_sha)
        self.assertError("INVALID", rc, out)
        self.assertTrue(os.path.exists(outside))
        rc, out = self.run_cli("setup", DEVICE_UUID, "relative-file",
                               self.certs.a_sha)
        self.assertError("INVALID", rc, out)
        self.assertEqual(self.ap.requests, [])

    @unittest.skipUnless(os.name == "posix", "POSIX modes and symlinks")
    def test_password_file_mode_and_symlink_refused(self):
        pwfile = self.password_file()
        os.chmod(pwfile, 0o644)
        rc, out = self.run_cli("setup", DEVICE_UUID, pwfile, self.certs.a_sha)
        self.assertError("INVALID", rc, out)
        self.assertFalse(os.path.exists(pwfile), "deleted even if refused")
        target = self.password_file(directory=self.dir)
        link = os.path.join(self.rundir, "link")
        os.symlink(target, link)
        rc, out = self.run_cli("setup", DEVICE_UUID, link, self.certs.a_sha)
        self.assertError("INVALID", rc, out)
        self.assertTrue(os.path.exists(target))
        self.assertEqual(self.ap.requests, [])

    def test_password_file_deleted_on_failure(self):
        rc, out = self.run_setup(cert="")
        self.assertError("INVALID", rc, out)
        pwfile = self.password_file()
        rc, out = self.run_cli("setup", "99999999-9999-4999-8999-999999999999",
                               pwfile, self.certs.a_sha)
        self.assertError("INVALID", rc, out)
        self.assertFalse(os.path.exists(pwfile))

    # -- pinning ----------------------------------------------------------

    def test_setup_refuses_without_fingerprint(self):
        for cert in ("", "none", "abc"):
            rc, out = self.run_setup(cert=cert)
            self.assertError("INVALID", rc, out)
        self.assertEqual(self.ap.requests, [])

    def test_setup_refuses_mismatched_fingerprint(self):
        rc, out = self.run_setup(cert=self.certs.b_sha)
        self.assertError("CERT_CHANGED", rc, out)
        # TLS failed before any HTTP request: the root password never left
        self.assertEqual(self.ap.requests, [])
        self.assertEqual(self.ap.login_sections(), [])
        self.assertIn("result=error:CERT_CHANGED", self.log())

    def test_wrong_root_password(self):
        rc, out = self.run_setup(pwfile=self.password_file("not-it"))
        self.assertError("AUTH_FAILED", rc, out)
        self.assertNotIn("not-it", out["message"])
        self.assertEqual(self.ap.login_sections(), [])
        self.assertNotIn(ACL_PATH, self.ap.files)

    def test_root_password_only_in_the_login_request(self):
        self.run_setup()
        carrying = [r for r in self.ap.requests
                    if ROOT_PASSWORD.encode() in r]
        self.assertEqual(len(carrying), 1)
        self.assertIn(b'"login"', carrying[0])

    # -- trust-cert ---------------------------------------------------------

    def test_trust_new_certificate(self):
        self.write_device(password=support.PASSWORD, cert=self.certs.a_sha)
        self.ap.set_cert(self.certs.b_crt, self.certs.b_key)
        rc, out = self.run_cli("board", DEVICE_UUID)
        self.assertError("CERT_CHANGED", rc, out)
        rc, out = self.run_cli("trust-cert", DEVICE_UUID, self.certs.b_sha)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out["cert_sha256"], self.certs.b_sha)
        self.assertEqual(out["previous_sha256"], self.certs.a_sha)
        self.assertIn("CN=OpenWrt", out["subject"])
        self.assertEqual(self.ap.requests, [], "trust-cert must not log in")
        self.assertIn("action=trust-cert cert %s->%s result=ok"
                      % (self.certs.a_sha, self.certs.b_sha), self.log())

    def test_trust_cert_refuses_a_stale_fingerprint(self):
        self.write_device(cert=self.certs.a_sha)
        self.ap.set_cert(self.certs.b_crt, self.certs.b_key)
        rc, out = self.run_cli("trust-cert", DEVICE_UUID, self.certs.a_sha)
        self.assertError("CERT_CHANGED", rc, out)
        rc, out = self.run_cli("trust-cert", DEVICE_UUID, "xyz")
        self.assertError("INVALID", rc, out)


class SetupUnitTestCase(unittest.TestCase):

    def test_hash_password_is_sha512_crypt(self):
        digest = setup.hash_password("abc")
        self.assertRegex(digest, r"^\$6\$[^$]+\$[./0-9A-Za-z]{86}$")
        certs = support.Certs()
        self.addCleanup(certs.cleanup)
        ap = fake_ap.FakeAP(certs.a_crt, certs.a_key)
        self.addCleanup(ap.httpd.server_close)
        self.assertTrue(ap._hash_ok(digest, "abc"))
        self.assertFalse(ap._hash_ok(digest, "abd"))

    def test_hash_password_rejects_line_breaks(self):
        with self.assertRaises(errors.OpenWrtError):
            setup.hash_password("a\nb")

    def test_generate_password(self):
        pws = {setup.generate_password() for _ in range(20)}
        self.assertEqual(len(pws), 20)
        for pw in pws:
            self.assertRegex(pw, r"^[A-Za-z0-9]{32}$")

    def test_read_secret_file_strips_one_newline(self):
        rundir = tempfile.mkdtemp(prefix="openwrt-run-")
        self.addCleanup(shutil.rmtree, rundir, True)
        for raw, want in (("pw\n", "pw"), ("pw\r\n", "pw"), (" pw ", " pw ")):
            path = os.path.join(rundir, "secret")
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(raw)
            os.chmod(path, 0o600)
            self.assertEqual(setup.read_secret_file(path, rundir), want)
            self.assertFalse(os.path.exists(path))

    def test_acl_file_matches_spec(self):
        with open(SPEC, encoding="utf-8") as fh:
            text = fh.read()
        section = text[text.index("### 4.4"):text.index("## 5.")]
        block = re.search(r"```json\n(.*?)```", section, re.S).group(1)
        spec_acl = json.loads(block)
        with open(setup.ACL_FILE, encoding="utf-8") as fh:
            shipped = json.load(fh)
        description = shipped["opnsense"].pop("description")
        spec_description = spec_acl["opnsense"].pop("description")
        self.assertRegex(description, r"^%s v\d+$"
                         % re.escape(spec_description))
        self.assertEqual(shipped, spec_acl)

    def test_manual_setup_doc_carries_the_same_acl(self):
        doc = os.path.join(os.path.dirname(SPEC), "manual-setup.md")
        with open(doc, encoding="utf-8") as fh:
            text = fh.read()
        embedded = re.search(r"<<'EOF'\n(.*?)^EOF$", text, re.S | re.M)
        with open(setup.ACL_FILE, encoding="utf-8") as fh:
            self.assertEqual(embedded.group(1), fh.read())


if __name__ == "__main__":
    unittest.main()
