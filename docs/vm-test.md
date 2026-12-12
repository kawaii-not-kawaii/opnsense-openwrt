# Test VM and end-to-end script

A disposable OpenWrt x86-64 VM (same release as the access points) and `os-openwrt/tests/vm_e2e.sh`, which exercises the installed backend against it (SPEC 14.2). No Wi-Fi hardware is needed.

## Danger: a stock OpenWrt image is a rogue router

A stock image boots with LAN `192.168.1.1/24`, a DHCP server (dnsmasq) and IPv6 router advertisements (odhcpd). On a home LAN that breaks the network for every device. Never attach a stock image to your LAN. `os-openwrt/tests/vm_create.sh` therefore:

1. edits the image before its first boot: `/etc/uci-defaults/99-oow-test` makes LAN a DHCP client, sets `dhcp.lan.ignore=1`, disables `dnsmasq` and `odhcpd`, sets the hostname `oow-test`;
2. creates the VM with its network cable unplugged (`link_down=1`) and starts it;
3. you plug the cable in (`linkup`) only after the first boot has finished, and check at once that the VM runs no DHCP server.

## Create the VM

Needs a Proxmox host with a bridge to the LAN, root SSH to it, `curl`, `sfdisk`, `e2fsck`, `resize2fs`, `openssl`, and an SSH key pair for root on that host (`/root/.ssh/id_rsa.pub`; the VM accepts it).

```sh
scp os-openwrt/tests/vm_create.sh root@<proxmox-host>:/root/
ssh root@<proxmox-host>
qm status <vm-id>                      # must say "does not exist"; pick a free id otherwise
VMID=<vm-id> bash /root/vm_create.sh create
```

Variables (defaults in brackets): `VMID` [991], `NAME` [oow-test], `VERSION` [25.12.6], `BRIDGE` [vmbr0], `STORAGE` [local-lvm], `DISKSIZE` [512M], `PASSFILE` [/root/oow-test.pw], `SSHKEY` [/root/.ssh/id_rsa.pub].

What `create` does: downloads `openwrt-<version>-x86-64-generic-ext4-combined.img.gz` from downloads.openwrt.org, verifies it against the release's `sha256sums`, grows the image to 512 MB (room for packages), mounts the root partition on a loop device and writes into it:

- the `99-oow-test` first-boot script above;
- the root password hash and `/etc/dropbear/authorized_keys` (your key).

rpcd stays stock: the plugin's setup works over SSH (SPEC 5), so the VM needs no extra rpcd rights.

It then creates VM `<vm-id>` (256 MB, 1 vCPU, SeaBIOS, virtio NIC on the bridge, disk on `STORAGE`, no autostart, tag `oow-test`) with the NIC link down, and prints the MAC address.

The root password is generated on the Proxmox host into a root-only file (`PASSFILE`, mode 0600) and only its hash goes into the image. Do not print it or commit it.

### Plug the cable in

Wait about 40 seconds (first boot), then:

```sh
VMID=<vm-id> bash /root/vm_create.sh linkup
```

The VM now asks the LAN's DHCP server for an address. It has hostname `oow-test` and the MAC address printed by `create`.

**Immediately** check that it serves no DHCP, from the Proxmox host (see the next section for the address):

```sh
ssh root@<vm-ip> 'pgrep -l dnsmasq; pgrep -l odhcpd; echo checked'     # must print only "checked"
```

If a process is listed, unplug it at once: `qm set <vm-id> --net0 virtio=<mac>,bridge=<bridge>,link_down=1`.

### Find its address

Look at the DHCP server's leases for the hostname `oow-test` or the MAC. On OPNsense with dnsmasq: `ssh root@<router> sh -s <<'E'` / `configctl dnsmasq list leases` / `E` (the root shell is csh: always pipe into `sh -s`). The address can change when the lease expires; a DHCP reservation for the MAC avoids that.

### What the image already has

The release image ships `uhttpd`, `uhttpd-mod-ubus`, `rpcd` and `luci-ssl`, so HTTPS on port 443 with a self-signed certificate works at first boot. Nothing had to be installed. If a future image lacks it: `apk add luci-ssl` on the VM, then `/etc/init.d/uhttpd restart`.

## Run the end-to-end script

