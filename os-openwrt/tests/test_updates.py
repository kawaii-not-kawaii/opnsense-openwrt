"""Update checks (SPEC section 9): pure functions, HTTP layer, AP flow.

No network: HTTP goes through a fake urllib3-like object or the on-disk
cache; the AP is the local fake.
"""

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

from lib import config, updates  # noqa: E402  (path set up by support)
from lib.errors import UNREACHABLE  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures")
OTHER_UUID = "0a0b0c0d-1111-4222-8333-444455556677"

VERSIONS_URL = updates.VERSIONS_URL
PROFILES_URL = updates.BASE_URL + \
    "/releases/25.12.0/targets/mediatek/filogic/profiles.json"
BASE_FEED = updates.BASE_URL + \
    "/releases/25.12.0/packages/aarch64_cortex-a53/base/index.json"
TARGET_FEED = updates.BASE_URL + \
    "/releases/25.12.0/targets/mediatek/filogic/packages/index.json"


def fixture(name):
    with open(os.path.join(FIXTURES, name), "r", encoding="utf-8") as fh:
        return json.load(fh)


def fixture_text(name):
    with open(os.path.join(FIXTURES, name), "r", encoding="utf-8") as fh:
        return fh.read()


MANIFEST_URL = updates.BASE_URL + "/releases/25.12.0/targets/mediatek/" \
    "filogic/openwrt-25.12.0-mediatek-filogic.manifest"

ALL_URLS = {VERSIONS_URL: "versions.json", PROFILES_URL: "profiles.json",
            MANIFEST_URL: "target.manifest",
            BASE_FEED: "index_base.json", TARGET_FEED: "index_target.json"}


class FakeResponse:
    def __init__(self, status, data):
        self.status = status
        self.data = data


class FakeHttp:
    """Stands in for a urllib3 PoolManager; counts requests per URL."""

    def __init__(self, urls=None):
        self.bodies = {url: (200, fixture_text(name).encode())
                       for url, name in (urls or ALL_URLS).items()}
        self.calls = []

    def request(self, method, url, **kwargs):
        assert method == "GET"
        self.calls.append(url)
        status, body = self.bodies.get(url, (404, b"not found"))
        return FakeResponse(status, body)


class ReleaseTests(unittest.TestCase):
    versions = fixture("versions.json")

    def check(self, installed):
        return updates.compare_release(installed, self.versions)

    def test_update_in_same_series(self):
        r = self.check("25.12.0")
        self.assertEqual((r["status"], r["latest"], r["new_series"]),
                         ("update", "25.12.6", False))

    def test_update_and_newer_series(self):
        r = self.check("24.10.3")
        self.assertEqual((r["status"], r["latest"], r["latest_stable"],
                          r["new_series"]),
                         ("update", "24.10.8", "25.12.6", True))

    def test_new_series_only(self):
        r = self.check("24.10.8")
        self.assertEqual((r["status"], r["latest_stable"]),
                         ("new-series", "25.12.6"))
        self.assertEqual(self.check("23.05.5")["status"], "new-series")

    def test_current(self):
        r = self.check("25.12.6")
        self.assertEqual((r["status"], r["latest"], r["new_series"]),
                         ("current", "25.12.6", False))

    def test_newer_than_stable_is_current(self):
        self.assertEqual(self.check("26.1.0")["status"], "current")

    def test_release_candidates(self):
        self.assertEqual(self.check("25.12.0-rc2")["status"], "update")
        self.assertEqual(self.check("25.12.6-rc1")["status"], "update")
        self.assertEqual(self.check("25.12.6-rc1")["latest"], "25.12.6")
        self.assertEqual(self.check("24.10.0-rc7")["latest"], "24.10.8")
        self.assertEqual(self.check("26.1.0-rc1")["status"], "current")

    def test_version_order(self):
        order = ["25.12.0-rc1", "25.12.0-rc2", "25.12.0-rc10", "25.12.0",
                 "25.12.1", "25.12.10", "26.1.0"]
        keys = [updates.version_key(updates.parse_version(v)) for v in order]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(set(keys)), len(keys))

    def test_unknown(self):
        for text in ("SNAPSHOT", "", None, "r12345-abcdef", "25.12"):
            self.assertEqual(self.check(text)["status"], "unknown", text)
        self.assertEqual(updates.compare_release("25.12.0", None)["status"],
                         "unknown")
        self.assertEqual(updates.compare_release("25.12.0", {})["status"],
                         "unknown")


