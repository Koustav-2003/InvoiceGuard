"""A real separate processes test. No API or frontend process is started."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from backend.app.config import Settings, ROOT
from backend.app.store import Store


class UnattendedWorkerTest(unittest.TestCase):
    def test_worker_polls_folder_after_startup_without_frontend(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(data_dir=Path(tmp), gemini_key="", interval=1)
            store = Store(settings)
            store.initialize()
            env = dict(os.environ, INVOICEGUARD_DATA_DIR=tmp, SCAN_INTERVAL_SECONDS="1",
                       GEMINI_API_KEY="", LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")
            proc = subprocess.Popen([sys.executable, "-m", "backend.worker"], cwd=ROOT,
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                until = time.monotonic() + 25
                while not store.status()["online"] and time.monotonic() < until:
                    self.assertIsNone(proc.poll())
                    time.sleep(0.2)
                self.assertTrue(store.status()["online"])
                # Add a file only AFTER startup, proving periodic polling.
                sample = ROOT / "sample_invoices/01_office_supplies.json"
                drop = settings.inbox / sample.name
                drop.write_bytes(sample.read_bytes())
                until = time.monotonic() + 20
                while not store.ledger() and time.monotonic() < until:
                    self.assertIsNone(proc.poll())
                    time.sleep(0.2)
                self.assertEqual(len(store.ledger()), 1)
                self.assertEqual(store.invoices()[0]["status"], "POSTED")
                self.assertFalse(drop.exists())
                self.assertEqual(len(list(settings.archive.iterdir())), 1)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


if __name__ == "__main__":
    unittest.main()
