"""Run queued jobs in their own process: WORKER_MODE=external for the API, then `python -m app.worker`."""
import signal
import threading

from app.db.session import init_db
from app.services.jobs import Worker

if __name__ == "__main__":
    init_db()
    w = Worker()
    w.start()
    done = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *a: done.set())
    done.wait()
    w.stop()
