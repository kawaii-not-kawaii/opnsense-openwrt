# os-openwrt

An OPNsense plugin to manage OpenWrt access points from the OPNsense web interface (**Services > OpenWrt**).

The access point stays the source of truth. The plugin reads the live settings from each AP and writes changes back, so editing in LuCI or over SSH keeps working, and a plugin bug cannot wipe an AP's configuration. OPNsense stores only the list of devices and the login for each.

## What it does

- **Radios**: enable or disable, channel, channel width, transmit power, country. Choices come from the AP itself.
- **Networks (SSIDs)**: name, password, encryption, enabled, hidden. Wi-Fi passwords are hidden behind a "show" button and are only sent when you type a new one.
- **System actions**: hostname, restart Wi-Fi, reboot.
- **Connected clients**: MAC, name and IP addresses (looked up on the router from DHCP leases and the neighbour tables), network, band, signal, link speed, connected time, bytes transferred and live usage. Shown per access point on its Clients tab, and for all access points together on **Services › OpenWrt › Clients**. Usage is computed while either is open (refresh every 5 seconds). Nothing is polled when they are closed, and there is no history.
- **Firmware and package update checks**: once a day, and on demand. It tells you whether a newer OpenWrt release exists, whether the AP runs the standard image or a custom build (extra packages installed), and which installed packages have newer versions in the AP's feeds.
- **Dashboard widget**: one row per AP with status, client count and update state.
- **Change log**: one syslog line per change, reboot, setup and update check (**Services > OpenWrt > Log File**). Wi-Fi passwords are logged only as "changed".

Every change is applied with OpenWrt's rollback timer and confirmed only if the AP still answers (see [Applying changes](#applying-changes)).

## What it deliberately does not do

Network interfaces, VLANs, firewall and package management (all easy ways to lock yourself out of an AP), adding or deleting networks, running firmware upgrades (it only checks), applying one change to several APs, usage history, and kicking or blocking clients.

## Requirements

- OPNsense 26.7 or newer.
- OpenWrt 25.12 on the access point. Other releases that have `rpcd` and `uhttpd-mod-ubus` may work; they are not tested. On older netifd, Wi-Fi status comes straight from `network.wireless status`; on 25.12, whose `network.wireless` refuses calls over HTTPS, the plugin falls back to `luci-rpc getWirelessDevices`.
- The AP serves its web interface over HTTPS (for example `luci-ssl`, which gives `uhttpd` a self-signed certificate). The plugin talks to `https://<ap>/ubus`. Plain HTTP is not supported.
- For the one-time setup: SSH password login for root on the AP (Dropbear allows it by default) and a root password set on the AP. If you only use SSH keys, set a password with `passwd` first; you can turn password login off again after setup. If you cannot or do not want to give OPNsense the root password, use the [manual setup](docs/manual-setup.md).

## Install

