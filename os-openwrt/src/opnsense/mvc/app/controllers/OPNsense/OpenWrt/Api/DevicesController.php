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

use OPNsense\Base\ApiMutableModelControllerBase;
use OPNsense\Core\Backend;
use OPNsense\Core\Config;

class DevicesController extends ApiMutableModelControllerBase
{
    protected static $internalModelName = 'openwrt';
    protected static $internalModelClass = 'OPNsense\OpenWrt\OpenWrt';

    public function searchDeviceAction()
    {
        return $this->searchBase(
            'devices.device',
            ['enabled', 'name', 'host', 'port', 'cert_sha256', 'description'],
            'name'
        );
    }

    public function getDeviceAction($uuid = null)
    {
        return $this->getBase('device', 'devices.device', $uuid);
    }

    public function addDeviceAction()
    {
        return $this->addBase('device', 'devices.device');
    }

    public function setDeviceAction($uuid)
    {
        return $this->setBase('device', 'devices.device', $uuid);
    }

    public function delDeviceAction($uuid)
    {
        return $this->delBase('devices.device', $uuid);
    }

    public function toggleDeviceAction($uuid, $enabled = null)
    {
        return $this->toggleBase('devices.device', $uuid, $enabled);
    }

    /* -- setup and trust-cert (SPEC section 5) ------------------------ */

    /* root password files for the backend; must match openwrt.py's rundir */
    private const RUNDIR = '/var/run/openwrt';
    private const UUID_RE = '/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i';

    private static function failure($code, $message)
    {
        return ['error' => $code, 'message' => $message];
    }

    private static function fingerprint($value)
    {
        $fp = strtolower(str_replace(':', '', trim((string)$value)));
        return preg_match('/^[0-9a-f]{64}$/', $fp) ? $fp : null;
    }

    /* an SSH host key fingerprint as ssh-keygen -l prints it */
    private static function hostkeyFingerprint($value)
    {
        $fp = trim((string)$value);
        return preg_match('/^SHA256:[A-Za-z0-9+\/]{43}$/', $fp) ? $fp : null;
    }

    private static function port($value)
    {
        $port = trim((string)$value);
        return (ctype_digit($port) && (int)$port >= 1 && (int)$port <= 65535) ? (string)(int)$port : null;
    }

    /**
     * Run one configd action of the backend and decode its JSON answer.
     * Never call these detached: configd logs the start of a detached
     * action's output, and setup's output carries the generated password.
     */
    private static function backend($action, array $params, $timeout = 120)
    {
        $out = (new Backend())->configdpRun('openwrt ' . $action, $params, false, $timeout);
        $data = json_decode(trim((string)$out), true);
        if (!is_array($data)) {
            return self::failure('INTERNAL', 'no valid answer from the backend');
        }
        return $data;
    }

    private function deviceNode($uuid)
    {
        if (!is_string($uuid) || !preg_match(self::UUID_RE, $uuid)) {
            return null;
        }
        return $this->getModel()->getNodeByReference('devices.device.' . $uuid);
    }

    /**
     * Store fields of one device record (under the config lock) with an
     * audit message for the configuration history.
     */
    private function storeDevice($uuid, array $values, $message)
    {
        Config::getInstance()->lock();
        $this->invalidateModel();
        $node = $this->deviceNode($uuid);
        if ($node === null) {
            Config::getInstance()->unlock();
            return self::failure('INVALID', 'the access point was deleted meanwhile');
        }
        foreach ($values as $field => $value) {
            $node->$field = $value;
        }
        $result = $this->validate($node, 'device');
        if (!empty($result['validations'])) {
            Config::getInstance()->unlock();
            return self::failure('INVALID', implode(' ', array_map(
                function ($v) {
                    return is_array($v) ? implode(' ', $v) : $v;
                },
                array_values($result['validations'])
            )));
        }
        $this->setSaveAuditMessage($message);
        $this->save();
        return null;
    }

    /**
     * POST {host, port}: the AP's certificate (sha256, subject, not_after),
     * fetched without verification for the user to confirm.
     */
    public function probeCertAction()
    {
        if (!$this->request->isPost()) {
            return self::failure('INVALID', 'POST required');
        }
        $host = trim((string)$this->request->getPost('host', 'string', ''));
        $port = (string)$this->request->getPost('port', 'string', '443');
        $valid_host = filter_var($host, FILTER_VALIDATE_IP) !== false ||
            filter_var($host, FILTER_VALIDATE_DOMAIN, FILTER_FLAG_HOSTNAME) !== false;
        if ($host === '' || !$valid_host) {
            return self::failure('INVALID', gettext('Enter a valid host name or IP address.'));
        }
        if (!ctype_digit($port) || (int)$port < 1 || (int)$port > 65535) {
            return self::failure('INVALID', gettext('Enter a valid port.'));
        }
        return self::backend('probe-cert', [$host, (string)(int)$port], 60);
    }

    /**
     * POST {host, port, ssh_port}: the AP's certificate (as probe_cert) and
     * its SSH host keys ([{type, sha256}]) for the setup dialog.
     */
    public function probeAction()
    {
        if (!$this->request->isPost()) {
            return self::failure('INVALID', 'POST required');
        }
        $host = trim((string)$this->request->getPost('host', 'string', ''));
        $valid_host = filter_var($host, FILTER_VALIDATE_IP) !== false ||
            filter_var($host, FILTER_VALIDATE_DOMAIN, FILTER_FLAG_HOSTNAME) !== false;
        if ($host === '' || !$valid_host) {
            return self::failure('INVALID', gettext('Enter a valid host name or IP address.'));
        }
        $port = self::port($this->request->getPost('port', 'string', '443'));
        $ssh_port = self::port($this->request->getPost('ssh_port', 'string', '22'));
        if ($port === null || $ssh_port === null) {
            return self::failure('INVALID', gettext('Enter a valid port.'));
        }
        return self::backend('probe', [$host, $port, $ssh_port], 90);
    }

