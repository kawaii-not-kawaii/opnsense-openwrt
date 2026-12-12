# os-openwrt: specification (version 1)

This turns [PLAN.md](PLAN.md) into something buildable. Where they disagree, this file wins; change both together.

Targets: OPNsense 26.7 (FreeBSD 15.1, Python 3.13) and OpenWrt 25.12 (apk, rpcd, uhttpd-mod-ubus). Older OpenWrt releases with `rpcd` and `uhttpd-mod-ubus` should work but are not tested.

## 1. Terms

- **AP**: an OpenWrt device managed by the plugin.
- **Device record**: one entry in the plugin's model (`config.xml`).
- **Backend**: the Python program `openwrt.py` run through configd.
- **Session**: an rpcd ubus session (`ubus_rpc_session` token).

## 2. Package layout

Upstream plugin conventions (reference: `security/tailscale`, `dns/ddclient` in `opnsense/plugins`).

```
os-openwrt/
  Makefile                      PLUGIN_NAME=openwrt, PLUGIN_VERSION, PLUGIN_COMMENT,
                                PLUGIN_DEPENDS=py${PLUGIN_PYTHON}-urllib3, PLUGIN_MAINTAINER,
                                .include "../../Mk/plugins.mk"
  pkg-descr
  src/etc/inc/plugins.inc.d/openwrt.inc            cron hook, syslog facility
  src/opnsense/mvc/app/models/OPNsense/OpenWrt/
      OpenWrt.php, OpenWrt.xml, ACL/ACL.xml, Menu/Menu.xml
  src/opnsense/mvc/app/controllers/OPNsense/OpenWrt/
      DevicesController.php, DeviceController.php      (pages)
      Api/DevicesController.php                        (device records, setup)
      Api/DeviceController.php                         (live data and changes for one AP)
      Api/UpdatesController.php                        (update check)
      forms/dialogDevice.xml, forms/radio.xml, forms/network.xml, forms/system.xml
  src/opnsense/mvc/app/views/OPNsense/OpenWrt/devices.volt, device.volt
  src/opnsense/scripts/OPNsense/OpenWrt/
      openwrt.py                (CLI entry point, one subcommand per configd action)
      lib/ubus.py               (HTTPS JSON-RPC client, sessions, pinning)
      lib/apply.py              (apply with rollback)
      lib/clients.py            (client list and router-side names)
      lib/updates.py            (update check)
      acl/opnsense.json         (rpcd ACL installed on each AP)
  src/opnsense/service/conf/actions.d/actions_openwrt.conf
  src/opnsense/service/templates/OPNsense/Syslog/local/openwrt.conf
  src/opnsense/www/js/widgets/OpenWrt.js, Metadata/OpenWrt.xml
  tests/                         (fake AP, unit tests, VM end-to-end script)
tools/build-pkg.sh               (standalone build without the opnsense/plugins tree)
```

## 3. Model

Mount `//OPNsense/openwrt`, class `OPNsense\OpenWrt\OpenWrt`.

```
general
  update_check          BooleanField, default 1     daily update check on/off
devices.device          ArrayField
  enabled               BooleanField, default 1
  name                  TextField, required, unique  shown everywhere
  host                  HostnameField (IP or hostname), required
  port                  PortField, default 443
  username              TextField, default "opnsense"
  password              UpdateOnlyTextField          generated at setup, never returned by the API
  cert_sha256           TextField                    pinned certificate, 64 hex chars, set by setup or "trust new certificate"
  description           DescriptionField
```

Runtime data (status, clients, update results) is never stored in the model. The backend caches it under `/var/db/openwrt/` (update results) and `/var/run/openwrt/` (sessions, short-lived status), root-only, mode 0600.

The backend reads `password` from `config.xml` directly (UpdateOnlyTextField returns an empty string through the model).

## 4. Talking to an AP

### 4.1 Transport

- HTTPS POST to `https://<host>:<port>/ubus`, JSON-RPC 2.0, method `call`, params `[session, object, method, args]`.
- Library: `urllib3` (no `requests`), timeout 5 s connect / 15 s read, no retries on writes.
- Certificate: no CA verification; the leaf certificate's SHA-256 fingerprint must equal `cert_sha256` (`urllib3` `assert_fingerprint`). A mismatch is error `CERT_CHANGED`; the plugin never falls back to an unpinned connection.

