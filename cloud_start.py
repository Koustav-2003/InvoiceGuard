"""Free Render demonstration: local API + worker + public Streamlit in one instance."""
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from start import shutdown

ROOT = Path(__file__).resolve().parent

def main():
    api_port = int(os.environ.get("API_PORT", "8000"))
    ui_port = int(os.environ.get("PORT", "10000"))
    if api_port == ui_port:
        raise SystemExit("API_PORT and PORT must differ")
    env = dict(os.environ, BACKEND_URL=f"http://127.0.0.1:{api_port}",
               PYTHONUNBUFFERED="1", STREAMLIT_BROWSER_GATHER_USAGE_STATS="false",
               INVOICEGUARD_CLOUD_DEMO="1", LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")
    commands = [
        ("API", [sys.executable, "-m", "uvicorn", "backend.app.main:app", "--host", "127.0.0.1", "--port", str(api_port)]),
        ("worker", [sys.executable, "-m", "backend.worker"]),
        ("UI", [sys.executable, "-m", "streamlit", "run", "frontend/app.py", "--server.address", "0.0.0.0", "--server.port", str(ui_port), "--server.headless", "true"]),
    ]
    children = []
    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    try:
        for name, command in commands:
            opts = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
            children.append((name, subprocess.Popen(command, cwd=ROOT, env=env, **opts)))
        while True:
            for name, child in children:
                if child.poll() is not None:
                    raise RuntimeError(f"{name} exited with code {child.returncode}")
            time.sleep(.5)
    except KeyboardInterrupt:
        return 0
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        shutdown(children)

if __name__ == "__main__":
    raise SystemExit(main())
