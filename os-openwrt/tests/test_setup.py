"""Probe, setup over SSH, trust-cert and the shipped ACL (SPEC 4.4, 5)."""

import base64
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
import fake_ssh

from lib import errors, setup, ssh, ubus  # noqa: E402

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
        # no built-in users: the opnsense login exists only once setup has
        # written it, and root cannot log in over ubus at all
        self.ap = fake_ap.FakeAP(self.certs.a_crt, self.certs.a_key,
                                 users={}).start()
        self.addCleanup(self.ap.stop)
        self.sshd = fake_ssh.FakeSSHD(self.ap, ROOT_PASSWORD).start()
        self.addCleanup(self.sshd.stop)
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
                   PYTHONIOENCODING="utf-8", **self.sshd.env())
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

    def hostkey(self, ktype="ssh-ed25519"):
        for t, b64 in self.sshd.host_keys:
            if t == ktype:
                return ssh.fingerprint(base64.b64decode(b64))
        raise KeyError(ktype)

    def run_setup(self, cert=None, hostkey=None, pwfile=None, *extra):
        pwfile = pwfile or self.password_file()
        rc, out = self.run_cli("setup", DEVICE_UUID, pwfile,
                               self.certs.a_sha if cert is None else cert,
                               self.hostkey() if hostkey is None else hostkey,
                               *extra)
        self.assertFalse(os.path.exists(pwfile), "password file not deleted")
        leftovers = [n for n in os.listdir(self.rundir)
                     if not n.endswith(".session")]
        self.assertEqual(leftovers, [], "askpass/known_hosts left behind")
        return rc, out

    def ssh_sessions(self):
        return [c for c in self.sshd.calls if c["op"] == "run"]

    def assertError(self, code, rc, out):
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.get("error"), code, out)
        self.assertEqual(sorted(out), ["error", "message"])

    def assertNoRootPasswordSent(self):
        self.assertEqual(self.sshd.askpass_runs, 0)
        self.assertEqual(self.ssh_sessions(), [])

    def client(self, password, username="opnsense"):
        c = ubus.UbusClient("127.0.0.1", self.ap.port, self.certs.a_sha,
                            username, password)
        self.addCleanup(c.close)
        return c

    # -- probe ------------------------------------------------------------

    def test_probe_returns_certificate_and_host_keys(self):
        rc, out = self.run_cli("probe", "127.0.0.1", str(self.ap.port), "22")
        self.assertEqual(rc, 0, out)
        self.assertEqual(out["sha256"], self.certs.a_sha)
        self.assertIn("CN=OpenWrt", out["subject"])
        self.assertEqual(out["ssh_port"], 22)
        self.assertEqual(sorted((k["type"], k["sha256"])
                                for k in out["ssh_hostkeys"]),
                         sorted([("ssh-ed25519", self.hostkey()),
                                 ("ssh-rsa", self.hostkey("ssh-rsa"))]))
        for key in out["ssh_hostkeys"]:
            self.assertRegex(key["sha256"], r"^SHA256:[A-Za-z0-9+/]{43}$")
        (scan,) = [c for c in self.sshd.calls if c["op"] == "keyscan"]
        self.assertEqual(scan["port"], 22)

    def test_probe_without_ssh(self):
        rc, out = self.run_cli("probe", "127.0.0.1", str(self.ap.port),
                               "2222")
        self.assertError("UNREACHABLE", rc, out)
        rc, out = self.run_cli("probe", "127.0.0.1", str(self.ap.port), "0")
        self.assertError("INVALID", rc, out)

    # -- setup ----------------------------------------------------------

    def test_setup_creates_restricted_login(self):
        rc, out = self.run_setup()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["username"], "opnsense")
        self.assertEqual(out["cert_sha256"], self.certs.a_sha)
        self.assertEqual(out["ssh_hostkey_sha256"], self.hostkey())
        self.assertEqual(out["board"]["model"], "GL.iNet GL-MT6000")
        self.assertRegex(out["password"], r"^[A-Za-z0-9]{32}$")
        self.assertEqual(list(out)[-1], "password")  # see setup.setup()

        # the ssh invocation: confirmed key only, password auth via askpass
        (session,) = self.ssh_sessions()
        opts = session["options"]
        self.assertEqual(opts["StrictHostKeyChecking"], "yes")
        self.assertEqual(opts["GlobalKnownHostsFile"], "/dev/null")
        self.assertEqual(opts["PubkeyAuthentication"], "no")
        self.assertEqual(opts["NumberOfPasswordPrompts"], "1")
        self.assertEqual(opts["HostKeyAlgorithms"], "ssh-ed25519")
        self.assertIn(["-l", "root"], session["flags"])
        self.assertEqual(session["command"], ["/bin/sh -s"])
        self.assertEqual(session["env"]["SSH_ASKPASS_REQUIRE"], "force")
        self.assertNotIn("DISPLAY", session["env"])
        self.assertEqual(self.sshd.askpass_runs, 1)
        self.assertFalse(os.path.exists(session["env"]["SSH_ASKPASS"]))
        self.assertFalse(os.path.exists(opts["UserKnownHostsFile"]))

        # 3.1 the shipped ACL, readable by rpcd
        with open(setup.ACL_FILE, encoding="utf-8") as fh:
            self.assertEqual(self.ap.files[ACL_PATH], fh.read())
        # 3.2 one login section, read/write as lists, a $6$ hash
        (login,) = self.ap.login_sections()
        self.assertEqual(login["read"], ["opnsense"])
        self.assertEqual(login["write"], ["opnsense"])
        self.assertTrue(login["password"].startswith("$6$"))
        self.assertNotIn(out["password"], self.sshd.scripts[0])
        # 3.3 sysupgrade.conf keeps the ACL across upgrades
        self.assertEqual(self.ap.files["/etc/sysupgrade.conf"]
                         .splitlines().count(ACL_PATH), 1)
        self.assertTrue(self.ap.files["/etc/sysupgrade.conf"]
                        .startswith(fake_ap.SYSUPGRADE_CONF))
        # 3.4 rpcd reloaded (the fake only loads logins on reload)
        self.assertEqual(self.ap.reloads, 1)
        self.assertEqual(len(self.ap.login_sections(loaded=True)), 1)
        # root never logged in over ubus
        self.assertEqual([r for r in self.ap.requests
                          if ROOT_PASSWORD.encode() in r], [])
        # 3.5/3.6 the returned password works for the stored record
        self.write_device(password=out["password"], cert=out["cert_sha256"])
        rc, board = self.run_cli("board", DEVICE_UUID)
        self.assertEqual(rc, 0, board)
        self.assertEqual(self.client(out["password"])
                         .call("hostapd.phy0-ap0", "get_status")["channel"],
                         36)
        with self.assertRaises(errors.OpenWrtError) as ctx:
            self.client(out["password"]).call("file", "exec", {
                "command": "/bin/sh", "params": ["-c", "id"]})
        self.assertEqual(ctx.exception.code, errors.ACL_DENIED)

        log = self.log()
        self.assertIn("device=Living room action=setup", log)
        self.assertIn("hostkey=%s" % self.hostkey(), log)
        self.assertIn("result=ok", log)
        self.assertNotIn(out["password"], log)
        self.assertNotIn("$6$", log)

    def test_root_password_never_in_argv_or_environment(self):
        self.assertEqual(self.run_setup()[0], 0)
        self.assertTrue(self.sshd.calls)
        for call in self.sshd.calls:
            if call["op"] == "askpass":
                continue
            for arg in call.get("argv", []):
                self.assertNotIn(ROOT_PASSWORD, arg)
            for value in call.get("env", {}).values():
                self.assertNotIn(ROOT_PASSWORD, value)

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
        # e.g. left by the manual script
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

    def test_other_ssh_port_and_rsa_key(self):
        self.sshd.ssh_port = 2222
        rc, out = self.run_setup(None, self.hostkey("ssh-rsa"), None, "2222")
        self.assertEqual(rc, 0, out)
        (session,) = self.ssh_sessions()
        self.assertIn(["-p", "2222"], session["flags"])
        self.assertEqual(session["options"]["HostKeyAlgorithms"],
                         "rsa-sha2-512,rsa-sha2-256")
        rc, out = self.run_setup(None, None, None, "70000")
        self.assertError("INVALID", rc, out)

    # -- refusals: nothing reaches ssh -----------------------------------

    def test_host_key_mismatch_sends_no_password(self):
        other = ssh.fingerprint(base64.b64decode(
            fake_ssh.make_key("ssh-ed25519")[1]))
        rc, out = self.run_setup(hostkey=other)
        self.assertError("HOSTKEY_CHANGED", rc, out)
        self.assertNoRootPasswordSent()
        self.assertEqual(self.ap.login_sections(), [])
        self.assertIn("result=error:HOSTKEY_CHANGED", self.log())

    def test_host_key_swapped_after_the_scan(self):
        # The scan matches, then ssh meets another key: ssh itself refuses
        # before authentication (StrictHostKeyChecking, one known key).
        real = self.sshd.host_keys
        original = self.sshd._keyscan

        def swap(req):
            resp = original(req)
            self.sshd.host_keys = [fake_ssh.make_key("ssh-ed25519")]
            return resp
        self.sshd._keyscan = swap
        rc, out = self.run_setup(hostkey=ssh.fingerprint(base64.b64decode(
            dict(real)["ssh-ed25519"])))
        self.assertError("HOSTKEY_CHANGED", rc, out)
        self.assertNoRootPasswordSent()
        self.assertEqual(len([c for c in self.sshd.calls
                              if c["op"] == "hostkey"]), 1)

    def test_setup_refuses_without_fingerprints(self):
        for cert in ("", "none", "abc"):
            rc, out = self.run_setup(cert=cert)
            self.assertError("INVALID", rc, out)
        for hostkey in ("", "none", "SHA256:short", "MD5:" + "a" * 43):
            rc, out = self.run_setup(hostkey=hostkey)
            self.assertError("INVALID", rc, out)
        self.assertEqual(self.sshd.calls, [])
        self.assertEqual(self.ap.requests, [])

    def test_setup_refuses_mismatched_certificate(self):
        rc, out = self.run_setup(cert=self.certs.b_sha)
        self.assertError("CERT_CHANGED", rc, out)
        self.assertNoRootPasswordSent()
        self.assertEqual(self.ap.requests, [])
        self.assertEqual(self.ap.login_sections(), [])
        self.assertIn("result=error:CERT_CHANGED", self.log())

    def test_wrong_root_password(self):
        rc, out = self.run_setup(pwfile=self.password_file("not-it"))
        self.assertError("AUTH_FAILED", rc, out)
        self.assertNotIn("not-it", out["message"])
        self.assertNotIn("not-it", self.log())
        self.assertEqual(self.sshd.askpass_runs, 1)
        self.assertEqual(self.sshd.scripts, [])
        self.assertEqual(self.ap.login_sections(), [])
        self.assertNotIn(ACL_PATH, self.ap.files)

    def test_script_failure(self):
        self.sshd.script_failure = (1, "uci: Invalid argument "
                                       "$6$salt$hashvalue\n")
        rc, out = self.run_setup()
        self.assertError("UBUS_ERROR", rc, out)
        self.assertIn("exit 1", out["message"])
        self.assertNotIn("$6$", out["message"])

    def test_unreachable_ssh(self):
        self.sshd.ssh_port = 2222      # nothing answers on 22
        rc, out = self.run_setup()
        self.assertError("UNREACHABLE", rc, out)
        self.assertNoRootPasswordSent()

    # -- the root password file ---------------------------------------

    def test_password_file_deleted_before_connecting(self):
        pwfile = self.password_file()
        seen = []
        self.ap.on_login = lambda user: seen.append(os.path.exists(pwfile))
        self.assertEqual(self.run_setup(pwfile=pwfile)[0], 0)
        self.assertEqual(seen and set(seen), {False})

    def test_password_file_outside_rundir_refused(self):
        outside = self.password_file(directory=self.dir)
        rc, out = self.run_cli("setup", DEVICE_UUID, outside,
                               self.certs.a_sha, self.hostkey())
        self.assertError("INVALID", rc, out)
        self.assertTrue(os.path.exists(outside), "must not touch it")
        sneaky = os.path.join(self.rundir, "..", os.path.basename(outside))
        rc, out = self.run_cli("setup", DEVICE_UUID, sneaky,
                               self.certs.a_sha, self.hostkey())
        self.assertError("INVALID", rc, out)
        self.assertTrue(os.path.exists(outside))
        rc, out = self.run_cli("setup", DEVICE_UUID, "relative-file",
                               self.certs.a_sha, self.hostkey())
        self.assertError("INVALID", rc, out)
        self.assertEqual(self.ap.requests, [])
        self.assertEqual(self.sshd.calls, [])

    @unittest.skipUnless(os.name == "posix", "POSIX modes and symlinks")
    def test_password_file_mode_and_symlink_refused(self):
        pwfile = self.password_file()
        os.chmod(pwfile, 0o644)
        rc, out = self.run_cli("setup", DEVICE_UUID, pwfile, self.certs.a_sha,
                               self.hostkey())
        self.assertError("INVALID", rc, out)
        self.assertFalse(os.path.exists(pwfile), "deleted even if refused")
        target = self.password_file(directory=self.dir)
        link = os.path.join(self.rundir, "link")
        os.symlink(target, link)
        rc, out = self.run_cli("setup", DEVICE_UUID, link, self.certs.a_sha,
                               self.hostkey())
        self.assertError("INVALID", rc, out)
        self.assertTrue(os.path.exists(target))
        self.assertEqual(self.ap.requests, [])

    def test_password_file_deleted_on_failure(self):
        rc, out = self.run_setup(cert="")
        self.assertError("INVALID", rc, out)
        pwfile = self.password_file()
        rc, out = self.run_cli("setup", "99999999-9999-4999-8999-999999999999",
                               pwfile, self.certs.a_sha, self.hostkey())
        self.assertError("INVALID", rc, out)
        self.assertFalse(os.path.exists(pwfile))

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

    def test_hostkey_fingerprint_matches_ssh_keygen(self):
        keygen = shutil.which("ssh-keygen")
        if keygen is None:
            self.skipTest("ssh-keygen not installed")
        tmp = tempfile.mkdtemp(prefix="openwrt-keys-")
        self.addCleanup(shutil.rmtree, tmp, True)
        for ktype in ("ed25519", "ecdsa", "rsa"):
            key = os.path.join(tmp, ktype)
            subprocess.run([keygen, "-q", "-t", ktype, "-N", "", "-f", key],
                           check=True, capture_output=True)
            with open(key + ".pub", encoding="ascii") as fh:
                pub = fh.read()
            want = subprocess.run([keygen, "-l", "-E", "sha256", "-f",
                                   key + ".pub"], check=True,
                                  capture_output=True,
                                  text=True).stdout.split()[1]
            (parsed,) = ssh.parse_keys("host " + pub)
            self.assertEqual(parsed["sha256"], want)

    def test_parse_keys_skips_bad_lines(self):
        ktype, b64 = fake_ssh.make_key("ssh-ed25519")
        _, rsa = fake_ssh.make_key("ssh-rsa")
        text = "\n".join([
            "# host:22 SSH-2.0-dropbear",
            "host ssh-ed25519 " + b64,
            "host ssh-ed25519 " + b64,          # duplicate
            "host ssh-ed25519 " + rsa,          # blob of another type
            "host ssh-dss " + b64,              # unsupported type
            "host ssh-rsa not-base64!",
            "garbage"])
        keys = ssh.parse_keys(text)
        self.assertEqual([(k["type"], k["key"]) for k in keys],
                         [(ktype, b64)])

    def test_build_script(self):
        digest = setup.hash_password("abc")
        acl = setup.load_acl()
        script = setup.build_script(acl, digest)
        self.assertIn("HASH='%s'\n" % digest, script)
        self.assertIn("<<'OPNSENSE_ACL_EOF'\n" + acl + "OPNSENSE_ACL_EOF\n",
                      script)
        self.assertNotIn("@", script.replace(acl, ""))
        self.assertTrue(script.endswith(
            'echo "OPENWRT-SETUP-OK login=$LOGIN sysupgrade=$SYSUPGRADE"\n'))
        for bad in ("", "$1$abc$def", digest + "'; reboot; '"):
            with self.assertRaises(errors.OpenWrtError):
                setup.build_script(acl, bad)
        with self.assertRaises(errors.OpenWrtError):
            setup.build_script("x\nOPNSENSE_ACL_EOF\n", digest)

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
