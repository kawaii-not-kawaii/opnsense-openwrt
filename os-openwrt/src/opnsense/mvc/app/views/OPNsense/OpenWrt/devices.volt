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
        $("#grid-devices").UIBootgrid({
            search: '/api/openwrt/devices/search_device',
            get: '/api/openwrt/devices/get_device/',
            set: '/api/openwrt/devices/set_device/',
            add: '/api/openwrt/devices/add_device/',
            del: '/api/openwrt/devices/del_device/',
            toggle: '/api/openwrt/devices/toggle_device/',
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
            <th data-column-id="commands" data-width="7em" data-formatter="commands" data-sortable="false">{{ lang._('Commands') }}</th>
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

{{ partial("layout_partials/base_dialog",['fields':formDialogDevice,'id':'DialogDevice','label':lang._('Edit device')])}}
