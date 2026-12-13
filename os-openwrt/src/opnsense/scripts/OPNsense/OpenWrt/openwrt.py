#!/usr/local/bin/python3
"""os-openwrt backend, run through configd (SPEC section 2).

Every subcommand prints exactly one JSON document on stdout. Failures print
{"error": CODE, "message": text} and exit with status 1.

Subcommands:
  version                  {"version": "0.1.0"}
  probe-cert <host> <port> leaf certificate: sha256, subject, not_after
  board <uuid>             log in to the device and return "system board"
  status <uuid>            board, system, radios and networks for the Overview tab
  check-updates <uuid|all> check firmware and packages, store updates.json
  update-status            print the stored update results
  probe <host> <https-port> <ssh-port>
                           certificate (as probe-cert) and SSH host key
                           fingerprints, for the setup dialog
  setup <uuid> <password-file> <cert_sha256> <ssh_hostkey_sha256> [ssh-port]
                           create the restricted login on the AP over SSH
                           (SPEC 5); returns the generated credentials for
                           the API controller to store; the file holds the
                           root password and is deleted before connecting
  trust-cert <uuid> <cert_sha256>
                           succeed if a fresh probe shows this fingerprint
  clients <uuid>           connected stations with router-side names (issue #7)
  overview                 state, model, firmware, clients and update
                           summary of every device record (issue #5)
  apply <uuid> <changes-file>
                           apply settings with rpcd's rollback timer (SPEC 6);
                           the file (JSON list of [config, section, option,
                           value], directly in the run dir) is read and
                           deleted first
  get-wireless <uuid>      radios with allowed values, AP networks (no keys)
  set-radio <uuid> <section> <form-file>
  set-network <uuid> <section> <form-file>
                           validate a Radios / Networks form (JSON object,
                           directly in the run dir, read and deleted first)
                           and apply it with rollback (SPEC 7.1, 7.2)
  set-hostname <uuid> <hostname>
                           change system.@system[0].hostname with rollback
  reboot <uuid>            ubus system reboot
  wifi-restart <uuid>      run "/sbin/wifi up" on the AP (rpcd file exec)
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lib import VERSION  # noqa: E402
from lib import config, ubus, updates  # noqa: E402
from lib import changelog, setup  # noqa: E402  (issue #3: setup)
from lib import overview  # noqa: E402  (issue #5: overview)
from lib import status  # noqa: E402  (issue #6: status)
from lib import apply  # noqa: E402  (issue #8: apply)
from lib import clients  # noqa: E402  (issue #7: clients)
from lib import wireless  # noqa: E402  (issues #9, #10: wireless)
from lib import system  # noqa: E402  (issues #11, #12: system)
from lib.errors import INTERNAL, INVALID, OpenWrtError  # noqa: E402


class _Parser(argparse.ArgumentParser):
    """argparse that reports usage errors as JSON instead of text."""

    def error(self, message):
        raise OpenWrtError(INVALID, "usage: %s" % message)

    def exit(self, status=0, message=None):
        # Only reached for --help; keep stdout JSON-only.
        raise OpenWrtError(INVALID, "usage: openwrt.py "
                           "{version,probe,probe-cert,board,status,check-updates,update-status,setup,"
                           "trust-cert,overview,clients,apply,set-hostname,reboot,wifi-restart,"
                           "get-wireless,set-radio,set-network} ...")


def _device(uuid):
    device = config.load_device(uuid)
    if not device.enabled:
        raise OpenWrtError(INVALID, "access point %s is disabled" % uuid)
    return device


def cmd_version(_args):
    return {"version": VERSION}


def cmd_probe_cert(args):
    try:
        port = int(args.port)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise OpenWrtError(INVALID, "invalid port")
    return ubus.probe_cert(args.host, port)


def cmd_board(args):
    device = _device(args.uuid)
    with ubus.client_for(device, config.ensure_rundir()) as client:
        return client.call("system", "board")


# -- update checks (SPEC section 9) ---------------------------------------

def cmd_check_updates(args):
    if args.target == "all":
        return updates.check_updates(updates.enabled_devices(), True)
    return updates.check_updates([_device(args.target)], False)


def cmd_update_status(_args):
    return updates.read_results()


# -- end of update checks ---------------------------------------------------

# -- status (issue #6) --
def cmd_status(args):
    device = _device(args.uuid)
    with ubus.client_for(device, config.ensure_rundir()) as client:
        return status.collect(client)


def _add_status_parser(sub):
    p = sub.add_parser("status", add_help=False)
    p.add_argument("uuid")
    p.set_defaults(func=cmd_status)
# -- end of status --
# -- clients (issue #7) --
def cmd_clients(args):
    device = _device(args.uuid)
    with ubus.client_for(device, config.ensure_rundir()) as client:
        return clients.collect(client)


def _add_clients_parser(sub):
    p = sub.add_parser("clients", add_help=False)
    p.add_argument("uuid")
    p.set_defaults(func=cmd_clients)
# -- end of clients --
# -- setup and trust-cert (issue #3, SPEC section 5) -----------------

def _port(value, what):
    try:
        port = int(value)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise OpenWrtError(INVALID, "invalid %s" % what)
    return port


def cmd_probe(args):
    return setup.probe(args.host, _port(args.port, "port"),
                       _port(args.ssh_port, "SSH port"))


def cmd_setup(args):
    # Read and delete the root password file before anything else, so it
    # is gone whatever fails next (an unknown device, a bad fingerprint).
    rundir = config.ensure_rundir()
    root_password = setup.read_secret_file(args.password_file, rundir)
    device = config.load_device(args.uuid)
    ssh_port = _port(args.ssh_port, "SSH port")
    host = "host=%s:%s ssh=%s" % (device.host, device.port, ssh_port)
    try:
        result = setup.setup(device, root_password, args.cert_sha256,
                             args.ssh_hostkey_sha256, rundir, ssh_port)
    except Exception as exc:
        changelog.log(device.name, "setup", host, changelog.result_of(exc))
        raise
    changelog.log(device.name, "setup", "%s cert=%s hostkey=%s user=%s"
                  % (host, result["cert_sha256"],
                     result["ssh_hostkey_sha256"], result["username"]), "ok")
    return result


def cmd_trust_cert(args):
    device = config.load_device(args.uuid)
    try:
        result = setup.trust_cert(device, args.cert_sha256)
    except Exception as exc:
        changelog.log(device.name, "trust-cert", "host=%s:%s"
                      % (device.host, device.port), changelog.result_of(exc))
        raise
    changelog.log(device.name, "trust-cert", "cert %s->%s"
                  % (result["previous_sha256"] or "none",
                     result["cert_sha256"]), "ok")
    return result


def _add_setup_parsers(sub):
    p = sub.add_parser("probe", add_help=False)
    p.add_argument("host")
    p.add_argument("port")
    p.add_argument("ssh_port")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("setup", add_help=False)
    p.add_argument("uuid")
    p.add_argument("password_file")
    p.add_argument("cert_sha256")
    p.add_argument("ssh_hostkey_sha256")
    p.add_argument("ssh_port", nargs="?", default="22")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("trust-cert", add_help=False)
    p.add_argument("uuid")
    p.add_argument("cert_sha256")
    p.set_defaults(func=cmd_trust_cert)

# -- end of setup and trust-cert ---------------------------------------

# -- overview (issue #5) --------------------------------------------------

def cmd_overview(_args):
    return overview.overview()


def _add_overview_parsers(sub):
    p = sub.add_parser("overview", add_help=False)
    p.set_defaults(func=cmd_overview)

# -- end of overview --------------------------------------------------------

# -- apply (issue #8) --
def cmd_apply(args):
    # Read and delete the changes file first (it can hold a Wi-Fi key).
    rundir = config.ensure_rundir()
    changes = apply.read_changes_file(args.changes_file, rundir)
    return apply.apply_changes(_device(args.uuid), changes, rundir)


def _add_apply_parser(sub):
    p = sub.add_parser("apply", add_help=False)
    p.add_argument("uuid")
    p.add_argument("changes_file")
    p.set_defaults(func=cmd_apply)
# -- end of apply --
# -- wireless (issues #9, #10) --
def cmd_get_wireless(args):
    device = _device(args.uuid)
    with ubus.client_for(device, config.ensure_rundir()) as client:
        return wireless.collect(client)


def _cmd_save(args, saver):
    # Read and delete the form file first (it can hold a Wi-Fi key).
    rundir = config.ensure_rundir()
    form = apply.read_run_file(args.form_file, rundir)
    wireless.check_section(args.section)
    return saver(_device(args.uuid), args.section, form, rundir)


def cmd_set_radio(args):
    return _cmd_save(args, wireless.set_radio)


def cmd_set_network(args):
    return _cmd_save(args, wireless.set_network)


def _add_wireless_parsers(sub):
    p = sub.add_parser("get-wireless", add_help=False)
    p.add_argument("uuid")
    p.set_defaults(func=cmd_get_wireless)
    for name, func in (("set-radio", cmd_set_radio),
                       ("set-network", cmd_set_network)):
        p = sub.add_parser(name, add_help=False)
        p.add_argument("uuid")
        p.add_argument("section")
        p.add_argument("form_file")
        p.set_defaults(func=func)
# -- end of wireless --

# -- system (issues #11, #12) --
def cmd_set_hostname(args):
    return system.set_hostname(_device(args.uuid), args.hostname,
                               config.ensure_rundir())


def cmd_reboot(args):
    return system.reboot(_device(args.uuid), config.ensure_rundir())


def cmd_wifi_restart(args):
    return system.wifi_restart(_device(args.uuid), config.ensure_rundir())


def _add_system_parsers(sub):
    p = sub.add_parser("set-hostname", add_help=False)
    p.add_argument("uuid")
    p.add_argument("hostname")
    p.set_defaults(func=cmd_set_hostname)

    p = sub.add_parser("reboot", add_help=False)
    p.add_argument("uuid")
    p.set_defaults(func=cmd_reboot)

    p = sub.add_parser("wifi-restart", add_help=False)
    p.add_argument("uuid")
    p.set_defaults(func=cmd_wifi_restart)
# -- end of system --


def build_parser():
    parser = _Parser(prog="openwrt.py", add_help=False)
    sub = parser.add_subparsers(dest="command", parser_class=_Parser)
    sub.required = True

    p = sub.add_parser("version", add_help=False)
    p.set_defaults(func=cmd_version)

    p = sub.add_parser("probe-cert", add_help=False)
    p.add_argument("host")
    p.add_argument("port")
    p.set_defaults(func=cmd_probe_cert)

    p = sub.add_parser("board", add_help=False)
    p.add_argument("uuid")
    p.set_defaults(func=cmd_board)

    # update checks
    p = sub.add_parser("check-updates", add_help=False)
    p.add_argument("target")    # device uuid or "all"
    p.set_defaults(func=cmd_check_updates)

    p = sub.add_parser("update-status", add_help=False)
    p.set_defaults(func=cmd_update_status)
    # end of update checks
    _add_setup_parsers(sub)
    _add_overview_parsers(sub)
    _add_status_parser(sub)
    _add_apply_parser(sub)  # issue #8
    _add_clients_parser(sub)
    _add_wireless_parsers(sub)  # issues #9, #10
    _add_system_parsers(sub)  # issues #11, #12
    return parser


def main(argv=None):
    os.umask(0o077)
    try:
        args = build_parser().parse_args(argv)
        result = args.func(args)
        status = 0
    except OpenWrtError as exc:
        result = exc.as_dict()
        status = 1
    except Exception as exc:  # noqa: BLE001  never leak a traceback
        # Only the exception type: its text could carry request data.
        result = {"error": INTERNAL,
                  "message": "internal error (%s)" % type(exc).__name__}
        status = 1
    sys.stdout.write(json.dumps(result) + "\n")
    sys.stdout.flush()
    return status


if __name__ == "__main__":
    sys.exit(main())