STOCK_WORLD = {
    "apk-mbedtls": "3.0.5-r3", "base-files": "1718~981c978eff",
    "busybox": "1.37.0-r1", "uci": "2025.1-r1", "kmod-mt7915e": "6.12.58-r1",
    "luci": "26.1-r1", "luci-base": "26.1-r1", "uhttpd": "2025.2-r3",
    "libgcc": "14.3.0-r5", "libubox": "2026.06.19~7dd12784-r1",
    "jansson": "2.14.1-r1", "libjson-c": "0.18-r1",
    "libmbedtls": "3.6.4-r1", "libustream-mbedtls": "2025.10.03~a5c4f9c1-r1",
}


class ImageTests(unittest.TestCase):
    profiles = fixture("profiles.json")
    manifest = updates.parse_manifest(fixture_text("target.manifest"))
    board = "glinet,gl-mt6000"

    def kind(self, installed, board=None):
        return updates.image_kind(self.profiles, self.manifest,
                                  board or self.board, installed)

    def test_parse_manifest(self):
        self.assertEqual(self.manifest["libubox20260213"],
                         "2026.06.19~7dd12784-r1")
        self.assertEqual(updates.parse_manifest("junk\n\n a - 1 \n"),
                         {"a": "1"})

    def test_stock_set_applies_device_packages(self):
        _, prof = updates.find_profile(self.profiles, self.board)
        stock = updates.stock_set(self.manifest, prof)
        self.assertIn("uhttpd", stock)          # device_packages
        self.assertNotIn("dropbear", stock)     # "-dropbear"
        self.assertIn("libubox20260213", stock)

    def test_stock_world_is_standard(self):
        # The world of a stock image holds busybox, kmod-*, luci-* and
        # libraries without their ABI suffix; none of that is "extra".
        r = self.kind(STOCK_WORLD)
        self.assertEqual((r["status"], r["extra"], r["profile"]),
                         ("standard", [], "glinet_gl-mt6000"))

    def test_fewer_packages_is_still_standard(self):
        self.assertEqual(self.kind({"busybox": "1"})["status"], "standard")

    def test_custom_lists_exactly_the_additions(self):
        r = self.kind(dict(STOCK_WORLD, tcpdump="4.99-r1",
                           **{"luci-app-sqm": "1-r1"}))
        self.assertEqual((r["status"], r["extra"]),
                         ("custom", ["luci-app-sqm", "tcpdump"]))

    def test_removed_package_counts_as_extra(self):
        r = self.kind(dict(STOCK_WORLD, dropbear="1"))
        self.assertEqual(r["extra"], ["dropbear"])

    def test_abi_suffix_needs_digits_only(self):
        self.assertTrue(updates.is_stock("jansson", {"jansson4"}))
        self.assertFalse(updates.is_stock("jans", {"jansson4"}))
        self.assertFalse(updates.is_stock("libubox", {"libubox-lua"}))

    def test_profile_by_supported_devices_and_id_fallback(self):
        self.assertEqual(updates.find_profile(
            self.profiles, "tplink,archer-ax23-v1")[0],
            "tplink_archer-ax23-v1")
        self.assertEqual(updates.find_profile(
            self.profiles, "vendor,by-id-only")[0], "vendor_by-id-only")

    def test_unknown_board_or_manifest(self):
        r = self.kind({"a": "1"}, "nobody,nothing")
        self.assertEqual((r["status"], r["extra"]), ("unknown", []))
        self.assertEqual(updates.image_kind({}, self.manifest, "x,y",
                                            {})["status"], "unknown")
        self.assertEqual(updates.image_kind(self.profiles, {}, self.board,
                                            {})["status"], "unknown")


