#!/bin/sh
# os-openwrt end-to-end test of apply with rollback (SPEC 6, 14.2) against an
# OpenWrt VM (docs/vm-test.md). Runs ON THE OPNSENSE ROUTER.
#
#   ssh root@<router> sh -s -- <vm-ip> <rpcd-password-file> < tests/vm_e2e_apply.sh
#
# The VM must already have the plugin's rpcd login "opnsense" (vm_e2e.sh's
# setup step or docs/manual-setup.md); <rpcd-password-file> holds its
# password and is deleted when the script ends. The certificate is pinned to
# what a probe sees now (a test VM on the LAN, nothing else).
#
# Optional environment:
#   OOW_PORT      default 443
#   OOW_PROG      backend to run (default: the installed one), e.g. a copy of
#                 the work tree's scripts directory under /tmp
#   OOW_ROLLBACK  1: also run the forced rollback step. Arm tests/vm_block.sh
#                 on the VM first, with this router's address and the
#                 trigger hostname <hostname>-rb (docs/vm-test.md).
#
# Steps: hostname to <hostname>-2 confirmed, the same value again unchanged,
# back to <hostname> confirmed, change log lines; with OOW_ROLLBACK=1 a change
# to <hostname>-rb during which the VM drops the router's packets: the
# backend must report ROLLED_BACK and the old hostname must be back.
# Passwords are never printed.

PROG=${OOW_PROG:-/usr/local/opnsense/scripts/OPNsense/OpenWrt/openwrt.py}
PY=/usr/local/bin/python3
VM=${1:-}
PWSRC=${2:-}
PORT=${OOW_PORT:-443}

[ -n "$VM" ] && [ -n "$PWSRC" ] || { echo "usage: sh -s -- <vm-ip> <rpcd-password-file> < vm_e2e_apply.sh" >&2; exit 2; }
[ -f "$PROG" ] || { echo "backend not found: $PROG" >&2; exit 2; }
[ -f "$PWSRC" ] || { echo "rpcd password file missing" >&2; exit 2; }

