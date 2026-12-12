"""A fake OpenSSH client and ssh-keyscan for the setup tests.

Two halves:

- FakeSSHD runs in the test process. It plays the AP's SSH server: host
  keys, root password, and the effect of the setup script on a FakeAP
  (ACL file, rpcd login sections, sysupgrade.conf, rpcd reload). It
  records every call.
- This file run as a program is the `ssh` / `ssh-keyscan` the backend
  starts (through OPENWRT_SSH / OPENWRT_SSH_KEYSCAN, see command()):

    python fake_ssh.py <port> ssh <ssh arguments>
    python fake_ssh.py <port> keyscan <ssh-keyscan arguments>

  Like real ssh it checks the host key against UserKnownHostsFile before
  asking for a password, gets the password by running SSH_ASKPASS (only
  with SSH_ASKPASS_REQUIRE=force), then sends the script from stdin.

The script is not run by a shell (tests also run on Windows): FakeSSHD
checks its structure and applies what it would do to the FakeAP, so the
backend's ubus verification afterwards runs against real state. The VM
end-to-end test (tests/vm_e2e.sh) runs the script for real.
"""

import base64
import copy
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import socketserver
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ACL_PATH = "/usr/share/rpcd/acl.d/opnsense.json"
SYSUPGRADE = "/etc/sysupgrade.conf"


def make_key(ktype):
    """(type, base64 blob) of a random public key blob of that type.

    Only the wire format matters (string type, then key data): nothing
    verifies a signature in these tests.
    """
    name = ktype.encode("ascii")
    blob = len(name).to_bytes(4, "big") + name
    size = 32 if ktype == "ssh-ed25519" else 256
    data = secrets.token_bytes(size)
    blob += len(data).to_bytes(4, "big") + data
    return ktype, base64.b64encode(blob).decode("ascii")


def command(port, tool):
    """JSON list for OPENWRT_SSH / OPENWRT_SSH_KEYSCAN."""
    return json.dumps([sys.executable, os.path.abspath(__file__), str(port),
                       tool])


# -- the server half (test process) -----------------------------------

class _Handler(socketserver.StreamRequestHandler):

    def handle(self):
        req = json.loads(self.rfile.readline().decode("utf-8"))
        resp = self.server.sshd.dispatch(req)
        self.wfile.write((json.dumps(resp) + "\n").encode("utf-8"))


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


class FakeSSHD:

    def __init__(self, ap, root_password, ssh_port=22):
        self.ap = ap
        self.root_password = root_password
        self.ssh_port = ssh_port
        self.host_keys = [make_key("ssh-rsa"), make_key("ssh-ed25519")]
        self.calls = []          # every request, as received
        self.scripts = []        # scripts of authenticated sessions
        self.askpass_runs = 0
        self.script_failure = None  # (rc, stderr) to make the script fail
        self.lock = threading.Lock()
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.sshd = self
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever,
                                        daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def env(self):
        return {"OPENWRT_SSH": command(self.port, "ssh"),
                "OPENWRT_SSH_KEYSCAN": command(self.port, "keyscan")}

    def dispatch(self, req):
        with self.lock:
            self.calls.append(req)
        op = req.get("op")
        if op == "keyscan":
            return self._keyscan(req)
        if op == "hostkey":
            known = req.get("known_hosts", "").split()
            ok = len(known) == 3 and (known[1], known[2]) in \
                [tuple(k) for k in self.host_keys]
            return {"ok": ok and req.get("port") == self.ssh_port}
        if op == "askpass":
            with self.lock:
                self.askpass_runs += 1
            return {}
        if op == "run":
            return self._run(req)
        return {"rc": 255, "stdout": "", "stderr": "bad request"}

    def _keyscan(self, req):
        if req.get("port") != self.ssh_port:
            return {"stdout": ""}
        lines = ["%s %s %s" % (req.get("host"), t, k)
                 for t, k in self.host_keys]
        return {"stdout": "\n".join(lines) + "\n"}

    def _run(self, req):
        if req.get("password") != self.root_password:
            return {"rc": 255, "stdout": "",
                    "stderr": "root@%s: Permission denied (password).\n"
                    % req.get("host")}
        script = req.get("script", "")
        with self.lock:
            self.scripts.append(script)
        if self.script_failure:
            rc, err = self.script_failure
            return {"rc": rc, "stdout": "", "stderr": err}
        try:
            out = apply_script(self.ap, script)
        except AssertionError as exc:
            return {"rc": 1, "stdout": "", "stderr": "fake: %s\n" % exc}
        return {"rc": 0, "stdout": out, "stderr": ""}


