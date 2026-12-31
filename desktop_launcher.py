"""Windowless desktop launcher for Silicon Pen BOM Studio (Free)."""
import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

APP_TITLE = "Silicon Pen BOM Studio"
APP_TAG = "free"


def _app_data_dir() -> Path:
    base = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    d = base / "SiliconPenBOMStudio"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _setup_windowless_streams() -> Path | None:
    """PyInstaller --windowed sets stdout/stderr to None; redirect to a log file so Streamlit never crashes."""
    log_path: Path | None = None
    if sys.stdout is None or sys.stderr is None:
        try:
            log_path = _app_data_dir() / f"launcher_{APP_TAG}.log"
            fh = open(log_path, "w", encoding="utf-8", buffering=1)
        except Exception:
            fh = open(os.devnull, "w", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = fh
        if sys.stderr is None:
            sys.stderr = fh
    return log_path


def _show_error_box(msg: str) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, msg, APP_TITLE, 0x10)
    except Exception:
        pass


def _find_app_browser() -> str | None:
    """Finds installed Microsoft Edge or Google Chrome to open a chromeless app window."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def _open_app_window(url: str) -> subprocess.Popen | None:
    exe = _find_app_browser()
    if exe:
        try:
            profile_dir = _app_data_dir() / f"window_{APP_TAG}"
            profile_dir.mkdir(parents=True, exist_ok=True)
            return subprocess.Popen(
                [
                    exe,
                    f"--app={url}",
                    "--window-size=1280,820",
                    f"--user-data-dir={profile_dir}",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
    webbrowser.open(url)
    return None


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


def _watch_app_window(url: str, health_url: str, timeout_s: float = 35.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.5) as resp:
                if resp.read().decode().strip() == "ok":
                    launched_at = time.time()
                    proc = _open_app_window(url)
                    if proc is not None:
                        rc = proc.wait()
                        # Exit background Streamlit server cleanly once the user closes the app window
                        if (time.time() - launched_at) > 2.0 or rc == 0:
                            os._exit(0)
                    return
        except Exception:
            time.sleep(0.4)
    _show_error_box(
        f"{APP_TITLE} took too long to start.\n\n"
        f"Check the log file for details:\n{_app_data_dir() / f'launcher_{APP_TAG}.log'}"
    )


def main() -> None:
    log_path = _setup_windowless_streams()
    os.environ["APP_MODE"] = "desktop"
    os.environ["ENABLE_PLAYWRIGHT"] = "true"
    os.environ["PYTHONIOENCODING"] = "utf-8"

    try:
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
        print(f"  {APP_TITLE}")
        print(f"  Running locally at: {url}")
        print("=" * 60)

        threading.Thread(
            target=_watch_app_window,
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
    except SystemExit:
        raise
    except Exception as exc:
        detail = f"\n\nLog: {log_path}" if log_path else ""
        _show_error_box(f"{APP_TITLE} failed to start:\n{exc}{detail}")
        raise


if __name__ == "__main__":
    main()
