import argparse
import os
import sys

from meterkeep.keys import PLANS, KeyStore
from meterkeep.store import Store

DEFAULT_DATA_DIR = "./data"


def _data_dir():
    return os.environ.get("DATA_DIR") or DEFAULT_DATA_DIR


def _cmd_keys_create(args):
    keys = KeyStore(Store(_data_dir()))
    raw_key = keys.create(
        args.account,
        args.plan,
        email=args.email,
        device_id=args.device_id,
        payment_fingerprint=args.payment_fingerprint,
        ip=args.ip,
        user_agent=args.user_agent,
    )
    print(raw_key)
    print("This key is shown once; store it now.", file=sys.stderr)
    return 0


def _cmd_keys_list(_args):
    keys = KeyStore(Store(_data_dir()))
    for record in keys.all_keys():
        print(
            f"{record.key_id}\t{record.account_id}\t{record.plan}\t"
            f"{record.key_created_at.isoformat()}"
        )
    return 0


def _build_parser():
    parser = argparse.ArgumentParser(prog="meterkeep")
    subparsers = parser.add_subparsers(dest="command", required=True)

    keys = subparsers.add_parser("keys", help="manage end-user keys")
    key_commands = keys.add_subparsers(dest="keys_command", required=True)

    create = key_commands.add_parser("create", help="issue a new key")
    create.add_argument("--account", required=True)
    create.add_argument("--plan", required=True, choices=PLANS)
    create.add_argument("--email")
    create.add_argument("--device-id")
    create.add_argument("--payment-fingerprint")
    create.add_argument("--ip")
    create.add_argument("--user-agent")
    create.set_defaults(func=_cmd_keys_create)

    listing = key_commands.add_parser("list", help="list keys")
    listing.set_defaults(func=_cmd_keys_list)
    return parser


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