def apply_script(ap, script):
    """Do to the FakeAP what the setup script does on OpenWrt."""
    assert script.startswith("set -e\n"), "script must start with set -e"
    acl = re.search(r"<<'OPNSENSE_ACL_EOF'\n(.*?)^OPNSENSE_ACL_EOF$", script,
                    re.S | re.M)
    pw_hash = re.search(r"^HASH='(\$6\$[^']+)'$", script, re.M)
    assert acl and pw_hash, "ACL heredoc or HASH missing"
    for needed in ('mv -f "$ACL.new" "$ACL"',
                   'uci add_list "rpcd.$SEC.read=opnsense"',
                   'uci add_list "rpcd.$SEC.write=opnsense"',
                   "uci commit rpcd", 'grep -qxF "$ACL" /etc/sysupgrade.conf',
                   "/etc/init.d/rpcd reload",
                   'echo "OPENWRT-SETUP-OK login=$LOGIN '
                   'sysupgrade=$SYSUPGRADE"'):
        assert needed in script, "script lacks: " + needed
    with ap.lock:
        ap.files[ACL_PATH] = acl.group(1)
        ap.file_modes[ACL_PATH] = 0o644
        ours = sorted((s for s in ap.rpcd.values()
                       if s.get(".type") == "login"
                       and s.get("username") == "opnsense"),
                      key=lambda s: s[".index"])
        for extra in ours[1:]:
            del ap.rpcd[extra[".name"]]
        if ours:
            sec, login = ours[0], "updated"
        else:
            name = "cfg%06x" % secrets.randbelow(1 << 24)
            sec = {".anonymous": True, ".type": "login", ".name": name,
                   ".index": max(s[".index"] for s in ap.rpcd.values()) + 1}
            ap.rpcd[name] = sec
            login = "created"
        sec.update({"username": "opnsense", "password": pw_hash.group(1),
                    "read": ["opnsense"], "write": ["opnsense"]})
        conf = ap.files.get(SYSUPGRADE, "")
        if ACL_PATH in conf.splitlines():
            sysupgrade = "present"
        else:
            if conf and not conf.endswith("\n"):
                conf += "\n"
            ap.files[SYSUPGRADE] = conf + ACL_PATH + "\n"
            sysupgrade = "added"
        ap.rpcd_loaded = copy.deepcopy(ap.rpcd)
        ap.reloads += 1
    return "OPENWRT-SETUP-OK login=%s sysupgrade=%s\n" % (login, sysupgrade)


# -- the client half (run by the backend) -----------------------------

def _ask(port, req):
    with socket.create_connection(("127.0.0.1", port), timeout=30) as sock:
        sock.sendall((json.dumps(req) + "\n").encode("utf-8"))
        data = b""
        while not data.endswith(b"\n"):
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
    return json.loads(data.decode("utf-8"))


def _keyscan_main(port, args):
    opts = {}
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] in ("-p", "-T", "-t"):
            opts[args[i]] = args[i + 1]
            i += 2
        else:
            opts[args[i]] = True
            i += 1
    host = args[i]
    resp = _ask(port, {"op": "keyscan", "argv": args, "host": host,
                       "port": int(opts.get("-p", "22"))})
    sys.stdout.write(resp["stdout"])
    return 0


def _run_askpass(port, program, prompt):
    """Run SSH_ASKPASS like ssh does; return what it printed."""
    _ask(port, {"op": "askpass"})
    if os.name == "posix":
        cmd = [program, prompt]
    else:
        sh = shutil.which("sh")
        if sh is None:
            # No POSIX shell on this Windows box: interpret the two-line
            # askpass script the backend writes ("exec cat <file>").
            with open(program, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
            assert lines[0] == "#!/bin/sh" and \
                shlex.split(lines[1])[:2] == ["exec", "cat"]
            with open(shlex.split(lines[1])[2], encoding="utf-8") as fh:
                return fh.read()
        cmd = [sh, program, prompt]
    return subprocess.run(cmd, capture_output=True, check=True,
                          text=True).stdout


def _ssh_main(port, args):
    opts = {}
    flags = []
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-o":
            name, _, value = args[i + 1].partition("=")
            opts[name] = value
            i += 2
        elif a in ("-p", "-l", "-F"):
            flags.append((a, args[i + 1]))
            i += 2
        elif a.startswith("-") and not rest:
            flags.append((a, None))
            i += 1
        else:
            rest.append(a)
            i += 1
    flagmap = dict(flags)
    host = rest[0]
    ssh_port = int(flagmap.get("-p", "22"))
    env = dict(os.environ)
    record = {"argv": args, "env": env, "options": opts, "flags": flags,
              "host": host, "port": ssh_port, "command": rest[1:]}

    known = ""
    if opts.get("StrictHostKeyChecking") == "yes":
        try:
            with open(opts.get("UserKnownHostsFile", ""), encoding="ascii") \
                    as fh:
                known = fh.read()
        except OSError:
            known = ""
        if opts.get("HostKeyAlias"):
            parts = known.split()
            if not parts or parts[0] != opts["HostKeyAlias"]:
                known = ""
    resp = _ask(port, dict(record, op="hostkey", known_hosts=known))
    if not resp["ok"]:
        sys.stderr.write("Host key verification failed.\n")
        return 255

    password = None
    if env.get("SSH_ASKPASS_REQUIRE") == "force" and env.get("SSH_ASKPASS"):
        password = _run_askpass(port, env["SSH_ASKPASS"],
                                "root@%s's password: " % host)
        password = password[:-1] if password.endswith("\n") else password
    script = sys.stdin.buffer.read().decode("utf-8")
    resp = _ask(port, dict(record, op="run", password=password,
                           script=script))
    sys.stdout.write(resp["stdout"])
    sys.stderr.write(resp["stderr"])
    return resp["rc"]


def main(argv):
    port, tool, args = int(argv[1]), argv[2], argv[3:]
    if tool == "keyscan":
        return _keyscan_main(port, args)
    return _ssh_main(port, args)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
