#!/bin/bash
# Create the os-openwrt test VM on a Proxmox host (see docs/vm-test.md).
# Run as root on the Proxmox host:   VMID=991 bash vm_create.sh create
#                                    VMID=991 bash vm_create.sh linkup
#
# SAFETY: a stock OpenWrt image answers on 192.168.1.1 and runs a DHCP
# server and router advertisements on its LAN port. On a home LAN that is a
# rogue DHCP server. This script therefore changes the image BEFORE its first
# boot (LAN becomes a DHCP client, dnsmasq and odhcpd are disabled) and
# starts the VM with its network cable unplugged (link_down=1). "linkup"
# plugs it in only after you have checked the VM, see docs/vm-test.md.
set -eu

VMID=${VMID:-991}
NAME=${NAME:-oow-test}
VERSION=${VERSION:-25.12.6}
BRIDGE=${BRIDGE:-vmbr0}
STORAGE=${STORAGE:-local-lvm}
WORK=${WORK:-/var/tmp/oow-image}
PASSFILE=${PASSFILE:-/root/oow-test.pw}
DISKSIZE=${DISKSIZE:-512M}
SSHKEY=${SSHKEY:-/root/.ssh/id_rsa.pub}
BASE=https://downloads.openwrt.org/releases/$VERSION/targets/x86/64
IMG=openwrt-$VERSION-x86-64-generic-ext4-combined.img

die() { echo "error: $*" >&2; exit 1; }

create() {
    [ -e /etc/pve/qemu-server/$VMID.conf ] && die "VM $VMID already exists"
    [ -e "$SSHKEY" ] || die "no public key $SSHKEY (ssh-keygen first)"
    mkdir -p "$WORK"
    cd "$WORK"

    # 1. download and verify
    curl -fsS -o sha256sums "$BASE/sha256sums"
    curl -fsS -o "$IMG.gz" "$BASE/$IMG.gz"
    grep " \*$IMG.gz\$" sha256sums | sha256sum -c -
    gzip -dc "$IMG.gz" > "$IMG" 2>/dev/null || true   # gzip warns about trailing garbage
    [ -s "$IMG" ] || die "decompress failed"

    # 2. grow the image and its root partition (room for luci-ssl)
    truncate -s "$DISKSIZE" "$IMG"
    echo ", +" | sfdisk -q -N 2 "$IMG" >/dev/null 2>&1 || true
    LOOP=$(losetup --find --show -P "$IMG")
    trap 'umount "$WORK/mnt" 2>/dev/null || true; losetup -d "$LOOP" 2>/dev/null || true' EXIT
    e2fsck -fp "${LOOP}p2" >/dev/null || true
    resize2fs "${LOOP}p2" >/dev/null
    mkdir -p mnt
    mount "${LOOP}p2" mnt

    # 3. first-boot settings: the VM must never serve DHCP or keep 192.168.1.1
    mkdir -p mnt/etc/uci-defaults
    cat > mnt/etc/uci-defaults/99-oow-test <<'UCI'
#!/bin/sh
uci -q delete network.lan.ipaddr
uci -q delete network.lan.netmask
uci -q delete network.lan.ip6assign
uci set network.lan.proto='dhcp'
uci -q delete network.globals.ula_prefix
uci commit network
uci set dhcp.lan.ignore='1'
uci -q delete dhcp.lan.dhcpv6
uci -q delete dhcp.lan.ra
uci commit dhcp
uci set system.@system[0].hostname='oow-test'
uci commit system
/etc/init.d/dnsmasq disable
/etc/init.d/odhcpd disable
exit 0
UCI
    chmod 0755 mnt/etc/uci-defaults/99-oow-test

    # Stock OpenWrt gives root over HTTP only the file/uci rights that LuCI
    # needs: not writing /usr/share/rpcd/acl.d, running `rpcd reload` or
    # editing the rpcd config, which the plugin's setup does as root.
    # This test-only ACL adds exactly those rights for root.
    mkdir -p mnt/usr/share/rpcd/acl.d
    cat > mnt/usr/share/rpcd/acl.d/oow-test-root.json <<'ACL'
{
  "oow-test-root": {
    "description": "test VM only: what os-openwrt setup needs from root",
    "read": {
      "ubus": { "uci": ["get"] },
      "uci": ["rpcd"]
    },
    "write": {
      "ubus": { "uci": ["add", "set", "delete", "commit"], "file": ["write", "exec"] },
      "uci": ["rpcd"],
      "file": {
        "/usr/share/rpcd/acl.d/opnsense.json": ["write"],
        "/etc/init.d/rpcd reload": ["exec"]
      }
    }
  }
}
ACL

    # root password: only its hash goes into the image, the clear text only
    # into a root-only file on this host
    if [ ! -s "$PASSFILE" ]; then
        (umask 077; tr -dc 'A-Za-z0-9' </dev/urandom | head -c 24 > "$PASSFILE")
    fi
    chmod 0600 "$PASSFILE"
    HASH=$(openssl passwd -6 -stdin < "$PASSFILE")
    HASH=$HASH awk -F: -v OFS=: '$1=="root"{$2=ENVIRON["HASH"]} {print}' \
        mnt/etc/shadow > mnt/etc/shadow.new
    mv mnt/etc/shadow.new mnt/etc/shadow
    chmod 0600 mnt/etc/shadow

    mkdir -p mnt/etc/dropbear
    chmod 0700 mnt/etc/dropbear
    cat "$SSHKEY" > mnt/etc/dropbear/authorized_keys
    chmod 0600 mnt/etc/dropbear/authorized_keys

    sync
    umount mnt
    losetup -d "$LOOP"
    trap - EXIT

    # 4. VM with the cable unplugged
    qm create "$VMID" --name "$NAME" --memory 256 --cores 1 --ostype l26 \
        --machine q35 --bios seabios --scsihw virtio-scsi-pci \
        --net0 "virtio,bridge=$BRIDGE,link_down=1" --onboot 0 --tags oow-test \
        --description "os-openwrt test VM, disposable; see opnsense-openwrt docs/vm-test.md"
    qm importdisk "$VMID" "$IMG" "$STORAGE" >/dev/null
    qm set "$VMID" --scsi0 "$STORAGE:vm-$VMID-disk-0" --boot order=scsi0 >/dev/null
    qm start "$VMID"
    echo "VM $VMID started with the network link DOWN."
    echo "MAC: $(qm config "$VMID" | sed -n 's/^net0: virtio=\([^,]*\),.*/\1/p')"
    echo "Wait about 40 s, then: VMID=$VMID bash $0 linkup"
}

linkup() {
    net=$(qm config "$VMID" | sed -n 's/^net0: //p')
    case "$net" in virtio=*) ;; *) die "unexpected net0: $net" ;; esac
    new=$(echo "$net" | sed 's/link_down=1/link_down=0/')
    qm set "$VMID" --net0 "$new" >/dev/null
    echo "link up. Find the VM's DHCP address (hostname oow-test, MAC above) in your DHCP server's leases,"
    echo "then check at once that it serves no DHCP:  ssh root@<vm-ip> 'pgrep dnsmasq odhcpd'  (must print nothing)."
    echo "If it does, unplug it again:  qm set $VMID --net0 \"$(echo "$net" | sed 's/link_down=0/link_down=1/')\""
}

case "${1:-}" in
    create) create ;;
    linkup) linkup ;;
    *) die "usage: VMID=... $0 create|linkup" ;;
esac
