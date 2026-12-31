"""LocalDrop entry point: single instance, logging, server lifecycle, browser launch."""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import logging.handlers
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

from . import __version__
from .app import Runtime, create_app
from .config import Config

APP_NAME = "LocalDrop"
MUTEX_NAME = "LocalDrop_SingleInstance_Mutex_v1"


def app_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def resolve_data_dir(base: Path) -> Path:
    override = os.environ.get("LOCALDROP_DATA_DIR")
    if override:
        path = Path(override)
        path.mkdir(parents=True, exist_ok=True)
        return path
    preferred = base / "LocalDrop"
    try:
        preferred.mkdir(parents=True, exist_ok=True)
        probe = preferred / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return preferred
    except OSError:
        fallback_base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
        fallback = fallback_base / "LocalDrop"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def setup_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.handlers.RotatingFileHandler(
        str(log_path), maxBytes=1_000_000, backupCount=2, encoding="utf-8", delay=False
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    # Keep noisy third-party loggers from flooding the diagnostic log.
    for name in ("uvicorn.access", "python_multipart", "asyncio"):
        logging.getLogger(name).setLevel(logging.WARNING)


def find_free_port(preferred: int) -> int:
    for offset in range(0, 50):
        port = preferred + offset
        if port > 65535:
            break
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("0.0.0.0", port))
            return port
        except OSError:
            continue
        finally:
            sock.close()
    raise RuntimeError("Could not find a free TCP port for LocalDrop.")


def _kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    return kernel32


def acquire_single_instance():
    """Return a mutex handle, or the string 'exists' if another instance is running."""
    if os.name != "nt":
        return None
    try:
        kernel32 = _kernel32()
        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not handle:
            return None
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(ctypes.c_void_p(handle))
            return "exists"
        return handle
    except Exception:
        return None


def release_single_instance(handle) -> None:
    if os.name != "nt" or not handle or handle == "exists":
        return
    try:
        _kernel32().CloseHandle(ctypes.c_void_p(handle))
    except Exception:
        pass


def show_message(text: str, title: str = APP_NAME, error: bool = True) -> None:
    if os.name == "nt":
        try:
            flags = 0x10 if error else 0x40
            ctypes.windll.user32.MessageBoxW(None, text, title, flags)
            return
        except Exception:
            pass
    try:
        print(f"{title}: {text}", file=sys.stderr)
    except Exception:
        pass


def open_url(url: str) -> None:
    try:
        if os.name == "nt":
            os.startfile(url)  # type: ignore[attr-defined]
        else:
            webbrowser.open(url)
    except Exception:
        try:
            webbrowser.open(url)
        except Exception:
            pass


def open_existing_instance(data_dir: Path) -> None:
    runtime_file = data_dir / "runtime.json"
    try:
        data = json.loads(runtime_file.read_text(encoding="utf-8"))
        url = data.get("url")
        if isinstance(url, str) and url.startswith("http://127.0.0.1:"):
            open_url(url)
            return
    except Exception:
        pass
    show_message("LocalDrop is already running. Open its page from the browser window that was opened at launch.", error=False)


def open_browser_when_ready(host_url: str, port: int, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                break
        except OSError:
            time.sleep(0.15)
    time.sleep(0.15)
    open_url(host_url)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="LocalDrop", add_help=True)
    parser.add_argument("--no-browser", action="store_true", help="Do not open the host page in the browser.")
    parser.add_argument("--port", type=int, default=None, help="Preferred TCP port (default 8765).")
    parser.add_argument("--data-dir", default=None, help="Override the LocalDrop data directory.")
    parser.add_argument("--allow-multi", action="store_true", help="Skip the single-instance check (development).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    base = app_base_dir()
    data_dir = Path(args.data_dir) if args.data_dir else resolve_data_dir(base)
    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = data_dir / "logs" / "localdrop.log"
    setup_logging(log_path)
    logger = logging.getLogger("localdrop")

    mutex_handle = None
    if not args.allow_multi:
        mutex_handle = acquire_single_instance()
        if mutex_handle == "exists":
            open_existing_instance(data_dir)
            return 0

    if getattr(sys, "frozen", False):
        static_dir = Path(getattr(sys, "_MEIPASS")) / "static"
    else:
        static_dir = Path(__file__).resolve().parent / "static"

    port_pref = args.port or int(os.environ.get("LOCALDROP_PORT", "8765"))
    try:
        port = find_free_port(port_pref)
    except Exception as exc:
        show_message(f"LocalDrop could not start: {exc}")
        return 1

    host_secret = secrets.token_urlsafe(24)
    token = secrets.token_urlsafe(12)
    config = Config(
        port=port,
        host_secret=host_secret,
        token=token,
        data_dir=data_dir,
        static_dir=static_dir,
        log_path=log_path,
    )
    runtime = Runtime(config, logger)
    app = create_app(config, runtime)

    import uvicorn

    uv_config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=port,
        log_config=None,
        access_log=False,
        lifespan="on",
        loop="asyncio",
        http="auto",
        timeout_graceful_shutdown=5,
        timeout_keep_alive=30,
    )
    server = uvicorn.Server(uv_config)
    runtime.on_shutdown = lambda: setattr(server, "should_exit", True)

    host_url = f"http://127.0.0.1:{port}/?host={host_secret}"
    runtime_file = data_dir / "runtime.json"
    try:
        runtime_file.write_text(
            json.dumps({"port": port, "url": host_url, "version": __version__}),
            encoding="utf-8",
        )
    except OSError:
        pass

    logger.info("LocalDrop %s starting on port %d (data: %s)", __version__, port, data_dir)
    if not args.no_browser:
        threading.Thread(
            target=open_browser_when_ready, args=(host_url, port), name="localdrop-browser", daemon=True
        ).start()

    exit_code = 0
    try:
        server.run()
    except Exception as exc:
        logger.exception("LocalDrop server failed: %s", exc)
        show_message(f"LocalDrop could not start its local server:\n{exc}")
        exit_code = 1
    finally:
        try:
            if runtime_file.exists():
                runtime_file.unlink()
        except OSError:
            pass
        try:
            runtime.store.cleanup.flush()
        except Exception:
            pass
        logger.info("LocalDrop stopped")
        logging.shutdown()
        release_single_instance(mutex_handle)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
