import json
import threading
from pathlib import Path


class Store:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._handles = {}

    def _path(self, name):
        return self.data_dir / f"{name}.jsonl"

    def append(self, name, record):
        line = json.dumps(record, sort_keys=True) + "\n"
        with self._lock:
            handle = self._handles.get(name)
            if handle is None:
                # One handle stays open per file for the life of the store.
                handle = open(self._path(name), "a", encoding="utf-8")  # noqa: SIM115
                self._handles[name] = handle
            handle.write(line)
            handle.flush()

    def read(self, name):
        path = self._path(name)
        if not path.exists():
            return []
        with self._lock, open(path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]
