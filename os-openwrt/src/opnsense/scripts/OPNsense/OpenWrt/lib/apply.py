"""Apply settings with rpcd's rollback timer (SPEC section 6).

rpcd semantics this follows (openwrt/rpcd uci.c):

- Staged changes belong to the session: every uci call sets the cursor's
  delta directory to /var/run/rpcd/uci-<session> (rpc_uci_set_savedir), so
  `uci get` on a session shows its own staged changes and a fresh session
  sees the committed values. Destroying a session purges its delta
  directory (rpc_uci_purge_savedir_cb).
- `uci apply {rollback: true, timeout}` (rpc_uci_apply) copies the current
  /etc/config files and the session's deltas into snapshot directories,
  commits the session's deltas and fires a config.change event per config
  (rpc_uci_apply_config: services reload), then arms a timer of `timeout`
  seconds (default RPC_APPLY_TIMEOUT 60). It answers NO_DATA when the
  session has nothing staged and PERMISSION_DENIED when a rollback-apply
  is already pending. Without `rollback` it commits and reloads with no
  timer, and does nothing at all while another apply is pending.
- `uci confirm` (rpc_uci_confirm) cancels the timer: NO_DATA when nothing
  is pending (also after the timer fired), PERMISSION_DENIED when the
  pending apply belongs to another session.
- When the timer fires (rpc_uci_apply_timeout -> rpc_uci_do_rollback) the
  snapshot files are copied back to /etc/config and reloaded; if the
  applying session still exists its deltas are restored into its delta
  directory, so that session would show the new values as staged again.
  The final read therefore uses a new session.
- `uci revert` and `uci commit` answer PERMISSION_DENIED while any
  rollback-apply is pending (rpc_uci_revert_commit), the same status as a
  missing uci write ACL; a `uci confirm` from our session tells them apart
  (NO_DATA: nothing pending, so it is the ACL).
"""

import json
import os
import re
import stat
import time

from . import changelog
from .errors import (ACL_DENIED, BUSY, INVALID, ROLLED_BACK, UBUS_ERROR,
                     UNREACHABLE, OpenWrtError)
from .ubus import UbusClient

try:
    import fcntl
except ImportError:  # not on POSIX (test runs on Windows)
    fcntl = None
    import msvcrt

STATUS_NOT_FOUND = 4
STATUS_NO_DATA = 5
STATUS_PERMISSION_DENIED = 6

APPLY_TIMEOUT = 60      # rpcd rolls back after this many seconds
VERIFY_WINDOW = 45      # stop polling the AP after this many seconds
POLL_INTERVAL = 2
SETTLE = 15             # after the rollback time, before the final read

MASK = "********"
MAX_CHANGES_FILE = 65536

_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
_SECTION_RE = re.compile(r"^(?:[A-Za-z0-9_]+|@[A-Za-z0-9_-]+\[-?[0-9]+\])$")
# Wi-Fi keys and other secrets: logged as "changed", returned masked.
_SECRET_RE = re.compile(r"(?:^|_)(?:key[0-9]?|password|passwd|secret|psk)$")


def is_secret(option):
    return bool(_SECRET_RE.search(option))


# -- per-device lock ------------------------------------------------------

class DeviceLock:
    """Non-blocking exclusive lock file <rundir>/<uuid>.lock."""

    def __init__(self, rundir, uuid):
        self.path = os.path.join(rundir, "%s.lock" % uuid)
        self._fd = None

    def __enter__(self):
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            os.close(fd)
            raise OpenWrtError(BUSY, "another change is in progress on "
                               "this access point") from None
        self._fd = fd
        return self

    def __exit__(self, *exc):
        if self._fd is not None:
            try:
                if fcntl is None:
                    os.lseek(self._fd, 0, os.SEEK_SET)
                    msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            os.close(self._fd)
            self._fd = None


# -- input ------------------------------------------------------------------

def _value(raw):
    if raw is None:
        return None
    if isinstance(raw, bool):
        return "1" if raw else "0"
    if isinstance(raw, (str, int)):
        return str(raw)
    if isinstance(raw, list) and raw and \
            all(isinstance(v, (str, int)) and not isinstance(v, bool)
                for v in raw):
        return [str(v) for v in raw]
    raise OpenWrtError(INVALID, "unsupported value type")


