import hashlib
from datetime import UTC, datetime

import pytest

from meterkeep.keys import KeyStore, normalize_email
from meterkeep.store import Store


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("A.B+x@gmail.com", "ab@gmail.com"),
        ("a.b@googlemail.com", "ab@gmail.com"),
        ("User.Name+tag@Example.COM", "user.name@example.com"),
        ("first.last@outlook.com", "first.last@outlook.com"),
    ],
)
def test_normalize_email(raw, expected):
    assert normalize_email(raw) == expected


def test_create_lookup_and_hash_only(tmp_path):
    data_dir = tmp_path / "data"
    keys = KeyStore(Store(data_dir))
    raw = keys.create(
        "acct1",
        "free",
        email="A.B+x@gmail.com",
        device_id="device-secret",
        payment_fingerprint="fp-secret",
        ip="203.0.113.9",
        user_agent="python-requests/2.31",
    )
    assert raw.startswith("mk_")
    record = keys.lookup(raw)
    assert record is not None
    assert record.account_id == "acct1"
    assert record.plan == "free"
    assert record.key_id == _sha(raw)[:8]
    assert keys.lookup("mk_not_a_key") is None

    for path in data_dir.rglob("*"):
        if path.is_file():
            text = path.read_text()
            for secret in (raw, "a.b", "ab@gmail", "device-secret", "fp-secret"):
                assert secret not in text

    signup = keys.signups()["acct1"]
    assert signup["email_hash"] == _sha("ab@gmail.com")
    assert signup["email_domain"] == "gmail.com"
    assert signup["device_id_hash"] == _sha("device-secret")
    assert signup["payment_hash"] == _sha("fp-secret")
    assert signup["network"] == "203.0.113.0/24"
    assert signup["ua_family"] == "python-requests"


def test_second_key_same_account_and_plan_conflict(tmp_path):
    keys = KeyStore(Store(tmp_path / "data"))
    first = keys.create("acct1", "free")
    second = keys.create("acct1", "free")
    assert first != second
    assert keys.lookup(first).account_id == "acct1"
    assert keys.lookup(second).account_id == "acct1"
    assert len(keys.signups()) == 1

    with pytest.raises(ValueError) as exc:
        keys.create("acct1", "paid")
    message = str(exc.value)
    assert "acct1" in message and "free" in message and "paid" in message


def test_key_created_by_other_store_is_found(tmp_path):
    data_dir = tmp_path / "data"
    first = KeyStore(Store(data_dir))
    first.create("acct1", "free")
    second = KeyStore(Store(data_dir))
    raw = second.create("acct2", "trial", email="x@example.com")
    record = first.lookup(raw)
    assert record is not None
    assert record.account_id == "acct2"
    assert record.plan == "trial"


def test_created_at_defaults_and_is_stored_as_iso(tmp_path):
    data_dir = tmp_path / "data"
    keys = KeyStore(Store(data_dir))
    when = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
    raw = keys.create("acct1", "paid", created_at=when)
    record = keys.lookup(raw)
    assert record.key_created_at == when
    assert record.account_created_at == when
    lines = (data_dir / "keys.jsonl").read_text().splitlines()
    assert when.isoformat() in lines[0]
