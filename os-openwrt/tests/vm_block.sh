#!/bin/sh
# Forced rollback helper for vm_e2e.sh (docs/vm-test.md). Runs ON THE TEST VM.
#
#   sh vm_block.sh <router-ip> <trigger-hostname> [hold-seconds] [expire-seconds]
#
# Waits until system.hostname is <trigger-hostname> (the change vm_e2e.sh
# applies), then drops every packet from <router-ip> for hold-seconds
# (default 70: longer than the backend's 45 s verify window, so rpcd's 60 s
# rollback timer fires) and removes the rule again. Gives up after
# expire-seconds (default 400) if the trigger never comes. The rule lives in
# its own nftables table "oowblock" and is removed on exit, HUP, INT, TERM.

ROUTER=${1:?router ip}
TRIGGER=${2:?trigger hostname}
HOLD=${3:-70}
EXPIRE=${4:-400}

unblock() { nft delete table inet oowblock 2>/dev/null; }
trap 'unblock; exit 0' HUP INT TERM
trap unblock EXIT

end=$(( $(date +%s) + EXPIRE ))
while [ "$(date +%s)" -lt "$end" ]; do
    if [ "$(uci -q get system.@system[0].hostname)" = "$TRIGGER" ]; then
        nft add table inet oowblock
        nft add chain inet oowblock input \
            '{ type filter hook input priority -400; policy accept; }'
        nft add rule inet oowblock input ip saddr "$ROUTER" drop
        echo "$(date +%T) blocked $ROUTER for $HOLD s"
        sleep "$HOLD"
        unblock
        echo "$(date +%T) unblocked; hostname now $(uci -q get system.@system[0].hostname)"
        exit 0
    fi
    sleep 1
done
echo "$(date +%T) trigger never came; nothing blocked"
