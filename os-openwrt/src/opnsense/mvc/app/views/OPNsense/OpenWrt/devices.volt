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
            checkFp: '{{ lang._('Compare the fingerprint with the certificate on the access point (see docs/manual-setup.md, step 2). Trust this certificate?') }}',
            rootPassword: '{{ lang._('Root password of the access point') }}',
            rootHelp: '{{ lang._('Used once to create the restricted login opnsense. It is not stored.') }}',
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
            enterPassword: '{{ lang._('Enter the root password.') }}'
        };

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

        /* load the record, then probe its certificate */
        function probeDevice(uuid, callback) {
            ajaxGet('/api/openwrt/devices/get_device/' + encodeURIComponent(uuid), {}, function (rec) {
                const dev = rec && rec.device ? rec.device : null;
                if (!dev) {
                    showMessage(BootstrapDialog.TYPE_DANGER, T.failed, $('<p>').text(T.failed));
                    return;
                }
                ajaxCall('/api/openwrt/devices/probe_cert', {host: dev.host, port: dev.port}, function (cert) {
                    if (!cert || cert.error || !cert.sha256) {
                        showMessage(BootstrapDialog.TYPE_DANGER, T.failed, $('<p>').text(errorText(cert)));
                        return;
                    }
                    callback(dev, cert);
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

        function openSetup(uuid) {
            probeDevice(uuid, function (dev, cert) {
                const pinned = (dev.cert_sha256 || '').toLowerCase();
                const $body = $('<div>');
                $body.append($('<p>').append($('<strong>').text(dev.name + ' (' + dev.host + ':' + dev.port + ')')));
                $body.append(certDetails(dev, cert));
                if (pinned && pinned === cert.sha256) {
                    $body.append($('<p class="text-success">').text(T.matchesPin));
                } else if (pinned) {
                    $body.append($('<p class="text-danger">').text(T.differsPin));
                }
                $body.append($('<p>').text(T.checkFp));
                const $pw = $('<input type="password" class="form-control" autocomplete="new-password">');
                $body.append($('<div class="form-group">')
                    .append($('<label>').text(T.rootPassword))
                    .append($pw)
                    .append($('<small class="help-block">').text(T.rootHelp)));
                const $status = $('<p>');
                $body.append($status);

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
                            $status.attr('class', '').text(T.working);
                            ajaxCall('/api/openwrt/devices/setup/' + encodeURIComponent(uuid),
                                {root_password: password, cert_sha256: cert.sha256},
                                function (data) {
                                    dlg.close();
                                    $('#grid-devices').bootgrid('reload');
                                    if (data && data.result === 'ok') {
                                        const board = data.board || {};
                                        showMessage(BootstrapDialog.TYPE_SUCCESS, T.done, details([
                                            [T.model, board.model], [T.firmware, board.release],
                                            [T.fingerprint, formatFp(data.cert_sha256)]
                                        ]));
                                    } else {
                                        showMessage(BootstrapDialog.TYPE_DANGER, T.failed, $('<p>').text(errorText(data)));
                                    }
                                });
                        }
                    }]
                });
            });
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
                                    $('#grid-devices').bootgrid('reload');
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
                    sequence: 10
                },
                trust_cert: {
                    method: function () {
                        openTrustCert($(this).data('row-id'));
                    },
                    classname: 'fa fa-fw fa-certificate',
                    title: T.trust,
                    sequence: 20,
                    /* status comes with the overview (#5); until then always offered */
                    filter: function (cell) {
                        const row = cell && cell.getData ? cell.getData() : {};
                        return row.cert_sha256 && (row.status === undefined || row.status === 'CERT_CHANGED');
                    }
                }
            },
            options: {
                formatters: {
                    name_link: function (column, row) {
                        const link = $('<a>').attr('href', '/ui/openwrt/device/' + encodeURIComponent(row.uuid));
                        link.text(row.name);
                        return link.prop('outerHTML');
                    }
                }
            }
        });
    });
</script>

<div class="tab-content content-box">
    <table id="grid-devices" class="table table-condensed table-hover table-striped table-responsive" data-editDialog="DialogDevice">
        <thead>
        <tr>
            <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">{{ lang._('ID') }}</th>
            <th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">{{ lang._('Enabled') }}</th>
            <th data-column-id="name" data-type="string" data-formatter="name_link">{{ lang._('Name') }}</th>
            <th data-column-id="host" data-type="string">{{ lang._('Host') }}</th>
            <th data-column-id="port" data-width="6em" data-type="string">{{ lang._('Port') }}</th>
            <th data-column-id="description" data-type="string">{{ lang._('Description') }}</th>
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

<div class="content-box" style="padding: 1em;">
    <p>{{ lang._('After adding an access point, use the key button to set it up: the plugin shows the certificate of the access point for you to confirm, then uses the root password once to create the restricted login opnsense.') }}</p>
    <p>{{ lang._('Deleting a device here does not change the access point. To remove the login there, run on the access point:') }}</p>
    <pre>for s in $(uci -X show rpcd | sed -n "s/^rpcd\.\([^.]*\)\.username='opnsense'$/\1/p"); do uci delete rpcd.$s; done
uci commit rpcd; rm -f /usr/share/rpcd/acl.d/opnsense.json
sed -i '\#^/usr/share/rpcd/acl.d/opnsense.json$#d' /etc/sysupgrade.conf
/etc/init.d/rpcd reload</pre>
</div>

{{ partial("layout_partials/base_dialog",['fields':formDialogDevice,'id':'DialogDevice','label':lang._('Edit device')])}}