def normalize_changes(changes):
    """Validate [(config, section, option, value), ...] (or JSON lists)."""
    if not isinstance(changes, (list, tuple)) or not changes:
        raise OpenWrtError(INVALID, "no changes given")
    out, seen = [], set()
    for item in changes:
        if not isinstance(item, (list, tuple)) or len(item) != 4:
            raise OpenWrtError(INVALID, "a change is [config, section, "
                               "option, value]")
        config, section, option, raw = item
        if not all(isinstance(v, str) for v in (config, section, option)):
            raise OpenWrtError(INVALID, "config, section and option must be "
                               "strings")
        if not _NAME_RE.match(config) or not _NAME_RE.match(option) \
                or not _SECTION_RE.match(section):
            raise OpenWrtError(INVALID, "invalid name in %s.%s.%s"
                               % (config[:32], section[:32], option[:32]))
        value = _value(raw)
        if isinstance(value, str) and value == "":
            # rpcd refuses an empty string (rpc_uci_format_blob); use None.
            raise OpenWrtError(INVALID, "%s.%s.%s: empty value (use null to "
                               "delete the option)" % (config, section, option))
        key = (config, section, option)
        if key in seen:
            raise OpenWrtError(INVALID, "%s.%s.%s given twice" % key)
        seen.add(key)
        out.append((config, section, option, value))
    return out


def read_changes_file(path, rundir):
    """Read and delete a JSON changes file that sits directly in rundir."""
    data = read_run_file(path, rundir)
    if isinstance(data, dict):
        data = data.get("changes")
    return normalize_changes(data)


def read_run_file(path, rundir):
    """Read, delete and parse a JSON file that sits directly in rundir.

    The file can hold a Wi-Fi key, so it is handled like setup's password
    file: a path outside rundir is refused and left alone, a file inside
    rundir is deleted whatever else is wrong with it.
    """
    if not path or not os.path.isabs(path):
        raise OpenWrtError(INVALID, "changes file must be an absolute path")
    real_dir = os.path.realpath(rundir)
    parent = os.path.realpath(os.path.dirname(path))
    if parent != real_dir or os.path.basename(path) in ("", ".", ".."):
        raise OpenWrtError(INVALID, "changes file must be in %s" % rundir)
    try:
        try:
            st = os.lstat(path)
        except OSError:
            raise OpenWrtError(INVALID, "changes file not found") from None
        if not stat.S_ISREG(st.st_mode):
            raise OpenWrtError(INVALID, "changes file is not a regular file")
        if os.name == "posix" and st.st_uid != os.geteuid():
            raise OpenWrtError(INVALID, "changes file has the wrong owner")
        if st.st_size > MAX_CHANGES_FILE:
            raise OpenWrtError(INVALID, "changes file too large")
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                raw = os.read(fd, MAX_CHANGES_FILE + 1)
            finally:
                os.close(fd)
        except OSError:
            raise OpenWrtError(INVALID, "cannot read changes file") from None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise OpenWrtError(INVALID, "changes file is not JSON") from None
    return data


# -- talking to the AP ------------------------------------------------------

class _OneSession(UbusClient):
    """A client bound to one fresh login: it never logs in a second time.

    Staged changes and the pending apply belong to the session; a silent
    re-login would apply nothing or fail to confirm.
    """

    def login(self):
        if getattr(self, "_logged_in", False):
            raise OpenWrtError(UBUS_ERROR, "session on %s lost during the "
                               "change" % self._where())
        token = super().login()
        self._logged_in = True
        return token


def _client(device, io_timeout):
    return _OneSession(device.host, device.port, device.cert_sha256,
                       device.username, device.password, store=None,
                       connect_timeout=io_timeout[0],
                       read_timeout=io_timeout[1])


def _status(exc):
    return getattr(exc, "ubus_status", None)


def _read_sections(client, wanted):
    """{(config, section): values} for the (config, section) pairs given."""
    out = {}
    for config, section in wanted:
        try:
            data = client.call("uci", "get",
                               {"config": config, "section": section})
        except OpenWrtError as exc:
            if _status(exc) == STATUS_NOT_FOUND:
                raise OpenWrtError(INVALID, "%s has no section %s"
                                   % (config, section)) from None
            raise
        values = data.get("values") if isinstance(data, dict) else None
        if not isinstance(values, dict):
            raise OpenWrtError(UBUS_ERROR, "uci get %s.%s: malformed answer"
                               % (config, section))
        out[(config, section)] = values
    return out