umask 077
T=$(mktemp -d /tmp/oow-apply.XXXXXX) || exit 2
cleanup() {
    rm -rf "$T"
    rm -f "$PWSRC"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

export OPENWRT_CONFIG="$T/config.xml"
export OPENWRT_RUNDIR="$T/run"
export OPENWRT_LOGFILE="$T/openwrt.log"
BACKEND_DIR=$(dirname "$PROG")
mkdir -p "$OPENWRT_RUNDIR"
chmod 0700 "$OPENWRT_RUNDIR"

UUID=$($PY -I -c 'import uuid; print(uuid.uuid4())')
FAILS=0

pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1${2:+: $2}"; FAILS=$((FAILS + 1)); }

# check <step> <file> <python expression over d>
check() {
    if $PY -I -c '
import json, sys
d = json.load(open(sys.argv[2]))
sys.exit(0 if eval(sys.argv[3]) else 1)
' "$1" "$2" "$3" >/dev/null 2>&1; then pass "$1"; else
        fail "$1" "$($PY -I -c '
import json, sys
try:
    d = json.load(open(sys.argv[1]))
    print("error=%s message=%s" % (d.get("error"), d.get("message")) if "error" in d else "unexpected result: %s" % d.get("status"))
except Exception:
    print("output is not JSON")
' "$2")"
    fi
}

CERT=$($PY "$PROG" probe-cert "$VM" "$PORT" | $PY -I -c 'import json,sys; print(json.load(sys.stdin).get("sha256",""))')
[ ${#CERT} -eq 64 ] || { echo "cannot probe $VM:$PORT" >&2; exit 1; }

$PY -I -c '
import sys
from xml.sax.saxutils import escape
uuid, host, port, pwfile, cert, path = sys.argv[1:7]
pw = open(pwfile).read().strip("\n")
open(path, "w").write("""<?xml version="1.0"?>
<opnsense><OPNsense><openwrt><general><update_check>0</update_check></general>
<devices><device uuid="%s"><enabled>1</enabled><name>oow-e2e</name><host>%s</host>
<port>%s</port><username>opnsense</username><password>%s</password>
<cert_sha256>%s</cert_sha256><description>vm_e2e_apply.sh</description></device></devices>
</openwrt></OPNsense></opnsense>
""" % (uuid, escape(host), port, escape(pw), cert))
' "$UUID" "$VM" "$PORT" "$PWSRC" "$CERT" "$OPENWRT_CONFIG"

echo "os-openwrt apply e2e: device $VM:$PORT, backend $PROG"

# hostname_now: the committed hostname, read with a fresh session
hostname_now() {
    $PY -I - "$BACKEND_DIR" "$UUID" <<'PYEOF'
import sys
sys.path.insert(0, sys.argv[1])
from lib import config, ubus
device = config.load_device(sys.argv[2])
try:
    with ubus.UbusClient(device.host, device.port, device.cert_sha256,
                         device.username, device.password) as client:
        print(client.call("uci", "get", {"config": "system",
                                         "section": "@system[0]",
                                         "option": "hostname"})["value"])
except Exception as exc:
    print("error:%s" % getattr(exc, "code", type(exc).__name__))
PYEOF
}

# apply_hostname <name> <output-file>: through the backend's apply command
apply_hostname() {
    printf '[["system", "@system[0]", "hostname", "%s"]]' "$1" \
        > "$OPENWRT_RUNDIR/changes.json"
    $PY "$PROG" apply "$UUID" "$OPENWRT_RUNDIR/changes.json" > "$2"
}

ORIG=$(hostname_now)
case "$ORIG" in
    ""|error:*) echo "cannot read system.hostname ($ORIG)" >&2; exit 1 ;;
esac

# 1. confirmed change and back
apply_hostname "$ORIG-2" "$T/apply1.json"
check "apply: hostname $ORIG -> $ORIG-2 confirmed" "$T/apply1.json" \
    'd["status"] == "confirmed" and d["changed"][0]["old"] == "'"$ORIG"'" and d["changed"][0]["new"] == "'"$ORIG"'-2"'
[ ! -e "$OPENWRT_RUNDIR/changes.json" ] \
    && pass "apply deleted the changes file" \
    || fail "apply deleted the changes file"
NOW=$(hostname_now)
[ "$NOW" = "$ORIG-2" ] && pass "AP has $ORIG-2" || fail "AP has $ORIG-2" "$NOW"

apply_hostname "$ORIG-2" "$T/apply2.json"
check "apply: the same value again is unchanged" "$T/apply2.json" \
    'd["status"] == "unchanged"'

apply_hostname "$ORIG" "$T/apply3.json"
check "apply: hostname back to $ORIG confirmed" "$T/apply3.json" \
    'd["status"] == "confirmed"'
NOW=$(hostname_now)
[ "$NOW" = "$ORIG" ] && pass "AP has $ORIG again" || fail "AP has $ORIG again" "$NOW"

grep -q "action=set system\..*\.hostname $ORIG->$ORIG-2 result=ok" "$OPENWRT_LOGFILE" \
    && pass "change log: one line per option" \
    || fail "change log: one line per option"

# 2. forced rollback (vm_block.sh drops this router while the hostname is
#    <name>-rb; rpcd restores the old value after 60 s)
if [ "${OOW_ROLLBACK:-0}" = 1 ]; then
    echo "forced rollback: about 80 s"
    START=$(date +%s)
    apply_hostname "$ORIG-rb" "$T/apply4.json"
    echo "      backend answered after $(( $(date +%s) - START )) s"
    check "apply: unreachable AP reports ROLLED_BACK" "$T/apply4.json" \
        'd.get("error") == "ROLLED_BACK"'
    NOW=$(hostname_now)
    [ "$NOW" = "$ORIG" ] && pass "rollback: AP has $ORIG again" \
        || fail "rollback: AP has $ORIG again" "$NOW"
    grep -q "action=set system\..*\.hostname $ORIG->$ORIG-rb result=rolled-back" "$OPENWRT_LOGFILE" \
        && pass "change log: rolled-back" \
        || fail "change log: rolled-back"
fi

echo
if [ "$FAILS" -eq 0 ]; then echo "ALL PASS"; else echo "$FAILS step(s) FAILED"; fi
[ "$FAILS" -eq 0 ]
