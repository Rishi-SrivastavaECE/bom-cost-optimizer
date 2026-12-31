"""Desktop launcher for Electronic Component BOM Optimizer (source or PyInstaller .exe)."""
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path


def _base_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def _pick_free_port(preferred: int = 8501) -> int:
    for port in range(preferred, preferred + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _open_browser_when_ready(url: str, health_url: str, timeout_s: float = 30.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.5) as resp:
                if resp.read().decode().strip() == "ok":
                    webbrowser.open(url)
                    return
        except Exception:
            time.sleep(0.4)


def main() -> None:
    os.environ["APP_MODE"] = "desktop"
    os.environ["ENABLE_PLAYWRIGHT"] = "true"

    base = _base_dir()
    app_path = base / "app.py"
    if not app_path.exists():
        raise FileNotFoundError(f"Could not locate app.py at {app_path}")

    # Ensure relative paths (like .streamlit/config.toml) resolve cleanly
    os.chdir(base)

    port = _pick_free_port(8501)
    url = f"http://127.0.0.1:{port}"
    health_url = f"{url}/_stcore/health"

    print("=" * 60)
    print("  Electronic Component BOM Optimizer - Silicon Pen")
    print(f"  Running locally at: {url}")
    print("  Your browser will open automatically.")
    print("  Close this window when you are done.")
    print("=" * 60)

    threading.Thread(
        target=_open_browser_when_ready,
        args=(url, health_url),
        daemon=True,
    ).start()

    from streamlit.web import cli as stcli

    sys.argv = [
        "streamlit",
        "run",
        str(app_path),
        "--global.developmentMode=false",
        "--server.headless=true",
        "--server.address=127.0.0.1",
        f"--server.port={port}",
        "--browser.gatherUsageStats=false",
    ]
    sys.exit(stcli.main())


if __name__ == "__main__":
    main()
