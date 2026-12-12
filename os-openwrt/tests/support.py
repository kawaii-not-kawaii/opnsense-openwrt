"""Shared test helpers: import path for the backend, temp certs, fixtures."""

import os
import shutil
import socket
import sys
import tempfile
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(os.path.dirname(HERE), "src", "opnsense", "scripts",
                       "OPNsense", "OpenWrt")
OPENWRT_PY = os.path.join(BACKEND, "openwrt.py")

if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

import fake_ap  # noqa: E402

DEVICE_UUID = "6f1c2a9e-3b4d-4e5f-8a7b-1c2d3e4f5a6b"
PASSWORD = "s3cret-rpcd-pass"


class Certs:
    """Two self-signed certificates in a temporary directory."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="openwrt-certs-")
        self.a_crt, self.a_key = fake_ap.make_cert(self.dir, "a")
        self.b_crt, self.b_key = fake_ap.make_cert(self.dir, "b")
        self.a_sha = fake_ap.cert_sha256(self.a_crt)
        self.b_sha = fake_ap.cert_sha256(self.b_crt)

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def closed_port():
    """A local TCP port with nothing listening."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def write_config(path, devices):
    """Write a config.xml fixture; devices is a list of dicts."""
    parts = ["<?xml version=\"1.0\"?>\n<opnsense>\n  <OPNsense>\n"
             "    <openwrt version=\"0.1.0\">\n"
             "      <general><update_check>1</update_check></general>\n"
             "      <devices>\n"]
    for dev in devices:
        parts.append("        <device uuid=\"%s\">\n" % dev["uuid"])
        for key in ("enabled", "name", "host", "port", "username",
                    "password", "cert_sha256", "description"):
            if key in dev:
                parts.append("          <%s>%s</%s>\n"
                             % (key, escape(str(dev[key])), key))
        parts.append("        </device>\n")
    parts.append("      </devices>\n    </openwrt>\n  </OPNsense>\n"
                 "</opnsense>\n")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("".join(parts))
