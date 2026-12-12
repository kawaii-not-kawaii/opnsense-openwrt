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
    <div id="tab_clients" class="tab-pane fade in"><p>{{ lang._('Coming soon') }}</p></div>
    <div id="tab_system" class="tab-pane fade in"><p>{{ lang._('Coming soon') }}</p></div>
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
});
</script>
{% endif %}
