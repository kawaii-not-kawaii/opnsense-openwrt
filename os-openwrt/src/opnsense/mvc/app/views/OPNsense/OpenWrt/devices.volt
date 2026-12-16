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

<script>
    $(document).ready(function () {
        /* same commands as docs/manual-setup.md, "Removing the login from an access point" */
        const removeLoginCommands = $('#remove-login-commands').text();

        const T = {
            setup: '{{ lang._('Set up') }}',
            trust: '{{ lang._('Trust new certificate') }}',
            setupTitle: '{{ lang._('Set up access point') }}',
            fingerprint: '{{ lang._('SHA-256 fingerprint') }}',
            pinned: '{{ lang._('Pinned fingerprint') }}',
            subject: '{{ lang._('Subject') }}',
            expires: '{{ lang._('Expires') }}',
            matchesPin: '{{ lang._('This is the pinned certificate.') }}',
            differsPin: '{{ lang._('This certificate differs from the pinned one. Only continue if the access point got a new certificate.') }}',
            checkFp: '{{ lang._('Compare the fingerprints with the certificate and the SSH host key on the access point (see docs/manual-setup.md, step 2). Trust them?') }}',
            certificate: '{{ lang._('HTTPS certificate') }}',
            sshHostKeys: '{{ lang._('SSH host keys') }}',
            sshPort: '{{ lang._('SSH port') }}',
            scanAgain: '{{ lang._('Scan again') }}',
            sshUsed: '{{ lang._('Setup logs in over SSH and accepts only this host key:') }}',
            hostkeyPinned: '{{ lang._('Host key from the last setup') }}',
            hostkeyDiffers: '{{ lang._('This SSH host key differs from the one seen at the last setup. Only continue if the access point got new host keys.') }}',
            rootPassword: '{{ lang._('Root password of the access point') }}',
            rootHelp: '{{ lang._('Used once, over SSH, to create the restricted login opnsense. It is not stored.') }}',
            trustSetup: '{{ lang._('Trust and set up') }}',
            cancel: '{{ lang._('Cancel') }}',
            close: '{{ lang._('Close') }}',
            working: '{{ lang._('Working...') }}',
            done: '{{ lang._('Setup complete') }}',
            failed: '{{ lang._('Failed') }}',
            unchanged: '{{ lang._('The access point still shows the pinned certificate. Nothing to do.') }}',
            newCert: '{{ lang._('New certificate') }}',
            trustTitle: '{{ lang._('Trust new certificate') }}',
            trusted: '{{ lang._('New certificate trusted.') }}',
            model: '{{ lang._('Model') }}',
            firmware: '{{ lang._('Firmware') }}',
            enterPassword: '{{ lang._('Enter the root password.') }}',
            /* devices overview (issue #5) */
            online: '{{ lang._('Online') }}',
            offline: '{{ lang._('Offline') }}',
            certChanged: '{{ lang._('Certificate changed') }}',
            authFailed: '{{ lang._('Login rejected') }}',
            aclDenied: '{{ lang._('Permissions out of date') }}',
            notSetUp: '{{ lang._('Not set up') }}',
            disabled: '{{ lang._('Disabled') }}',
            invalid: '{{ lang._('Invalid record') }}',
            error: '{{ lang._('Error') }}',
            checking: '{{ lang._('Checking...') }}',
            refresh: '{{ lang._('Refresh') }}',
            updateTo: '{{ lang._('Update') }}',
            newSeries: '{{ lang._('New series') }}',
            upToDate: '{{ lang._('Up to date') }}',
            packageUpdates: '{{ lang._('package updates') }}',
            packageUpdate: '{{ lang._('package update') }}',
            standardImage: '{{ lang._('Standard image') }}',
            customBuild: '{{ lang._('Custom build') }}',
            extra: '{{ lang._('extra') }}',
            notChecked: '{{ lang._('Not checked') }}',
            checkFailed: '{{ lang._('Check failed') }}',
            lastChecked: '{{ lang._('Last checked') }}',
            deleteTitle: '{{ lang._('Delete access point') }}',
            deleteText: '{{ lang._('Delete this access point? This only deletes the record in OPNsense. The login opnsense stays on the access point until you remove it there (see docs/manual-setup.md, "Removing the login from an access point"):') }}',
            deleteCmd: '{{ lang._('Delete') }}'
        };

        /* ---- overview (issue #5): status cells come from one extra call ---- */
        let overview = {};          /* uuid -> overview row */
        let overviewLoaded = false;
        let overviewChecked = '';
        let gridLoaded = false;     /* the grid's first load is done */

        /* ISO time from the backend, shown in the browser's locale and time zone */
        function localTime(s) {
            const d = s ? new Date(s) : null;
            return d && !isNaN(d.getTime()) ? d.toLocaleString() : (s || '');
        }

        function statusOf(row) {
            return overview[row.uuid] ? overview[row.uuid].status : undefined;
        }

        /* status code -> [label text, bootstrap label class] */
        function statusLabel(status) {
            switch (status) {
                case 'online': return [T.online, 'label-success'];
                case 'UNREACHABLE': return [T.offline, 'label-danger'];
                case 'CERT_CHANGED': return [T.certChanged, 'label-warning'];
                case 'AUTH_FAILED': return [T.authFailed, 'label-danger'];
                case 'ACL_DENIED': return [T.aclDenied, 'label-danger'];
                case 'not-set-up': return [T.notSetUp, 'label-default'];
                case 'disabled': return [T.disabled, 'label-default'];
                case 'INVALID': return [T.invalid, 'label-danger'];
                default: return [T.error + (status ? ' (' + status + ')' : ''), 'label-danger'];
            }
        }

        /* update summary -> {text, cls, second, title}; plain strings, escaped by the caller */
        function updateInfo(u) {
            if (!u) {
                return {text: T.notChecked, cls: 'text-muted'};
            }
            const title = u.checked ? T.lastChecked + ': ' + localTime(u.checked) : '';
            if (u.error) {
                return {text: T.checkFailed + ': ' + u.error, cls: 'text-danger', title: u.message || title};
            }
            if (u.release === 'error') {
                return {text: T.checkFailed, cls: 'text-danger', title: title};
            }
            let text = '', cls = 'text-muted';
            if (u.release === 'update') {
                text = T.updateTo + ': ' + (u.latest || '');
                cls = 'text-warning';
            } else if (u.release === 'new-series') {
                const major = String(u.latest_stable || '').split('.')[0];
                text = T.newSeries + ': ' + (major ? major + '.x' : '');
                cls = 'text-info';
            }
            const n = typeof u.packages === 'number' ? u.packages : 0;
            if (n > 0) {
                const pk = n + ' ' + (n === 1 ? T.packageUpdate : T.packageUpdates);
                text = text ? text + ', ' + pk : pk;
                cls = cls === 'text-muted' ? 'text-warning' : cls;
            }
            if (!text) {
                if (u.release === 'current' || u.packages === 0) {
                    text = T.upToDate;
                    cls = 'text-success';
                } else {
                    text = T.notChecked;
                }
            }
            let second = '';
            if (u.image === 'standard') {
                second = T.standardImage;
            } else if (u.image === 'custom') {
                second = T.customBuild + (typeof u.extra === 'number' ? ' (' + u.extra + ' ' + T.extra + ')' : '');
            }
            return {text: text, cls: cls, second: second, title: title};
        }

        function updateCell(u) {
            const i = updateInfo(u);
            /* the theme's warning colour is hard to read as text: it only colours an icon */
            const $c = $('<span>').append(i.cls === 'text-warning'
                ? $('<span>').append('<i class="fa fa-arrow-circle-up text-warning" aria-hidden="true"></i> ', document.createTextNode(i.text))
                : $('<span>').addClass(i.cls).text(i.text));
            if (i.second) {
                $c.append('<br>').append($('<small class="text-muted">').text(i.second));
            }
            if (i.title) {
                $c.attr('title', i.title);
            }
            return $c.prop('outerHTML');
        }

        function loadOverview() {
            $('#overview-refresh .fa').addClass('fa-spin');
            ajaxGet('/api/openwrt/devices/overview', {}, function (data) {
                $('#overview-refresh .fa').removeClass('fa-spin');
                if (data && data.devices && !data.error) {
                    overview = data.devices;
                    overviewLoaded = true;
                    overviewChecked = data.checked || '';
                    $('#overview-checked').text(overviewChecked ? T.lastChecked + ': ' + localTime(overviewChecked) : '');
                    /* a load still running paints with the new data anyway; reloading
                       now would cancel it (and log "Data Load Response Blocked") */
                    if (gridLoaded) {
                        $('#grid-devices').bootgrid('reload');
                    }
                }
            });
        }

        function reloadAll() {
            $('#grid-devices').bootgrid('reload');
            loadOverview();
        }

        /* the grid is only repainted, the row data comes from search_device */
        function cellFormatter(render) {
            return function (column, row) {
                const o = overview[row.uuid];
                if (!overviewLoaded || !o) {
                    return $('<span class="text-muted">').text(overviewLoaded ? '-' : '').prop('outerHTML');
                }
                return render(o);
            };
        }

        function textCell(value) {
            const text = (value === null || value === undefined || value === '') ? '-' : String(value);
            return $('<span>').text(text).prop('outerHTML');
        }

        /* 64 hex chars -> AB:CD:... for reading */
        function formatFp(fp) {
            return (fp || '').toUpperCase().match(/.{1,2}/g)?.join(':') ?? '';
        }

        /* a <dl> of label/value pairs, all set as text (escaped) */
        function details(pairs) {
            const $dl = $('<dl class="dl-horizontal">');
            pairs.forEach(function (pair) {
                $dl.append($('<dt>').text(pair[0]));
                $dl.append($('<dd>').append($('<code style="word-break: break-all;">').text(pair[1] || '-')));
            });
            return $dl;
        }

        function errorText(data) {
            if (data && data.error) {
                return data.error + ': ' + (data.message || '');
            }
            return T.failed;
        }

        function showMessage(type, title, $content) {
            BootstrapDialog.show({
                type: type,
                title: title,
                message: $content,
                buttons: [{label: T.close, action: function (dlg) { dlg.close(); }}]
            });
        }

        /* the SSH host key setup uses: ed25519, else ecdsa, else rsa */
        function preferredHostKey(keys) {
            const order = ['ssh-ed25519', 'ecdsa-sha2-nistp256', 'ecdsa-sha2-nistp384', 'ecdsa-sha2-nistp521', 'ssh-rsa'];
            const sorted = (keys || []).slice().sort(function (a, b) {
                return order.indexOf(a.type) - order.indexOf(b.type);
            });
            return sorted.length ? sorted[0] : null;
        }

        /* certificate (and with sshPort, SSH host keys) of a device record */
        function probeHost(dev, sshPort, callback, onError) {
            const url = sshPort ? '/api/openwrt/devices/probe' : '/api/openwrt/devices/probe_cert';
            const params = {host: dev.host, port: dev.port};
            if (sshPort) {
                params.ssh_port = sshPort;
            }
            ajaxCall(url, params, function (cert) {
                if (!cert || cert.error || !cert.sha256 || (sshPort && !preferredHostKey(cert.ssh_hostkeys))) {
                    onError(errorText(cert));
                    return;
                }
                callback(cert);
            });
        }

        /* load the record, then probe it */
        function probeDevice(uuid, callback, sshPort) {
            ajaxGet('/api/openwrt/devices/get_device/' + encodeURIComponent(uuid), {}, function (rec) {
                const dev = rec && rec.device ? rec.device : null;
                if (!dev) {
                    showMessage(BootstrapDialog.TYPE_DANGER, T.failed, $('<p>').text(T.failed));
                    return;
                }
                probeHost(dev, sshPort, function (cert) {
                    callback(dev, cert);
                }, function (text) {
                    showMessage(BootstrapDialog.TYPE_DANGER, T.failed, $('<p>').text(text));
                });
            });
        }

        function certDetails(dev, cert) {
            const pairs = [[T.fingerprint, formatFp(cert.sha256)], [T.subject, cert.subject], [T.expires, cert.not_after]];
            if (dev.cert_sha256) {
                pairs.push([T.pinned, formatFp(dev.cert_sha256)]);
            }
            return details(pairs);
        }

        /* fingerprints shown for confirmation; returns the host key setup will use */
        function renderProbe($box, dev, cert) {
            const pinned = (dev.cert_sha256 || '').toLowerCase();
            const pinnedKey = dev.ssh_hostkey_sha256 || '';
            const used = preferredHostKey(cert.ssh_hostkeys);
            $box.empty();
            $box.append($('<h4>').text(T.certificate));
            $box.append(certDetails(dev, cert));
            if (pinned && pinned === cert.sha256) {
                $box.append($('<p class="text-success">').text(T.matchesPin));
            } else if (pinned) {
                $box.append($('<p class="text-danger">').text(T.differsPin));
            }
            $box.append($('<h4>').text(T.sshHostKeys + ' (' + T.sshPort + ' ' + cert.ssh_port + ')'));
            $box.append(details(cert.ssh_hostkeys.map(function (k) {
                return [k.type, k.sha256];
            })));
            $box.append($('<p>').text(T.sshUsed + ' ').append($('<code>').text(used.type + ' ' + used.sha256)));
            if (pinnedKey) {
                $box.append(details([[T.hostkeyPinned, pinnedKey]]));
                if (pinnedKey !== used.sha256) {
                    $box.append($('<p class="text-danger">').text(T.hostkeyDiffers));
                }
            }
            $box.append($('<p>').text(T.checkFp));
            return used;
        }

        function openSetup(uuid) {
            probeDevice(uuid, function (dev, firstCert) {
                let cert = firstCert;
                let used = null;
                const $body = $('<div>');
                $body.append($('<p>').append($('<strong>').text(dev.name + ' (' + dev.host + ':' + dev.port + ')')));
                const $probe = $('<div>');
                $body.append($probe);
                used = renderProbe($probe, dev, cert);
                const $sshPort = $('<input type="number" min="1" max="65535" class="form-control" style="width: 8em; display: inline-block;">')
                    .val(cert.ssh_port);
                const $rescan = $('<button type="button" class="btn btn-default btn-sm">').text(T.scanAgain);
                $body.append($('<div class="form-group">')
                    .append($('<label>').text(T.sshPort))
                    .append($('<div>').append($sshPort).append(' ').append($rescan)));
                const $pw = $('<input type="password" class="form-control" autocomplete="new-password">');
                $body.append($('<div class="form-group">')
                    .append($('<label>').text(T.rootPassword))
                    .append($pw)
                    .append($('<small class="help-block">').text(T.rootHelp)));
                const $status = $('<p>');
                $body.append($status);
                $rescan.on('click', function () {
                    $rescan.prop('disabled', true);
                    $status.attr('class', '').text(T.working);
                    probeHost(dev, String($sshPort.val()), function (fresh) {
                        $rescan.prop('disabled', false);
                        $status.attr('class', '').text('');
                        cert = fresh;
                        used = renderProbe($probe, dev, cert);
                    }, function (text) {
                        $rescan.prop('disabled', false);
                        $status.attr('class', 'text-danger').text(text);
                    });
                });

                const pinned = (dev.cert_sha256 || '').toLowerCase();
                BootstrapDialog.show({
                    type: pinned && pinned !== cert.sha256 ? BootstrapDialog.TYPE_WARNING : BootstrapDialog.TYPE_PRIMARY,
                    title: T.setupTitle,
                    message: $body,
                    closable: true,
                    onhidden: function () { $pw.val(''); },
                    buttons: [{
                        label: T.cancel,
                        action: function (dlg) { dlg.close(); }
                    }, {
                        label: T.trustSetup,
                        cssClass: 'btn-primary',
                        icon: 'fa fa-check',
                        action: function (dlg) {
                            const password = $pw.val();
                            if (!password) {
                                $status.attr('class', 'text-danger').text(T.enterPassword);
                                return;
                            }
                            $pw.val('');
                            const btn = this;
                            btn.disable();
                            btn.spin();
                            dlg.setClosable(false);
                            $rescan.prop('disabled', true);
                            $status.attr('class', '').text(T.working);
                            /* the port and key that were shown, not the input's current value */
                            ajaxCall('/api/openwrt/devices/setup/' + encodeURIComponent(uuid), {
                                root_password: password,
                                cert_sha256: cert.sha256,
                                ssh_hostkey_sha256: used.sha256,
                                ssh_port: cert.ssh_port
                            }, function (data) {
                                dlg.close();
                                reloadAll();
                                if (data && data.result === 'ok') {
                                    const board = data.board || {};
                                    showMessage(BootstrapDialog.TYPE_SUCCESS, T.done, details([
                                        [T.model, board.model], [T.firmware, board.release],
                                        [T.fingerprint, formatFp(data.cert_sha256)],
                                        [T.sshHostKeys, data.ssh_hostkey_sha256]
                                    ]));
                                } else {
                                    showMessage(BootstrapDialog.TYPE_DANGER, T.failed, $('<p>').text(errorText(data)));
                                }
                            });
                        }
                    }]
                });
            }, '22');
        }

        function openTrustCert(uuid) {
            probeDevice(uuid, function (dev, cert) {
                const pinned = (dev.cert_sha256 || '').toLowerCase();
                if (pinned === cert.sha256) {
                    showMessage(BootstrapDialog.TYPE_INFO, T.trustTitle, $('<p>').text(T.unchanged));
                    return;
                }
                const $body = $('<div>');
                $body.append($('<p>').append($('<strong>').text(dev.name + ' (' + dev.host + ':' + dev.port + ')')));
                $body.append(details([
                    [T.pinned, formatFp(pinned)],
                    [T.newCert, formatFp(cert.sha256)], [T.subject, cert.subject], [T.expires, cert.not_after]
                ]));
                $body.append($('<p class="text-danger">').text(T.differsPin));
                BootstrapDialog.show({
                    type: BootstrapDialog.TYPE_WARNING,
                    title: T.trustTitle,
                    message: $body,
                    buttons: [{
                        label: T.cancel,
                        action: function (dlg) { dlg.close(); }
                    }, {
                        label: T.trust,
                        cssClass: 'btn-warning',
                        action: function (dlg) {
                            this.disable();
                            this.spin();
                            ajaxCall('/api/openwrt/devices/trust_cert/' + encodeURIComponent(uuid),
                                {cert_sha256: cert.sha256},
                                function (data) {
                                    dlg.close();
                                    reloadAll();
                                    if (data && data.result === 'ok') {
                                        showMessage(BootstrapDialog.TYPE_SUCCESS, T.trustTitle, $('<p>').text(T.trusted));
                                    } else {
                                        showMessage(BootstrapDialog.TYPE_DANGER, T.failed, $('<p>').text(errorText(data)));
                                    }
                                });
                        }
                    }]
                });
            });
        }

        $("#grid-devices").UIBootgrid({
            search: '/api/openwrt/devices/search_device',
            get: '/api/openwrt/devices/get_device/',
            set: '/api/openwrt/devices/set_device/',
            add: '/api/openwrt/devices/add_device/',
            del: '/api/openwrt/devices/del_device/',
            toggle: '/api/openwrt/devices/toggle_device/',
            commands: {
                setup: {
                    method: function () {
                        openSetup($(this).data('row-id'));
                    },
                    classname: 'fa fa-fw fa-key',
                    title: T.setup,
                    sequence: 10,
                    /* offered on every enabled device: running setup again is safe and
                       is how a newer plugin's ACL reaches an AP that still answers
                       with the old one (on OpenWrt 25.12 that looks Online, with
                       empty Wi-Fi data, rather than ACL_DENIED) */
                    filter: function (cell) {
                        const row = cell && cell.getData ? cell.getData() : {};
                        return statusOf(row) !== 'disabled';
                    }
                },
                trust_cert: {
                    method: function () {
                        openTrustCert($(this).data('row-id'));
                    },
                    classname: 'fa fa-fw fa-certificate',
                    title: T.trust,
                    sequence: 20,
                    filter: function (cell) {
                        const row = cell && cell.getData ? cell.getData() : {};
                        const status = statusOf(row);
                        return row.cert_sha256 && (!overviewLoaded || status === undefined || status === 'CERT_CHANGED');
                    }
                },
                /* replaces the stock delete button: the text says how to remove the login on the AP */
                delete: {
                    method: function () {
                        const uuid = $(this).data('row-id');
                        const $body = $('<div>').append($('<p>').text(T.deleteText))
                            .append($('<pre>').text(removeLoginCommands));
                        BootstrapDialog.show({
                            type: BootstrapDialog.TYPE_DANGER,
                            title: T.deleteTitle,
                            message: $body,
                            buttons: [{
                                label: T.cancel,
                                action: function (dlg) { dlg.close(); }
                            }, {
                                label: T.deleteCmd,
                                cssClass: 'btn-danger',
                                action: function (dlg) {
                                    dlg.close();
                                    ajaxCall('/api/openwrt/devices/del_device/' + encodeURIComponent(uuid), {}, function () {
                                        reloadAll();
                                    });
                                }
                            }]
                        });
                    },
                    classname: 'fa fa-fw fa-trash-o',
                    title: T.deleteCmd,
                    sequence: 100
                }
            },
            options: {
                formatters: {
                    name_link: function (column, row) {
                        const link = $('<a>').attr('href', '/ui/openwrt/device/index/' + encodeURIComponent(row.uuid));
                        link.text(row.name);
                        return link.prop('outerHTML');
                    },
                    status: cellFormatter(function (o) {
                        const l = statusLabel(o.status);
                        return $('<span class="label">').addClass(l[1]).text(l[0]).prop('outerHTML');
                    }),
                    model: cellFormatter(function (o) { return textCell(o.model); }),
                    firmware: cellFormatter(function (o) { return textCell(o.firmware); }),
                    /* the count opens the access point page on its Clients tab */
                    clients: function (column, row) {
                        const o = overview[row.uuid];
                        if (o && typeof o.clients === 'number') {
                            return $('<a>').attr('href', '/ui/openwrt/device/index/' + encodeURIComponent(row.uuid) + '#clients')
                                .text(o.clients).prop('outerHTML');
                        }
                        return cellFormatter(function (x) { return textCell(x.clients); })(column, row);
                    },
                    update: cellFormatter(function (o) { return updateCell(o.update); })
                }
            }
        });

        /* a click anywhere on a row opens the access point page (the same URL as the name
           link). Clicks on links, buttons, inputs and the command and toggle cells keep
           their own meaning. Delegated on the wrapper, so it survives grid repaints and
           works for both the table and the tabulator row markup. */
        $('#grid-devices-box').on('click', 'tbody tr, .tabulator-row', function (e) {
            if (e.which > 1 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) {
                return;
            }
            if ($(e.target).closest('a, button, input, select, textarea, label, .command, [class*="command-"], [data-action], .bootstrap-dialog').length) {
                return;
            }
            const href = $(this).find('a[href^="/ui/openwrt/device/index/"]').first().attr('href');
            if (href) {
                window.location.href = href;
            }
        });

        $('#grid-devices').on('loaded.rs.jquery.bootgrid', function () {
            gridLoaded = true;
        });
        $('#overview-refresh').on('click', loadOverview);
        loadOverview();
    });
