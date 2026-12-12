#!/usr/local/bin/python3
"""os-openwrt backend, run through configd (SPEC section 2).

Every subcommand prints exactly one JSON document on stdout. Failures print
{"error": CODE, "message": text} and exit with status 1.

Subcommands:
  version                  {"version": "0.1.0"}
  probe-cert <host> <port> leaf certificate: sha256, subject, not_after
  board <uuid>             log in to the device and return "system board"
  check-updates <uuid|all> check firmware and packages, store updates.json
  update-status            print the stored update results
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lib import VERSION  # noqa: E402
from lib import config, ubus, updates  # noqa: E402
from lib.errors import INTERNAL, INVALID, OpenWrtError  # noqa: E402


class _Parser(argparse.ArgumentParser):
    """argparse that reports usage errors as JSON instead of text."""

    def error(self, message):
        raise OpenWrtError(INVALID, "usage: %s" % message)

    def exit(self, status=0, message=None):
        # Only reached for --help; keep stdout JSON-only.
        raise OpenWrtError(INVALID, "usage: openwrt.py "
                           "{version,probe-cert,board,check-updates,update-status} ...")


def _device(uuid):
    device = config.load_device(uuid)
    if not device.enabled:
        raise OpenWrtError(INVALID, "device %s is disabled" % uuid)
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
