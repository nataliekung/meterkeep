from meterkeep.cli import main
from meterkeep.keys import KeyStore
from meterkeep.store import Store


def test_keys_create_and_list(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    code = main(
        [
            "keys",
            "create",
            "--account",
            "a1",
            "--plan",
            "free",
            "--email",
            "A.B+x@gmail.com",
            "--device-id",
            "dev-secret",
            "--payment-fingerprint",
            "fp-secret",
            "--ip",
            "203.0.113.9",
            "--user-agent",
            "curl/8.0",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    lines = captured.out.strip().splitlines()
    assert len(lines) == 1
    raw = lines[0]
    assert raw.startswith("mk_")
    assert captured.err.strip()

    for path in (tmp_path / "data").rglob("*"):
        if path.is_file():
            text = path.read_text()
            for secret in (raw, "a.b", "ab@gmail", "dev-secret", "fp-secret"):
                assert secret not in text

    assert main(["keys", "list"]) == 0
    listed = capsys.readouterr().out.strip().splitlines()
    assert len(listed) == 1
    row = listed[0]
    assert "a1" in row and "free" in row
    assert raw not in row
    key_id = row.split()[0]
    assert len(key_id) == 8
    assert row.split()[-1] == "false"


def test_keys_create_canary_and_list(tmp_path, monkeypatch, capsys):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    code = main(["keys", "create", "--canary", "--label", "github:org/repo/.env"])
    assert code == 0
    captured = capsys.readouterr()
    raw = captured.out.strip()
    assert raw.startswith("mk_")
    assert captured.err.strip()

    keys = KeyStore(Store(data_dir))
    record = keys.lookup(raw)
    assert record.canary is True
    assert record.label == "github:org/repo/.env"
    assert record.account_id == f"canary-{record.key_id}"
    assert record.plan == "paid"
    assert Store(data_dir).read("signups") == []

    assert main(["keys", "list"]) == 0
    row = capsys.readouterr().out.strip()
    assert record.key_id in row
    assert "true" in row.split()

    assert main(["keys", "create", "--canary", "--account", "a1"]) == 1
    assert main(["keys", "create", "--account", "a1"]) == 1