Install the prebuilt package from the [latest release](https://github.com/kawaii-not-kawaii/opnsense-openwrt/releases/latest) (as root on the OPNsense box, for example over SSH; built for OPNsense 26.7 on amd64):

```sh
pkg install py313-urllib3
pkg add https://github.com/kawaii-not-kawaii/opnsense-openwrt/releases/download/v1.0/os-openwrt-1.0.pkg
```

To upgrade from an older version, use `pkg add -f` with the new package's address.

Or build the package there yourself (type `sh` first):

```sh
pkg install py313-urllib3
fetch -o /tmp/opnsense-openwrt.tar.gz https://github.com/kawaii-not-kawaii/opnsense-openwrt/archive/refs/heads/main.tar.gz
tar -xzf /tmp/opnsense-openwrt.tar.gz -C /tmp
cd /tmp/opnsense-openwrt-main
sh tools/build-pkg.sh
pkg add os-openwrt/dist/os-openwrt-*.pkg
```

(`py313-urllib3` matches Python 3.13 on OPNsense 26.7. The build script resolves the exact name and warns if the dependency is missing. With git you can clone the repository instead of downloading the archive.)

The install restarts configd and the log service, so **Services > OpenWrt** appears without a reboot.

To uninstall:

```sh
pkg delete os-openwrt
```

This leaves your access point records in OPNsense's configuration and does not touch any AP. Remove the login from each AP first if you want it gone (see [Removing an AP](#removing-an-access-point)).

## Adding an AP

1. Go to **Services > OpenWrt > Access points** and click **+**. Enter a name, the host (IP address or hostname) and the HTTPS port (usually 443). Save. The access point shows **Not set up**.
2. Click the key button (**Set up**) on the row. The plugin contacts the AP and shows two things to confirm:
   - the **HTTPS certificate** fingerprint (SHA-256), subject and expiry;
   - the **SSH host key** fingerprints. Setup uses one key: ed25519, else ecdsa, else rsa. The SSH port defaults to 22; change it and click **Scan again** if needed.
3. Compare both with what the AP says. On the AP (`ssh root@<ap-address>`):

   ```sh
   # HTTPS certificate: uhttpd's certificate, usually /etc/uhttpd.crt (uci get uhttpd.main.cert)
   openssl x509 -in /etc/uhttpd.crt -noout -fingerprint -sha256     # if openssl is installed
   sha256sum /etc/uhttpd.crt                                        # DER file (no "-----BEGIN" line) without openssl

   # SSH host key (the form shown is "SHA256:...")
   dropbearkey -y -f /etc/dropbear/dropbear_ed25519_host_key | grep Fingerprint
   dropbearkey -y -f /etc/dropbear/dropbear_rsa_host_key | grep Fingerprint
   ```

   The certificate fingerprint is shown by the plugin as hex pairs separated by colons; on the AP it may print with or without colons. Compare the hex digits. More detail is in [docs/manual-setup.md](docs/manual-setup.md), step 2. If the AP is on a network you trust and you are on the same wire, the check is easy; over an untrusted path it is the only protection against someone in the middle, so do it.
4. Enter the AP's **root password** and click **Trust and set up**.

The plugin first probes the certificate and host key again; if either differs from what you confirmed it stops before sending the password (`CERT_CHANGED` / `HOSTKEY_CHANGED`). It then logs in over SSH, trusting only the host key you confirmed, and runs one script on the AP that:

1. writes the ACL file `/usr/share/rpcd/acl.d/opnsense.json`;
2. creates (or updates) the rpcd login `opnsense` with a random 32-character password, stored on the AP only as a hash;
3. adds the ACL file to `/etc/sysupgrade.conf`, so the login survives firmware upgrades;
4. reloads rpcd.

It then logs in over HTTPS as `opnsense` to prove it works and saves the login and both fingerprints in the access point record. **The root password is used once, over SSH, and is never stored or logged.** Running setup again is safe: it replaces the password and the ACL and keeps one login.

The Access points list then shows status (Online, Offline, Certificate changed, Login rejected, Permissions out of date), model, firmware, client count and update state. Click a row to open the access point page: **Overview**, **Radios**, **Networks**, **Clients** and **System** tabs; click the client count to go straight to its Clients tab.

### What the plugin's AP login can and cannot do

The `opnsense` login is a restricted rpcd user. Its ACL (`os-openwrt/src/opnsense/scripts/OPNsense/OpenWrt/acl/opnsense.json`, version 3) allows:

- **Read**: system info and board data; Wi-Fi status and capabilities (`iwinfo`, `hostapd` client lists, `network.wireless status`, `luci-rpc getWirelessDevices`); the installed package list; UCI `wireless` and `system`; reading the single file `/etc/apk/repositories.d/distfeeds.list`.
- **Write**: UCI `wireless` and `system` (set, delete, revert, apply, confirm, rollback); running `/sbin/wifi up` (Restart Wi-Fi); reboot.

It can run exactly one command, `/sbin/wifi up`: the ACL grants that command line, not the program, so other arguments (`down`, `config`, ...) are refused. It cannot run anything else, read other files, open a shell, or touch any other UCI config (network, firewall, dhcp, rpcd and so on). It cannot change interfaces, VLANs or packages.

## Applying changes

Each Save on **Radios**, **Networks** or the hostname:

1. sends only the options that differ from what the AP currently has (nothing is sent if nothing differs: the page says **Unchanged**);
2. applies them with OpenWrt's rollback timer (60 seconds);
3. checks every 2 seconds, for up to 45 seconds, that the AP still answers;
4. confirms the change as soon as it does.

If the AP does not answer, the plugin does not confirm and the AP undoes the change by itself when the timer runs out. The plugin then reads the settings back and tells you the result. **Rolled back** means the AP stopped answering after the change, so the previous settings are in place again; nothing is half applied. Allow about 75 seconds for the answer. If the plugin cannot reach the AP even then, it reports `UNREACHABLE` ("state unknown"), and you should check the AP directly.

**BUSY** ("Another change is in progress") means a change to the same AP is already running, or another session (for example LuCI) has an apply waiting for confirmation on the AP. Only one change per AP can be pending. Wait a minute and try again.

Restart Wi-Fi and Reboot ask for confirmation first; they are not covered by the rollback timer.

## Removing an AP

Deleting an access point in OPNsense removes only its record. The `opnsense` login and ACL stay on the AP until you remove them. The delete dialog shows the commands; they are also in [docs/manual-setup.md](docs/manual-setup.md#removing-the-login-from-an-access-point). Sessions the plugin still holds end at their 5-minute timeout at the latest.

## Security notes

- The root password is used once for setup and is never stored or logged. It reaches the SSH client only through a private temporary file, not on a command line or in the environment.
- The plugin pins each AP's HTTPS certificate by SHA-256 fingerprint. A different certificate is refused (`CERT_CHANGED`) until you choose **Trust new certificate**. There is no "ignore certificate errors" option and no fallback to an unpinned connection.
- Setup trusts only the SSH host key you confirmed. There is no "accept any host key" option.
- The `opnsense` login's password is random, per AP, and stored in OPNsense's `config.xml`. **Configuration backups from OPNsense therefore contain these logins**, like other OPNsense secrets; protect them accordingly. Anyone with that login can do what the ACL above allows, including changing Wi-Fi settings and rebooting the AP.
- Passwords, Wi-Fi keys and session tokens are never written to the log; the change log records Wi-Fi passwords only as "changed".
- The API and pages need the **Services: OpenWrt** privilege.

## Troubleshooting

The Access points page and the access point page show the code or a short message for each failure.

| Code | What it means | What to do |
|---|---|---|
| `UNREACHABLE` | The AP did not answer (timeout, refused). Shown as **Offline**. | Check that the AP is on and reachable from OPNsense, the host and port are right, and `uhttpd` serves HTTPS. After a change it can also mean the state after a lost connection is unknown: look at the AP. |
| `CERT_CHANGED` | The AP presents a different HTTPS certificate than the pinned one. | If you reset the AP, reinstalled it or replaced the certificate, compare the new fingerprint with the AP (see [Adding an AP](#adding-an-ap)) and use **Trust new certificate** (the certificate button on the row, or on the System tab). If you did nothing to the AP, do not trust it: something else is answering at that address. |
| `HOSTKEY_CHANGED` | During setup the AP's SSH host key is not the one you confirmed (or changed since the last setup). | Probe again and compare the fingerprints with the AP. Continue only if the AP got new host keys (for example after a reset). Otherwise someone else may be answering. |
| `AUTH_FAILED` | The AP rejected the `opnsense` login (shown as **Login rejected**), or setup's root password was wrong. | Run setup again. This happens after a factory reset or a firmware flash that dropped `/etc/config/rpcd`. For a wrong root password, retry with the right one. |
| `ACL_DENIED` | The AP refused a call the ACL should allow (shown as **Permissions out of date**). The ACL file on the AP is missing or older than the plugin's (the current version is v3). An AP set up with an older plugin shows **Permissions out of date**, or on OpenWrt 25.12 empty Wi-Fi data (radios down, no clients, unknown client count), until setup is run again. | Run setup again. It always writes the ACL shipped with the installed plugin, so an upgraded plugin brings the AP's ACL up to date the same way. |
| `ROLLED_BACK` | A change made the AP stop answering, so it was undone by the rollback timer. | Nothing is lost; the old settings are back. Try a smaller change, or check the setting (a different channel, a changed network) that cut the path to the AP. |
| `BUSY` | Another change to this AP is running or waiting for confirmation. | Wait a minute and try again; confirm or revert the pending change in LuCI if there is one. |
| `INVALID` | A value failed validation (for example a channel not allowed, a password shorter than 8 characters, a bad hostname). | Fix the marked field. Values are checked against the AP's own lists. |
| `UBUS_ERROR` | Any other error from the AP, or a failed setup step. The message names the ubus object, method and status code, or the exit code and last error line of the setup script. | Read the message. After a rollback check, the message "check the AP" means the AP may hold the new values: look at the AP in LuCI. For setup errors, try again and, if it keeps failing, use the [manual setup](docs/manual-setup.md). |
| `INTERNAL` | A bug in the plugin's backend (an unexpected exception). | Look in the system log (`configd` and **Services > OpenWrt > Log File**) and report an issue with the message, without any passwords. |

## Screenshots

All names and addresses are made up.

Access points:

![Access points list with status, clients and updates](docs/screenshots/access-points.png)

Clients of every access point:

![Clients page with live usage](docs/screenshots/clients.png)

A change that cut the access point off was rolled back:

![Network form with a rollback message](docs/screenshots/rollback.png)

## Development

Layout:

```
os-openwrt/            the plugin (Makefile, pkg-descr, src/ installed under /usr/local)
  src/etc/inc/plugins.inc.d/openwrt.inc    cron (daily update check) and syslog hooks
  src/opnsense/mvc/                        model, ACL, menu, controllers, forms, Volt views
  src/opnsense/scripts/OPNsense/OpenWrt/   Python backend (openwrt.py, lib/), acl/opnsense.json
  src/opnsense/service/                    configd actions, syslog filter
  src/opnsense/www/js/widgets/             dashboard widget
  tests/                                   fake AP, unit tests, VM end-to-end scripts
tools/build-pkg.sh     standalone package build (no opnsense/plugins tree needed)
tools/checks.py        secret, private-detail and hygiene checks used by hooks and CI
docs/                  PLAN.md, SPEC.md (source of truth for behaviour), manual-setup.md, vm-test.md
```

Run the unit tests with a Python that has `urllib3`:

```sh
python -m unittest discover -s os-openwrt/tests
```

Git hooks run `tools/checks.py` (secrets and private details) before each commit, check commit messages, and run the checks and tests before a push. Enable them once per clone as described in [.githooks/README.md](.githooks/README.md).

A disposable OpenWrt VM and an end-to-end script exercise the backend against real OpenWrt: see [docs/vm-test.md](docs/vm-test.md). Read its warning about stock OpenWrt images first.

CI (`.github/workflows/checks.yml`) runs the repository checks and the unit tests on every push and pull request.

The design is in [docs/PLAN.md](docs/PLAN.md) and the specification in [docs/SPEC.md](docs/SPEC.md).

## License

BSD 2-Clause (see `LICENSE`).
