#!/usr/bin/env python3
"""Repository checks, run by the git hooks and by CI (.github/workflows/checks.yml).

Modes:
  --staged        files in the index (pre-commit)
  --range A..B    every line added in the commits A..B, plus the files they touch (pre-push)
  --all           every tracked file (CI)

Checks:
  secrets   private keys, API tokens, password hashes, key/cert files
  privacy   private IPv4 addresses outside an allowlist, plus every regex in the
            local deny list (one per line, never committed):
            $OOW_DENYLIST or ~/.config/opnsense-openwrt/denylist.txt
  syntax    Python compiles, shell parses (sh -n), JSON and XML parse, PHP lints (if php exists)
  hygiene   no CRLF line endings, no file over 1 MB, no merge conflict markers

Exit status 1 on any finding. There is no override switch: fix the content.
"""

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

MAX_BYTES = 1024 * 1024

SECRET_PATTERNS = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{50,}")),
    ("AWS key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("OpenAI/Anthropic key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}")),
    ("crypt password hash", re.compile(r"\$(?:1|5|6|2[aby]|y)\$[./A-Za-z0-9]{1,16}\$[./A-Za-z0-9]{20,}")),
    ("Backblaze key", re.compile(r"\bK00[0-9A-Za-z]{28}\b")),
]
SECRET_FILES = re.compile(r"(^|/)(id_rsa|id_ed25519|id_ecdsa)[^/]*$|\.(pem|key|p12|pfx|crt|der|keystore)$|(^|/)\.env$")

PRIVATE_IPV4 = re.compile(
    r"(?<![\d.])(10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})(?![\d.])")
# OpenWrt's defaults and failsafe addresses are public knowledge.
IPV4_ALLOW = {"192.168.1.1", "192.168.1.2", "192.168.1.0"}

TEXT_EXT = {".py", ".sh", ".php", ".inc", ".xml", ".volt", ".json", ".md", ".conf", ".js", ".css",
            ".txt", ".yml", ".yaml", ".cfg", ".ini", ".manifest", ""}


def git(*args, binary=False):
    out = subprocess.run(["git", *args], capture_output=True, check=True)
    return out.stdout if binary else out.stdout.decode("utf-8", "replace")


def load_denylist():
    path = os.environ.get("OOW_DENYLIST") or os.path.expanduser("~/.config/opnsense-openwrt/denylist.txt")
    pats = []
    if os.path.isfile(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#"):
                pats.append(re.compile(line, re.IGNORECASE))
    return pats


class Findings:
    def __init__(self):
        self.items = []

    def add(self, check, where, what):
        self.items.append((check, where, what))

    def report(self):
        for check, where, what in self.items:
            print("  [%s] %s: %s" % (check, where, what), file=sys.stderr)
        return not self.items


def scan_text(path, lineno, line, denylist, f, check_ip=True):
    where = "%s:%s" % (path, lineno) if lineno else path
    for name, pat in SECRET_PATTERNS:
        if pat.search(line):
            f.add("secrets", where, name)
    if check_ip:
        for ip in PRIVATE_IPV4.findall(line):
            if ip not in IPV4_ALLOW:
                f.add("privacy", where, "private address %s (use 192.168.1.1 or a documentation range like 192.0.2.x)" % ip)
    for pat in denylist:
        if pat.search(line):
            # Do not echo the matched private value back into logs.
            f.add("privacy", where, "matches local deny list entry #%d" % (denylist.index(pat) + 1))


def check_file(path, data, denylist, f):
    if SECRET_FILES.search(path):
        f.add("secrets", path, "key or certificate file must not be committed")
    if len(data) > MAX_BYTES:
        f.add("hygiene", path, "larger than 1 MB")
        return
    ext = os.path.splitext(path)[1].lower()
    if ext not in TEXT_EXT and b"\0" in data[:8000]:
        return  # binary
    text = data.decode("utf-8", "replace")
    if b"\r\n" in data:
        f.add("hygiene", path, "CRLF line endings")
    for i, line in enumerate(text.splitlines(), 1):
        if re.match(r"^(<{7}|>{7})( |$)|^={7}$", line):
            f.add("hygiene", "%s:%d" % (path, i), "merge conflict marker")
        scan_text(path, i, line, denylist, f)
    check_syntax(path, ext, data, text, f)


def check_syntax(path, ext, data, text, f):
    try:
        if ext == ".py":
            ast.parse(text, filename=path)
        elif ext == ".json":
            json.loads(text)
        elif ext == ".xml":
            ET.fromstring(data)
    except (SyntaxError, ValueError, ET.ParseError) as exc:
        f.add("syntax", path, str(exc).splitlines()[0])
        return
    if ext == ".sh" or text.startswith("#!/bin/sh"):
        sh = shutil.which("sh")
        if sh:
            r = subprocess.run([sh, "-n"], input=data, capture_output=True)
            if r.returncode:
                f.add("syntax", path, r.stderr.decode("utf-8", "replace").strip()[:200])
    if ext in (".php", ".inc"):
        php = shutil.which("php")
        if php:
            with tempfile.NamedTemporaryFile(suffix=".php", delete=False) as tmp:
                tmp.write(data)
            try:
                r = subprocess.run([php, "-l", tmp.name], capture_output=True)
                if r.returncode:
                    f.add("syntax", path, r.stdout.decode("utf-8", "replace").strip()[:200])
            finally:
                os.unlink(tmp.name)
        elif os.environ.get("CI"):
            f.add("syntax", path, "php not available in CI")


def staged(denylist, f):
    names = git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split("\0")
    for path in filter(None, names):
        check_file(path, git("show", ":" + path, binary=True), denylist, f)


def all_files(denylist, f):
    for path in filter(None, git("ls-files", "-z").split("\0")):
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                check_file(path, fh.read(), denylist, f)


def commit_range(rng, denylist, f):
    # Every added line in every commit of the range, so content committed with
    # --no-verify and removed again later is still caught before it leaves.
    log = git("log", "-p", "--no-color", "--format=commit %H", rng)
    commit, path, lineno = None, None, 0
    for line in log.splitlines():
        if line.startswith("commit "):
            commit = line.split()[1][:9]
        elif line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            lineno = int(m.group(1)) - 1 if m else 0
        elif path and line.startswith("+"):
            lineno += 1
            scan_text("%s (%s)" % (path, commit), lineno, line[1:], denylist, f)
        elif path and not line.startswith("-"):
            lineno += 1
    # Messages too.
    for line in git("log", "--format=%H %B", rng).splitlines():
        scan_text("commit message", 0, line, denylist, f)
    # And the files as they are at the tip.
    tip = rng.split("..")[-1] or "HEAD"
    base = rng.split("..")[0] if ".." in rng else None
    names = git("diff", "--name-only", "--diff-filter=ACMR", "-z", *( [base, tip] if base else [tip + "^!"] )).split("\0")
    for p in filter(None, names):
        check_file(p, git("show", "%s:%s" % (tip, p), binary=True), denylist, f)


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--staged", action="store_true")
    g.add_argument("--range")
    g.add_argument("--all", action="store_true")
    args = ap.parse_args()
    os.chdir(git("rev-parse", "--show-toplevel").strip())
    denylist = load_denylist()
    f = Findings()
    if args.staged:
        staged(denylist, f)
    elif args.range:
        commit_range(args.range, denylist, f)
    else:
        all_files(denylist, f)
    if f.report():
        return 0
    print("checks failed: fix the findings above (there is no override).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
