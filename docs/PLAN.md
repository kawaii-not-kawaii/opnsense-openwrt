# os-openwrt: plan

An OPNsense plugin (package `os-openwrt`) that manages OpenWrt access points. It follows OPNsense's plugin layout and conventions (MVC model, API controllers, Volt views, menu, ACL, configd actions) so it could be submitted to `opnsense/plugins` later; it is published from this repository.

## Principles

- **The AP is the source of truth.** The plugin reads live settings from each AP and writes changes back. OPNsense stores only the device list and the credentials. Editing in LuCI or over SSH stays safe; a plugin bug cannot wipe an AP's configuration.
- **Every change can undo itself.** Changes are applied with OpenWrt's rollback timer and confirmed only when the AP still answers.
- **Light on the AP.** The plugin talks to an AP only while its page is open, plus one daily update check.

## Access points and connection

- A list of access points, each added by hand by hostname or IP.
- Transport: ubus JSON-RPC over HTTPS (`/ubus`, served by `uhttpd-mod-ubus` and `rpcd`, as used by LuCI). Nothing extra is installed on the AP.
- TLS: OpenWrt uses a self-signed certificate. When a device is added, the plugin shows the certificate fingerprint and pins it after confirmation; any other certificate is refused until the user chooses "trust new certificate" (after a reset or certificate change).
- Login: when adding a device the user enters the AP's root password once. The plugin creates a restricted rpcd user `opnsense` with a random password and an ACL file allowing only what the plugin needs, stores those credentials, and discards the root password. The ACL file is added to `/etc/sysupgrade.conf` so it survives firmware upgrades. A documented shell script does the same by hand as a fallback.

## Architecture

- Web page → plugin API controller (PHP) → configd action → Python backend script → AP.
- The same backend serves the web pages, the daily update check (cron) and the dashboard widget.
- Credentials stay on the router (in `config.xml`, like other OPNsense secrets).

## Features (version 1)

### Settings
- **Radios:** enabled, channel, channel width, transmit power, country.
- **Networks (SSIDs):** name, password, encryption, enabled, hidden, which radios.
- **System:** hostname, reboot, Wi-Fi restart.
- Wi-Fi passwords are hidden behind a "show" button and only sent when changed; an untouched field never alters the AP's password.

### Applying changes
- Apply with rollback (about 90 s) → check the AP still answers → confirm. If the AP becomes unreachable, the change rolls back and the page says so.

### Connected clients
- Per client: MAC, hostname and IP (from OPNsense's DHCP leases and neighbour table), network (SSID), band, signal, link speed (TX/RX), connected time, bytes transferred, current usage.
- Current usage is computed live from byte counters while the page is open (refresh every 5 s). No background polling, no history.
- Read-only (no kick/block).

### Firmware updates
- Daily check per device: new OpenWrt release and package updates.
- Shows whether the device can use the standard release image or needs a custom build (attended sysupgrade), because packages beyond the default image are installed.
- Check only; upgrading is version 2.

### Interface
- Menu: **Services › OpenWrt**.
- **Access points:** list with status (online), model, firmware, client count, update status; Add access point; a click on a row opens its page.
- **Access point page** tabs: Overview, Radios, Networks, Clients, System (reboot, Wi-Fi restart, update check).
- **Dashboard widget:** access points with status, client count and update availability.

### Change log
- One system log line per change, reboot and update check: device, setting, old → new value (Wi-Fi passwords logged only as "changed"), and the result (confirmed or rolled back).

## Out of scope for version 1

Network interfaces, VLANs, firewall and packages (easy ways to lose access to an AP); running firmware upgrades; applying a network change to several APs at once; usage history.

## Version 2 ideas

- Run upgrades: standard image with checksum check, or a custom build through `owut` / attended sysupgrade.
- When a network with the same SSID exists on several APs, offer to apply a change to all of them, each with its own rollback.
- Usage history (periodic collection, graphs, top clients).

## Testing

1. **Fake AP:** a Python server imitating the ubus JSON-RPC API, for unit tests of the backend, including rollback, a changed certificate and an unreachable AP.
2. **OpenWrt x86 VM:** end-to-end tests against real OpenWrt (logins, settings, rollback, update checks; no Wi-Fi hardware).
3. **Real AP last:** read-only first, then one harmless change with rollback.

## Build order

1. **Read-only:** add an access point (provisioning the restricted login, pinning the certificate), Overview, Clients (live usage, DHCP names), Access points list.
2. **Editing:** Radios, Networks with rollback; System actions; change log.
3. **Updates:** daily check, standard-image or custom-build status, dashboard widget.
4. **Packaging:** README, release, install.
