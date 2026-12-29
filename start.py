"""Launch API, worker, and Streamlit using the current Python installation."""
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def port_available(port):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))


def shutdown(children):
    # New process groups let Ctrl+C reach the launcher first.
    for _, child in children:
        if child.poll() is None:
            try:
                if os.name == "nt":
                    child.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    os.killpg(child.pid, signal.SIGTERM)
            except OSError:
                child.terminate()
    deadline = time.monotonic() + 8
    for _, child in children:
        try:
            child.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                # taskkill also cleans up a child process tree on Windows.
                subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], capture_output=True, check=False)
            else:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            child.wait(timeout=5)


def main():
    from backend.app.config import Settings
    from backend.app.store import Store
    api_port, ui_port = int(os.getenv("API_PORT", "8000")), int(os.getenv("UI_PORT", "8501"))
    if api_port == ui_port:
        raise SystemExit("API_PORT and UI_PORT must differ.")
    try:
        port_available(api_port)
        port_available(ui_port)
    except OSError:
        raise SystemExit("One of the ports is in use. Stop the other app or change API_PORT/UI_PORT in .env.")
    Store(Settings()).initialize()
    env = dict(os.environ, BACKEND_URL=f"http://127.0.0.1:{api_port}", PYTHONUNBUFFERED="1",
               STREAMLIT_BROWSER_GATHER_USAGE_STATS="false",
               LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")
    commands = [
        ("API", [sys.executable, "-m", "uvicorn", "backend.app.main:app", "--host", "127.0.0.1", "--port", str(api_port)]),
        ("Worker", [sys.executable, "-m", "backend.worker"]),
        ("UI", [sys.executable, "-m", "streamlit", "run", "frontend/app.py", "--server.address", "127.0.0.1",
                "--server.port", str(ui_port), "--server.headless", "true"]),
    ]
    children = []

    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, interrupt)
    try:
        for name, command in commands:
            opts = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
            children.append((name, subprocess.Popen(command, cwd=ROOT, env=env, **opts)))
        print(f"\nInvoiceGuard UI: http://localhost:{ui_port}\nAPI docs: http://127.0.0.1:{api_port}/docs\nPress Ctrl+C to stop all three services.\n", flush=True)
        while True:
            for name, child in children:
                if child.poll() is not None:
                    raise RuntimeError(f"{name} exited with code {child.returncode}. Stopping remaining services.")
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopping InvoiceGuard...", flush=True)
        return 0
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        shutdown(children)
        print("All services stopped.", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
