"""Firmware and package update checks (SPEC section 9).

The first half is pure functions over already-fetched data (easy to test).
The second half is the HTTP layer (proxy, CA bundle, 20 s timeout, one hour
on-disk cache) and the orchestration that talks to the APs.

Environment overrides (for tests):
  OPENWRT_UPDATES   path of updates.json (default /var/db/openwrt/updates.json)

Proxy: the standard HTTP_PROXY / HTTPS_PROXY / NO_PROXY variables are
honoured (urllib.request.getproxies). OPNsense has no system-wide outbound
proxy setting a plugin could read without parsing config.xml, so none is
read from there.
"""

import datetime
import hashlib
import json
import os
import re
import ssl
import time
import urllib.request
import xml.etree.ElementTree as ET

try:
    import fcntl
except ImportError:  # not FreeBSD (unit tests on another OS)
    fcntl = None

try:
    import syslog
except ImportError:
    syslog = None

import urllib3

from . import config, ubus
from .errors import INVALID, UNREACHABLE, UBUS_ERROR, OpenWrtError

BASE_URL = "https://downloads.openwrt.org"
VERSIONS_URL = BASE_URL + "/.versions.json"
DISTFEEDS_PATH = "/etc/apk/repositories.d/distfeeds.list"
DEFAULT_UPDATES = "/var/db/openwrt/updates.json"
FREEBSD_CA = "/usr/local/etc/ssl/cert.pem"

HTTP_TIMEOUT = 20.0
CACHE_TTL = 3600
MAX_BODY = 32 * 1024 * 1024

# -- release comparison --------------------------------------------------

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-rc(\d+))?$")


def parse_version(text):
    """Return (major, minor, patch, rc) with rc None for a final release.

    Returns None for snapshots and anything else unparseable.
    """
    match = _VERSION_RE.match((text or "").strip())
    if not match:
        return None
    major, minor, patch, rc = match.groups()
    return (int(major), int(minor), int(patch),
            None if rc is None else int(rc))


def version_key(parsed):
    """Sort key: 25.12.0-rc2 < 25.12.0 < 25.12.1."""
    major, minor, patch, rc = parsed
    return (major, minor, patch, 1 if rc is None else 0, rc or 0)


def compare_release(installed, versions):
    """Compare the installed release with .versions.json content.

    status: "update" (newer release in the same series), "new-series"
    (already on the newest of its series, a newer series exists), "current",
    or "unknown" (snapshot, unparseable, or no usable version list).
    "latest" is the newest release of the installed series; "latest_stable"
    the newest stable release overall; "new_series" is set when a newer
    series exists whatever the status.
    """
    result = {"status": "unknown", "installed": installed or "",
              "latest": None, "latest_stable": None}
    parsed = parse_version(installed)
    if parsed is None or not isinstance(versions, dict):
        return result

    finals = []
    candidates = list(versions.get("versions_list") or [])
    for key in ("stable_version", "oldstable_version"):
        candidates.append(versions.get(key))
    for text in candidates:
        p = parse_version(text) if isinstance(text, str) else None
        if p is not None and p[3] is None:
            finals.append(p)
    if not finals:
        return result

    stable = parse_version(versions.get("stable_version") or "")
    if stable is None:
        stable = max(finals, key=version_key)
    series = (parsed[0], parsed[1])
    same = [p for p in finals if (p[0], p[1]) == series]
    latest = max(same, key=version_key) if same else None

    def fmt(p):
        return "%d.%d.%d" % p[:3]

    result["latest_stable"] = fmt(stable)
    result["new_series"] = (stable[0], stable[1]) > series
    if latest is not None:
        result["latest"] = fmt(latest)
    if latest is not None and version_key(latest) > version_key(parsed):
        result["status"] = "update"
    elif result["new_series"]:
        result["status"] = "new-series"
    else:
        result["status"] = "current"
    return result


# -- standard image or custom build --------------------------------------

