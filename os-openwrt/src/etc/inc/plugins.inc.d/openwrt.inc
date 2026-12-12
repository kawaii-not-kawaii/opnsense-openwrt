<?php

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
 * POSSIBILITY OF SUCH DAMAGE.
 */

function openwrt_syslog()
{
    $logfacilities = [];

    $logfacilities['openwrt'] = [
        'facility' => ['openwrt'],
    ];

    return $logfacilities;
}

/*
 * Daily update check (SPEC section 9) at a fixed minute between 03:00 and
 * 05:00. Hour and minute come from the hostname, so they differ between
 * routers (the OpenWrt mirrors see no thundering herd) but do not change on
 * every reload.
 */
function openwrt_cron()
{
    $jobs = [];

    $model = new \OPNsense\OpenWrt\OpenWrt();
    if ((string)$model->general->update_check !== '1') {
        return $jobs;
    }

    $seed = hexdec(substr(md5((string)gethostname()), 0, 6)) % 120;
    $hour = 3 + intdiv($seed, 60);
    $minute = $seed % 60;
    $jobs[]['autocron'] = [
        '/usr/local/sbin/configctl -d openwrt check-updates all',
        (string)$minute,
        (string)$hour,
    ];

    return $jobs;
}
