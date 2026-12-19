import os
from dataclasses import dataclass, field

DEFAULT_TRUSTED_PEERS = ("127.0.0.1", "::1")


@dataclass
class Config:
    data_dir: str = "./data"
    fireworks_api_key: str | None = None
    admin_token: str = ""
    host: str = "127.0.0.1"
    port: int = 8787
    mode: str = "shadow"
    upstream: str = "fireworks"
    daily_budget_usd: float = 5.0
    trusted_peer: list[str] = field(default_factory=lambda: list(DEFAULT_TRUSTED_PEERS))
    client_ip_header: str = "X-Meterkeep-End-User-IP"
    sim_clock: bool = False
    free_quota: int = 20000
    trial_quota: int = 50000
    public_dashboard: bool = False
    containment: str = "silent"
    decoy_model: str | None = None
    alert_webhook: str | None = None
    demo_loop: bool = False
    demo_loop_minutes: float = 15.0

    @classmethod
    def from_args(cls, args):
        trusted = args.trusted_peer or list(DEFAULT_TRUSTED_PEERS)
        return cls(
            data_dir=os.environ.get("DATA_DIR") or "./data",
            fireworks_api_key=(
                None if args.upstream == "mock" else os.environ.get("FIREWORKS_API_KEY")
            ),
            admin_token=os.environ.get("MK_ADMIN_TOKEN", ""),
            host=args.host,
            port=args.port,
            mode=args.mode,
            upstream=args.upstream,
            daily_budget_usd=args.daily_budget_usd,
            trusted_peer=list(trusted),
            client_ip_header=args.client_ip_header,
            sim_clock=args.sim_clock,
            free_quota=args.free_quota,
            trial_quota=args.trial_quota,
            public_dashboard=args.public_dashboard,
            containment=args.containment,
            decoy_model=args.decoy_model,
            alert_webhook=args.alert_webhook,
            demo_loop=args.demo_loop,
            demo_loop_minutes=args.demo_loop_minutes,
        )
