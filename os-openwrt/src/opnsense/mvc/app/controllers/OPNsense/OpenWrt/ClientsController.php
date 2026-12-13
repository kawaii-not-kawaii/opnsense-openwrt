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

namespace OPNsense\OpenWrt;

use OPNsense\OpenWrt\OpenWrt;

/**
 * Clients of every enabled access point in one table (SPEC section 12).
 */
class ClientsController extends \OPNsense\Base\IndexController
{
    public function indexAction()
    {
        $sources = [];
        foreach ((new OpenWrt())->devices->device->iterateItems() as $uuid => $node) {
            if ((string)$node->enabled === '1') {
                $sources[] = ['uuid' => $uuid, 'name' => (string)$node->name];
            }
        }
        usort($sources, function ($a, $b) {
            return strnatcasecmp($a['name'], $b['name']);
        });
        $this->view->sources = $sources;
        $this->view->pick('OPNsense/OpenWrt/clients');
    }
}
