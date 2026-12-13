# Manual setup of an access point

The plugin normally sets up an access point itself (SPEC section 5): you confirm the HTTPS certificate and the SSH host key, enter the root password once, and it logs in over SSH and creates a restricted rpcd login `opnsense`. Use this page when that is not possible, for example when SSH password login is off on the access point or you do not want to give the root password to OPNsense. The script below does the same steps 3.1 to 3.4 by hand.

## 1. Run the script on the access point

Log in to the access point as root (`ssh root@<ap>`) and paste the whole block. It is idempotent: running it again replaces the password and keeps one login section.

```sh
#!/bin/sh
# os-openwrt manual setup: restricted rpcd login "opnsense" (SPEC 5, steps 3.1-3.4)
set -e
ACL=/usr/share/rpcd/acl.d/opnsense.json

# 3.1 the ACL (same content as the plugin's acl/opnsense.json)
mkdir -p /usr/share/rpcd/acl.d
cat > "$ACL" <<'EOF'
{
  "opnsense": {
    "description": "OPNsense os-openwrt plugin v3",
    "read": {
      "ubus": {
        "session": ["access"],
        "system": ["board", "info"],
        "iwinfo": ["devices", "info", "assoclist", "freqlist", "txpowerlist", "countrylist"],
        "hostapd.*": ["get_clients", "get_status"],
        "network.wireless": ["status"],
        "luci-rpc": ["getWirelessDevices"],
        "rpc-sys": ["packagelist"],
        "uci": ["get", "changes"],
        "file": ["read"]
      },
      "uci": ["wireless", "system"],
      "file": { "/etc/apk/repositories.d/distfeeds.list": ["read"] }
    },
    "write": {
      "ubus": {
        "uci": ["set", "delete", "revert", "apply", "confirm", "rollback"],
        "system": ["reboot"],
        "file": ["exec"]
      },
      "uci": ["wireless", "system"],
      "file": { "/sbin/wifi up": ["exec"] }
    }
  }
}
EOF
chmod 0644 "$ACL"

# 3.2 random 32-character password and its crypt hash
PW=$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32)
HASH=
if command -v openssl >/dev/null 2>&1; then
    HASH=$(printf '%s\n' "$PW" | openssl passwd -6 -stdin)
fi
# uhttpd -m makes an MD5 crypt hash ($1$); rpcd accepts it. The password is
# briefly visible in the AP's own process list, nowhere else.
[ -n "$HASH" ] || HASH=$(uhttpd -m "$PW")
case "$HASH" in '$'*) ;; *) echo "could not hash the password" >&2; exit 1 ;; esac

# rpcd login section: update the one for username opnsense, else add one.
# read/write must be lists: rpcd ignores them as plain options.
SECS=$(uci -X show rpcd | sed -n "s/^rpcd\.\([^.]*\)\.username='opnsense'$/\1/p")
SEC=$(echo "$SECS" | sed -n 1p)
for extra in $(echo "$SECS" | sed 1d); do uci delete "rpcd.$extra"; done
[ -n "$SEC" ] || SEC=$(uci add rpcd login)
uci set "rpcd.$SEC.username=opnsense"
uci set "rpcd.$SEC.password=$HASH"
uci -q delete "rpcd.$SEC.read" || true
uci -q delete "rpcd.$SEC.write" || true
uci add_list "rpcd.$SEC.read=opnsense"
uci add_list "rpcd.$SEC.write=opnsense"
uci commit rpcd

# 3.3 keep the ACL across firmware upgrades
touch /etc/sysupgrade.conf
grep -qxF "$ACL" /etc/sysupgrade.conf || echo "$ACL" >> /etc/sysupgrade.conf

# 3.4 reload rpcd
/etc/init.d/rpcd reload

echo "rpcd login: opnsense"
echo "password:   $PW"
```

The password is printed once. Copy it now; it is not stored in clear anywhere on the access point.

## 2. Find the certificate fingerprint

The plugin pins the access point's HTTPS certificate by its SHA-256 fingerprint (64 hex characters). On the access point, for the certificate uhttpd uses (`uci get uhttpd.main.cert`, usually `/etc/uhttpd.crt`):

- if `openssl` is installed: `openssl x509 -in /etc/uhttpd.crt -noout -fingerprint -sha256 | cut -d= -f2 | tr -d :` (PEM; add `-inform DER` for a DER file);
- for a DER file without openssl: `sha256sum /etc/uhttpd.crt`. The file is DER if it does not start with `-----BEGIN`.

The **Set up** dialog in OPNsense shows the fingerprint it sees; it must be the same.

The dialog also shows the SSH host key fingerprints. Compare them on the access point with `dropbearkey -y -f /etc/dropbear/dropbear_ed25519_host_key | grep Fingerprint` (and `dropbear_rsa_host_key`); it prints `Fingerprint: SHA256:...` in the same form as the dialog.

## 3. Enter the access point in OPNsense

Services > OpenWrt > Access points > **+**. Fill in name, host and port, then switch on the advanced view and enter:

- **Password**: the password the script printed;
- **Certificate fingerprint**: the 64 hex characters from step 2, without colons.

Save. The access point then works like one set up by the plugin. Do not use the **Set up** button for it unless you want the plugin to replace the password.

## Removing the login from an access point

Deleting an access point in OPNsense only deletes its record. To remove the login from the access point, run there:

```sh
for s in $(uci -X show rpcd | sed -n "s/^rpcd\.\([^.]*\)\.username='opnsense'$/\1/p"); do uci delete "rpcd.$s"; done
uci commit rpcd
rm -f /usr/share/rpcd/acl.d/opnsense.json
sed -i '\#^/usr/share/rpcd/acl.d/opnsense.json$#d' /etc/sysupgrade.conf
/etc/init.d/rpcd reload
```

Sessions the plugin still holds end at their timeout (5 minutes) at the latest.