### 4.2 Sessions

- `session login {username, password, timeout: 300}`; the token is cached in `/var/run/openwrt/<uuid>.session` and reused until rpcd answers "access denied" (expired), then the backend logs in once more.
- Each change (§6) uses a fresh session.

### 4.3 Errors

The backend always prints JSON. Failures are `{"error": CODE, "message": text}` with:

| Code | Meaning | Shown to the user as |
|---|---|---|
| `UNREACHABLE` | connect or read timeout, refused | "Offline" |
| `CERT_CHANGED` | fingerprint differs | "Certificate changed" + button "Trust new certificate" |
| `AUTH_FAILED` | login rejected | "Login rejected: run setup again" |
| `ACL_DENIED` | rpcd refused a call the ACL should allow | "AP permissions out of date: run setup again" |
| `ROLLED_BACK` | change undone by the rollback timer (§6) | "Change rolled back: AP stopped answering" |
| `INVALID` | value failed validation | field-level message |
| `UBUS_ERROR` | any other ubus status code | message with object, method and code |
| `BUSY` | another change to the same AP is running (lock file, §6), or a change from another session waits for confirmation on the AP | "Another change is in progress" |

### 4.4 Permissions on the AP

The plugin logs in as a restricted rpcd user whose ACL (`/usr/share/rpcd/acl.d/opnsense.json`, shipped in the package and copied during setup) allows only:

```json
{
  "opnsense": {
    "description": "OPNsense os-openwrt plugin",
    "read": {
      "ubus": {
        "session": ["access"],
        "system": ["board", "info"],
        "iwinfo": ["devices", "info", "assoclist", "freqlist", "txpowerlist", "countrylist"],
        "hostapd.*": ["get_clients", "get_status"],
        "network.wireless": ["status"],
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
        "network.wireless": ["up", "down"],
        "system": ["reboot"]
      },
      "uci": ["wireless", "system"]
    }
  }
}
```

The ACL file carries a version (`"description": "... v1"`); setup always writes the shipped file, so a newer package replaces it on the next setup. rpcd matches ACL objects and methods with `fnmatch()` (rpcd `session.c`, `uh_foreach_matching_acl`), so `hostapd.*` covers every `hostapd.<ifname>` object.

## 5. Adding a device (setup)

1. **Form**: name, host, port, root password (this field is not part of the model and is never saved).
2. **Certificate**: `openwrt.py probe-cert <host> <port>` connects without verification and returns the SHA-256 fingerprint, subject and expiry. The dialog shows them and asks "Trust this certificate?".
3. **Setup** (`openwrt.py setup <uuid> <password-file> <cert_sha256>`), using a root session that exists only for these steps and is pinned to the fingerprint the user confirmed (no connection, and so no root password, goes to an unconfirmed certificate):
   1. `file write /usr/share/rpcd/acl.d/opnsense.json` with the shipped ACL.
   2. Generate a random 32-character password; hash it on the router (`openssl passwd -6 -stdin`); create or update the rpcd login section with `username=opnsense` (`uci` on config `rpcd`: `username=opnsense`, `password=<hash>`, lists `read=opnsense`, `write=opnsense`; rpcd ignores `read`/`write` unless they are lists), commit. Extra sections for the same username are deleted.
   3. Append `/usr/share/rpcd/acl.d/opnsense.json` to `/etc/sysupgrade.conf` if missing.
   4. Restart rpcd (`file exec /etc/init.d/rpcd reload`), destroy the root session.
   5. Log in as `opnsense` and call `system board` to prove it works.
   6. Save `username`, `password`, `cert_sha256` in the device record. The backend prints them as JSON (`{"status": "ok", "username", "cert_sha256", "board": {hostname, model, release}, "password"}`) and the API controller stores them through the model, so config locking and history apply; the password never goes back to the browser.
4. **Passing the root password**: the API controller writes it to a fresh file in `/var/run/openwrt/` (mode 0600) and passes only the file path to configd; the backend reads and deletes the file before connecting. The root password is never logged, stored in the model or put on a command line.
5. **Trust new certificate**: probe again, show the new fingerprint, save on confirmation (`openwrt.py trust-cert <uuid> <cert_sha256>` checks that a fresh probe still shows it, without logging in). Logged.
6. **Manual fallback**: `docs/manual-setup.md` gives a shell script for the AP doing steps 3.1–3.4 and printing the password to paste into OPNsense.
7. **Deleting a device** removes only the device record. The page tells the user how to remove the `opnsense` login from the AP.

