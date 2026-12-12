"""openwrt.py run as a subprocess with a fixture config.xml."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import support
from support import DEVICE_UUID, PASSWORD
import fake_ap

DISABLED_UUID = "0a0b0c0d-1111-4222-8333-444455556666"


class CliTestCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.certs = support.Certs()
        cls.outputs = []    # (stdout, stderr) of every run, for leak checks
        cls.tokens = set()

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()
        # Secrets must never appear in anything the CLI printed.
        for out, err in cls.outputs:
            for text in (out, err):
                assert PASSWORD not in text, "password leaked"
                for token in cls.tokens:
                    assert token not in text, "session token leaked"

    def setUp(self):
        self.ap = fake_ap.FakeAP(self.certs.a_crt, self.certs.a_key).start()
        self.addCleanup(self._stop_ap)
        self.dir = tempfile.mkdtemp(prefix="openwrt-cli-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.config = os.path.join(self.dir, "config.xml")
        self.rundir = os.path.join(self.dir, "run")
        self.write_device()

    def _stop_ap(self):
        self.tokens.update(self.ap.issued)
        self.ap.stop()

    def write_device(self, password=PASSWORD, port=None, cert=None):
        support.write_config(self.config, [
            {"uuid": DEVICE_UUID, "enabled": "1", "name": "Living room",
             "host": "127.0.0.1", "port": port or self.ap.port,
             "username": "opnsense", "password": password,
             "cert_sha256": cert or self.certs.a_sha},
            {"uuid": DISABLED_UUID, "enabled": "0", "name": "Spare",
             "host": "127.0.0.1", "port": self.ap.port,
             "username": "opnsense", "password": password,
             "cert_sha256": self.certs.a_sha},
        ])

    def run_cli(self, *args):
        env = dict(os.environ, OPENWRT_CONFIG=self.config,
                   OPENWRT_RUNDIR=self.rundir, PYTHONIOENCODING="utf-8")
        proc = subprocess.run([sys.executable, support.OPENWRT_PY] + list(args),
                              capture_output=True, text=True, env=env,
                              timeout=60)
        self.outputs.append((proc.stdout, proc.stderr))
        self.assertEqual(proc.stderr, "", "stderr must stay empty")
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1, "exactly one JSON document")
        return proc.returncode, json.loads(lines[0])

    def assertError(self, code, *args):
        rc, out = self.run_cli(*args)
        self.assertNotEqual(rc, 0)
        self.assertEqual(out["error"], code, out)
        self.assertIsInstance(out["message"], str)
        return out

    def test_version(self):
        self.assertEqual(self.run_cli("version"), (0, {"version": "0.1.0"}))

    def test_board(self):
        rc, out = self.run_cli("board", DEVICE_UUID)
        self.assertEqual(rc, 0)
        self.assertEqual(out["model"], "GL.iNet GL-MT6000")
        self.assertEqual(out["release"]["distribution"], "OpenWrt")
        # Second run reuses the cached session.
        self.assertEqual(self.run_cli("board", DEVICE_UUID)[0], 0)
        self.assertEqual(self.ap.logins, 1)

    def test_board_after_session_expiry(self):
        self.run_cli("board", DEVICE_UUID)
        self.ap.expire_sessions()
        self.assertEqual(self.run_cli("board", DEVICE_UUID)[0], 0)
        self.assertEqual(self.ap.logins, 2)

    def test_cert_changed(self):
        self.ap.set_cert(self.certs.b_crt, self.certs.b_key)
        self.assertError("CERT_CHANGED", "board", DEVICE_UUID)

    def test_auth_failed(self):
        self.write_device(password="not-the-password")
        out = self.assertError("AUTH_FAILED", "board", DEVICE_UUID)
        self.assertNotIn("not-the-password", out["message"])

    def test_unreachable(self):
        self.write_device(port=support.closed_port())
        self.assertError("UNREACHABLE", "board", DEVICE_UUID)

    def test_unknown_and_disabled_device(self):
        self.assertError("INVALID", "board",
                         "99999999-9999-4999-8999-999999999999")
        self.assertError("INVALID", "board", DISABLED_UUID)

    def test_missing_pin(self):
        support.write_config(self.config, [
            {"uuid": DEVICE_UUID, "host": "127.0.0.1",
             "port": self.ap.port, "password": PASSWORD}])
        self.assertError("INVALID", "board", DEVICE_UUID)
        self.assertEqual(self.ap.requests, [])

    def test_usage_errors_are_json(self):
        self.assertError("INVALID")
        self.assertError("INVALID", "nosuch")
        self.assertError("INVALID", "board")
        self.assertError("INVALID", "--help")

    def test_probe_cert(self):
        rc, out = self.run_cli("probe-cert", "127.0.0.1", str(self.ap.port))
        self.assertEqual(rc, 0)
        self.assertEqual(out["sha256"], self.certs.a_sha)
        self.assertEqual(sorted(out), ["not_after", "sha256", "subject"])


if __name__ == "__main__":
    unittest.main()