def _same(current, new):
    return current == new


def _revert(client, config):
    try:
        client.call("uci", "revert", {"config": config})
    except OpenWrtError as exc:
        if _status(exc) != STATUS_PERMISSION_DENIED:
            raise
        # Pending apply of another session, or no write ACL for config?
        try:
            client.call("uci", "confirm")
        except OpenWrtError as probe:
            if _status(probe) == STATUS_PERMISSION_DENIED:
                raise OpenWrtError(BUSY, "another change on the AP is "
                                   "waiting for confirmation; try again "
                                   "in a minute") from None
        raise


def _stage(client, plan):
    """uci set / uci delete per section; plan: list of change dicts."""
    by_section = {}
    for ch in plan:
        by_section.setdefault((ch["config"], ch["section"]), []).append(ch)
    for (config, section), items in by_section.items():
        values = {c["option"]: c["new"] for c in items if c["new"] is not None}
        deletes = [c["option"] for c in items if c["new"] is None]
        if values:
            client.call("uci", "set", {"config": config, "section": section,
                                       "values": values})
        if deletes:
            client.call("uci", "delete", {"config": config,
                                          "section": section,
                                          "options": deletes})


def _final_state(device, plan, io_timeout, deadline, poll, sleep, clock):
    """Read the options with a new session: "old", "new" or "mixed".

    Keeps trying until deadline; UNREACHABLE if the AP never answers.
    """
    wanted = sorted({(c["config"], c["section"]) for c in plan})
    last = None
    while True:
        try:
            with _client(device, io_timeout) as client:
                try:
                    current = _read_sections(client, wanted)
                finally:
                    client.logout()
            break
        except OpenWrtError as exc:
            last = exc
            if clock() >= deadline:
                raise OpenWrtError(UNREACHABLE, "AP did not answer after "
                                   "the rollback time (%s); state unknown, "
                                   "check the AP" % last.code) from None
            sleep(poll)
    olds = news = 0
    for ch in plan:
        value = current[(ch["config"], ch["section"])].get(ch["option"])
        if _same(value, ch["old"]):
            olds += 1
        elif _same(value, ch["new"]):
            news += 1
    if olds == len(plan):
        return "old"
    if news == len(plan):
        return "new"
    return "mixed"


def _public(plan):
    out = []
    for ch in plan:
        item = dict(ch)
        if is_secret(ch["option"]):
            item["old"] = MASK if ch["old"] is not None else None
            item["new"] = MASK if ch["new"] is not None else None
        out.append(item)
    return out


def _show(value):
    if value is None:
        return "(unset)"
    if isinstance(value, list):
        return json.dumps(value)
    if value == "" or re.search(r"\s|->", value):
        return json.dumps(value)
    return value


def _log_lines(logger, name, plan, result):
    for ch in plan:
        where = "%s.%s.%s" % (ch["config"], ch["section"], ch["option"])
        if is_secret(ch["option"]):
            details = "%s changed" % where
        else:
            details = "%s %s->%s" % (where, _show(ch["old"]),
                                     _show(ch["new"]))
        logger(name, "set", details, result)


def _plan(client, changes):
    """Resolve sections, read current values, keep the changed options."""
    wanted = []
    for config, section, _o, _v in changes:
        if (config, section) not in wanted:
            wanted.append((config, section))
    current = _read_sections(client, wanted)
    plan = []
    for config, section, option, new in changes:
        values = current[(config, section)]
        real = values.get(".name") or section
        if not _NAME_RE.match(real):
            raise OpenWrtError(UBUS_ERROR, "uci get %s.%s: bad section name"
                               % (config, section))
        old = values.get(option)
        if _same(old, new):
            continue
        plan.append({"config": config, "section": real, "option": option,
                     "old": old, "new": new})
    return plan


