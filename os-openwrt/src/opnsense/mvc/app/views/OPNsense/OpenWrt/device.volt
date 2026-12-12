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
    <div id="tab_overview" class="tab-pane fade in active"><p>{{ lang._('Coming soon') }}</p></div>
    <div id="tab_radios" class="tab-pane fade in"><p>{{ lang._('Coming soon') }}</p></div>
    <div id="tab_networks" class="tab-pane fade in"><p>{{ lang._('Coming soon') }}</p></div>
    <div id="tab_clients" class="tab-pane fade in"><p>{{ lang._('Coming soon') }}</p></div>
    <div id="tab_system" class="tab-pane fade in"><p>{{ lang._('Coming soon') }}</p></div>
</div>