def find_profile(profiles, board_name):
    """Profile id and record for a board_name, or (None, None).

    Prefers a profile whose supported_devices lists board_name; falls back
    to the profile id board_name with "," replaced by "_".
    """
    table = (profiles or {}).get("profiles")
    if not isinstance(table, dict) or not board_name:
        return None, None
    for pid, prof in sorted(table.items()):
        devices = prof.get("supported_devices") if isinstance(prof, dict) \
            else None
        if isinstance(devices, list) and board_name in devices:
            return pid, prof
    pid = board_name.replace(",", "_")
    if isinstance(table.get(pid), dict):
        return pid, table[pid]
    return None, None


def default_set(profiles, profile):
    """default_packages + device_packages, minus "-pkg" removals."""
    names = set()
    removed = set()
    for entry in list(profiles.get("default_packages") or []) \
            + list(profile.get("device_packages") or []):
        if not isinstance(entry, str) or not entry:
            continue
        if entry.startswith("-"):
            removed.add(entry[1:])
        else:
            names.add(entry)
    return names - removed


def extra_packages(installed, defaults):
    """Installed (user-selected) packages that the image does not include."""
    return sorted(set(installed) - set(defaults))


def image_kind(profiles, board_name, installed):
    """Standard image or custom build.

    {"status": "standard"|"custom"|"unknown", "extra": [...], "profile": id}
    "unknown" when the profile is not in the target's profiles.json.
    """
    pid, profile = find_profile(profiles, board_name)
    if profile is None:
        return {"status": "unknown", "profile": None, "extra": []}
    extra = extra_packages(installed, default_set(profiles, profile))
    return {"status": "custom" if extra else "standard", "profile": pid,
            "extra": extra}


# -- package updates ------------------------------------------------------

