"""Android-local Flask launcher for NST Cloud.

This server binds to IPv4 loopback only and stores its database/cache in the
Android app-private files directory. Telegram file content remains in Saved
Messages; no cloud hosting is used.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Optional

_started = False
_server_thread: Optional[threading.Thread] = None
_start_lock = threading.Lock()


def _crypto():
    from java import jclass
    return jclass("com.nstcloud.app.SessionCrypto")


def start_server(files_dir: str, web_root: str, port: int = 8765) -> bool:
    global _started, _server_thread
    with _start_lock:
        if _started:
            return True

        app_files = Path(files_dir)
        data_dir = app_files / "nst-cloud-data"
        data_dir.mkdir(parents=True, exist_ok=True)
        temp_dir = data_dir / "tmp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        Path(web_root).mkdir(parents=True, exist_ok=True)

        os.environ["HOME"] = str(app_files)
        os.environ["TMPDIR"] = str(temp_dir)
        import tempfile
        tempfile.tempdir = str(temp_dir)

        os.environ["NST_ANDROID"] = "1"
        os.environ["NST_DATA_DIR"] = str(data_dir)
        os.environ["NST_WEB_ROOT"] = str(web_root)
        os.environ["PORT"] = str(int(port))

        # Credentials are encrypted by Android Keystore, not written as plain text.
        encrypted_path = data_dir / "telegram-api.enc"
        if encrypted_path.exists():
            try:
                raw = _crypto().decrypt(encrypted_path.read_text(encoding="ascii"))
                config = json.loads(str(raw))
                os.environ["TELEGRAM_API_ID"] = str(int(config["api_id"]))
                os.environ["TELEGRAM_API_HASH"] = str(config["api_hash"])
            except Exception:
                # The app will ask the user to enter the credentials again.
                os.environ.pop("TELEGRAM_API_ID", None)
                os.environ.pop("TELEGRAM_API_HASH", None)

        import app as backend
        backend.init_db()

        def serve() -> None:
            backend.app.run(
                host="127.0.0.1",
                port=int(port),
                debug=False,
                threaded=True,
                use_reloader=False,
            )

        _server_thread = threading.Thread(target=serve, name="NSTCloudLocalServer", daemon=True)
        _server_thread.start()
        _started = True
        return True
