import argparse
import os
import secrets
import sys

from meterkeep import audit, evaluate, replay, synth
from meterkeep.config import Config
from meterkeep.gateway import make_server, start_demo_loop
from meterkeep.keys import PLANS, KeyStore
from meterkeep.store import Store

DEFAULT_DATA_DIR = "./data"


def _data_dir():
    return os.environ.get("DATA_DIR") or DEFAULT_DATA_DIR


def _cmd_keys_create(args):
    keys = KeyStore(Store(_data_dir()))
    if args.canary:
        if args.account or args.plan:
            raise ValueError("--canary cannot be combined with --account or --plan")
        raw_key = keys.create_canary(args.label)
    else:
        if not args.account:
            raise ValueError("--account is required unless --canary is set")
        if args.plan not in PLANS:
            raise ValueError(f"--plan must be one of {PLANS} unless --canary is set")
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
            f"{record.key_created_at.isoformat()}\t"
            f"{str(record.canary).lower()}"
        )
    return 0


def _cmd_serve(args):
    config = Config.from_args(args)
    if not config.admin_token:
        config.admin_token = secrets.token_urlsafe(24)
        print(f"admin token: {config.admin_token}", file=sys.stderr)
    server = make_server(
        config,
        config.data_dir,
        host=config.host,
        port=config.port,
        upstream_base=config.upstream_url,
    )
    demo_stop = None
    if config.demo_loop:
        demo_stop = start_demo_loop(server, minutes=config.demo_loop_minutes)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if demo_stop is not None:
            demo_stop.set()
        server.server_close()
    return 0


def _cmd_replay(args):
    try:
        result = replay.run_replay(
            args.target,
            args.admin_token,
            speed=args.speed,
            seed=args.seed,
            run_id=args.run_id,
            sim_start=args.sim_start,
            real_model=args.real_model,
        )
    except replay.ReplayError as exc:
        print(str(exc), file=sys.stderr)
        return exc.exit_code
    print(replay.format_result(result))
    return 0


def _cmd_synth(args):
    signups, usage, truth = synth.build(
        days=args.days, accounts=args.accounts, seed=args.seed, hard=args.hard
    )
    synth.write(args.out, signups, usage, truth)
    print(
        f"wrote {len(signups)} signups, {len(usage)} usage rows and "
        f"{len(truth['keys'])} keys to {args.out}"
    )
    return 0


def _cmd_eval(args):
    signups, usage, truth = evaluate.load_data(args.data)
    metrics = evaluate.evaluate(signups, usage, truth)
    print(evaluate.format_metrics(metrics))
    return 0 if metrics.hard or metrics.all_targets_met else 1


def _cmd_audit(args):
    findings = audit.run_audit(args.signups, args.usage, args.out)
    print(
        f"flagged {len(findings['flagged_accounts'])} accounts and "
        f"{len(findings['alerted_keys'])} keys; "
        f"{len(findings['groups'])} linked groups, "
        f"{len(findings['relays'])} relays; "
        f"wrote {args.out}/findings.json and {args.out}/report.html"
    )
    return 0


def _build_parser():
    parser = argparse.ArgumentParser(prog="meterkeep")
    subparsers = parser.add_subparsers(dest="command", required=True)

    keys = subparsers.add_parser("keys", help="manage end-user keys")
    key_commands = keys.add_subparsers(dest="keys_command", required=True)

    create = key_commands.add_parser("create", help="issue a new key")
    create.add_argument("--account")
    create.add_argument("--plan", choices=PLANS)
    create.add_argument("--canary", action="store_true")
    create.add_argument("--label", default="")
    create.add_argument("--email")
    create.add_argument("--device-id")
    create.add_argument("--payment-fingerprint")
    create.add_argument("--ip")
    create.add_argument("--user-agent")
    create.set_defaults(func=_cmd_keys_create)

    listing = key_commands.add_parser("list", help="list keys")
    listing.set_defaults(func=_cmd_keys_list)

    serve = subparsers.add_parser("serve", help="run the gateway")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8787")))
    serve.add_argument("--mode", choices=("shadow", "enforce"), default="shadow")
    serve.add_argument("--upstream", choices=("fireworks", "mock"), default="fireworks")
    serve.add_argument("--upstream-url", default=None)
    serve.add_argument("--daily-budget-usd", type=float, default=5.0)
    serve.add_argument("--trusted-peer", action="append", default=None)
    serve.add_argument("--client-ip-header", default="X-Meterkeep-End-User-IP")
    serve.add_argument("--sim-clock", action="store_true")
    serve.add_argument("--free-quota", type=int, default=20000)
    serve.add_argument("--trial-quota", type=int, default=50000)
    serve.add_argument("--public-dashboard", action="store_true")
    serve.add_argument(
        "--containment", choices=("silent", "explicit"), default="silent"
    )
    serve.add_argument("--decoy-model")
    serve.add_argument("--alert-webhook")
    serve.add_argument("--demo-loop", action="store_true")
    serve.add_argument("--demo-loop-minutes", type=float, default=15.0)
    serve.set_defaults(func=_cmd_serve)

    replay_parser = subparsers.add_parser(
        "replay", help="drive the attack replay against a gateway"
    )
    replay_parser.add_argument("--target", required=True)
    replay_parser.add_argument("--admin-token", required=True)
    replay_parser.add_argument("--speed", type=float, default=1.0)
    replay_parser.add_argument("--seed", type=int, default=7)
    replay_parser.add_argument("--run-id")
    replay_parser.add_argument("--sim-start")
    replay_parser.add_argument("--real-model")
    replay_parser.set_defaults(func=_cmd_replay)

    synth_parser = subparsers.add_parser(
        "synth", help="generate synthetic logs with ground truth"
    )
    synth_parser.add_argument("--days", type=int, default=30)
    synth_parser.add_argument("--accounts", type=int, default=1400)
    synth_parser.add_argument("--seed", type=int, default=7)
    synth_parser.add_argument("--out", default="data/synth")
    synth_parser.add_argument("--hard", action="store_true")
    synth_parser.set_defaults(func=_cmd_synth)

    eval_parser = subparsers.add_parser(
        "eval", help="evaluate detector metrics on synthetic data"
    )
    eval_parser.add_argument("--data", default="data/synth")
    eval_parser.set_defaults(func=_cmd_eval)

    audit_parser = subparsers.add_parser(
        "audit", help="audit exported signup and usage logs offline"
    )
    audit_parser.add_argument("--signups", required=True)
    audit_parser.add_argument("--usage", required=True)
    audit_parser.add_argument("--out", default="report/")
    audit_parser.set_defaults(func=_cmd_audit)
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
