{#
Copyright (C) 2026 kawaii-not-kawaii
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice,
   this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright
   notice, this list of conditions and the following disclaimer in the
   documentation and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED ``AS IS' AND ANY EXPRESS OR IMPLIED WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY
AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE
AUTHOR BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY,
OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.
#}

<h2>{% if deviceName is not empty %}{{ deviceName|escape }}{% else %}{{ lang._('unknown device') }}{% endif %}</h2>

<ul class="nav nav-tabs" data-tabs="tabs" id="maintabs">
    <li class="active"><a data-toggle="tab" href="#tab_overview">{{ lang._('Overview') }}</a></li>
    <li><a data-toggle="tab" href="#tab_radios">{{ lang._('Radios') }}</a></li>
    <li><a data-toggle="tab" href="#tab_networks">{{ lang._('Networks') }}</a></li>
    <li><a data-toggle="tab" href="#tab_clients">{{ lang._('Clients') }}</a></li>
    <li><a data-toggle="tab" href="#tab_system">{{ lang._('System') }}</a></li>
</ul>
<div class="tab-content content-box">
    <div id="tab_overview" class="tab-pane fade in active">
        <div class="content-box-main">
            <div id="ov_error" class="alert alert-danger" style="display:none"></div>
            <div id="ov_body" style="display:none">
                <table class="table table-condensed table-striped" id="ov_summary" style="max-width:40em">
                    <tbody></tbody>
                </table>
                <h3>{{ lang._('Radios') }}</h3>
                <table class="table table-condensed table-striped" id="ov_radios">
                    <thead><tr>
                        <th>{{ lang._('Radio') }}</th><th>{{ lang._('Band') }}</th>
                        <th>{{ lang._('Channel') }}</th><th>{{ lang._('Width') }}</th>
                        <th>{{ lang._('Power') }}</th><th>{{ lang._('State') }}</th>
                        <th>{{ lang._('Clients') }}</th>
                    </tr></thead>
                    <tbody></tbody>
                </table>
                <h3>{{ lang._('Networks') }}</h3>
                <table class="table table-condensed table-striped" id="ov_networks">
                    <thead><tr>
                        <th>{{ lang._('SSID') }}</th><th>{{ lang._('Radio') }}</th>
                        <th>{{ lang._('Band') }}</th><th>{{ lang._('Encryption') }}</th>
                        <th>{{ lang._('Hidden') }}</th><th>{{ lang._('State') }}</th>
                        <th>{{ lang._('Interface') }}</th><th>{{ lang._('Clients') }}</th>
                    </tr></thead>
                    <tbody></tbody>
                </table>
            </div>
            <button class="btn btn-default" id="ov_refresh" type="button">
                <i class="fa fa-refresh"></i> {{ lang._('Refresh') }}
            </button>
            <span id="ov_loading" style="display:none"><i class="fa fa-spinner fa-spin"></i></span>
        </div>
    </div>
    <div id="tab_radios" class="tab-pane fade in"><p>{{ lang._('Coming soon') }}</p></div>
    <div id="tab_networks" class="tab-pane fade in"><p>{{ lang._('Coming soon') }}</p></div>
    <div id="tab_clients" class="tab-pane fade in">
        <div class="content-box-main">
            <div id="cl_error" class="alert alert-danger" style="display:none"></div>
            <table class="table table-condensed table-striped" id="cl_table">
                <thead><tr>
                    <th data-key="hostname">{{ lang._('Name') }}</th>
                    <th data-key="mac">{{ lang._('MAC') }}</th>
                    <th data-key="ipv4">{{ lang._('IPv4') }}</th>
                    <th data-key="ipv6">{{ lang._('IPv6') }}</th>
                    <th data-key="ssid">{{ lang._('Network') }}</th>
                    <th data-key="band">{{ lang._('Band') }}</th>
                    <th data-key="signal">{{ lang._('Signal') }}</th>
                    <th data-key="rate_down_mbps">{{ lang._('Link down') }}</th>
                    <th data-key="rate_up_mbps">{{ lang._('Link up') }}</th>
                    <th data-key="standard">{{ lang._('Standard') }}</th>
                    <th data-key="connected_s">{{ lang._('Connected') }}</th>
                    <th data-key="use_down">{{ lang._('Usage down') }}</th>
                    <th data-key="use_up">{{ lang._('Usage up') }}</th>
                    <th data-key="bytes_down">{{ lang._('Total down') }}</th>
                    <th data-key="bytes_up">{{ lang._('Total up') }}</th>
                </tr></thead>
                <tbody></tbody>
            </table>
            <p id="cl_empty" style="display:none">{{ lang._('No clients connected') }}</p>
            <span id="cl_loading" style="display:none"><i class="fa fa-spinner fa-spin"></i></span>
        </div>
    </div>
    {# -- system (issues #11, #12) -- #}
    <div id="tab_system" class="tab-pane fade in">
        <div class="content-box-main">
            <h3>{{ lang._('Hostname') }}</h3>
            <form class="form-inline" id="sys_hostname_form" onsubmit="return false;">
                <input type="text" class="form-control" id="sys_hostname" maxlength="63" autocomplete="off">
                <button class="btn btn-primary" id="sys_hostname_save" type="button">
                    <i class="fa fa-save"></i> {{ lang._('Save') }}
                </button>
                <span id="sys_hostname_state"></span>
            </form>
            <p class="text-muted">{{ lang._('1 to 63 letters, digits or hyphens; not starting or ending with a hyphen. The change is rolled back if the device stops answering.') }}</p>

            <h3>{{ lang._('Restart') }}</h3>
            <button class="btn btn-warning" id="sys_wifi_restart" type="button">
                <i class="fa fa-refresh"></i> {{ lang._('Restart Wi-Fi') }}
            </button>
            <button class="btn btn-danger" id="sys_reboot" type="button">
                <i class="fa fa-power-off"></i> {{ lang._('Reboot') }}
            </button>
            <span id="sys_action_state"></span>

            <h3>{{ lang._('Certificate') }}</h3>
            <table class="table table-condensed table-striped" style="max-width:60em">
                <tbody>
                    <tr><th>{{ lang._('Certificate SHA-256') }}</th><td id="sys_cert"></td></tr>
                    <tr><th>{{ lang._('SSH host key SHA-256') }}</th><td id="sys_hostkey"></td></tr>
                </tbody>
            </table>
            <button class="btn btn-default" id="sys_trust" type="button">
                <i class="fa fa-certificate"></i> {{ lang._('Trust new certificate') }}
            </button>
            <span id="sys_cert_state"></span>

            <h3>{{ lang._('Updates') }}</h3>
            <div id="sys_updates"><p class="text-muted">{{ lang._('Update status will appear here.') }}</p></div>
        </div>
    </div>
    {# -- end of system -- #}
</div>

{% if deviceUuid is not empty %}
<script>
$(document).ready(function () {
    // Error texts follow SPEC section 4.3.
    var errorText = {
        UNREACHABLE: {{ lang._('Offline')|json_encode }},
        CERT_CHANGED: {{ lang._('Certificate changed')|json_encode }},
        AUTH_FAILED: {{ lang._('Login rejected: run setup again')|json_encode }},
        ACL_DENIED: {{ lang._('AP permissions out of date: run setup again')|json_encode }},
        ROLLED_BACK: {{ lang._('Change rolled back: AP stopped answering')|json_encode }}
    };
    var uuid = {{ deviceUuid|json_encode }};
    var dash = '\u2013';

    function val(v) {
        return (v === null || v === undefined || v === '') ? dash : String(v);
    }
    function yesNo(v) {
        return v ? {{ lang._('yes')|json_encode }} : {{ lang._('no')|json_encode }};
    }
    function humanUptime(s) {
        if (typeof s !== 'number') { return dash; }
        var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
        if (d > 0) { return d + 'd ' + h + 'h ' + m + 'm'; }
        if (h > 0) { return h + 'h ' + m + 'm'; }
        return m + 'm ' + Math.floor(s % 60) + 's';
    }
    function humanBytes(b) {
        if (typeof b !== 'number') { return dash; }
        return (b / 1048576).toFixed(0) + ' MiB';
    }
    function row(cells) {
        var tr = $('<tr>');
        $.each(cells, function (i, c) { tr.append($('<td>').text(c)); });
        return tr;
    }
    function showError(data) {
        var text = errorText[data.error] || (data.error ? data.error + ': ' + (data.message || '') : '');
        $('#ov_body').hide();
        $('#ov_error').text(text || {{ lang._('No answer from the device')|json_encode }}).show();
    }
    function render(d) {
        var b = d.board || {}, sys = d.system || {}, mem = sys.memory || {};
        var load = (sys.load || []).join(' / ');
        var used = (mem.total && typeof mem.available === 'number')
            ? Math.round((mem.total - mem.available) * 100 / mem.total) + '% (' +
              humanBytes(mem.total - mem.available) + ' / ' + humanBytes(mem.total) + ')'
            : dash;
        var summary = $('#ov_summary tbody').empty();
        $.each([
            [{{ lang._('Model')|json_encode }}, b.model],
            [{{ lang._('Hostname')|json_encode }}, b.hostname],
            [{{ lang._('Firmware')|json_encode }}, b.firmware],
            [{{ lang._('Target')|json_encode }}, b.target],
            [{{ lang._('Kernel')|json_encode }}, b.kernel],
            [{{ lang._('Uptime')|json_encode }}, humanUptime(sys.uptime_s)],
            [{{ lang._('Load (1/5/15 min)')|json_encode }}, load || dash],
            [{{ lang._('Memory used')|json_encode }}, used]
        ], function (i, r) {
            summary.append($('<tr>').append($('<th>').text(r[0]), $('<td>').text(val(r[1]))));
        });
        var radios = $('#ov_radios tbody').empty();
        $.each(d.radios || [], function (i, r) {
            var channel = val(r.channel);
            if (r.channel_live !== null && r.channel_live !== undefined && String(r.channel_live) !== channel) {
                channel += ' (' + r.channel_live + ')';
            }
            var state = !r.enabled ? {{ lang._('disabled')|json_encode }}
                : (r.up ? {{ lang._('up')|json_encode }} : {{ lang._('down')|json_encode }});
            radios.append(row([r.section, val(r.band), channel, val(r.width),
                typeof r.txpower_live === 'number' ? r.txpower_live + ' dBm' : dash,
                state, val(r.clients)]));
        });
        var nets = $('#ov_networks tbody').empty();
        $.each(d.networks || [], function (i, n) {
            nets.append(row([val(n.ssid), val(n.radio), val(n.band), val(n.encryption),
                yesNo(n.hidden),
                n.enabled ? {{ lang._('enabled')|json_encode }} : {{ lang._('disabled')|json_encode }},
                val(n.ifname), val(n.clients)]));
        });
        $('#ov_error').hide();
        $('#ov_body').show();
    }
    function load_status() {
        $('#ov_loading').show();
        $('#ov_refresh').prop('disabled', true);
        $.ajax({url: '/api/openwrt/device/status/' + encodeURIComponent(uuid), dataType: 'json'})
            .done(function (data) {
                if (data && data.error) { showError(data); } else { render(data); }
            })
            .fail(function () { showError({error: 'UNREACHABLE'}); })
            .always(function () {
                $('#ov_loading').hide();
                $('#ov_refresh').prop('disabled', false);
            });
    }
    $('#ov_refresh').click(load_status);
    load_status();

    // -- clients tab (issue #7) --
    // Usage is computed here from byte counters of consecutive samples.
    var CL_INTERVAL = 5000;
    var clTimer = null, clBusy = false, clPrev = null, clRows = [];
    var clSort = {key: 'hostname', dir: 1};

    function humanRate(bps) {
        if (typeof bps !== 'number') { return dash; }
        var bits = bps * 8, units = ['bit/s', 'kbit/s', 'Mbit/s', 'Gbit/s'], i = 0;
        while (bits >= 1000 && i < units.length - 1) { bits /= 1000; i++; }
        return (i === 0 ? bits.toFixed(0) : bits.toFixed(bits < 10 ? 2 : 1)) + ' ' + units[i];
    }
    function humanSize(b) {
        if (typeof b !== 'number') { return dash; }
        var units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'], i = 0;
        while (b >= 1024 && i < units.length - 1) { b /= 1024; i++; }
        return (i === 0 ? b.toFixed(0) : b.toFixed(1)) + ' ' + units[i];
    }
    function humanDuration(s) {
        if (typeof s !== 'number') { return dash; }
        return humanUptime(s);
    }
    // bytes per second between two counters; null for the first sample, a
    // reset (counter went down) or a non-positive time step
    function rateOf(now, before, seconds) {
        if (typeof now !== 'number' || typeof before !== 'number' || !(seconds > 0) || now < before) {
            return null;
        }
        return (now - before) / seconds;
    }
    function clCompute(data) {
        var seconds = clPrev ? (data.sampled_ms - clPrev.t) / 1000 : 0;
        var next = {t: data.sampled_ms, byKey: {}};
        clRows = $.map(data.clients || [], function (c) {
            var key = c.mac + '|' + c.ifname;    // new key: appeared, no previous sample
            var before = clPrev ? clPrev.byKey[key] : null;
            var row = $.extend({}, c, {
                use_down: before ? rateOf(c.bytes_down, before.d, seconds) : null,
                use_up: before ? rateOf(c.bytes_up, before.u, seconds) : null
            });
            next.byKey[key] = {d: c.bytes_down, u: c.bytes_up};    // vanished clients drop out here
            return row;
        });
        clPrev = next;
    }
    function clValue(row, key) {
        var v = row[key];
        if (key === 'ipv6') { v = (v || []).join(' '); }
        return (v === undefined || v === '') ? null : v;
    }
    function clRender() {
        var rows = clRows.slice().sort(function (a, b) {
            var x = clValue(a, clSort.key), y = clValue(b, clSort.key);
            if (x === null && y === null) { return 0; }
            if (x === null) { return 1; }         // unknown values last
            if (y === null) { return -1; }
            if (typeof x === 'string' || typeof y === 'string') {
                return String(x).localeCompare(String(y), undefined, {numeric: true}) * clSort.dir;
            }
            return (x - y) * clSort.dir;
        });
        var body = $('#cl_table tbody').empty();
        $.each(rows, function (i, c) {
            var rate = function (v) { return typeof v === 'number' ? v + ' Mbit/s' : dash; };
            body.append(row([val(c.hostname), c.mac, val(c.ipv4), (c.ipv6 || []).join(', ') || dash,
                val(c.ssid), val(c.band),
                typeof c.signal === 'number' ? c.signal + ' dBm' : dash,
                rate(c.rate_down_mbps), rate(c.rate_up_mbps),
                val(c.standard) + (typeof c.width_mhz === 'number' ? ' / ' + c.width_mhz + ' MHz' : ''),
                humanDuration(c.connected_s),
                humanRate(c.use_down), humanRate(c.use_up),
                humanSize(c.bytes_down), humanSize(c.bytes_up)]));
        });
        $('#cl_empty').toggle(rows.length === 0);
        $('#cl_table th').removeClass('cl-sorted').find('i').remove();
        $('#cl_table th[data-key="' + clSort.key + '"]').addClass('cl-sorted')
            .append($('<i>').addClass('fa ' + (clSort.dir > 0 ? 'fa-caret-up' : 'fa-caret-down')));
    }
    function clPoll() {
        if (clBusy) { return; }
        clBusy = true;
        $('#cl_loading').show();
        $.ajax({url: '/api/openwrt/device/clients/' + encodeURIComponent(uuid), dataType: 'json'})
            .done(function (data) {
                if (data && data.error) {
                    var text = errorText[data.error] || (data.error + ': ' + (data.message || ''));
                    $('#cl_error').text(text).show();
                    clPrev = null;                // a gap: do not diff across it
                } else if (data && $.isArray(data.clients)) {
                    $('#cl_error').hide();
                    clCompute(data);
                    clRender();
                }
            })
            .fail(function () {
                $('#cl_error').text(errorText.UNREACHABLE).show();
                clPrev = null;
            })
            .always(function () { clBusy = false; $('#cl_loading').hide(); });
    }
    function clVisible() {
        return !document.hidden && $('#tab_clients').hasClass('active');
    }
    function clStart() {
        if (clTimer !== null || !clVisible()) { return; }
        clPoll();
        clTimer = setInterval(clPoll, CL_INTERVAL);
    }
    function clStop() {
        if (clTimer !== null) { clearInterval(clTimer); clTimer = null; }
        clPrev = null;    // the next sample after a pause has no usable delta
    }
    function clSync() { if (clVisible()) { clStart(); } else { clStop(); } }
    $('#maintabs a[data-toggle="tab"]').on('shown.bs.tab', function () { setTimeout(clSync, 0); });
    $(document).on('visibilitychange', clSync);
    $('#cl_table th').css('cursor', 'pointer').click(function () {
        var key = $(this).data('key');
        clSort = {key: key, dir: clSort.key === key ? -clSort.dir : 1};
        clRender();
    });
    clSync();
    // -- end of clients tab --

    // -- system tab (issues #11, #12) --
    var sysT = {
        applying: {{ lang._('Applying…')|json_encode }},
        confirmed: {{ lang._('Confirmed')|json_encode }},
        unchanged: {{ lang._('Unchanged')|json_encode }},
        rolledBack: {{ lang._('Rolled back')|json_encode }},
        busy: {{ lang._('Another change is waiting for confirmation on the device; try again in a minute')|json_encode }},
        failed: {{ lang._('Failed')|json_encode }},
        invalidName: {{ lang._('Use 1 to 63 letters, digits or hyphens, not starting or ending with a hyphen.')|json_encode }},
        cancel: {{ lang._('Cancel')|json_encode }},
        sending: {{ lang._('Sending…')|json_encode }},
        done: {{ lang._('Done')|json_encode }},
        rebootTitle: {{ lang._('Reboot device')|json_encode }},
        rebootAsk: {{ lang._('Reboot the device now? Wi-Fi and the network behind it are down for a few minutes.')|json_encode }},
        wifiTitle: {{ lang._('Restart Wi-Fi')|json_encode }},
        wifiAsk: {{ lang._('Restart Wi-Fi on the device now? All clients disconnect for a moment.')|json_encode }},
        trustTitle: {{ lang._('Trust new certificate')|json_encode }},
        pinned: {{ lang._('Trusted certificate')|json_encode }},
        offered: {{ lang._('Certificate the device presents now')|json_encode }},
        sameCert: {{ lang._('The device presents the trusted certificate; nothing to change.')|json_encode }},
        differs: {{ lang._('The certificate differs from the trusted one. Trust it only if you changed it on the device.')|json_encode }},
        trust: {{ lang._('Trust')|json_encode }},
        trusted: {{ lang._('New certificate trusted.')|json_encode }}
    };
    var sysHostLoaded = false, sysRecord = null;
    var AJAX_LONG = 170000;    // above the backend's rollback wait (about two minutes)

    function sysFp(fp) {
        return fp ? String(fp).toUpperCase().replace(/(..)(?=.)/g, '$1:') : dash;
    }
    function sysErrorText(data) {
        if (data && data.error === 'BUSY') { return sysT.busy; }
        if (data && data.error === 'INVALID') { return data.message || sysT.invalidName; }
        if (data && data.error) { return errorText[data.error] || (data.error + ': ' + (data.message || '')); }
        return sysT.failed;
    }
    function sysPost(path, data, timeout) {
        return $.ajax({url: '/api/openwrt/' + path + encodeURIComponent(uuid), type: 'POST',
                       data: data || {}, dataType: 'json', timeout: timeout || 70000});
    }
    function sysState($el, kind, text) {
        $el.empty().append($('<span>').addClass(kind).text(' ' + text));
    }
    function sysConfirm(title, message, label, cssClass, onYes) {
        BootstrapDialog.show({
            type: BootstrapDialog.TYPE_WARNING,
            title: title,
            message: $('<p>').text(message),
            buttons: [{label: sysT.cancel, action: function (dlg) { dlg.close(); }},
                      {label: label, cssClass: cssClass, action: function (dlg) { dlg.close(); onYes(); }}]
        });
    }

    // hostname: prefilled from the live status, saved through apply with rollback
    function sysLoadHostname() {
        if (sysHostLoaded) { return; }
        $.ajax({url: '/api/openwrt/device/status/' + encodeURIComponent(uuid), dataType: 'json'})
            .done(function (d) {
                if (d && d.board && d.board.hostname && !sysHostLoaded) {
                    sysHostLoaded = true;
                    $('#sys_hostname').val(d.board.hostname);
                }
            });
    }
    $('#sys_hostname_save').click(function () {
        var name = $.trim($('#sys_hostname').val()), $state = $('#sys_hostname_state');
        if (!/^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/.test(name)) {
            sysState($state, 'text-danger', sysT.invalidName);
            return;
        }
        var $btn = $(this).prop('disabled', true);
        sysState($state, 'text-info', sysT.applying);
        sysPost('device/set_hostname/', {hostname: name}, AJAX_LONG)
            .done(function (d) {
                if (d && d.status === 'confirmed') {
                    sysState($state, 'text-success', sysT.confirmed);
                    $('#sys_hostname').val(name);
                } else if (d && d.status === 'unchanged') {
                    sysState($state, 'text-muted', sysT.unchanged);
                } else if (d && d.error === 'ROLLED_BACK') {
                    sysState($state, 'text-danger', sysT.rolledBack + ': ' + sysErrorText(d));
                } else {
                    sysState($state, 'text-danger', sysErrorText(d));
                }
            })
            .fail(function () { sysState($state, 'text-danger', sysT.failed); })
            .always(function () { $btn.prop('disabled', false); });
    });

    // reboot and Wi-Fi restart, each behind a confirmation
    function sysAction(path, $btn) {
        var $state = $('#sys_action_state');
        $('#sys_reboot, #sys_wifi_restart').prop('disabled', true);
        sysState($state, 'text-info', sysT.sending);
        sysPost(path)
            .done(function (d) {
                if (d && d.status === 'ok') { sysState($state, 'text-success', sysT.done); }
                else { sysState($state, 'text-danger', sysErrorText(d)); }
            })
            .fail(function () { sysState($state, 'text-danger', sysT.failed); })
            .always(function () { $('#sys_reboot, #sys_wifi_restart').prop('disabled', false); });
    }
    $('#sys_reboot').click(function () {
        sysConfirm(sysT.rebootTitle, sysT.rebootAsk, {{ lang._('Reboot')|json_encode }}, 'btn-danger',
            function () { sysAction('device/reboot/'); });
    });
    $('#sys_wifi_restart').click(function () {
        sysConfirm(sysT.wifiTitle, sysT.wifiAsk, {{ lang._('Restart Wi-Fi')|json_encode }}, 'btn-warning',
            function () { sysAction('device/wifi_restart/'); });
    });

    // certificate: pinned values from the device record; trust = probe, confirm, trust_cert
    function sysLoadRecord() {
        $.ajax({url: '/api/openwrt/devices/get_device/' + encodeURIComponent(uuid), dataType: 'json'})
            .done(function (rec) {
                sysRecord = rec && rec.device ? rec.device : null;
                $('#sys_cert').text(sysFp(sysRecord ? sysRecord.cert_sha256 : null));
                $('#sys_hostkey').text(sysRecord && sysRecord.ssh_hostkey_sha256 ? sysRecord.ssh_hostkey_sha256 : dash);
            });
    }
    $('#sys_trust').click(function () {
        var $state = $('#sys_cert_state'), $btn = $(this);
        if (!sysRecord) { sysLoadRecord(); return; }
        $btn.prop('disabled', true);
        sysState($state, 'text-info', sysT.sending);
        $.ajax({url: '/api/openwrt/devices/probe_cert', type: 'POST', dataType: 'json', timeout: 70000,
                data: {host: sysRecord.host, port: sysRecord.port}})
            .done(function (cert) {
                $state.empty();
                if (!cert || cert.error || !cert.sha256) { sysState($state, 'text-danger', sysErrorText(cert)); return; }
                var pinned = String(sysRecord.cert_sha256 || '').toLowerCase();
                if (pinned === cert.sha256) {
                    sysState($state, 'text-muted', sysT.sameCert);
                    return;
                }
                var $body = $('<div>').append(
                    $('<dl class="dl-horizontal">').append(
                        $('<dt>').text(sysT.pinned), $('<dd>').text(sysFp(pinned)),
                        $('<dt>').text(sysT.offered), $('<dd>').text(sysFp(cert.sha256))),
                    $('<p class="text-danger">').text(sysT.differs));
                BootstrapDialog.show({
                    type: BootstrapDialog.TYPE_WARNING,
                    title: sysT.trustTitle,
                    message: $body,
                    buttons: [{label: sysT.cancel, action: function (dlg) { dlg.close(); }},
                              {label: sysT.trust, cssClass: 'btn-warning', action: function (dlg) {
                                  dlg.close();
                                  sysState($state, 'text-info', sysT.sending);
                                  sysPost('devices/trust_cert/', {cert_sha256: cert.sha256})
                                      .done(function (d) {
                                          if (d && d.result === 'ok') {
                                              sysState($state, 'text-success', sysT.trusted);
                                              sysLoadRecord();
                                          } else {
                                              sysState($state, 'text-danger', sysErrorText(d));
                                          }
                                      })
                                      .fail(function () { sysState($state, 'text-danger', sysT.failed); });
                              }}]
                });
            })
            .fail(function () { sysState($state, 'text-danger', sysT.failed); })
            .always(function () { $btn.prop('disabled', false); });
    });
    $('#maintabs a[href="#tab_system"]').on('shown.bs.tab', function () {
        sysLoadHostname();
        sysLoadRecord();
    });
    // -- end of system tab --
});
</script>
{% endif %}