class PackageTests(unittest.TestCase):

    def test_feed_urls(self):
        text = ("# comment\n\n"
                "https://d.example/a/base/packages.adb\n"
                "  https://d.example/b/packages/packages.adb  \n"
                "https://d.example/a/base/packages.adb\n"
                "src/gz opkg https://d.example/c/Packages.gz\n"
                "ftp://d.example/x/packages.adb\n")
        self.assertEqual(updates.feed_index_urls(text), [
            "https://d.example/a/base/index.json",
            "https://d.example/b/packages/index.json"])
        self.assertEqual(updates.feed_index_urls(None), [])

    def test_updates_only_differing_known_packages(self):
        feeds = [fixture("index_base.json"), fixture("index_target.json")]
        installed = {"base-files": "1-r1", "busybox": "1.37.0-r1",
                     "uhttpd": "2025.2-r2", "local-only": "1"}
        self.assertEqual(updates.package_updates(installed, feeds), [
            {"name": "base-files", "installed": "1-r1",
             "available": "1-r2"},
            {"name": "uhttpd", "installed": "2025.2-r2",
             "available": "2025.2-r3"}])

    def test_suffixed_feed_names(self):
        feeds = [{"packages": {"libubox20260213": "2-r1", "jansson": "3-r1"}}]
        self.assertEqual(
            updates.package_updates({"libubox": "1-r1", "jansson": "3-r1"},
                                    feeds),
            [{"name": "libubox", "installed": "1-r1", "available": "2-r1"}])

    def test_no_feeds_no_updates(self):
        self.assertEqual(updates.package_updates({"a": "1"}, []), [])
        self.assertEqual(updates.package_updates({"a": "1"}, [None, {}]), [])


