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

class UpdatesController extends ApiControllerBase
{
    /**
     * Cached results of the last update checks (SPEC section 9).
     */
    public function statusAction()
    {
        $result = json_decode((new Backend())->configdRun('openwrt update-status'), true);
        return is_array($result) ? $result : ['error' => 'INTERNAL', 'message' => 'no answer from the backend'];
    }

    /**
     * Check one device now.
     * @param string $uuid device id
     */
    public function checkAction($uuid = null)
    {
        if (!$this->request->isPost()) {
            return ['error' => 'INVALID', 'message' => 'POST required'];
        }
        // The id goes onto a command line: accept nothing but a UUID.
        if (!is_string($uuid) || !preg_match('/^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$/', $uuid)) {
            return ['error' => 'INVALID', 'message' => 'invalid access point id'];
        }
        $result = json_decode((new Backend())->configdpRun('openwrt check-updates', [$uuid]), true);
        return is_array($result) ? $result : ['error' => 'INTERNAL', 'message' => 'no answer from the backend'];
    }
}
