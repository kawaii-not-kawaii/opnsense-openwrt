# os-openwrt: specification (version 1)

This turns [PLAN.md](PLAN.md) into something buildable. Where they disagree, this file wins; change both together.

Targets: OPNsense 26.7 (FreeBSD 15.1, Python 3.13) and OpenWrt 25.12 (apk, rpcd, uhttpd-mod-ubus). Older OpenWrt releases with `rpcd` and `uhttpd-mod-ubus` should work but are not tested.

## 1. Terms

- **AP** (access point): an OpenWrt device managed by the plugin. The interface says "access point"; "clients" are the Wi-Fi stations connected to one.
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
      DevicesController.php, DeviceController.php,
      ClientsController.php                            (pages)
      Api/DevicesController.php                        (device records, setup)
      Api/DeviceController.php                         (live data and changes for one AP)
      Api/UpdatesController.php                        (update check)
      forms/dialogDevice.xml   (device record; the device page builds its forms from get_wireless)
  src/opnsense/mvc/app/views/OPNsense/OpenWrt/devices.volt, device.volt, clients.volt,
      clients_table.volt       (clients table shared by the Clients tab and the Clients page)
  src/opnsense/scripts/OPNsense/OpenWrt/
      openwrt.py                (CLI entry point, one subcommand per configd action)
      lib/ubus.py               (HTTPS JSON-RPC client, sessions, pinning)
      lib/config.py             (device records from config.xml)
      lib/errors.py             (error codes, §4.3)
      lib/setup.py, lib/ssh.py  (setup over SSH, host key probe; SPEC 5)
      lib/apply.py              (apply with rollback)
      lib/changelog.py          (change log lines, §10)
      lib/status.py, lib/overview.py  (device page status, Devices list and widget)
      lib/system.py             (hostname, reboot, Wi-Fi restart)
      lib/clients.py            (client list and router-side names)
      lib/wireless.py           (Radios and Networks: allowed values, validation)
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
  ssh_hostkey_sha256    TextField, optional          SSH host key confirmed at the last setup ("SHA256:" + 43 base64 chars, as ssh-keygen -l prints it)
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
| `HOSTKEY_CHANGED` | setup: the AP's SSH host key is not the one the user confirmed | "SSH host key changed: probe again" |
| `AUTH_FAILED` | login rejected | "Login rejected: run setup again" |
| `ACL_DENIED` | rpcd refused a call the ACL should allow | "AP permissions out of date: run setup again" |
| `ROLLED_BACK` | change undone by the rollback timer (§6) | "Change rolled back: AP stopped answering" |
| `INVALID` | value failed validation | field-level message |
| `UBUS_ERROR` | any other ubus status code | message with object, method and code |
| `BUSY` | another change to the same AP is running (lock file, §6), or a change from another session waits for confirmation on the AP | "Another change is in progress" |
| `INTERNAL` | unexpected exception in the backend (a bug) | message; details in the system log |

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
```

The ACL file carries a version (`"description": "... v3"` today); setup always writes the shipped file, so a newer package replaces it on the next setup, and a login set up with an older version gets `ACL_DENIED` for the calls it lacks ("run setup again"). rpcd matches ACL objects and methods with `fnmatch()` (rpcd `session.c`, `uh_foreach_matching_acl`), so `hostapd.*` covers every `hostapd.<ifname>` object.

Wireless state is read with `network.wireless status`. On OpenWrt 25.12 netifd's `network.wireless` is a ucode object that rejects arguments it does not declare, and uhttpd adds `ubus_rpc_session` to every call over HTTPS, so the call fails with ubus status 2 (`INVALID_ARGUMENT`); the backend then asks `luci-rpc getWirelessDevices`, which answers the same per-radio shape (plus iwinfo data) and accepts the extra argument. Older netifd answers the first call. Both answers include each interface's Wi-Fi `key`; fields are copied by name, so it never reaches the output. The same ucode restriction rules out `network.wireless up`/`down`, so Restart Wi-Fi (§7.3) runs `/sbin/wifi up` through rpcd `file exec`. rpcd checks exec as `session access` on scope `file`, function `exec`, objects matched with `fnmatch()` (`file.c`, `rpc_file_exec_run`): first against the canonical command path alone; if that is not granted and `params` was sent, against the path followed by each string parameter, joined by single spaces. The ACL grants only the string `/sbin/wifi up`, so the bare path fails and exactly these arguments pass; `/sbin/wifi` alone, `/sbin/wifi down`, `/sbin/wifi config` or extra arguments are refused. rpcd grants a scope's entries from the `read` or `write` table alike when the login holds that permission for the group (`session.c`, `rpc_login_setup_acl_file`); the entry lives under `write` because running it changes state, as in LuCI's own ACLs.

## 5. Adding an access point (setup)

A stock OpenWrt root session over HTTP ubus has only the rights LuCI's ACL files grant: it may not write `/usr/share/rpcd/acl.d/` or the uci config `rpcd`. Setup therefore logs in once over SSH as root (dropbear allows root password login by default) and uses ubus only afterwards, as the restricted user.

1. **Form**: name, host, port (the model); the setup dialog adds the root password and the SSH port (default 22), which are not part of the model and never saved.
2. **Probe**: `openwrt.py probe <host> <https-port> <ssh-port>` returns the HTTPS certificate (SHA-256 fingerprint, subject, expiry, as `probe-cert`) and the SSH host keys (`ssh-keyscan -t ed25519,ecdsa,rsa`), each as `{"type", "sha256"}` with the fingerprint in `ssh-keygen -l` form (`SHA256:` + unpadded base64 of the SHA-256 of the key blob). The dialog shows both and asks "Trust and set up". Setup uses one host key: ed25519, else ecdsa, else rsa.
3. **Setup** (`openwrt.py setup <uuid> <password-file> <cert_sha256> <ssh_hostkey_sha256> [ssh-port]`). Both fingerprints are required. Before the root password goes anywhere, the backend probes the certificate again (`CERT_CHANGED` if it differs) and scans the host keys again (`HOSTKEY_CHANGED` if none has the confirmed fingerprint).

   *SSH connection.* It runs the system OpenSSH client (`/usr/local/bin/ssh` on OPNsense) as `ssh -F /dev/null -T -p <port> -l root <host> '/bin/sh -s'` with `StrictHostKeyChecking=yes`, `UserKnownHostsFile=<temporary file holding only the confirmed key>` (under a `HostKeyAlias`), `GlobalKnownHostsFile=/dev/null`, `HostKeyAlgorithms` limited to that key's type, `PreferredAuthentications=password,keyboard-interactive`, `PubkeyAuthentication=no`, `NumberOfPasswordPrompts=1`, `ConnectTimeout=8`. A different host key stops ssh at key exchange, before authentication (`HOSTKEY_CHANGED`); a rejected password is `AUTH_FAILED`.

   *Root password.* It reaches ssh only through `SSH_ASKPASS` with `SSH_ASKPASS_REQUIRE=force` (OpenSSH 8.4 or later): a two-line askpass script that `cat`s a mode 0600 file, both in a private 0700 directory in `/var/run/openwrt/` that is deleted when ssh ends. It is never in argv, an environment value, a log or the model.

   *Steps.* 1 to 4 are one script sent to ssh on stdin (POSIX sh, `set -e`, idempotent); 5 and 6 run on the router:

   1. Write `/usr/share/rpcd/acl.d/opnsense.json` (the shipped ACL, in a quoted here-document), mode 0644.
   2. Set the rpcd login: the backend generates a random 32-character password and hashes it on the router (`openssl passwd -6 -stdin`); only the hash goes into the script. The script updates the `login` section with `username=opnsense` (deleting extra ones) or adds one, sets `password=<hash>`, lists `read=opnsense`, `write=opnsense` (`uci add_list`: rpcd ignores `read`/`write` unless they are lists), commits.
   3. Append `/usr/share/rpcd/acl.d/opnsense.json` to `/etc/sysupgrade.conf` if missing.
   4. `/etc/init.d/rpcd reload`, then print `OPENWRT-SETUP-OK login=<created|updated> sysupgrade=<added|present>`. Without that line, or with a non-zero exit, setup fails with `UBUS_ERROR` (message with the exit code and the last error line, hashes redacted).
   5. Log in over ubus as `opnsense` (pinned to the confirmed certificate, retrying for a few seconds while rpcd restarts) and call `system board` to prove it works.
   6. Save `username`, `password`, `cert_sha256` and `ssh_hostkey_sha256` in the device record. The backend prints them as JSON (`{"status": "ok", "username", "cert_sha256", "ssh_hostkey_sha256", "board": {hostname, model, release}, "password"}`) and the API controller stores them through the model, so config locking and history apply; the password never goes back to the browser.
4. **Passing the root password**: the API controller writes it to a fresh file in `/var/run/openwrt/` (mode 0600) and passes only the file path to configd; the backend reads and deletes the file before connecting, and hands the password to ssh as described above. The root password is never logged, stored in the model or put on a command line.
5. **Trust new certificate**: probe again, show the new fingerprint, save on confirmation (`openwrt.py trust-cert <uuid> <cert_sha256>` checks that a fresh probe still shows it, without logging in). Logged.
6. **Manual fallback**: `docs/manual-setup.md` gives a shell script for the AP doing steps 3.1–3.4 and printing the password to paste into OPNsense.
7. **Deleting an access point** removes only its record. The page tells the user how to remove the `opnsense` login from the AP.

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

The radio's `iwinfo` device is found through the wireless state of §4.4 (`network.wireless status`, or `luci-rpc getWirelessDevices` on 25.12; section → ifname); a radio with no interface up shows its UCI values and an empty choice list with a note.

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

Password rules: `get-wireless` reports only `has_key`. A password is required when switching from `none`/`owe` to a PSK/SAE mode and when the section has no key yet. Switching to `none`/`owe` leaves the `key` option in place (hostapd ignores it for those modes, and the plugin never deletes a secret the user did not ask to remove); switching back asks for a new password.

Validation (§7.1, §7.2): only the fields sent are considered; a value equal to the AP's current one is always accepted and not sent, so a current value outside the lists (for example `psk2+ccmp` set in LuCI) does not block saving another field. Enabling a radio or network, or clearing Hidden, deletes `disabled` / `hidden` (the OpenWrt default). Failures are `INVALID` with `"fields": {field: message}`. Backend: `openwrt.py get-wireless <uuid>`, `set-radio <uuid> <section> <form-file>`, `set-network <uuid> <section> <form-file>`; the form file (a JSON object) is handled like the `apply` changes file (§6).

### 7.3 System

- Hostname: `system.@system[0].hostname`, RFC 1123 label. Uses §6.
- Reboot: `system reboot`, after a confirmation dialog. Logged.
- Restart Wi-Fi: rpcd `file exec` of `/sbin/wifi` with `params: ["up"]`, after a confirmation dialog. Logged. OpenWrt's `/sbin/wifi up` (the same as no argument) runs `network.wireless down`, `network reload`, `network.wireless up`, a full restart in one call run from the AP's shell, where the ucode object accepts it (§4.4). (`wifi reload` only runs `network reload`, which is no restart.) A non-zero exit code is `UBUS_ERROR`. The AP is reached over its wired address, so the call returns while the radios restart; it gets the usual timeouts, like Reboot.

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

"Current usage" is computed in the browser: the Clients tab and the Clients page (§12) poll every 5 s while visible (the page polls each enabled access point) and divides the byte difference by the time difference. The first sample shows "–". Nothing is polled when the tab is hidden or closed. Clients are read-only.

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
- `setup` details: `host=<host>:<port> ssh=<ssh-port> cert=<sha256> hostkey=<SHA256:...> user=opnsense` (on failure only the hosts and ports).
- Never logged: root password, rpcd password, Wi-Fi keys, session tokens.

## 11. API

All under `/api/openwrt/`, POST for changes, JSON in and out.

| Endpoint | Purpose |
|---|---|
| `devices/search_device`, `get_device/<uuid>`, `add_device`, `set_device/<uuid>`, `del_device/<uuid>`, `toggle_device/<uuid>` | device records (ApiMutableModelControllerBase) |
| `devices/probe_cert` | `{host, port}` → fingerprint, subject, expiry |
| `devices/probe` | `{host, port, ssh_port}` → as `probe_cert`, plus `ssh_port` and `ssh_hostkeys` `[{type, sha256}]` |
| `devices/setup/<uuid>` | `{root_password, cert_sha256, ssh_hostkey_sha256, ssh_port}` → runs §5; returns `{result: "ok", ...}` without the password (the backend's `status: "ok"` stays server-side) |
| `devices/trust_cert/<uuid>` | `{cert_sha256}` → saves after a fresh probe matches |
| `devices/overview` | all devices: online, model, firmware, client count, update status (cached ≤ 60 s) |
| `device/status/<uuid>` | board, system info, radios, networks (read-only view) |
| `device/clients/<uuid>` | §8 |
| `device/get_wireless/<uuid>` | radios and networks with their allowed values |
| `device/set_radio/<uuid>/<section>`, `device/set_network/<uuid>/<section>` | §6 |
| `device/set_hostname/<uuid>` | hostname (POST `{hostname}`) |
| `device/reboot/<uuid>`, `device/wifi_restart/<uuid>` (POST) | §7.3 |
| `updates/status`, `updates/check/<uuid>` | §9 |

Each live endpoint runs one configd action (`configctl openwrt <action> <uuid> ...`); configd `cache_ttl` is 60 s for `overview` and 0 for the others.

## 12. Interface

- **Menu**: Services › OpenWrt › Access points (`/ui/openwrt/devices`; the URL, API and model paths keep the name `devices`), Clients (`/ui/openwrt/clients`), Log File. The device page `/ui/openwrt/device/index/<uuid>` (OPNsense routes the third path part to an action, so `index` must be explicit) is reached from the Access points list (a hidden menu entry nested under Access points, so the menu shows Access points as the current page).
- **ACL**: `page-services-openwrt`, patterns `ui/openwrt/devices`, `ui/openwrt/*`, `api/openwrt/*`. The first pattern is there for the landing page: OPNsense sends a user without the dashboard to the first page pattern of their privileges, and `ui/openwrt/*` alone would make that `/ui/openwrt`, which does not exist.
- **Access points**: grid with name, host, status (Online / Offline / Certificate changed / Login rejected / Permissions out of date / Not set up / Disabled / Invalid record), model, firmware, clients (the count links to the access point page's Clients tab), update. Add creates the record; clicking anywhere on a row (except its buttons, checkbox, toggle and links) opens the access point page, like the name link; on narrow screens the grid scrolls sideways. Times ("Last checked") are shown in the browser's locale and time zone. Each enabled row has a **Set up** button (always offered: setup is safe to repeat and is how a newer ACL reaches an AP) that opens the setup dialog (§5), and a **Trust new certificate** button on Certificate changed.
- **Access point page** (`/ui/openwrt/device/index/<uuid>`) tabs (wide tables scroll sideways inside the box; bands are shown as 2.4 / 5 / 6 / 60 GHz, encryption by name, e.g. WPA2-PSK; a number and its unit never wrap apart; the theme's warning colour is used for icons, not text, because it is hard to read on white; the URL fragment names the open tab, `#overview`, `#radios`, `#networks`, `#clients` or `#system`, so a link or a reload opens that tab):
  - **Overview**: model, firmware, uptime, load, memory, radios (band, channel, width, power, clients) and networks.
  - **Radios**, **Networks**: forms per section, one Save per section (§6), with a progress state "Applying… / Confirmed / Rolled back".
  - **Clients**: §8 table, sortable, 5 s refresh while visible. IPv6, Standard and the totals are hidden until "Show all columns" is ticked; the browser remembers the choice (same on the Clients page).
  - **System**: hostname, Reboot, Restart Wi-Fi, update status with "Check now" (the package list is collapsed under its count), certificate fingerprint with "Trust new certificate".
- **Clients** (`/ui/openwrt/clients`): the §8 table for every enabled access point at once, with an Access point column linking to that access point's Clients tab. An access point that does not answer shows its error above the table ("name: Offline"); the others still list their clients.
- **Widget** `OpenWrt` (BaseTableWidget): one row per access point: name (linking to its access point page), status, clients (linking to its Clients tab), update. Uses only `devices/overview`, so it never polls APs more than once a minute.

## 13. Security

- Root passwords are used once for setup (§5) and never stored or logged.
- The rpcd password is random, per AP, stored only in `config.xml` (and so in the router's config backups, like other OPNsense secrets).
- Certificates are pinned; there is no "ignore certificate" option.
- The one SSH login (setup) trusts only the host key the user confirmed; there is no "accept any host key" option, and the password goes to ssh only through `SSH_ASKPASS` (§5).
- The AP ACL grants no shell and no file access beyond reading one feed list file and running exactly one command, `/sbin/wifi up` (Restart Wi-Fi, §7.3): the ACL grants that string, not the bare path, so no other argument is accepted (§4.4). There is no access to configs other than `wireless` and `system`. rpcd runs the program without a shell.
- The API is reachable only with the `page-services-openwrt` privilege.

## 14. Testing

1. **Unit tests** (`python3 -m unittest`, stdlib only) against `tests/fake_ap.py`, an HTTPS server that imitates rpcd: session login and expiry, ACL denials, `uci` staging, apply/confirm/rollback timing, `iwinfo` and `hostapd` data, a 25.12-style `network.wireless` that rejects the `ubus_rpc_session` argument (and a lenient one), `luci-rpc getWirelessDevices`, `file exec` of `/sbin/wifi up` with rpcd's exec check, a switched certificate, an unreachable host. Required cases: pinning failure, expired session re-login, rollback path, password never in logs, only changed options sent.
2. **VM end-to-end**: `tests/vm_e2e.sh` against an OpenWrt x86-64 VM (same release as the APs): setup, read-only calls, a change to `system.hostname` with confirm, a change that is forced to roll back (firewall rule dropping the router during apply; `tests/vm_e2e_apply.sh` with `tests/vm_block.sh`), update check. No Wi-Fi hardware: radio settings are checked through `uci` only.
3. **Real AP**: read-only first (overview, clients), then one transmit power change with confirm; the AP's own LuCI must show the same values.

## 15. Not in version 1

Network interfaces, VLANs, firewall, packages, adding or removing networks, running upgrades, applying one change to several APs, usage history, client kick/block.
