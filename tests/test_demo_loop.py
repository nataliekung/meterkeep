import json
import threading
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from meterkeep.cli import _build_parser
from meterkeep.config import Config
from meterkeep.gateway import make_server, run_demo_loop_iteration
from meterkeep.store import Store

SIM_START = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parent.parent


def _start(tmp_path, **overrides):
    data_dir = tmp_path / "data"
    values = {
        "data_dir": str(data_dir),
        "admin_token": "demotoken",
        "upstream": "mock",
        "mode": "shadow",
        "sim_clock": True,
        "public_dashboard": True,
        "trusted_peer": ["127.0.0.1"],
    }
    values.update(overrides)
    config = Config(**values)
    server = make_server(
        config,
        data_dir,
        host="127.0.0.1",
        port=0,
        upstream_base="http://127.0.0.1:1/unused",
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    return server, config, data_dir


def test_demo_loop_iteration_flags_accounts(tmp_path):
    server, config, data_dir = _start(tmp_path)
    try:
        result = run_demo_loop_iteration(
            server, speed=0, seed=7, run_id="demo-test", sim_start=SIM_START
        )
    finally:
        server.shutdown()
        server.server_close()
    assert result is not None
    for name in ("farm", "relay"):
        population = result.population(name)
        assert population.ok, (name, population.mismatches)
        assert population.decisions.get("challenge") or population.decisions.get(
            "block"
        )
    events = Store(data_dir).read("events")
    flagged = [
        event
        for event in events
        if event["decision"] in ("challenge", "block") and event["signals"]
    ]
    assert flagged
    assert config.mode == "enforce"


def test_port_env_reaches_config_and_healthz(tmp_path, monkeypatch):
    monkeypatch.setenv("PORT", "0")
    args = _build_parser().parse_args(["serve", "--upstream", "mock"])
    config = Config.from_args(args)
    assert config.port == 0
    server = make_server(
        config,
        tmp_path / "data",
        host="127.0.0.1",
        port=config.port,
        upstream_base="http://127.0.0.1:1/unused",
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/healthz"
        with urllib.request.urlopen(url, timeout=5) as response:
            assert response.status == 200
            assert json.loads(response.read()) == {"status": "ok"}
    finally:
        server.shutdown()
        server.server_close()


def test_demo_loop_flags_reach_config(monkeypatch):
    parser = _build_parser()
    defaults = Config.from_args(parser.parse_args(["serve", "--upstream", "mock"]))
    assert defaults.demo_loop is False
    assert defaults.demo_loop_minutes == 15.0
    args = parser.parse_args(
        ["serve", "--upstream", "mock", "--demo-loop", "--demo-loop-minutes", "1"]
    )
    config = Config.from_args(args)
    assert config.demo_loop is True
    assert config.demo_loop_minutes == 1.0


def test_mock_upstream_ignores_fireworks_key(monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", "fw-secret-value")
    parser = _build_parser()
    mock_config = Config.from_args(parser.parse_args(["serve", "--upstream", "mock"]))
    assert mock_config.fireworks_api_key is None
    real_config = Config.from_args(parser.parse_args(["serve"]))
    assert real_config.fireworks_api_key == "fw-secret-value"


def test_dockerfile_and_dockerignore():
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "FROM python:3.12-slim" in dockerfile
    assert "EXPOSE 8787" in dockerfile
    assert "DATA_DIR=/tmp/meterkeep" in dockerfile
    assert "FIREWORKS" not in dockerfile
    assert "\nUSER " in dockerfile
    for pair in (
        ("--host", "0.0.0.0"),
        ("--upstream", "mock"),
        ("--mode", "shadow"),
        ("--sim-clock",),
        ("--trusted-peer", "127.0.0.1"),
        ("--public-dashboard",),
        ("--demo-loop",),
    ):
        assert ", ".join(f'"{part}"' for part in pair) in dockerfile
    ignored = {
        line.strip()
        for line in (ROOT / ".dockerignore").read_text().splitlines()
        if line.strip()
    }
    assert {"data/", "report/", ".git", ".env", "__pycache__"} <= ignored
