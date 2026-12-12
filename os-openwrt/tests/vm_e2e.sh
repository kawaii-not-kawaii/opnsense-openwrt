#!/bin/sh
# os-openwrt end-to-end test against an OpenWrt VM (SPEC 14.2, docs/vm-test.md).
#
# Runs ON THE OPNSENSE ROUTER with the installed plugin backend. It never
# touches /conf/config.xml or /var/db/openwrt: it builds a temporary device
# record and points the backend at temporary paths.
#
#   ssh root@<router> sh -s -- <vm-ip> [<root-password-file>] < tests/vm_e2e.sh
#
# <root-password-file>: file on the router holding the VM's root password
# (mode 0600 is enforced, the file is deleted when the script ends). Without
# it the script reads the password from the environment variable OOW_ROOT_PW_FILE.
# Optional environment: OOW_PORT (default 443), OOW_SSH_PORT (default 22),
# OOW_PROG (backend to test, default the installed one), OOW_TMPDIR (parent
# of the temporary directory, default /tmp).
#
# Steps: version, probe-cert, probe (certificate and SSH host keys), setup
# with a wrong host key (refused before the password is sent), setup over
# SSH (root password never in the process list), board, setup again
# (idempotent), check-updates, update-status, restricted login (allowed
# call works, calls outside the ACL are denied). Passwords are never
# printed.

PROG=${OOW_PROG:-/usr/local/opnsense/scripts/OPNsense/OpenWrt/openwrt.py}
PY=/usr/local/bin/python3
VM=${1:-}
PWSRC=${2:-${OOW_ROOT_PW_FILE:-}}
PORT=${OOW_PORT:-443}
SSH_PORT=${OOW_SSH_PORT:-22}

[ -n "$VM" ] || { echo "usage: sh -s -- <vm-ip> [<root-password-file>] < vm_e2e.sh" >&2; exit 2; }
[ -x "$PROG" ] || [ -f "$PROG" ] || { echo "backend not installed: $PROG" >&2; exit 2; }
[ -n "$PWSRC" ] && [ -f "$PWSRC" ] || { echo "root password file missing" >&2; exit 2; }

