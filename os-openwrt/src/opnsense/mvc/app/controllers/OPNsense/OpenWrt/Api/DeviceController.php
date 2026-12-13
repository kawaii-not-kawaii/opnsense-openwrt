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
            return ['error' => 'INVALID', 'message' => 'invalid access point id'];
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
            return ['error' => 'INVALID', 'message' => 'invalid access point id'];
        }
        $result = json_decode(trim((string)(new Backend())->configdpRun('openwrt clients', [$uuid], false, 60)), true);
        return is_array($result) ? $result : ['error' => 'INTERNAL', 'message' => 'no answer from the backend'];
    }
    // -- end of clients --

    // -- wireless (issues #9, #10) --
    private const WIFI_RUNDIR = '/var/run/openwrt';
    private const SECTION_RE = '/^[A-Za-z0-9_]+$/';
    private const FORM_MAX = 65536;

    /**
     * Radios with their allowed values and AP networks (SPEC 7.1, 7.2); never a key.
     * @param string $uuid device id
     */
    public function getWirelessAction($uuid = null)
    {
        if (!$this->request->isGet()) {
            return ['error' => 'INVALID', 'message' => 'GET required'];
        }
        if (!is_string($uuid) || !preg_match(self::UUID_RE, $uuid)) {
            return ['error' => 'INVALID', 'message' => 'invalid access point id'];
        }
        $result = json_decode(trim((string)(new Backend())->configdpRun('openwrt get-wireless', [$uuid], false, 90)), true);
        return is_array($result) ? $result : ['error' => 'INTERNAL', 'message' => 'no answer from the backend'];
    }

    /**
     * POST {enabled, channel, htmode, txpower, country}: change one radio (SPEC 6, 7.1).
     */
    public function setRadioAction($uuid = null, $section = null)
    {
        return $this->saveWireless('set-radio', $uuid, $section);
    }

    /**
     * POST {enabled, ssid, encryption, key, hidden}: change one network (SPEC 6, 7.2).
     * A blank key keeps the current one. The body can hold a Wi-Fi key: it is
     * never logged and reaches the backend only as a 0600 file.
     */
    public function setNetworkAction($uuid = null, $section = null)
    {
        return $this->saveWireless('set-network', $uuid, $section);
    }

    private function saveWireless($action, $uuid, $section)
    {
        if (!$this->request->isPost()) {
            return ['error' => 'INVALID', 'message' => 'POST required'];
        }
        if (!is_string($uuid) || !preg_match(self::UUID_RE, $uuid)) {
            return ['error' => 'INVALID', 'message' => 'invalid access point id'];
        }
        if (!is_string($section) || !preg_match(self::SECTION_RE, $section)) {
            return ['error' => 'INVALID', 'message' => 'invalid section name',
                'fields' => ['section' => 'invalid section name']];
        }
        $raw = (string)$this->request->getRawBody();
        $form = strlen($raw) <= self::FORM_MAX ? json_decode($raw, true) : null;
        $raw = null;
        if (!is_array($form)) {
            $form = $this->request->getPost();
        }
        if (!is_array($form) || ($form !== [] && array_keys($form) === range(0, count($form) - 1))) {
            return ['error' => 'INVALID', 'message' => 'the form must be a JSON object'];
        }
        $json = json_encode((object)$form);
        $form = null;
        if ($json === false || strlen($json) > self::FORM_MAX) {
            return ['error' => 'INVALID', 'message' => 'the form cannot be encoded'];
        }

        if (!is_dir(self::WIFI_RUNDIR)) {
            @mkdir(self::WIFI_RUNDIR, 0700, true);
        }
        @chmod(self::WIFI_RUNDIR, 0700);
        $old_umask = umask(0077);
        $file = @tempnam(self::WIFI_RUNDIR, 'form-');
        umask($old_umask);
        if ($file === false || dirname($file) !== self::WIFI_RUNDIR) {
            if ($file !== false) {
                @unlink($file);
            }
            return ['error' => 'INTERNAL', 'message' => 'cannot create a file in ' . self::WIFI_RUNDIR];
        }
        try {
            chmod($file, 0600);
            if (file_put_contents($file, $json) !== strlen($json)) {
                return ['error' => 'INTERNAL', 'message' => 'cannot write the form file'];
            }
            $json = null;
            /* up to ~75 s when rpcd rolls back (SPEC 6) */
            $out = (new Backend())->configdpRun('openwrt ' . $action, [$uuid, $section, $file], false, 150);
        } finally {
            $json = null;
            if (file_exists($file)) {
                @unlink($file);
            }
        }
        $result = json_decode(trim((string)$out), true);
        return is_array($result) ? $result : ['error' => 'INTERNAL', 'message' => 'no answer from the backend'];
    }
    // -- end of wireless --

    // -- system (issues #11, #12) --
    /**
     * Run one POST-only configd action on a device and return its JSON.
     * @param string $uuid device id
     * @param string $action configd action name
     * @param array $extra further parameters
     * @param int $timeout seconds to wait for the backend
     */
    private function runSystem($uuid, $action, $extra, $timeout)
    {
        if (!$this->request->isPost()) {
            return ['error' => 'INVALID', 'message' => 'POST required'];
        }
        if (!is_string($uuid) || !preg_match(self::UUID_RE, $uuid)) {
            return ['error' => 'INVALID', 'message' => 'invalid access point id'];
        }
        $result = json_decode(
            trim((string)(new Backend())->configdpRun('openwrt ' . $action, array_merge([$uuid], $extra), false, $timeout)),
            true
        );
        return is_array($result) ? $result : ['error' => 'INTERNAL', 'message' => 'no answer from the backend'];
    }

    /**
     * POST {hostname}: change the hostname with rollback (SPEC sections 6, 7.3).
     * Waits for the AP to confirm or roll back (about two minutes at most).
     * @param string $uuid device id
     */
    public function setHostnameAction($uuid = null)
    {
        $hostname = $this->request->getPost('hostname', 'string', '');
        // RFC 1123 label; checked again by the backend.
        if (!is_string($hostname) || !preg_match('/^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/D', $hostname)) {
            return ['error' => 'INVALID', 'message' => gettext(
                'Use 1 to 63 letters, digits or hyphens, not starting or ending with a hyphen.'
            )];
        }
        return $this->runSystem($uuid, 'set-hostname', [$hostname], 150);
    }

    /**
     * POST: reboot the device (ubus system reboot).
     * @param string $uuid device id
     */
    public function rebootAction($uuid = null)
    {
        return $this->runSystem($uuid, 'reboot', [], 60);
    }

    /**
     * POST: restart Wi-Fi ("/sbin/wifi up" on the AP via rpcd file exec).
     * @param string $uuid device id
     */
    public function wifiRestartAction($uuid = null)
    {
        return $this->runSystem($uuid, 'wifi-restart', [], 60);
    }
    // -- end of system --
}