The script runs on the OPNsense router with the plugin installed, and uses the installed backend `/usr/local/opnsense/scripts/OPNsense/OpenWrt/openwrt.py`. It never touches `/conf/config.xml`: it builds a temporary device record, points the backend at temporary paths (`OPENWRT_CONFIG`, `OPENWRT_RUNDIR`, `OPENWRT_UPDATES`, `OPENWRT_LOGFILE`) and deletes everything at the end, so no device record is left behind. The VM keeps the `opnsense` rpcd login, which a re-run replaces.

Copy the root password to the router, then run the script (the password file is deleted by the script; do not echo the password):

```sh
ssh root@<proxmox-host> 'cat /root/oow-test.pw' | ssh root@<router> 'umask 077; cat > /tmp/oow.pw'
ssh root@<router> sh -s -- <vm-ip> /tmp/oow.pw < os-openwrt/tests/vm_e2e.sh
```

To test a working copy instead of the installed package, copy `os-openwrt/src/opnsense/scripts/OPNsense/OpenWrt/` to a directory on the router and set `OOW_PROG=<dir>/openwrt.py` (and `OOW_TMPDIR=<dir>` to keep the temporary files there too).

Steps (one `PASS` or `FAIL` line each; exit status 0 only if all pass): `version`; `probe-cert` (64-hex fingerprint, subject, expiry); `probe` (also the SSH host key fingerprints); `setup` with a wrong host key fingerprint (`HOSTKEY_CHANGED`, root password file consumed); `setup` over SSH (returns `opnsense` login, both fingerprints, board; ssh runs through a wrapper that waits 1.5 s, so the `ps -axwwe` sampler (every 50 ms) always catches it, and the root password must never show; no askpass or known_hosts file is left and neither log nor output holds the password); `board` with the generated login; `setup` again (idempotent: a new password that works); `check-updates <uuid>` and `update-status` (needs internet access from the router); and the restricted login: `uci get system` is allowed, while `uci get network`, `file read /etc/passwd` and `file exec` are refused with `ACL_DENIED`. After a run the VM has exactly one `opnsense` login section (`uci -X show rpcd` on the VM).

## Apply with rollback

`os-openwrt/tests/vm_e2e_apply.sh` tests SPEC 6 against the VM. It needs the `opnsense` rpcd login on the VM (from `vm_e2e.sh`'s setup or `docs/manual-setup.md`) and a file on the router with its password (deleted by the script). Steps: `system.hostname` to `<hostname>-2` confirmed, the same value again `unchanged`, back to `<hostname>` confirmed, change log lines. With `OOW_ROLLBACK=1` it then changes the hostname to `<hostname>-rb` while the VM drops the router's packets: the backend must answer `ROLLED_BACK` after about 75 s and the old hostname must be back.

The drop comes from `os-openwrt/tests/vm_block.sh`, which runs on the VM: it waits until the hostname is the trigger name, drops the router's address in its own nftables table `oowblock` for 70 s (longer than the 45 s verify window, so rpcd's 60 s timer fires), then removes the table. It gives up after 400 s if the trigger never comes. Arm it from the Proxmox host just before the run (`<router-ip>` is the router's address on the VM's LAN):

```sh
ssh root@<proxmox-host> "ssh root@<vm-ip> 'cat > /tmp/vm_block.sh; setsid sh /tmp/vm_block.sh <router-ip> oow-test-rb 70 400 </dev/null >/tmp/vm_block.log 2>&1 &'" < os-openwrt/tests/vm_block.sh
ssh root@<router> 'env OOW_ROLLBACK=1 sh -s -- <vm-ip> /tmp/oow-rpcd.pw' < os-openwrt/tests/vm_e2e_apply.sh
```

`OOW_PROG=<path>` runs another copy of the backend instead of the installed one, for example the work tree's `src/opnsense/scripts/OPNsense/OpenWrt` copied to the router's `/tmp`. Afterwards `nft list tables` on the VM must not show `oowblock`.

## Destroy and recreate

```sh
qm stop <vm-id>; qm destroy <vm-id> --purge
rm -rf /var/tmp/oow-image             # downloaded image and work files
```

Then create it again as above (the password file is reused, so the router's copy step is unchanged). Remove the old host key if the address is reused: `ssh-keygen -R <vm-ip>` (the plugin's setup itself never uses a known_hosts file: it asks you to confirm the fingerprint). Never reuse the VM id of a machine you did not create for this purpose.