    /**
     * POST {root_password, cert_sha256, ssh_hostkey_sha256, ssh_port}:
     * create the restricted login on the AP over SSH (SPEC 5 step 3), then
     * store username, generated password and the confirmed fingerprints.
     * Neither password is ever sent back.
     */
    public function setupAction($uuid = null)
    {
        if (!$this->request->isPost()) {
            return self::failure('INVALID', 'POST required');
        }
        $node = $this->deviceNode($uuid);
        if ($node === null) {
            return self::failure('INVALID', gettext('Unknown access point.'));
        }
        $fp = self::fingerprint($this->request->getPost('cert_sha256', null, ''));
        if ($fp === null) {
            $fp = self::fingerprint((string)$node->cert_sha256);
        }
        if ($fp === null) {
            return self::failure('INVALID', gettext('Confirm the certificate first.'));
        }
        $hostkey = self::hostkeyFingerprint($this->request->getPost('ssh_hostkey_sha256', null, ''));
        if ($hostkey === null) {
            return self::failure('INVALID', gettext('Confirm the SSH host key first.'));
        }
        $ssh_port = self::port($this->request->getPost('ssh_port', 'string', '22'));
        if ($ssh_port === null) {
            return self::failure('INVALID', gettext('Enter a valid SSH port.'));
        }
        $root_password = $this->request->getPost('root_password', null, '');
        if (!is_string($root_password) || $root_password === '') {
            return self::failure('INVALID', gettext('Enter the root password of the access point.'));
        }
        if (strpbrk($root_password, "\r\n") !== false) {
            return self::failure('INVALID', gettext('The password cannot contain line breaks.'));
        }

        /* The root password goes to the backend only as a 0600 file. */
        if (!is_dir(self::RUNDIR)) {
            @mkdir(self::RUNDIR, 0700, true);
        }
        @chmod(self::RUNDIR, 0700);
        $old_umask = umask(0077);
        $file = @tempnam(self::RUNDIR, 'setup-');
        umask($old_umask);
        if ($file === false || dirname($file) !== self::RUNDIR) {
            if ($file !== false) {
                @unlink($file);
            }
            return self::failure('INTERNAL', 'cannot create a file in ' . self::RUNDIR);
        }
        try {
            chmod($file, 0600);
            if (file_put_contents($file, $root_password) !== strlen($root_password)) {
                return self::failure('INTERNAL', 'cannot write the password file');
            }
            $root_password = null;
            $data = self::backend('setup', [$uuid, $file, $fp, $hostkey, $ssh_port], 180);
        } finally {
            $root_password = null;
            if (file_exists($file)) {
                @unlink($file);
            }
        }

        if (isset($data['error'])) {
            return self::failure((string)$data['error'], (string)($data['message'] ?? ''));
        }
        if (
            ($data['status'] ?? '') !== 'ok' || empty($data['password']) ||
            empty($data['username']) || self::fingerprint($data['cert_sha256'] ?? '') !== $fp ||
            ($data['ssh_hostkey_sha256'] ?? '') !== $hostkey
        ) {
            return self::failure('INTERNAL', 'unexpected answer from the backend');
        }
        $name = (string)$node->name;
        $error = $this->storeDevice($uuid, [
            'username' => $data['username'],
            'password' => $data['password'],
            'cert_sha256' => $fp,
            'ssh_hostkey_sha256' => $hostkey,
        ], sprintf('OpenWrt: set up access point %s', $name));
        unset($data['password']);
        if ($error !== null) {
            return $error;
        }
        return [
            'result' => 'ok',
            'username' => $data['username'],
            'cert_sha256' => $fp,
            'ssh_hostkey_sha256' => $hostkey,
            'board' => $data['board'] ?? [],
        ];
    }

    /**
     * POST {cert_sha256}: pin a new certificate after a fresh probe shows
     * the same fingerprint.
     */
    public function trustCertAction($uuid = null)
    {
        if (!$this->request->isPost()) {
            return self::failure('INVALID', 'POST required');
        }
        $node = $this->deviceNode($uuid);
        if ($node === null) {
            return self::failure('INVALID', gettext('Unknown access point.'));
        }
        $fp = self::fingerprint($this->request->getPost('cert_sha256', null, ''));
        if ($fp === null) {
            return self::failure('INVALID', gettext('Invalid certificate fingerprint.'));
        }
        $data = self::backend('trust-cert', [$uuid, $fp], 60);
        if (isset($data['error'])) {
            return self::failure((string)$data['error'], (string)($data['message'] ?? ''));
        }
        if (($data['status'] ?? '') !== 'ok' || self::fingerprint($data['cert_sha256'] ?? '') !== $fp) {
            return self::failure('INTERNAL', 'unexpected answer from the backend');
        }
        $error = $this->storeDevice(
            $uuid,
            ['cert_sha256' => $fp],
            sprintf('OpenWrt: trust new certificate of access point %s', (string)$node->name)
        );
        if ($error !== null) {
            return $error;
        }
        return ['result' => 'ok', 'cert_sha256' => $fp];
    }

    /* -- overview (issue #5, SPEC section 11) -------------------------- */

    /**
     * GET: {"devices": {uuid: {name, host, enabled, status, model,
     * firmware, clients, update}}, "checked": time}. configd caches the
     * answer for 60 seconds, so the grid and the widget never poll the APs
     * more often than that.
     */
    public function overviewAction()
    {
        /* up to four waves of 6 seconds per four devices, plus slack */
        return self::backend('overview', [], 120);
    }

    /* -- end of overview ------------------------------------------------ */
}
