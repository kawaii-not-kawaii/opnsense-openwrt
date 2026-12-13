"""Syntax checks of the browser scripts (node --check), skipped without node."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src",
                    "opnsense")
VIEWS = os.path.join(ROOT, "mvc", "app", "views", "OPNsense", "OpenWrt")
WIDGET = os.path.join(ROOT, "www", "js", "widgets", "OpenWrt.js")
NODE = shutil.which("node")


def volt_script(path):
    """The <script> bodies of a Volt view with the Volt tags neutralised."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
    text = re.sub(r"\{%.*?%\}", "", text, flags=re.S)
    text = re.sub(r"\{\{.*?\}\}", "0", text, flags=re.S)
    return "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", text,
                                flags=re.S))


@unittest.skipUnless(NODE, "node is not installed")
class JavaScriptSyntax(unittest.TestCase):
    def check(self, source, suffix):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "x" + suffix)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(source)
            proc = subprocess.run([NODE, "--check", path],
                                  capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_widget(self):
        with open(WIDGET, encoding="utf-8") as fh:
            self.check(fh.read(), ".mjs")

    def test_volt_pages(self):
        for name in ("devices.volt", "device.volt", "clients.volt",
                     "clients_table.volt"):
            with self.subTest(name):
                source = volt_script(os.path.join(VIEWS, name))
                self.assertTrue(source.strip())
                self.check(source, ".js")


if __name__ == "__main__":
    unittest.main()
