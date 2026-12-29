"""Optional end-to-end smoke test with the real launcher and Streamlit AppTest.

Run from the project folder: python tests/smoke_application.py
Uses ephemeral ports, a temporary data directory, synthetic documents and no live key.
"""
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import httpx
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]


def ports():
    with socket.socket() as first, socket.socket() as second:
        first.bind(("127.0.0.1", 0))
        second.bind(("127.0.0.1", 0))
        return first.getsockname()[1], second.getsockname()[1]


def wait_for(fn, timeout=35):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if fn():
                return
        except httpx.RequestError:
            pass
        time.sleep(0.3)
    raise AssertionError("Timed out waiting for application state.")


def main():
    api_port, ui_port = ports()
    api = f"http://127.0.0.1:{api_port}"
    ui = f"http://127.0.0.1:{ui_port}"

    def get(path):
        return httpx.get(api + path, trust_env=False, timeout=4)

    def state():
        return get("/dashboard").json()

    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, INVOICEGUARD_DATA_DIR=tmp, SCAN_INTERVAL_SECONDS="2",
                   RETRY_BASE_SECONDS="1", GEMINI_API_KEY="", API_PORT=str(api_port), UI_PORT=str(ui_port))
        opts = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        with (Path(tmp) / "launch.log").open("w+", encoding="utf-8") as log:
            proc = subprocess.Popen([sys.executable, "start.py"], cwd=ROOT, env=env,
                                    stdout=log, stderr=log, **opts)
            try:
                wait_for(lambda: get("/health").status_code == 200)
                wait_for(lambda: httpx.get(ui + "/_stcore/health", trust_env=False, timeout=4).status_code == 200)
                wait_for(lambda: state()["worker"]["online"])
                print("All three services healthy.")
                with patch.dict(os.environ, {"BACKEND_URL": api}):
                    app = AppTest.from_file(str(ROOT / "frontend/app.py"), default_timeout=35).run()
                    assert not app.exception, [e.value for e in app.exception]
                    assert len(app.tabs) == 5
                    next(b for b in app.button if b.label == "Load demo invoices").click().run()
                    assert not app.exception
                    wait_for(lambda: len(state()["ledger"]) == 2 and sum(
                        r["status"] == "REVIEW" for r in state()["invoices"]) == 7)
                    app.run()
                    target = next(r for r in state()["invoices"] if r["filename"].startswith("04"))
                    next(s for s in app.selectbox if s.label == "Choose invoice to review").set_value(target["id"]).run()
                    assert not app.exception, [e.value for e in app.exception]
                    assert get(f"/invoices/{target['id']}/pages/1").content.startswith(b"\x89PNG")
                    next(t for t in app.text_input if t.label == "Reviewer name").set_value("Smoke reviewer")
                    next(t for t in app.text_area if t.label == "Decision note").set_value("Checked PDF against PO.")
                    next(b for b in app.button if b.label == "Approve").click().run()
                    assert not app.exception
                    wait_for(lambda: len(state()["ledger"]) == 3)
                    print("Streamlit demo, review form and PDF preview passed.")
                response = httpx.post(api + "/invoices", files={"file": ("fresh.json",
                    b'{"vendor":"BluePeak Cloud","invoice_number":"LIVE-UPLOAD","po_number":"PO-1004","amount":"33.00","currency":"USD"}')}, trust_env=False)
                assert response.status_code == 202
                wait_for(lambda: len(state()["ledger"]) == 4)
                (Path(tmp) / "inbox" / "ui_closed.txt").write_text(
                    "INVOICE\nVendor: BluePeak Cloud\nInvoice Number: UI-CLOSED\nPO Number: PO-1004\nAmount: 42.00\nCurrency: USD\n",
                    encoding="utf-8")
                wait_for(lambda: len(state()["ledger"]) == 5)
                print("Live HTTP upload and folder monitoring passed.")
            finally:
                if proc.poll() is None:
                    proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
                    try:
                        proc.wait(timeout=25)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                        raise
                log.seek(0)
                output = log.read()
                if proc.returncode or "All services stopped." not in output:
                    print(output[-5000:])
                assert proc.returncode == 0, proc.returncode
            for endpoint in (api + "/health", ui + "/_stcore/health"):
                try:
                    httpx.get(endpoint, trust_env=False, timeout=1)
                except httpx.RequestError:
                    pass
                else:
                    raise AssertionError("An HTTP listener remained after shutdown.")
            print("Launcher shutdown passed.")


if __name__ == "__main__":
    main()
