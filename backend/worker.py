"""Runs separately from the UI and API. APScheduler wakes the persistent queue."""
import logging
import signal
import threading
import time
import uuid
from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from .app.config import ALLOWED, MAX_FILE_BYTES, Settings
from .app.extraction import RetryableExtraction
from .app.store import Conflict, Store
from .app.workflow import build_graph

log = logging.getLogger("invoiceguard.worker")


class Worker:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = Store(settings)
        self.store.initialize()
        self.id = uuid.uuid4().hex[:12]
        self.graph = build_graph(self.store)
        self.stop = threading.Event()

    def scan_folder(self):
        # Files become durable queue records before they are removed from the inbox.
        # A crash before the archive move is safe: the hash detects a repeated source.
        for path in sorted(self.settings.inbox.iterdir()):
            if self.stop.is_set():
                break
            if path.is_symlink() or not path.is_file() or path.suffix.lower() not in ALLOWED:
                continue
            try:
                before = path.stat()
                if time.time() - before.st_mtime < 2:
                    continue  # avoid reading a file still being copied
                if not 0 < before.st_size <= MAX_FILE_BYTES:
                    self.store.log_error("Inbox file ignored: empty or exceeds 10 MB.", {"file": path.name})
                    # Archive invalid-size files to avoid repeating the same error each minute.
                    path.replace(self.settings.archive / f"invalid-{uuid.uuid4().hex[:10]}-{path.name[:120]}")
                    continue
                with path.open("rb") as handle:
                    data = handle.read(MAX_FILE_BYTES + 1)
                after = path.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    continue
                receipt = self.store.ingest(path.name, data, "folder")
                # UUID prevents replacing any existing archived original.
                current = path.stat()
                if (current.st_size, current.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    # A newer copy appeared during ingestion. Leave it for the next scan.
                    continue
                path.replace(self.settings.archive / f"{receipt['id']}-{uuid.uuid4().hex[:10]}-{path.name[:120]}")
            except (OSError, ValueError) as exc:
                self.store.log_error("Inbox read/archive failed; file retained for another scan.",
                                     {"file": path.name, "type": type(exc).__name__})

    def tick(self):
        self.store.worker_status(self.id, "scanning", "Checking invoice folder and pending queue.")
        try:
            self.scan_folder()
            self.store.worker_status(self.id, "processing", "Processing claimed invoices.", scanned=True)
            # Limit each scan to keep the worker responsive, even for large batches.
            for _ in range(30):
                if self.stop.is_set():
                    break
                job = self.store.recover_and_claim()
                if job is None:
                    break
                try:
                    self.graph.invoke({"job": job})
                except Conflict:
                    self.store.log_error("Claim expired; recovery will handle it.", {"invoice_id": job["id"]})
                except Exception as exc:
                    # Avoid leaking document contents, secrets or provider responses into logs.
                    message = str(exc) if isinstance(exc, RetryableExtraction) else f"Processing failed ({type(exc).__name__})."
                    try:
                        self.store.fail(job["id"], job["claim_token"], message)
                    except Conflict:
                        self.store.log_error("Failed job claim expired.", {"invoice_id": job["id"]})
            self.store.worker_status(self.id, "idle", "Waiting for the next scan.")
        except Exception as exc:
            log.error("Worker cycle failed (%s)", type(exc).__name__)
            self.store.log_error("Worker scan failed.", {"type": type(exc).__name__})
            self.store.worker_status(self.id, "error", "Scan failed. A new scan will be attempted.")

    def heartbeat(self):
        self.store.worker_status(self.id)

    def start(self):
        scheduler = BackgroundScheduler(timezone="UTC")
        scheduler.add_job(self.tick, "interval", seconds=self.settings.interval, id="scan",
                          max_instances=1, coalesce=True, misfire_grace_time=None,
                          next_run_time=datetime.now(timezone.utc))
        scheduler.add_job(self.heartbeat, "interval", seconds=5, id="heartbeat", max_instances=1,
                          coalesce=True)
        self.store.worker_status(self.id, "starting", "Worker starting.")
        scheduler.start()
        return scheduler


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # Suppress routine APScheduler tick chatter.
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    worker = Worker(Settings())
    for signum in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", signal.SIGINT)):
        signal.signal(signum, lambda *_: worker.stop.set())
    scheduler = worker.start()
    print(f"InvoiceGuard worker active. Polling every {worker.settings.interval}s.", flush=True)
    try:
        worker.stop.wait()
    finally:
        scheduler.shutdown(wait=True)
        worker.store.worker_status(worker.id, "stopped", "Worker stopped.")
        print("InvoiceGuard worker stopped.", flush=True)


if __name__ == "__main__":
    main()