class FetcherTests(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="openwrt-fetch-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.now = 1000000.0

    def fetcher(self, http):
        return updates.Fetcher(os.path.join(self.dir, "cache"), http,
                               clock=lambda: self.now)

    def test_cache_hit_within_hour(self):
        http = FakeHttp()
        f = self.fetcher(http)
        self.assertEqual(f.get_json(VERSIONS_URL)["stable_version"],
                         "25.12.6")
        self.now += 3599
        # A second fetcher (a later process) uses the same cache.
        self.fetcher(http).get_json(VERSIONS_URL)
        self.assertEqual(http.calls, [VERSIONS_URL])

    def test_cache_expires(self):
        http = FakeHttp()
        f = self.fetcher(http)
        f.get_json(VERSIONS_URL)
        self.now += 3601
        f.get_json(VERSIONS_URL)
        self.assertEqual(len(http.calls), 2)

    def test_purge(self):
        f = self.fetcher(FakeHttp())
        f.get_json(VERSIONS_URL)
        f.cache_put("https://x/y", "{}")
        path = f._path(VERSIONS_URL)
        os.utime(path, (self.now - 7200, self.now - 7200))
        os.utime(f._path("https://x/y"), (self.now, self.now))
        f.purge()
        self.assertFalse(os.path.exists(path))
        self.assertTrue(os.path.exists(f._path("https://x/y")))

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_cache_modes(self):
        f = self.fetcher(FakeHttp())
        f.get_json(VERSIONS_URL)
        self.assertEqual(os.stat(f._path(VERSIONS_URL)).st_mode & 0o777,
                         0o600)

    def test_http_error_and_bad_json(self):
        http = FakeHttp({})
        http.bodies["https://x/bad"] = (200, b"<html>")
        f = self.fetcher(http)
        with self.assertRaises(updates.FetchError) as ctx:
            f.get_json("https://x/missing")
        self.assertEqual((ctx.exception.code, ctx.exception.status),
                         (UNREACHABLE, 404))
        with self.assertRaises(updates.FetchError):
            f.get_json("https://x/bad")
        # Failures are not cached.
        self.assertFalse(os.path.exists(f._path("https://x/missing")))

    def test_proxy_environment(self):
        old = {k: os.environ.get(k) for k in
               ("HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy")}
        self.addCleanup(lambda: [os.environ.__setitem__(k, v) if v
                                 else os.environ.pop(k, None)
                                 for k, v in old.items()])
        for k in old:
            os.environ.pop(k, None)
        self.assertIsNone(updates._proxy_for(VERSIONS_URL))
        os.environ["HTTPS_PROXY"] = "http://proxy.lan:3128"
        self.assertEqual(updates._proxy_for(VERSIONS_URL),
                         "http://proxy.lan:3128")
        os.environ["NO_PROXY"] = "downloads.openwrt.org"
        self.assertIsNone(updates._proxy_for(VERSIONS_URL))


class DeviceFlowTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.certs = support.Certs()

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()

    def setUp(self):
        self.ap = fake_ap.FakeAP(self.certs.a_crt, self.certs.a_key).start()
        self.addCleanup(self.ap.stop)
        self.dir = tempfile.mkdtemp(prefix="openwrt-upd-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.run = os.path.join(self.dir, "run")
        os.makedirs(self.run)
        self.path = os.path.join(self.dir, "db", "updates.json")
        self.ap.packages = dict(STOCK_WORLD, **{
            "base-files": "1-r1", "dropbear": "2025.89-r1",
            "tcpdump": "4.99-r1"})
        self.http = FakeHttp()
        self.fetcher = updates.Fetcher(os.path.join(self.run, "http-cache"),
                                       self.http)

    def device(self, uuid=DEVICE_UUID, name="Living room", port=None):
        return config.Device(uuid, True, name, "127.0.0.1",
                             port or self.ap.port, "opnsense", PASSWORD,
                             self.certs.a_sha)

    def check(self, devices, replace=True):
        return updates.check_updates(devices, replace, rundir=self.run,
                                     fetcher=self.fetcher, now=1700000000,
                                     path=self.path)

    def test_full_result(self):
        doc = self.check([self.device()])
        self.assertEqual(doc["checked"], "2023-11-14T22:13:20Z")
        entry = doc["devices"][DEVICE_UUID]
        self.assertIsNone(entry["error"])
        self.assertEqual(entry["board"], {
            "model": "GL.iNet GL-MT6000", "board_name": "glinet,gl-mt6000",
            "version": "25.12.0", "target": "mediatek/filogic"})
        self.assertEqual(entry["release"]["status"], "update")
        self.assertEqual(entry["release"]["latest"], "25.12.6")
        self.assertEqual(entry["image"]["status"], "custom")
        self.assertEqual(entry["image"]["extra"], ["dropbear", "tcpdump"])
        self.assertEqual(entry["packages"]["updates"], [
            {"name": "base-files", "installed": "1-r1",
             "available": "1-r2"}])
        self.assertEqual(entry["packages"]["feeds_checked"], 2)
        self.assertEqual(entry["packages"]["feeds_failed"], [])
        with open(self.path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), doc)
        if os.name != "nt":
            self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_second_device_same_target_fetches_once(self):
        self.check([self.device(), self.device(OTHER_UUID, "Hall")])
        self.assertEqual(sorted(self.http.calls), sorted(ALL_URLS))

    def test_one_device_fails_other_succeeds(self):
        bad = self.device(OTHER_UUID, "Hall", port=support.closed_port())
        doc = self.check([bad, self.device()])
        self.assertEqual(doc["devices"][OTHER_UUID]["error"]["error"],
                         "UNREACHABLE")
        self.assertNotIn("release", doc["devices"][OTHER_UUID])
        good = doc["devices"][DEVICE_UUID]
        self.assertIsNone(good["error"])
        self.assertEqual(good["release"]["status"], "update")

    def test_single_check_merges_and_all_replaces(self):
        self.check([self.device(), self.device(OTHER_UUID, "Hall")])
        self.check([self.device()], replace=False)
        stored = updates.read_results(self.path)
        self.assertEqual(set(stored["devices"]), {DEVICE_UUID, OTHER_UUID})
        self.check([self.device()], replace=True)
        self.assertEqual(set(updates.read_results(self.path)["devices"]),
                         {DEVICE_UUID})

    def test_missing_feed(self):
        del self.http.bodies[TARGET_FEED]
        entry = self.check([self.device()])["devices"][DEVICE_UUID]
        self.assertEqual(entry["packages"]["status"], "ok")
        self.assertEqual(entry["packages"]["feeds_failed"], [TARGET_FEED])
        self.assertEqual(entry["packages"]["feeds_checked"], 1)
        self.assertEqual([p["name"] for p in entry["packages"]["updates"]],
                         ["base-files"])

    def test_no_feed_and_no_internet(self):
        self.http.bodies.clear()
        entry = self.check([self.device()])["devices"][DEVICE_UUID]
        self.assertIsNone(entry["error"])
        self.assertEqual(entry["release"]["status"], "error")
        self.assertEqual(entry["release"]["error"], "UNREACHABLE")
        self.assertEqual(entry["image"]["status"], "error")
        self.assertEqual(entry["packages"]["status"], "error")

    def test_snapshot_and_unknown_board(self):
        board = json.loads(json.dumps(fake_ap.BOARD))
        board["release"]["version"] = "SNAPSHOT"
        board["board_name"] = "nobody,nothing"
        self.ap.board = board
        entry = self.check([self.device()])["devices"][DEVICE_UUID]
        self.assertEqual(entry["release"]["status"], "unknown")
        self.assertEqual(entry["image"]["status"], "unknown")
        self.assertNotIn(PROFILES_URL, self.http.calls)

    def test_standard_image(self):
        self.ap.packages = dict(STOCK_WORLD)
        entry = self.check([self.device()])["devices"][DEVICE_UUID]
        self.assertEqual(entry["image"]["status"], "standard")


class CliTests(unittest.TestCase):
    """openwrt.py as a subprocess, HTTP answered from a seeded cache."""

    @classmethod
    def setUpClass(cls):
        cls.certs = support.Certs()

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()

    def setUp(self):
        self.ap = fake_ap.FakeAP(self.certs.a_crt, self.certs.a_key).start()
        self.addCleanup(self.ap.stop)
        self.dir = tempfile.mkdtemp(prefix="openwrt-cliupd-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.config = os.path.join(self.dir, "config.xml")
        self.rundir = os.path.join(self.dir, "run")
        self.updates = os.path.join(self.dir, "db", "updates.json")
        support.write_config(self.config, [
            {"uuid": DEVICE_UUID, "enabled": "1", "name": "Living room",
             "host": "127.0.0.1", "port": self.ap.port,
             "username": "opnsense", "password": PASSWORD,
             "cert_sha256": self.certs.a_sha},
            {"uuid": OTHER_UUID, "enabled": "0", "name": "Spare",
             "host": "127.0.0.1", "port": self.ap.port,
             "username": "opnsense", "password": PASSWORD,
             "cert_sha256": self.certs.a_sha}])
        fetcher = updates.Fetcher(os.path.join(self.rundir, "http-cache"))
        for url, name in ALL_URLS.items():
            fetcher.cache_put(url, fixture_text(name))

    def run_cli(self, *args):
        env = dict(os.environ, OPENWRT_CONFIG=self.config,
                   OPENWRT_RUNDIR=self.rundir, OPENWRT_UPDATES=self.updates,
                   PYTHONIOENCODING="utf-8")
        proc = subprocess.run([sys.executable, support.OPENWRT_PY]
                              + list(args), capture_output=True, text=True,
                              env=env, timeout=60)
        self.assertEqual(proc.stderr, "")
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1)
        return proc.returncode, json.loads(lines[0])

    def test_status_before_any_check(self):
        self.assertEqual(self.run_cli("update-status"),
                         (0, {"checked": None, "devices": {}}))

    def test_check_all_then_status(self):
        rc, out = self.run_cli("check-updates", "all")
        self.assertEqual(rc, 0, out)
        # The disabled device is skipped.
        self.assertEqual(list(out["devices"]), [DEVICE_UUID])
        entry = out["devices"][DEVICE_UUID]
        self.assertEqual(entry["release"]["status"], "update")
        self.assertEqual(entry["image"]["status"], "custom"
                         if entry["image"]["extra"] else "standard")
        self.assertEqual(self.run_cli("update-status"), (0, out))

    def test_check_one(self):
        rc, out = self.run_cli("check-updates", DEVICE_UUID)
        self.assertEqual(rc, 0, out)
        self.assertEqual(list(out["devices"]), [DEVICE_UUID])

    def test_check_one_bad_targets(self):
        for target in (OTHER_UUID, "not-a-uuid",
                       "11111111-2222-4333-8444-555555555555"):
            rc, out = self.run_cli("check-updates", target)
            self.assertEqual((rc, out["error"]), (1, "INVALID"), target)


if __name__ == "__main__":
    unittest.main()
