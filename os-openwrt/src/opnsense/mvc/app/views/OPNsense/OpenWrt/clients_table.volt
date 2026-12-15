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

{#
    Connected clients table (SPEC section 8), shared by the Clients tab of an
    access point page and the Clients page (all access points). Include it with
    partial("OPNsense/OpenWrt/clients_table"), then start it from the page:
        var table = openwrtClients({sources: [{uuid, name}], showAp: bool, visible: fn});
        table.sync();     // after anything that changes visible()
    One table per page.
#}
<style>
    /* the wide table scrolls sideways inside its box at every width */
    .owc-scroll { overflow-x: auto; }
    #owc_table th { cursor: pointer; white-space: nowrap; }
    #owc_table .owc-ap { display: none; }
    #owc_table.owc-show-ap .owc-ap { display: table-cell; }
    #owc_table .owc-more { display: none; }
    #owc_table.owc-show-more .owc-more { display: table-cell; }
</style>
<div id="owc_error" class="alert alert-danger" style="display:none"></div>
<div class="checkbox" style="margin-top: 0;">
    <label><input type="checkbox" id="owc_more"> {{ lang._('Show all columns') }}</label>
</div>
<div class="table-responsive owc-scroll">
    <table class="table table-condensed table-striped" id="owc_table">
        <thead><tr>
            <th data-key="hostname">{{ lang._('Name') }}</th>
            <th data-key="ap" class="owc-ap">{{ lang._('Access point') }}</th>
            <th data-key="mac">{{ lang._('MAC') }}</th>
            <th data-key="ipv4">{{ lang._('IPv4') }}</th>
            <th data-key="ipv6" class="owc-more">{{ lang._('IPv6') }}</th>
            <th data-key="ssid">{{ lang._('Network') }}</th>
            <th data-key="band">{{ lang._('Band') }}</th>
            <th data-key="signal">{{ lang._('Signal') }}</th>
            <th data-key="rate_down_mbps">{{ lang._('Link down') }}</th>
            <th data-key="rate_up_mbps">{{ lang._('Link up') }}</th>
            <th data-key="standard" class="owc-more">{{ lang._('Standard') }}</th>
            <th data-key="connected_s">{{ lang._('Connected') }}</th>
            <th data-key="use_down">{{ lang._('Usage down') }}</th>
            <th data-key="use_up">{{ lang._('Usage up') }}</th>
            <th data-key="bytes_down" class="owc-more">{{ lang._('Total down') }}</th>
            <th data-key="bytes_up" class="owc-more">{{ lang._('Total up') }}</th>
        </tr></thead>
        <tbody></tbody>
    </table>
</div>
<p id="owc_empty" style="display:none"></p>
<span id="owc_loading" style="display:none"><i class="fa fa-spinner fa-spin"></i></span>
<script>
window.openwrtClients = function (opts) {
    // Error texts follow SPEC section 4.3.
    var errorText = {
        UNREACHABLE: {{ lang._('Offline')|json_encode }},
        CERT_CHANGED: {{ lang._('Certificate changed')|json_encode }},
        AUTH_FAILED: {{ lang._('Login rejected: run setup again')|json_encode }},
        ACL_DENIED: {{ lang._('AP permissions out of date: run setup again')|json_encode }}
    };
    var T = {
        none: {{ lang._('No clients connected')|json_encode }},
        noSources: {{ lang._('No access points are enabled.')|json_encode }}
    };
    // Usage is computed here from byte counters of consecutive samples.
    var INTERVAL = 5000;
    var dash = '–', nb = ' ';
    var bandNames = {'2g': '2.4 GHz', '5g': '5 GHz', '6g': '6 GHz', '60g': '60 GHz'};
    var timer = null, sort = {key: 'hostname', dir: 1};
    var showAp = !!opts.showAp, visible = opts.visible || function () { return true; };
    var states = [];    // per access point: {uuid, name, prev, rows, error, busy, answered}

    function val(v) {
        return (v === null || v === undefined || v === '') ? dash : String(v);
    }
    function band(b) {
        return bandNames[b] || val(b);
    }
    function humanDuration(s) {
        if (typeof s !== 'number') { return dash; }
        var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
        if (d > 0) { return d + 'd' + nb + h + 'h' + nb + m + 'm'; }
        if (h > 0) { return h + 'h' + nb + m + 'm'; }
        return m + 'm' + nb + Math.floor(s % 60) + 's';
    }
    function humanRate(bps) {
        if (typeof bps !== 'number') { return dash; }
        var bits = bps * 8, units = ['bit/s', 'kbit/s', 'Mbit/s', 'Gbit/s'], i = 0;
        while (bits >= 1000 && i < units.length - 1) { bits /= 1000; i++; }
        return (i === 0 ? bits.toFixed(0) : bits.toFixed(bits < 10 ? 2 : 1)) + nb + units[i];
    }
    function humanSize(b) {
        if (typeof b !== 'number') { return dash; }
        var units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'], i = 0;
        while (b >= 1024 && i < units.length - 1) { b /= 1024; i++; }
        return (i === 0 ? b.toFixed(0) : b.toFixed(1)) + nb + units[i];
    }
    // bytes per second between two counters; null for the first sample, a
    // reset (counter went down) or a non-positive time step
    function rateOf(now, before, seconds) {
        if (typeof now !== 'number' || typeof before !== 'number' || !(seconds > 0) || now < before) {
            return null;
        }
        return (now - before) / seconds;
    }
    function compute(st, data) {
        var seconds = st.prev ? (data.sampled_ms - st.prev.t) / 1000 : 0;
        var next = {t: data.sampled_ms, byKey: {}};
        st.rows = $.map(data.clients || [], function (c) {
            var key = c.mac + '|' + c.ifname;    // new key: appeared, no previous sample
            var before = st.prev ? st.prev.byKey[key] : null;
            next.byKey[key] = {d: c.bytes_down, u: c.bytes_up};    // vanished clients drop out here
            return $.extend({}, c, {
                ap: st.name, ap_uuid: st.uuid,
                use_down: before ? rateOf(c.bytes_down, before.d, seconds) : null,
                use_up: before ? rateOf(c.bytes_up, before.u, seconds) : null
            });
        });
        st.prev = next;
    }
    function sortValue(row, key) {
        var v = row[key];
        if (key === 'ipv6') { v = (v || []).join(' '); }
        return (v === undefined || v === '') ? null : v;
    }
    function render() {
        var rows = [];
        $.each(states, function (i, st) { rows = rows.concat(st.rows); });
        rows.sort(function (a, b) {
            var x = sortValue(a, sort.key), y = sortValue(b, sort.key);
            if (x === null && y === null) { return 0; }
            if (x === null) { return 1; }         // unknown values last
            if (y === null) { return -1; }
            if (typeof x === 'string' || typeof y === 'string') {
                return String(x).localeCompare(String(y), undefined, {numeric: true}) * sort.dir;
            }
            return (x - y) * sort.dir;
        });
        var body = $('#owc_table tbody').empty();
        var rate = function (v) { return typeof v === 'number' ? v + nb + 'Mbit/s' : dash; };
        $.each(rows, function (i, c) {
            var tr = $('<tr>'), td = function (text) { tr.append($('<td>').text(text)); },
                more = function (text) { tr.append($('<td class="owc-more">').text(text)); };
            td(val(c.hostname));
            tr.append($('<td class="owc-ap">').append($('<a>')
                .attr('href', '/ui/openwrt/device/index/' + encodeURIComponent(c.ap_uuid) + '#clients')
                .text(val(c.ap))));
            td(c.mac); td(val(c.ipv4)); more((c.ipv6 || []).join(', ') || dash);
            td(val(c.ssid)); td(band(c.band));
            td(typeof c.signal === 'number' ? c.signal + nb + 'dBm' : dash);
            td(rate(c.rate_down_mbps)); td(rate(c.rate_up_mbps));
            more(val(c.standard) + (typeof c.width_mhz === 'number' ? ' / ' + c.width_mhz + nb + 'MHz' : ''));
            td(humanDuration(c.connected_s));
            td(humanRate(c.use_down)); td(humanRate(c.use_up));
            more(humanSize(c.bytes_down)); more(humanSize(c.bytes_up));
            body.append(tr);
        });

        var errors = $.grep(states, function (st) { return st.error; });
        var $err = $('#owc_error').empty().toggle(errors.length > 0);
        $.each(errors, function (i, st) {
            $err.append($('<div>').text(showAp ? st.name + ': ' + st.error : st.error));
        });
        var answered = $.grep(states, function (st) { return st.answered && !st.error; }).length > 0;
        var empty = states.length === 0 ? T.noSources : (answered && rows.length === 0 ? T.none : '');
        $('#owc_empty').text(empty).toggle(empty !== '');
        $('#owc_loading').toggle($.grep(states, function (st) { return st.busy; }).length > 0);

        $('#owc_table th').find('i').remove();
        $('#owc_table th[data-key="' + sort.key + '"]')
            .append($('<i>').addClass('fa ' + (sort.dir > 0 ? 'fa-caret-up' : 'fa-caret-down')));
    }
    function fail(st, text) {
        st.error = text;
        st.rows = [];
        st.prev = null;    // a gap: do not diff across it
    }
    function poll(st) {
        if (st.busy) { return; }
        st.busy = true;
        render();
        $.ajax({url: '/api/openwrt/device/clients/' + encodeURIComponent(st.uuid), dataType: 'json'})
            .done(function (data) {
                if (data && data.error) {
                    fail(st, errorText[data.error] || (data.error + ': ' + (data.message || '')));
                } else if (data && $.isArray(data.clients)) {
                    st.error = null;
                    compute(st, data);
                } else {
                    fail(st, errorText.UNREACHABLE);
                }
            })
            .fail(function () { fail(st, errorText.UNREACHABLE); })
            .always(function () { st.busy = false; st.answered = true; render(); });
    }
    function pollAll() {
        $.each(states, function (i, st) { poll(st); });
    }
    function start() {
        if (timer !== null) { return; }
        pollAll();
        timer = setInterval(pollAll, INTERVAL);
    }
    function stop() {
        if (timer !== null) { clearInterval(timer); timer = null; }
        // the next sample after a pause has no usable delta
        $.each(states, function (i, st) { st.prev = null; });
    }
    function sync() {
        if (!document.hidden && visible()) { start(); } else { stop(); }
    }

    $.each(opts.sources || [], function (i, s) {
        states.push({uuid: s.uuid, name: s.name, prev: null, rows: [], error: null, busy: false, answered: false});
    });
    $('#owc_table').toggleClass('owc-show-ap', showAp);
    // IPv6, standard and totals are hidden until asked for; the browser remembers
    // the choice (storage can be blocked: then it lasts until the page is left)
    var MORE_KEY = 'openwrt.clients.allColumns';
    function showMore(on) {
        $('#owc_more').prop('checked', on);
        $('#owc_table').toggleClass('owc-show-more', on);
        if (!on && $('#owc_table th[data-key="' + sort.key + '"]').hasClass('owc-more')) {
            sort = {key: 'hostname', dir: 1};    // never sort by a hidden column
            render();
        }
    }
    var stored = null;
    try { stored = window.localStorage.getItem(MORE_KEY); } catch (e) { /* blocked */ }
    showMore(stored === '1');
    $('#owc_more').on('change', function () {
        showMore(this.checked);
        try { window.localStorage.setItem(MORE_KEY, this.checked ? '1' : '0'); } catch (e) { /* blocked */ }
    });
    $('#owc_table th').off('click.owc').on('click.owc', function () {
        var key = $(this).data('key');
        sort = {key: key, dir: sort.key === key ? -sort.dir : 1};
        render();
    });
    $(document).on('visibilitychange', sync);
    render();
    return {sync: sync};
};
</script>