umask 077
T=$(mktemp -d "${OOW_TMPDIR:-/tmp}/oow-e2e.XXXXXX") || exit 2
cleanup() {
    rm -rf "$T"
    [ -n "$PWSRC" ] && rm -f "$PWSRC"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

export OPENWRT_CONFIG="$T/config.xml"
export OPENWRT_RUNDIR="$T/run"
export OPENWRT_UPDATES="$T/updates.json"
export OPENWRT_LOGFILE="$T/openwrt.log"
BACKEND_DIR=$(dirname "$PROG")

UUID=$($PY -I -c 'import uuid; print(uuid.uuid4())')
FAILS=0

pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1${2:+: $2}"; FAILS=$((FAILS + 1)); }

# check <step> <file> <python expression over d>
check() {
    if r=$($PY -I -c '
import json, sys
d = json.load(open(sys.argv[2]))
sys.exit(0 if eval(sys.argv[3]) else 1)
' "$1" "$2" "$3" 2>&1); then pass "$1"; else
        fail "$1" "$($PY -I -c '
import json, sys
try:
    d = json.load(open(sys.argv[1]))
    print("error=%s message=%s" % (d.get("error"), d.get("message")) if "error" in d else "unexpected result")
except Exception:
    print("output is not JSON")
' "$2")"
    fi
}

# write_config <username> <password-file|-> <cert>   (device record, SPEC 3)
write_config() {
    $PY -I -c '
import sys
from xml.sax.saxutils import escape
uuid, host, port, user, pwfile, cert, path = sys.argv[1:8]
pw = open(pwfile).read() if pwfile != "-" else ""
open(path, "w").write("""<?xml version="1.0"?>
<opnsense><OPNsense><openwrt><general><update_check>1</update_check></general>
<devices><device uuid="%s"><enabled>1</enabled><name>oow-e2e</name><host>%s</host>
<port>%s</port><username>%s</username><password>%s</password>
<cert_sha256>%s</cert_sha256><description>vm_e2e.sh</description></device></devices>
</openwrt></OPNsense></opnsense>
""" % (uuid, escape(host), port, escape(user), escape(pw), cert))
' "$UUID" "$VM" "$PORT" "$1" "$2" "$3" "$OPENWRT_CONFIG"
}

mkdir -p "$OPENWRT_RUNDIR"
chmod 0700 "$OPENWRT_RUNDIR"
write_config opnsense - ""

echo "os-openwrt e2e: device $VM:$PORT, temporary record $UUID"

# 1. backend present
$PY "$PROG" version > "$T/version.json"
check "version" "$T/version.json" '"version" in d'

# 2. probe-cert
$PY "$PROG" probe-cert "$VM" "$PORT" > "$T/probe.json"
check "probe-cert" "$T/probe.json" \
    'len(d["sha256"]) == 64 and d["subject"] and d["not_after"]'
CERT=$($PY -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("sha256",""))' "$T/probe.json")
if [ ${#CERT} -ne 64 ]; then
    fail "abort" "no certificate fingerprint, cannot continue"
    exit 1
fi

# 3. probe: certificate and SSH host keys (the setup dialog's data)
$PY "$PROG" probe "$VM" "$PORT" "$SSH_PORT" > "$T/probe2.json"
check "probe" "$T/probe2.json" \
    'd["sha256"] == "'"$CERT"'" and d["ssh_hostkeys"] and all(k["sha256"].startswith("SHA256:") and len(k["sha256"]) == 50 for k in d["ssh_hostkeys"])'
# the key the dialog would pick: ed25519, else ecdsa, else rsa
HOSTKEY=$($PY -I -c '
import json, sys
keys = json.load(open(sys.argv[1])).get("ssh_hostkeys") or []
order = ["ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
         "ecdsa-sha2-nistp521", "ssh-rsa"]
keys.sort(key=lambda k: order.index(k["type"]) if k["type"] in order else 99)
print(keys[0]["sha256"] if keys else "")
' "$T/probe2.json")
if [ -z "$HOSTKEY" ]; then
    fail "abort" "no SSH host key fingerprint, cannot continue"
    exit 1
fi

# root password file for one setup run (the backend deletes it)
rootpw() {
    cp "$PWSRC" "$OPENWRT_RUNDIR/rootpw"
    chmod 0600 "$OPENWRT_RUNDIR/rootpw"
}

# 4. a host key other than the AP's: refused before any password is sent
rootpw
WRONG="SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
$PY "$PROG" setup "$UUID" "$OPENWRT_RUNDIR/rootpw" "$CERT" "$WRONG" "$SSH_PORT" > "$T/wrong.json"
check "setup with a wrong host key is refused" "$T/wrong.json" \
    'd.get("error") == "HOSTKEY_CHANGED"'
[ ! -e "$OPENWRT_RUNDIR/rootpw" ] && pass "refused setup deleted the root password file" \
    || fail "refused setup deleted the root password file"

# 5. setup over SSH, watching the process list for the root password
# The backend runs ssh through a wrapper that waits 1.5 s before exec'ing the
# real ssh with the same argv and environment, so the sampler (a tight loop)
# always sees the ssh process, however fast the run is.
cat > "$T/slow-ssh" <<'WRAP'
#!/bin/sh
sleep 1.5
exec /usr/local/bin/ssh "$@"
WRAP
chmod 0755 "$T/slow-ssh"
rootpw
OPENWRT_SSH="[\"$T/slow-ssh\"]" $PY "$PROG" setup "$UUID" "$OPENWRT_RUNDIR/rootpw" "$CERT" "$HOSTKEY" "$SSH_PORT" > "$T/setup.json" &
SETUP_PID=$!
: > "$T/ps.txt"
while kill -0 "$SETUP_PID" 2>/dev/null; do
    ps -axwwe >> "$T/ps.txt" 2>/dev/null
    sleep 0.05
done
wait "$SETUP_PID"
check "setup" "$T/setup.json" \
    'd["status"] == "ok" and d["username"] == "opnsense" and d["cert_sha256"] == "'"$CERT"'" and d["ssh_hostkey_sha256"] == "'"$HOSTKEY"'" and len(d["password"]) == 32 and d["board"]["hostname"]'
[ ! -e "$OPENWRT_RUNDIR/rootpw" ] && pass "setup deleted the root password file" \
    || fail "setup deleted the root password file"
grep -q 'HostKeyAlias=openwrt-setup' "$T/ps.txt" && pass "process list sampled during setup (ssh seen)" \
    || fail "process list sampled during setup (ssh seen)"
grep -qF -f "$PWSRC" "$T/ps.txt" && fail "root password not in the process list or environment" \
    || pass "root password not in the process list or environment"
[ -z "$(ls "$OPENWRT_RUNDIR" | grep -v '\.session$')" ] && pass "no askpass or known_hosts file left" \
    || fail "no askpass or known_hosts file left" "$(ls "$OPENWRT_RUNDIR")"
grep -qF -f "$PWSRC" "$OPENWRT_LOGFILE" "$T/setup.json" && fail "root password not in log or output" \
    || pass "root password not in log or output"

# store the generated credentials in the temporary record (what the API does)
store_login() {
    $PY -I -c '
import json, sys
d = json.load(open(sys.argv[1]))
open(sys.argv[2], "w").write(d.get("password", ""))
print(d.get("username", "opnsense"))
' "$1" "$T/rpcdpw" > "$T/rpcduser"
    write_config "$(cat "$T/rpcduser")" "$T/rpcdpw" "$CERT"
}
store_login "$T/setup.json"

# 6. board with the restricted login
$PY "$PROG" board "$UUID" > "$T/board.json"
check "board" "$T/board.json" \
    'd["hostname"] and d["release"]["version"] and d["board_name"]'

# 7. setup again: replaces the password of the same login
cp "$T/rpcdpw" "$T/rpcdpw.first"
rootpw
$PY "$PROG" setup "$UUID" "$OPENWRT_RUNDIR/rootpw" "$CERT" "$HOSTKEY" "$SSH_PORT" > "$T/setup2.json"
check "setup again" "$T/setup2.json" 'd["status"] == "ok" and len(d["password"]) == 32'
store_login "$T/setup2.json"
cmp -s "$T/rpcdpw" "$T/rpcdpw.first" && fail "setup again generated a new password" \
    || pass "setup again generated a new password"
rm -f "$OPENWRT_RUNDIR/$UUID.session"
$PY "$PROG" board "$UUID" > "$T/board2.json"
check "board after setup again" "$T/board2.json" 'd["hostname"]'

# 8. update check, then the stored result
$PY "$PROG" check-updates "$UUID" > "$T/check.json"
check "check-updates" "$T/check.json" \
    'd["checked"] and d["devices"]["'"$UUID"'"]["error"] is None and d["devices"]["'"$UUID"'"]["board"]["version"] and d["devices"]["'"$UUID"'"]["packages"]["status"] in ("ok", "error")'
$PY "$PROG" update-status > "$T/status.json"
check "update-status" "$T/status.json" \
    'd["checked"] and "'"$UUID"'" in d["devices"]'

# 9. the restricted login: allowed read works, anything outside the ACL is denied
$PY -I - "$BACKEND_DIR" "$UUID" > "$T/acl.out" <<'PYEOF'
import sys
sys.path.insert(0, sys.argv[1])
from lib import config, ubus
from lib.errors import OpenWrtError

device = config.load_device(sys.argv[2])
rundir = config.ensure_rundir()

def attempt(obj, method, args):
    try:
        with ubus.client_for(device, rundir) as client:
            client.call(obj, method, args)
        return "ok"
    except OpenWrtError as exc:
        return exc.code

print("system_uci_get=" + attempt("uci", "get", {"config": "system"}))
print("network_uci_get=" + attempt("uci", "get", {"config": "network"}))
print("file_read_passwd=" + attempt("file", "read", {"path": "/etc/passwd"}))
print("file_exec=" + attempt("file", "exec", {"command": "/bin/true"}))
PYEOF
grep -qx 'system_uci_get=ok' "$T/acl.out" \
    && pass "restricted login: uci get system allowed" \
    || fail "restricted login: uci get system allowed" "$(grep system_uci "$T/acl.out")"
for denied in network_uci_get file_read_passwd file_exec; do
    grep -qx "$denied=ACL_DENIED" "$T/acl.out" \
        && pass "restricted login: $denied is ACL_DENIED" \
        || fail "restricted login: $denied is ACL_DENIED" "$(grep "^$denied" "$T/acl.out")"
done

# 10. nothing real was touched; the temporary record goes with $T
echo
if [ "$FAILS" -eq 0 ]; then echo "ALL PASS"; else echo "$FAILS step(s) FAILED"; fi
[ "$FAILS" -eq 0 ]
