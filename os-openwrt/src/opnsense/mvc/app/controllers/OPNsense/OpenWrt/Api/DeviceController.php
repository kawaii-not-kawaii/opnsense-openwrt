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

namespace OPNsense\OpenWrt\Api;

use OPNsense\Base\ApiControllerBase;
use OPNsense\Core\Backend;

class DeviceController extends ApiControllerBase
{
    private const UUID_RE = '/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i';

    /**
     * Board, system info, radios and networks of one device (SPEC section 11).
     * @param string $uuid device id
     */
    public function statusAction($uuid = null)
    {
        // The id goes onto a command line: accept nothing but a UUID.
        if (!is_string($uuid) || !preg_match(self::UUID_RE, $uuid)) {
            return ['error' => 'INVALID', 'message' => 'invalid device id'];
        }
        $result = json_decode(trim((string)(new Backend())->configdpRun('openwrt status', [$uuid], false, 60)), true);
        return is_array($result) ? $result : ['error' => 'INTERNAL', 'message' => 'no answer from the backend'];
    }

    // -- clients (issue #7) --
    /**
     * Connected stations with router-side names and byte counters (SPEC section 8).
     * @param string $uuid device id
     */
    public function clientsAction($uuid = null)
    {
        if (!$this->request->isGet()) {
            return ['error' => 'INVALID', 'message' => 'GET required'];
        }
        if (!is_string($uuid) || !preg_match(self::UUID_RE, $uuid)) {
            return ['error' => 'INVALID', 'message' => 'invalid device id'];
        }
        $result = json_decode(trim((string)(new Backend())->configdpRun('openwrt clients', [$uuid], false, 60)), true);
        return is_array($result) ? $result : ['error' => 'INTERNAL', 'message' => 'no answer from the backend'];
    }
    // -- end of clients --
}
