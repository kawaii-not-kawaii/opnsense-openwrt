/*
 * Copyright (C) 2026 kawaii-not-kawaii
 * All rights reserved.
 *
 * Redistribution and use in source and binary forms, with or without
 * modification, are permitted provided that the following conditions are met:
 *
 * 1. Redistributions of source code must retain the above copyright notice,
 *    this list of conditions and the following disclaimer.
 *
 * 2. Redistributions in binary form must reproduce the above copyright
 *    notice, this list of conditions and the following disclaimer in the
 *    documentation and/or other materials provided with the distribution.
 *
 * THIS SOFTWARE IS PROVIDED ``AS IS' AND ANY EXPRESS OR IMPLIED WARRANTIES,
 * INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY
 * AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE
 * AUTHOR BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY,
 * OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
 * SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
 * INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
 * CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
 * ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE

/*
 * OpenWrt access points: one row per device (name, status, clients, update).
 * Reads only /api/openwrt/devices/overview, which configd caches for 60 s, so
 * the dashboard never polls the access points more than once a minute.
 */
export default class OpenWrt extends BaseTableWidget {
    constructor(config) {
        super(config);
        this.tickTimeout = 60;
    }

    getGridOptions() {
        return {
            // Scroll vertically beyond 650px
            sizeToContent: 650
        };
    }

    getMarkup() {
        return $('<div></div>')
            .append(this.createTable('openwrtTable', {
                headerPosition: 'top',
                headers: [
                    this.translations.name,
                    this.translations.status,
                    this.translations.clients,
                    this.translations.update
                ]
            }))
            .append('<div id="openwrtMessage" class="error-message" style="display:none;"></div>');
    }

    async onWidgetTick() {
        const data = await this.ajaxCall('/api/openwrt/devices/overview');
        if (!data || data.error || typeof data.devices !== 'object' || data.devices === null) {
            if (this.dataChanged('openwrt-state', 'error')) {
                this.displayMessage(this.translations.noData);
            }
            return;
        }

        // keyed by uuid: the key links the row to the access point page
        const devices = Object.entries(data.devices).map(
            ([uuid, d]) => Object.assign({}, d, {uuid: uuid})
        ).sort(
            (a, b) => String(a.name).localeCompare(String(b.name))
        );
        if (devices.length === 0) {
            if (this.dataChanged('openwrt-state', 'empty')) {
                this.displayMessage(this.translations.nodevices, '/ui/openwrt/devices');
            }
            return;
        }

        const rows = devices.map(d => this.buildRow(d));
        // Nothing to redraw when neither the rows nor the message state changed
        const rowsChanged = this.dataChanged('openwrt-state', rows);
        if (!rowsChanged) {
            return;
        }
        $('#openwrtMessage').hide().empty();
        $('#openwrtTable').show();
        super.updateTable('openwrtTable', rows);
    }

    // Escaped HTML for one text element
    el(tag, text, cls, title) {
        const $e = $('<' + tag + '>').text(text === null || text === undefined ? '' : String(text));
        if (cls) {
            $e.addClass(cls);
        }
        if (title) {
            $e.attr('title', title);
        }
        return $e;
    }

    html($e) {
        return $('<div>').append($e).html();
    }

    statusInfo(status) {
        const t = this.translations;
        switch (status) {
            case 'online': return [t.online, 'label-success'];
            case 'UNREACHABLE': return [t.offline, 'label-danger'];
            case 'CERT_CHANGED': return [t.certChanged, 'label-warning'];
            case 'AUTH_FAILED': return [t.authFailed, 'label-danger'];
            case 'ACL_DENIED': return [t.aclDenied, 'label-danger'];
            case 'not-set-up': return [t.notSetUp, 'label-default'];
            case 'disabled': return [t.disabled, 'label-default'];
            default: return [t.error, 'label-danger'];
        }
    }

    updateInfo(u) {
        const t = this.translations;
        if (!u) {
            return [t.notChecked, 'text-muted', ''];
        }
        if (u.error) {
            return [t.checkFailed, 'text-danger', u.message || u.error];
        }
        if (u.release === 'error') {
            return [t.checkFailed, 'text-danger', ''];
        }
        let text = '';
        let cls = 'text-muted';
        if (u.release === 'update') {
            text = t.update + ': ' + (u.latest || '');
            cls = 'text-warning';
        } else if (u.release === 'new-series') {
            const major = String(u.latest_stable || '').split('.')[0];
            text = t.newSeries + ': ' + (major ? major + '.x' : '');
            cls = 'text-info';
        }
        const n = typeof u.packages === 'number' ? u.packages : 0;
        if (n > 0) {
            const pk = n + ' ' + (n === 1 ? t.packageUpdate : t.packageUpdates);
            text = text ? text + ', ' + pk : pk;
            if (cls === 'text-muted') {
                cls = 'text-warning';
            }
        }
        if (!text) {
            if (u.release === 'current' || u.packages === 0) {
                return [t.upToDate, 'text-success', u.checked || ''];
            }
            return [t.notChecked, 'text-muted', ''];
        }
        return [text, cls, u.checked || ''];
    }

    buildRow(d) {
        const status = this.statusInfo(d.status);
        const upd = this.updateInfo(d.update);
        /* the theme's warning colour is hard to read as text: it only colours an icon */
        const warn = upd[1] === 'text-warning';
        const updCell = this.el('span', (warn ? ' ' : '') + upd[0], warn ? '' : upd[1], upd[2]);
        if (warn) {
            updCell.prepend($('<i class="fa fa-arrow-circle-up text-warning" aria-hidden="true">'));
        }
        const link = $('<a>').attr('href', '/ui/openwrt/device/index/' + encodeURIComponent(d.uuid))
            .text(d.name || '');
        /* a count opens the access point page on its Clients tab */
        const clients = (typeof d.clients === 'number')
            ? $('<a>').attr('href', '/ui/openwrt/device/index/' + encodeURIComponent(d.uuid) + '#clients').text(d.clients)
            : this.el('span', '-');
        return [
            this.html(link),
            this.html(this.el('span', status[0], 'label ' + status[1])),
            this.html(clients),
            this.html(updCell)
        ];
    }

    displayMessage(message, linkHref) {
        const $msg = $('#openwrtMessage').empty();
        if (linkHref) {
            $msg.append($('<a>').attr('href', linkHref).text(message));
        } else {
            $msg.text(message);
        }
        $('#openwrtTable').hide();
        $msg.show();
    }
}
