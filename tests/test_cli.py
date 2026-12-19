from meterkeep.cli import main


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