</script>

<div class="content-box" style="padding: 0.5em 1em;">
    <button id="overview-refresh" type="button" class="btn btn-xs btn-default"><span class="fa fa-fw fa-refresh"></span> {{ lang._('Refresh') }}</button>
    <small id="overview-checked" class="text-muted" style="margin-left: 0.5em;"></small>
</div>
<style>
    #grid-devices-box tbody tr, #grid-devices-box .tabulator-row { cursor: pointer; }
</style>
<div class="tab-content content-box" id="grid-devices-box">
  <div class="table-responsive">
    <table id="grid-devices" class="table table-condensed table-hover table-striped table-responsive" data-editDialog="DialogDevice">
        <thead>
        <tr>
            <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">{{ lang._('ID') }}</th>
            <th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">{{ lang._('Enabled') }}</th>
            <th data-column-id="name" data-type="string" data-formatter="name_link">{{ lang._('Name') }}</th>
            <th data-column-id="host" data-type="string" data-min-width="110">{{ lang._('Host') }}</th>
            <th data-column-id="status" data-width="12em" data-sortable="false" data-formatter="status">{{ lang._('Status') }}</th>
            <th data-column-id="model" data-sortable="false" data-formatter="model">{{ lang._('Model') }}</th>
            <th data-column-id="firmware" data-width="9em" data-sortable="false" data-formatter="firmware">{{ lang._('Firmware') }}</th>
            <th data-column-id="clients" data-width="6em" data-sortable="false" data-formatter="clients">{{ lang._('Clients') }}</th>
            <th data-column-id="update" data-sortable="false" data-formatter="update">{{ lang._('Update') }}</th>
            <th data-column-id="port" data-width="6em" data-type="string" data-visible="false">{{ lang._('Port') }}</th>
            <th data-column-id="description" data-type="string" data-visible="false">{{ lang._('Description') }}</th>
            <th data-column-id="cert_sha256" data-type="string" data-visible="false">{{ lang._('Certificate') }}</th>
            <th data-column-id="commands" data-width="10em" data-formatter="commands" data-sortable="false">{{ lang._('Commands') }}</th>
        </tr>
        </thead>
        <tbody>
        </tbody>
        <tfoot>
        <tr>
            <td></td>
            <td>
                <button data-action="add" type="button" class="btn btn-xs btn-primary"><span class="fa fa-fw fa-plus"></span></button>
                <button data-action="deleteSelected" type="button" class="btn btn-xs btn-default"><span class="fa fa-fw fa-trash-o"></span></button>
            </td>
        </tr>
        </tfoot>
    </table>
  </div>
</div>

<div class="content-box" style="padding: 1em;">
    <p>{{ lang._('After adding an access point, use the key button to set it up: the plugin shows the HTTPS certificate and the SSH host key of the access point for you to confirm, then logs in over SSH with the root password once to create the restricted login opnsense.') }}</p>
    <p>{{ lang._('Deleting an access point here does not change the access point itself. To remove the login there, run on the access point:') }}</p>
    <pre id="remove-login-commands">for s in $(uci -X show rpcd | sed -n "s/^rpcd\.\([^.]*\)\.username='opnsense'$/\1/p"); do uci delete "rpcd.$s"; done
uci commit rpcd
rm -f /usr/share/rpcd/acl.d/opnsense.json
sed -i '\#^/usr/share/rpcd/acl.d/opnsense.json$#d' /etc/sysupgrade.conf
/etc/init.d/rpcd reload</pre>
</div>

{{ partial("layout_partials/base_dialog",['fields':formDialogDevice,'id':'DialogDevice','label':lang._('Edit access point')])}}
