"""Non-blocking lock between processes (Linux/macOS)."""
import fcntl
import json
import os
import socket
from datetime import datetime, timezone
from pathlib import Path

from .errors import AlreadyRunning


class RunLock:
    """`with RunLock(path):` raises AlreadyRunning if someone else holds it. The OS drops the lock
    when the process dies, so there are no stale locks to clean up."""

    def __init__(self, path):
        self.path = Path(path)
        self._file = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+", encoding="utf-8")
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            f.seek(0)
            try:
                owner = json.load(f)
            except ValueError:
                owner = {}
            f.close()
            raise AlreadyRunning(self.path, owner) from None
        f.truncate(0)
        json.dump({"pid": os.getpid(), "hostname": socket.gethostname(),
                   "acquired_at": datetime.now(timezone.utc).isoformat()}, f)
        f.flush()
        self._file = f
        return self

    def release(self):
        if self._file:
            self._file.close()      # closing drops the flock
            self._file = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
