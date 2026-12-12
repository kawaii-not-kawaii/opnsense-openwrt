"""The plugin's change log (SPEC section 10).

One syslog line per action, program "openwrt", facility LOG_LOCAL4:
  device=<name> action=<action> <details> result=<ok|rolled-back|error:CODE>

Callers pass only names, hosts, fingerprints and error codes: never a root
password, rpcd password, Wi-Fi key or session token.

Environment override (for tests): OPENWRT_LOGFILE appends the lines to that
file instead of syslog.
"""

import os
import re

try:
    import syslog
except ImportError:  # not on POSIX (test runs on Windows)
    syslog = None

_UNSAFE = re.compile(r"[\x00-\x1f\x7f]+")


def _clean(value):
    return _UNSAFE.sub(" ", str(value)).strip()


def line(device, action, details, result):
    parts = ["device=%s" % _clean(device), "action=%s" % _clean(action)]
    if details:
        parts.append(_clean(details))
    parts.append("result=%s" % _clean(result))
    return " ".join(parts)


def log(device, action, details, result):
    """Write one change log line; logging never makes an action fail."""
    text = line(device, action, details, result)
    path = os.environ.get("OPENWRT_LOGFILE")
    try:
        if path:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(text + "\n")
        elif syslog is not None:
            syslog.openlog("openwrt", 0, syslog.LOG_LOCAL4)
            syslog.syslog(syslog.LOG_NOTICE, text)
            syslog.closelog()
    except OSError:
        pass


def result_of(exc):
    """"error:CODE" for an OpenWrtError (or INTERNAL for anything else)."""
    return "error:%s" % getattr(exc, "code", "INTERNAL")
