import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from meterkeep import replay
from meterkeep.config import Config
from meterkeep.gateway import make_server

SIM_START = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


@dataclass
class ReplayRun:
    result: replay.ReplayResult
    data_dir: Path
    elapsed: float
    snapshot: dict


def _run_replay(tmp_path_factory, run_id, **config_overrides):
    data_dir = tmp_path_factory.mktemp("replay") / "data"
    values = {
        "data_dir": str(data_dir),
        "admin_token": "replaytoken",
        "upstream": "mock",
        "mode": "enforce",
        "sim_clock": True,
    }
    values.update(config_overrides)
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
    target = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        started = time.monotonic()
        result = replay.run_replay(
            target,
            "replaytoken",
            speed=0,
            seed=7,
            run_id=run_id,
            sim_start=SIM_START,
        )
        elapsed = time.monotonic() - started
        snapshot = server.engine.snapshot()
        return ReplayRun(
            result=result, data_dir=data_dir, elapsed=elapsed, snapshot=snapshot
        )
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="session")
def replay_run(tmp_path_factory):
    return _run_replay(tmp_path_factory, "fixture-run-1")


@pytest.fixture(scope="session")
def explicit_replay_run(tmp_path_factory):
    return _run_replay(tmp_path_factory, "fixture-explicit-1", containment="explicit")