def apply_changes(device, changes, rundir, timeout=APPLY_TIMEOUT,
                  verify_window=VERIFY_WINDOW, poll=POLL_INTERVAL,
                  settle=SETTLE, logger=None, io_timeout=(5.0, 10.0),
                  sleep=time.sleep, clock=time.monotonic):
    """Apply changes to one AP with rpcd's rollback timer (SPEC 6).

    changes: [(config, section, option, value)], value a string, a list
    (list option) or None (delete the option).
    Returns {"status": "confirmed"|"unchanged", "changed": [...]}; raises
    OpenWrtError (ROLLED_BACK when rpcd restored the old values).
    logger(name, action, details, result) defaults to changelog.log.
    """
    logger = logger or changelog.log
    changes = normalize_changes(changes)
    with DeviceLock(rundir, device.uuid):
        plan = []
        try:
            result = _apply_locked(device, changes, plan, timeout,
                                   verify_window, poll, settle, io_timeout,
                                   sleep, clock)
        except OpenWrtError as exc:
            outcome = "rolled-back" if exc.code == ROLLED_BACK \
                else changelog.result_of(exc)
            _log_lines(logger, device.name, plan, outcome)
            logger(device.name, "set", "%d option(s)" % len(plan), outcome)
            raise
        except Exception as exc:
            _log_lines(logger, device.name, plan, changelog.result_of(exc))
            logger(device.name, "set", "%d option(s)" % len(plan),
                   changelog.result_of(exc))
            raise
        if result == "unchanged":
            return {"status": "unchanged", "changed": []}
        _log_lines(logger, device.name, plan, "ok")
        logger(device.name, "set", "%d option(s)" % len(plan), "ok")
        return {"status": "confirmed", "changed": _public(plan)}


def _apply_locked(device, changes, plan, timeout, verify_window, poll,
                  settle, io_timeout, sleep, clock):
    configs = []
    for config, _s, _o, _v in changes:
        if config not in configs:
            configs.append(config)

    client = _client(device, io_timeout)
    applied = False
    confirmed = None
    try:
        client.login()
        # 1. drop stale staged changes of this (new) session
        for config in configs:
            _revert(client, config)
        # 2. current values; only differing options are sent
        plan.extend(_plan(client, changes))
        if not plan:
            return "unchanged"
        _stage(client, plan)

        # 3. apply with rollback
        started = clock()
        applied = True
        try:
            client.call("uci", "apply", {"rollback": True,
                                         "timeout": int(timeout)})
        except OpenWrtError as exc:
            status = _status(exc)
            if status == STATUS_PERMISSION_DENIED:
                raise OpenWrtError(BUSY, "another change on the AP is "
                                   "waiting for confirmation; try again "
                                   "in a minute") from None
            if status is not None or exc.code in (ACL_DENIED, INVALID):
                raise
            # The answer was lost (UNREACHABLE, uhttpd timeout): the apply
            # may have happened. Poll as if it did; confirm tells.

        # 4. poll on the same session, confirm on the first answer
        while clock() - started < verify_window:
            sleep(poll)
            try:
                client.call("system", "board")
            except OpenWrtError:
                continue
            try:
                client.call("uci", "confirm")
                confirmed = True
            except OpenWrtError as exc:
                if _status(exc) in (STATUS_NO_DATA,
                                    STATUS_PERMISSION_DENIED):
                    confirmed = False   # timer already fired (or no apply)
                else:
                    continue
            break
        if confirmed:
            return "confirmed"

        # 5. no confirm: rpcd rolls back at `timeout`; read with a new session
        if confirmed is None:
            remaining = started + timeout + settle - clock()
            if remaining > 0:
                sleep(remaining)
        deadline = clock() + max(settle, poll)
        state = _final_state(device, plan, io_timeout, deadline, poll,
                             sleep, clock)
    finally:
        # A rollback puts the changes back into this session's staging
        # (rpc_uci_do_rollback); drop them. The plugin's ACL has no
        # session.destroy, so the session itself just expires.
        if applied and not confirmed:
            for config in configs:
                try:
                    client.call("uci", "revert", {"config": config})
                except Exception:   # noqa: BLE001  cleanup must not mask
                    pass
        try:
            client.logout()     # root: destroys it and its delta directory
        except Exception:       # noqa: BLE001
            pass
        client.close()

    if state == "old":
        raise OpenWrtError(ROLLED_BACK, "AP stopped answering after the "
                           "change; rpcd restored the previous settings")
    if state == "new":
        raise OpenWrtError(UBUS_ERROR, "AP did not confirm the change in "
                           "time but the new settings are still in place; "
                           "check the AP")
    raise OpenWrtError(UBUS_ERROR, "neither the old nor the new settings are "
                       "in place; state unknown, check the AP")
