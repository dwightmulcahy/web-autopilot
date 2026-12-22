"""Runs started from the web page: one at a time, in a background thread, cancellable."""
import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

from .. import automations, db
from ..settings import Settings

log = logging.getLogger(__name__)


class Runner:
    def __init__(self, settings: Settings, execute: Callable = automations.execute):
        self.settings, self._execute = settings, execute
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="run")
        self._cancel: dict[int, threading.Event] = {}
        self._lock = threading.Lock()

    def submit(self, run_id: int, secrets: dict[str, str]) -> Future:
        event = threading.Event()
        with self._lock:
            self._cancel[run_id] = event

        def work():
            try:
                return self._execute(self.settings, run_id, secrets, cancelled=event.is_set)
            finally:
                with self._lock:
                    self._cancel.pop(run_id, None)
        return self._pool.submit(work)

    def busy(self) -> bool:
        """Whether a run is queued or running."""
        with self._lock:
            return bool(self._cancel)

    def cancel(self, run_id: int) -> bool:
        """Ask a queued or running run to stop at the next step. Returns whether it was known."""
        with self._lock:
            event = self._cancel.get(run_id)
        if event:
            event.set()
        return event is not None

    def shutdown(self) -> None:
        with self._lock:
            for event in self._cancel.values():
                event.set()
        self._pool.shutdown(wait=False, cancel_futures=True)


def recover(settings: Settings) -> int:
    """At start-up: runs left queued or running by a stopped app are marked interrupted, not retried."""
    con = db.connect(settings.db_path)
    try:
        with db.transaction(con):
            n = con.execute("UPDATE runs SET status = 'interrupted', finished_at = ?, error_kind = 'interrupted', "
                            "message = 'the app stopped before this run finished' "
                            "WHERE status IN ('queued', 'running')", (db.utcnow(),)).rowcount
    finally:
        con.close()
    if n:
        log.warning("%s unfinished run(s) marked interrupted", n)
    return n