## 6. Changing settings (apply with rollback)

Every write follows this sequence (`lib/apply.py`):

1. Fresh session (never the cached one, and no silent re-login: staged changes and the pending apply belong to the session). `uci revert` for the configs touched (drops stale staged changes of this session).
2. `uci get` the sections (`@type[n]` names are resolved to the real section name), then `uci set` for each changed option and `uci delete` for options set to null (staged in the session, nothing applied yet). Only options whose value differs from the AP's current value are sent; if none differs, nothing is sent and the result is `{"status": "unchanged"}`.
3. `uci apply {rollback: true, timeout: 60}`: rpcd commits the session's changes, reloads the services and arms its rollback timer.
4. Poll `system board` every 2 s, up to 45 s, on the same session. The first success → `uci confirm`. Wi-Fi reloads do not drop the wired path, so the AP normally answers within a few seconds. A confirm answered with "no data" means the timer already fired: go to step 5's check.
5. No answer by 45 s → stop; rpcd rolls back by itself at 60 s. Wait until 75 s, then read the options with a new session (rpcd puts the changes back into the applying session's staging): old values → `ROLLED_BACK`; new values or a mix → `UBUS_ERROR` "check the AP"; no answer → `UNREACHABLE` "state unknown". The restored staging of the applying session is reverted.
6. Log one line per changed option (§10), then one result line `<n> option(s)`.

Result: `{"status": "confirmed" | "unchanged", "changed": [{config, section, option, old, new}]}`; values of secret options (`key`, `key1`..`key4`, `*_password`, `*_secret`, `*_psk`, ...) are `"********"`.

Only one change per AP at a time: a lock file `/var/run/openwrt/<uuid>.lock` (`flock`, non-blocking); a second request gets `BUSY` "another change is in progress". rpcd itself allows one pending apply: while another session's apply waits for confirmation, rpcd refuses `uci revert` and `uci apply` with "permission denied", which the backend reports as `BUSY` too (a `uci confirm` from its own session answers "no data" when nothing is pending, which tells this apart from a missing ACL).

rpcd behaviour this relies on (openwrt/rpcd `uci.c`): per-session delta directories (`rpc_uci_set_savedir`), `rpc_uci_apply` (snapshot, commit, reload, timer; `NO_DATA` with nothing staged, `PERMISSION_DENIED` while an apply is pending), `rpc_uci_confirm` (`NO_DATA` when nothing is pending), `rpc_uci_do_rollback` (restores the snapshot and the session's deltas), `rpc_uci_revert_commit` (refused while an apply is pending).

Backend command (configd action `apply`): `openwrt.py apply <uuid> <changes-file>`, the file a JSON list of `[config, section, option, value]` (value a string, a list for list options, or null to delete), directly in `/var/run/openwrt/`; it is read and deleted before connecting, since it can hold a Wi-Fi key.

## 7. Settings

All values are read live from `uci get` and validated against the AP's own lists from `iwinfo` before writing.

### 7.1 Radios (`wifi-device` sections)

| Field | UCI option | Allowed values |
|---|---|---|
| Enabled | `disabled` (inverted) | on/off |
| Band | `band` | read-only |
| Channel | `channel` | `auto` or a channel from `iwinfo freqlist` for that radio, excluding `restricted` entries |
| Channel width | `htmode` | values in `iwinfo info.htmodes` |
| Transmit power | `txpower` | empty (driver default) or a dBm value from `iwinfo txpowerlist` |
| Country | `country` | codes from `iwinfo countrylist` |

The radio's `iwinfo` device is found through `network.wireless status` (section → ifname); a radio with no interface up shows its UCI values and an empty choice list with a note.

### 7.2 Networks (`wifi-iface` sections with `mode=ap`)

| Field | UCI option | Rules |
|---|---|---|
| Enabled | `disabled` (inverted) | |
| SSID | `ssid` | 1–32 bytes |
| Radios | `device` | one radio per section (OpenWrt model); to put an SSID on both bands the user keeps one section per radio |
| Encryption | `encryption` | `psk2`, `psk-mixed`, `sae`, `sae-mixed`, `owe`, `none` |
| Password | `key` | 8–63 characters for PSK/SAE modes; hidden, "show" button; sent only when typed; blank keeps the current key |
| Hidden | `hidden` | on/off |

Other options in these sections (for example `hostapd_bss_options`, `network`, roaming settings) are never touched. Adding or deleting networks is out of scope for version 1.

### 7.3 System

- Hostname: `system.@system[0].hostname`, RFC 1123 label. Uses §6.
- Reboot: `system reboot`, after a confirmation dialog. Logged.
- Restart Wi-Fi: `network.wireless down` then `up`, after a confirmation dialog. Logged.

## 8. Connected clients

`openwrt.py clients <uuid>` returns, per client:

| Field | Source |
|---|---|
| MAC | `hostapd.<ifname> get_clients` keys |
| Hostname, IPv4 | router: `configctl dnsmasq list leases` (by MAC), then `configctl interface list arp json` |
| IPv6 | router: `configctl interface list ndp` (by MAC; global addresses only) |
| Network (SSID), band | the `wifi-iface` / radio of `<ifname>` |
| Signal | `get_clients.signal` (dBm) |
| Link speed down/up | `iwinfo assoclist` `tx.rate` / `rx.rate` (kbit/s → Mbit/s), plus width and standard (HE/VHT/HT) |
| Connected time | `assoclist.connected_time` (s) |
| Bytes down/up | `get_clients.bytes.tx` / `bytes.rx` (AP perspective: tx = to the client) |
| Sample time | backend timestamp (ms) |

"Current usage" is computed in the browser: the Clients tab polls every 5 s while visible and divides the byte difference by the time difference. The first sample shows "–". Nothing is polled when the tab is hidden or closed. Clients are read-only.

Randomised per-network MACs are shown as they are; names still come from the router's DHCP leases.

## 9. Firmware updates

Checked from the router; the AP only answers `system board`, `rpc-sys packagelist` and `file read distfeeds.list`.

1. **Release**: fetch `https://downloads.openwrt.org/.versions.json`. Compare the AP's `board.release.version`:
   - newer version in the same series (for example 25.12.6 → 25.12.7): **update available**;
   - newer series (`stable_version` is a newer major): **new release series available**;
   - snapshots and unknown versions: "not checked".
2. **Standard image or custom build**: `rpc-sys packagelist {all: false}` returns the apk world, which on a stock image already holds every top-level package of the image (busybox, kmod-*, luci-*, ...), so it cannot be compared with `default_packages` alone. Fetch the target manifest of the installed release, `https://downloads.openwrt.org/releases/<version>/targets/<target>/openwrt-<version>-<target with / as ->.manifest` (lines `name - version`), and `.../profiles.json` of the same directory. The profile is found by `board_name` in `supported_devices`, else `board_name` with `,` → `_`. Stock set = manifest names + profile `device_packages` (minus entries starting with `-`). Manifest library names carry an ABI suffix that the world does not (`libubox20260213` vs `libubox`): an installed name is stock when it equals a stock name or a stock name is it plus trailing digits. Extra packages = world minus the stock set. None → "standard image"; otherwise "custom build (N extra packages)" with the list. No profile or manifest → not checked.
3. **Package updates**: for each feed in the AP's `distfeeds.list`, fetch the feed's `index.json` (same path with `packages.adb` → `index.json`; contains `{"packages": {name: version}}`; names are matched with the same ABI-suffix rule). Packages whose installed version differs from the feed's version are listed as updatable.
4. Results go to `/var/db/openwrt/updates.json` with a timestamp per device.
5. Schedule: daily at a random minute between 03:00 and 05:00, through `openwrt_cron()` in `openwrt.inc`, when `general.update_check` is on. A "Check now" button runs it for one device.
6. HTTP fetches use the router's normal proxy settings, a 20 s timeout, and are cached for one hour (several APs on one target fetch once).

## 10. Change log

- Program name `openwrt`, via Python `syslog` (`LOG_LOCAL4`), filter `src/opnsense/service/templates/OPNsense/Syslog/local/openwrt.conf` → `/var/log/openwrt/`, menu entry "Log File" (`/ui/diagnostics/log/core/openwrt`).
- Format: `device=<name> action=<set|reboot|wifi-restart|setup|trust-cert|update-check> <details> result=<ok|rolled-back|error:<code>>`.
- `set` details: `wireless.radio1.channel 36->44`. Passwords: `wireless.default_radio1.key changed`.
- Never logged: root password, rpcd password, Wi-Fi keys, session tokens.

## 11. API

All under `/api/openwrt/`, POST for changes, JSON in and out.

| Endpoint | Purpose |
|---|---|
| `devices/search_device`, `get_device/<uuid>`, `add_device`, `set_device/<uuid>`, `del_device/<uuid>`, `toggle_device/<uuid>` | device records (ApiMutableModelControllerBase) |
| `devices/probe_cert` | `{host, port}` → fingerprint, subject, expiry |
| `devices/setup/<uuid>` | `{root_password}` → runs §5 |
| `devices/trust_cert/<uuid>` | `{cert_sha256}` → saves after a fresh probe matches |
| `devices/overview` | all devices: online, model, firmware, client count, update status (cached ≤ 60 s) |
| `device/status/<uuid>` | board, system info, radios, networks (read-only view) |
| `device/clients/<uuid>` | §8 |
| `device/get_wireless/<uuid>` | radios and networks with their allowed values |
| `device/set_radio/<uuid>/<section>`, `device/set_network/<uuid>/<section>` | §6 |
| `device/set_system/<uuid>` | hostname |
| `device/reboot/<uuid>`, `device/wifi_restart/<uuid>` | §7.3 |
| `updates/status`, `updates/check/<uuid>` | §9 |

Each live endpoint runs one configd action (`configctl openwrt <action> <uuid> ...`); configd `cache_ttl` is 60 s for `overview` and 0 for the others.

## 12. Interface

- **Menu**: Services › OpenWrt › Devices (`/ui/openwrt/devices`), Log File. The device page `/ui/openwrt/device/<uuid>` is reached from the Devices list (hidden menu entry for the ACL).
- **ACL**: `page-services-openwrt`, patterns `ui/openwrt/*`, `api/openwrt/*`.
- **Devices**: grid with name, host, status (Online / Offline / Certificate changed / Login rejected), model, firmware, clients, update; Add opens the setup dialog (§5).
- **Device page** tabs:
  - **Overview**: model, firmware, uptime, load, memory, radios (band, channel, width, power, clients) and networks.
  - **Radios**, **Networks**: forms per section, one Save per section (§6), with a progress state "Applying… / Confirmed / Rolled back".
  - **Clients**: §8 table, sortable, 5 s refresh while visible.
  - **System**: hostname, Reboot, Restart Wi-Fi, update status with "Check now", certificate fingerprint with "Trust new certificate".
- **Widget** `OpenWrt` (BaseTableWidget): one row per device: name, status, clients, update. Uses only `devices/overview`, so it never polls APs more than once a minute.

## 13. Security

- Root passwords are used once for setup (§5) and never stored or logged.
- The rpcd password is random, per AP, stored only in `config.xml` (and so in the router's config backups, like other OPNsense secrets).
- Certificates are pinned; there is no "ignore certificate" option.
- The AP ACL grants no shell access beyond reading one feed list file, and no access to configs other than `wireless` and `system`.
- The API is reachable only with the `page-services-openwrt` privilege.

## 14. Testing

1. **Unit tests** (`python3 -m unittest`, stdlib only) against `tests/fake_ap.py`, an HTTPS server that imitates rpcd: session login and expiry, ACL denials, `uci` staging, apply/confirm/rollback timing, `iwinfo` and `hostapd` data, a switched certificate, an unreachable host. Required cases: pinning failure, expired session re-login, rollback path, password never in logs, only changed options sent.
2. **VM end-to-end**: `tests/vm_e2e.sh` against an OpenWrt x86-64 VM (same release as the APs): setup, read-only calls, a change to `system.hostname` with confirm, a change that is forced to roll back (firewall rule dropping the router during apply; `tests/vm_e2e_apply.sh` with `tests/vm_block.sh`), update check. No Wi-Fi hardware: radio settings are checked through `uci` only.
3. **Real AP**: read-only first (overview, clients), then one transmit power change with confirm; the AP's own LuCI must show the same values.

## 15. Not in version 1

Network interfaces, VLANs, firewall, packages, adding or removing networks, running upgrades, applying one change to several APs, usage history, client kick/block.