def feed_index_urls(distfeeds):
    """index.json URLs for the feeds in a distfeeds.list (apk format).

    Comments and lines that are not packages.adb URLs are ignored.
    """
    urls = []
    for line in (distfeeds or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        url = line.split()[-1]
        if not url.startswith(("http://", "https://")) \
                or not url.endswith("/packages.adb"):
            continue
        url = url[:-len("packages.adb")] + "index.json"
        if url not in urls:
            urls.append(url)
    return urls


def package_updates(installed, feeds):
    """Packages whose installed version differs from the feed's.

    feeds is a list of feed index documents ({"packages": {name: version}});
    the first feed listing a package wins. Packages in no feed are ignored.
    Returns a sorted list of {"name", "installed", "available"}.
    """
    available = {}
    for feed in feeds:
        pkgs = feed.get("packages") if isinstance(feed, dict) else None
        if isinstance(pkgs, dict):
            for name, version in pkgs.items():
                available.setdefault(name, version)
    out = []
    for name in sorted(installed):
        version = available.get(name)
        if isinstance(version, str) and version != installed[name]:
            out.append({"name": name, "installed": installed[name],
                        "available": version})
    return out


# -- HTTP fetching --------------------------------------------------------

def _ssl_context():
    ctx = ssl.create_default_context()
    stats = ctx.cert_store_stats()
    if not stats.get("x509_ca") and os.path.exists(FREEBSD_CA):
        ctx.load_verify_locations(cafile=FREEBSD_CA)
    return ctx


def _proxy_for(url):
    """Proxy URL from the environment for url, or None."""
    host = urllib3.util.parse_url(url).host or ""
    try:
        if urllib.request.proxy_bypass(host):
            return None
    except Exception:  # noqa: BLE001  odd environments
        pass
    proxies = urllib.request.getproxies()
    return proxies.get(url.split(":", 1)[0].lower())


def make_http(url=BASE_URL):
    """urllib3 manager honouring the proxy environment, verified TLS."""
    kwargs = {"ssl_context": _ssl_context(),
              "timeout": urllib3.Timeout(connect=HTTP_TIMEOUT / 2,
                                         read=HTTP_TIMEOUT)}
    proxy = _proxy_for(url)
    if proxy:
        return urllib3.ProxyManager(proxy, **kwargs)
    return urllib3.PoolManager(**kwargs)


class FetchError(OpenWrtError):
    """HTTP failure; .status is the HTTP status or None."""

    def __init__(self, code, message, status=None):
        super().__init__(code, message)
        self.status = status


class Fetcher:
    """GET JSON documents with a one-hour on-disk cache keyed by URL."""

    def __init__(self, cache_dir, http=None, clock=time.time, ttl=CACHE_TTL):
        self.cache_dir = cache_dir
        self._http = http
        self._clock = clock
        self.ttl = ttl
        self.fetched = []       # URLs actually requested (for tests)

    def _path(self, url):
        return os.path.join(self.cache_dir,
                            hashlib.sha256(url.encode("utf-8")).hexdigest()
                            + ".json")

    def cache_get(self, url):
        try:
            with open(self._path(url), "r", encoding="utf-8") as fh:
                entry = json.load(fh)
            if entry.get("url") == url \
                    and self._clock() - float(entry["fetched"]) < self.ttl:
                return entry["body"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def cache_put(self, url, body):
        try:
            os.makedirs(self.cache_dir, mode=0o700, exist_ok=True)
            tmp = "%s.%d.tmp" % (self._path(url), os.getpid())
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, json.dumps({"url": url,
                                         "fetched": self._clock(),
                                         "body": body}).encode("utf-8"))
            finally:
                os.close(fd)
            os.replace(tmp, self._path(url))
        except OSError:
            pass  # caching is best effort

    def purge(self):
        """Delete cache files older than the TTL."""
        try:
            names = os.listdir(self.cache_dir)
        except OSError:
            return
        for name in names:
            path = os.path.join(self.cache_dir, name)
            try:
                if self._clock() - os.path.getmtime(path) > self.ttl:
                    os.unlink(path)
            except OSError:
                pass

    def get_json(self, url):
        body = self.cache_get(url)
        if body is None:
            body = self._download(url)
            self.cache_put(url, body)
        try:
            return json.loads(body)
        except ValueError:
            raise FetchError(UBUS_ERROR, "%s is not valid JSON" % url) \
                from None

    def _download(self, url):
        if self._http is None:
            self._http = make_http(url)
        self.fetched.append(url)
        try:
            resp = self._http.request(
                "GET", url, timeout=urllib3.Timeout(connect=HTTP_TIMEOUT / 2,
                                                    read=HTTP_TIMEOUT),
                retries=urllib3.Retry(total=1, redirect=3),
                preload_content=True)
        except (urllib3.exceptions.HTTPError, OSError) as exc:
            raise FetchError(UNREACHABLE, "cannot fetch %s (%s)"
                             % (url, type(exc).__name__)) from None
        if resp.status != 200:
            raise FetchError(UNREACHABLE, "%s answered HTTP %d"
                             % (url, resp.status), resp.status)
        if len(resp.data) > MAX_BODY:
            raise FetchError(UBUS_ERROR, "%s is too large" % url)
        try:
            return resp.data.decode("utf-8")
        except UnicodeDecodeError:
            raise FetchError(UBUS_ERROR, "%s is not text" % url) from None


# -- one device ------------------------------------------------------------

def _iso(now):
    return datetime.datetime.fromtimestamp(
        now, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _err(exc):
    return {"status": "error", "error": exc.code, "message": exc.message}


def evaluate(board, installed, distfeeds, fetcher):
    """Compute the three results for one AP from its data.

    Internet failures are reported per section, never raised.
    """
    release = board.get("release") or {}
    version = release.get("version", "")
    target = release.get("target", "")
    board_name = board.get("board_name", "")
    out = {"board": {"model": board.get("model", ""),
                     "board_name": board_name,
                     "version": version, "target": target}}

    try:
        out["release"] = compare_release(
            version, fetcher.get_json(VERSIONS_URL))
    except OpenWrtError as exc:
        out["release"] = dict(_err(exc), installed=version)

    if parse_version(version) is None or not target:
        out["image"] = {"status": "unknown", "profile": None, "extra": []}
    else:
        url = "%s/releases/%s/targets/%s/profiles.json" % (
            BASE_URL, version, target)
        try:
            out["image"] = image_kind(fetcher.get_json(url), board_name,
                                      installed)
        except OpenWrtError as exc:
            out["image"] = dict(_err(exc), profile=None, extra=[])

    feeds, failed = [], []
    for url in feed_index_urls(distfeeds):
        try:
            feeds.append(fetcher.get_json(url))
        except OpenWrtError:
            failed.append(url)
    if feeds or not failed:
        out["packages"] = {"status": "ok",
                           "updates": package_updates(installed, feeds),
                           "feeds_checked": len(feeds),
                           "feeds_failed": failed}
    else:
        out["packages"] = {"status": "error", "error": UNREACHABLE,
                           "message": "no package feed could be fetched",
                           "updates": [], "feeds_checked": 0,
                           "feeds_failed": failed}
    return out


def gather(device, rundir):
    """Read board, installed packages and feed list from an AP."""
    with ubus.client_for(device, rundir) as client:
        board = client.call("system", "board")
        pkgs = client.call("rpc-sys", "packagelist", {"all": False})
        feeds = client.call("file", "read", {"path": DISTFEEDS_PATH})
    installed = pkgs.get("packages") if isinstance(pkgs, dict) else None
    if not isinstance(installed, dict) or not isinstance(board, dict):
        raise OpenWrtError(UBUS_ERROR, "%s sent unexpected update data"
                           % device.host)
    text = feeds.get("data", "") if isinstance(feeds, dict) else ""
    return board, installed, text if isinstance(text, str) else ""


def check_device(device, rundir, fetcher, now=None):
    """Result record for one device; AP failures are recorded, not raised."""
    now = time.time() if now is None else now
    entry = {"name": device.name, "checked": _iso(now), "error": None}
    try:
        board, installed, distfeeds = gather(device, rundir)
    except OpenWrtError as exc:
        entry["error"] = exc.as_dict()
        log_check(device.name, exc.code)
        return entry
    entry.update(evaluate(board, installed, distfeeds, fetcher))
    log_check(device.name, None)
    return entry


def log_check(name, code):
    """SPEC section 10 line; no-op where syslog does not exist."""
    if syslog is None:
        return
    try:
        syslog.openlog("openwrt", 0, syslog.LOG_LOCAL4)
        syslog.syslog(syslog.LOG_INFO, "device=%s action=update-check "
                      "result=%s" % (name, "ok" if code is None
                                     else "error:" + code))
    except Exception:  # noqa: BLE001  logging must not break the check
        pass


# -- updates.json ------------------------------------------------------------

def updates_path():
    return os.environ.get("OPENWRT_UPDATES") or DEFAULT_UPDATES


def read_results(path=None):
    try:
        with open(path or updates_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {"checked": None, "devices": {}}
    if not isinstance(data, dict) or not isinstance(data.get("devices"),
                                                    dict):
        return {"checked": None, "devices": {}}
    return data


def write_results(data, path=None):
    """Atomic write, mode 0600."""
    path = path or updates_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(data, indent=1, sort_keys=True)
                 .encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class _Lock:
    """flock around read-modify-write of updates.json."""

    def __init__(self, path):
        self.path = path + ".lock"
        self.fd = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        self.fd = os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600)
        if fcntl is not None:
            fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        os.close(self.fd)


def check_updates(devices, replace, rundir=None, fetcher=None, now=None,
                  path=None):
    """Check devices (config.Device list), store and return the results.

    replace=True (the "all" run) rewrites the device table; otherwise the
    checked devices are merged into the stored results. The returned
    document holds only the devices checked in this run.
    """
    path = path or updates_path()
    rundir = rundir or config.ensure_rundir()
    now = time.time() if now is None else now
    if fetcher is None:
        fetcher = Fetcher(os.path.join(rundir, "http-cache"))
    fetcher.purge()
    results = {}
    for device in devices:
        results[device.uuid] = check_device(device, rundir, fetcher, now)
    doc = {"checked": _iso(now), "devices": results}
    with _Lock(path):
        stored = doc if replace else read_results(path)
        if not replace:
            stored["devices"].update(results)
            stored["checked"] = doc["checked"]
        write_results(stored, path)
    return doc


def enabled_devices(path=None):
    """All enabled device records, in config order; bad records skipped."""
    path = path or config.config_path()
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise OpenWrtError(INVALID, "cannot read configuration: %s"
                           % type(exc).__name__)
    devices = []
    for node in root.iterfind(config.DEVICES_PATH):
        try:
            device = config.load_device(node.get("uuid", ""), path)
        except OpenWrtError:
            continue
        if device.enabled:
            devices.append(device)
    return devices
