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
# Optional environment: OOW_PORT (default 443).
#
# Steps: version, probe-cert, setup, board, check-updates, update-status,
# restricted login (allowed call works, calls outside the ACL are denied).
# Passwords are never printed.

PROG=/usr/local/opnsense/scripts/OPNsense/OpenWrt/openwrt.py
PY=/usr/local/bin/python3
VM=${1:-}
PWSRC=${2:-${OOW_ROOT_PW_FILE:-}}
PORT=${OOW_PORT:-443}

[ -n "$VM" ] || { echo "usage: sh -s -- <vm-ip> [<root-password-file>] < vm_e2e.sh" >&2; exit 2; }
[ -x "$PROG" ] || [ -f "$PROG" ] || { echo "backend not installed: $PROG" >&2; exit 2; }
[ -n "$PWSRC" ] && [ -f "$PWSRC" ] || { echo "root password file missing" >&2; exit 2; }

umask 077
T=$(mktemp -d /tmp/oow-e2e.XXXXXX) || exit 2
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

# 3. setup: the root password file is consumed (deleted) by the backend
cp "$PWSRC" "$OPENWRT_RUNDIR/rootpw"
chmod 0600 "$OPENWRT_RUNDIR/rootpw"
$PY "$PROG" setup "$UUID" "$OPENWRT_RUNDIR/rootpw" "$CERT" > "$T/setup.json"
check "setup" "$T/setup.json" \
    'd["status"] == "ok" and d["username"] == "opnsense" and d["cert_sha256"] == "'"$CERT"'" and len(d["password"]) == 32 and d["board"]["hostname"]'
[ ! -e "$OPENWRT_RUNDIR/rootpw" ] && pass "setup deleted the root password file" \
    || fail "setup deleted the root password file"

# 4. store the generated credentials in the temporary record (what the API does)
$PY -I -c '
import json, sys
d = json.load(open(sys.argv[1]))
open(sys.argv[2], "w").write(d.get("password", ""))
print(d.get("username", "opnsense"))
' "$T/setup.json" "$T/rpcdpw" > "$T/rpcduser"
write_config "$(cat "$T/rpcduser")" "$T/rpcdpw" "$CERT"

# 5. board with the restricted login
$PY "$PROG" board "$UUID" > "$T/board.json"
check "board" "$T/board.json" \
    'd["hostname"] and d["release"]["version"] and d["board_name"]'

# 6. update check, then the stored result
$PY "$PROG" check-updates "$UUID" > "$T/check.json"
check "check-updates" "$T/check.json" \
    'd["checked"] and d["devices"]["'"$UUID"'"]["error"] is None and d["devices"]["'"$UUID"'"]["board"]["version"] and d["devices"]["'"$UUID"'"]["packages"]["status"] in ("ok", "error")'
$PY "$PROG" update-status > "$T/status.json"
check "update-status" "$T/status.json" \
    'd["checked"] and "'"$UUID"'" in d["devices"]'

# 7. the restricted login: allowed read works, anything outside the ACL is denied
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

# 8. nothing real was touched; the temporary record goes with $T
echo
if [ "$FAILS" -eq 0 ]; then echo "ALL PASS"; else echo "$FAILS step(s) FAILED"; fi
[ "$FAILS" -eq 0 ]
