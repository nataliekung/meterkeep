import json

from meterkeep.store import Store


def test_append_and_read_roundtrip(tmp_path):
    store = Store(tmp_path / "data")
    store.append("events", {"b": 1, "a": 2})
    store.append("events", {"a": 3})
    assert store.read("events") == [{"a": 2, "b": 1}, {"a": 3}]
    lines = (tmp_path / "data" / "events.jsonl").read_text().splitlines()
    assert lines[0] == json.dumps({"a": 2, "b": 1}, sort_keys=True)


def test_read_missing_file_returns_empty(tmp_path):
    store = Store(tmp_path / "data")
    assert store.read("nothing") == []


def test_data_persists_across_instances(tmp_path):
    Store(tmp_path / "data").append("keys", {"key_id": "x"})
    assert Store(tmp_path / "data").read("keys") == [{"key_id": "x"}]
