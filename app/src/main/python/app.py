from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from flask import (
    Flask, Response, abort, jsonify, make_response, render_template, request,
    send_file, session,
)
from telethon import errors, types
from telethon.sessions import StringSession
from telethon.sync import TelegramClient
from werkzeug.utils import secure_filename


ROOT = Path(__file__).resolve().parent
MOBILE_MODE = os.getenv("NST_ANDROID", "0") == "1"
if MOBILE_MODE:
    Fernet = None
    InvalidToken = Exception
else:
    from cryptography.fernet import Fernet, InvalidToken
ENV_PATH = ROOT / ".env"
if not MOBILE_MODE:
    load_dotenv(ENV_PATH)
WEB_ROOT = Path(os.getenv("NST_WEB_ROOT", str(ROOT)))
DATA_DIR = Path(os.getenv("NST_DATA_DIR", str(ROOT / "data")))
TEMP_DIR = DATA_DIR / "tmp"
DB_PATH = DATA_DIR / "televault.sqlite3"
KEY_PATH = DATA_DIR / "vault.key"
DATA_DIR.mkdir(parents=True, exist_ok=True)
TEMP_DIR.mkdir(parents=True, exist_ok=True)

APP_TITLE = "NST Cloud"
MARKER_FILE = "TVLT1F:"
MARKER_FOLDER = "TVLT1D:"
MAX_NAME_LENGTH = 140
MAX_PATH_LENGTH = 420
PENDING_TTL_SECONDS = 10 * 60

API_ID_RAW = os.getenv("TELEGRAM_API_ID", "").strip()
API_HASH = os.getenv("TELEGRAM_API_HASH", "").strip()
try:
    API_ID = int(API_ID_RAW) if API_ID_RAW else 0
except ValueError:
    API_ID = 0


def _load_or_create_secret(path: Path, size: int = 32) -> bytes:
    if path.exists():
        value = path.read_bytes().strip()
        if value:
            return value
    if size == 32 and Fernet is not None:
        value = Fernet.generate_key()
    else:
        value = secrets.token_bytes(size)
    path.write_bytes(value)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return value


# On Android, Telegram authorization sessions are encrypted by a key stored in
# Android Keystore. Desktop/local mode retains the Fernet file-key implementation.
FERNET = None if MOBILE_MODE else Fernet(_load_or_create_secret(KEY_PATH))
APP_SECRET_PATH = DATA_DIR / "app.secret"
APP_SECRET = _load_or_create_secret(APP_SECRET_PATH)

app = Flask(
    __name__,
    template_folder=str(WEB_ROOT / "templates"),
    static_folder=str(WEB_ROOT / "static"),
)
app.config.update(
    SECRET_KEY=APP_SECRET,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    SESSION_COOKIE_SECURE=False,  # Localhost is served over HTTP by default.
    PERMANENT_SESSION_LIFETIME=60 * 60 * 12,
    MAX_CONTENT_LENGTH=None,
)

_PENDING: dict[str, dict[str, Any]] = {}
_PENDING_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db() -> None:
    with db_connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tg_id INTEGER NOT NULL UNIQUE,
                phone TEXT DEFAULT '',
                first_name TEXT DEFAULT '',
                last_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                session_enc BLOB NOT NULL,
                created_at TEXT NOT NULL,
                last_seen TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                folder_uid TEXT NOT NULL,
                path TEXT NOT NULL,
                parent_path TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL,
                telegram_message_id INTEGER,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(account_id, path),
                UNIQUE(account_id, folder_uid),
                FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                file_uid TEXT NOT NULL,
                telegram_message_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                folder_path TEXT NOT NULL DEFAULT '',
                size INTEGER NOT NULL DEFAULT 0,
                mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
                sha256 TEXT DEFAULT '',
                is_deleted INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(account_id, file_uid),
                UNIQUE(account_id, telegram_message_id),
                FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_files_folder ON files(account_id, folder_path, is_deleted);
            CREATE INDEX IF NOT EXISTS idx_files_name ON files(account_id, name);
            CREATE INDEX IF NOT EXISTS idx_folders_parent ON folders(account_id, parent_path, is_deleted);
            """
        )


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _android_session_crypto():
    from java import jclass
    return jclass("com.nstcloud.app.SessionCrypto")


def encrypt_session(value: str) -> bytes:
    if MOBILE_MODE:
        encrypted = str(_android_session_crypto().encrypt(value))
        return encrypted.encode("ascii")
    return FERNET.encrypt(value.encode("utf-8"))


def decrypt_session(value: bytes) -> str:
    try:
        if MOBILE_MODE:
            return str(_android_session_crypto().decrypt(value.decode("ascii")))
        return FERNET.decrypt(value).decode("utf-8")
    except Exception as exc:
        raise RuntimeError("লোকাল encrypted session key পাওয়া যাচ্ছে না। আবার Telegram login করুন।") from exc


def update_telegram_credentials(api_id: int, api_hash: str) -> None:
    """Save API credentials locally and update the live Telegram client config."""
    global API_ID, API_HASH
    if api_id <= 0 or not re.fullmatch(r"[a-fA-F0-9]{32}", api_hash):
        raise ValueError("Valid Telegram API ID এবং 32-character API Hash দিন।")
    if MOBILE_MODE:
        payload = json.dumps({"api_id": api_id, "api_hash": api_hash.lower()}, separators=(",", ":"))
        encrypted = str(_android_session_crypto().encrypt(payload))
        (DATA_DIR / "telegram-api.enc").write_text(encrypted, encoding="ascii")
    else:
        ENV_PATH.write_text(
            "TELEGRAM_API_ID=" + str(api_id) + "\n" +
            "TELEGRAM_API_HASH=" + api_hash.lower() + "\n" +
            "PORT=5000\n",
            encoding="utf-8",
        )
    API_ID = api_id
    API_HASH = api_hash.lower()


def account_row(account_id: int):
    with db_connect() as conn:
        return conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()


def current_account_id() -> int | None:
    try:
        value = session.get("account_id")
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def current_account():
    account_id = current_account_id()
    return account_row(account_id) if account_id else None


def require_account(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        account = current_account()
        if not account:
            session.pop("account_id", None)
            return jsonify({"error": "আগে Telegram account দিয়ে login করুন।", "auth_required": True}), 401
        return fn(account, *args, **kwargs)
    return wrapper


def ensure_api_config() -> None:
    if not API_ID or not API_HASH:
        raise RuntimeError(
            "Telegram API credentials সেট করা হয়নি। .env ফাইলে TELEGRAM_API_ID এবং TELEGRAM_API_HASH দিন।"
        )


@contextmanager
def telegram_client(account):
    ensure_api_config()
    session_string = decrypt_session(account["session_enc"])
    client = TelegramClient(StringSession(session_string), API_ID, API_HASH)
    client.connect()
    try:
        if not client.is_user_authorized():
            raise RuntimeError("Telegram session আর authorized নেই। আবার login করুন।")
        yield client
        # Refresh the stored StringSession in case Telegram rotated session state.
        fresh = client.session.save()
        with db_connect() as conn:
            conn.execute(
                "UPDATE accounts SET session_enc = ?, last_seen = ? WHERE id = ?",
                (encrypt_session(fresh), now_iso(), account["id"]),
            )
    finally:
        client.disconnect()


# ---------------------------------------------------------------------------
# Telegram metadata markers and recovery
# ---------------------------------------------------------------------------

def b64_json(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_b64_json(value: str) -> dict[str, Any] | None:
    try:
        padded = value + ("=" * (-len(value) % 4))
        parsed = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def file_caption(meta: dict[str, Any]) -> str:
    short = {
        "u": meta["uid"], "n": meta["name"], "p": meta.get("path", ""),
        "s": int(meta.get("size", 0)), "m": meta.get("mime", "application/octet-stream"),
        "h": meta.get("sha256", ""), "d": int(meta.get("deleted", 0)),
        "c": meta.get("created", now_iso()),
    }
    return f"📄 NST Cloud • {meta['name']}\n{MARKER_FILE}{b64_json(short)}"


def folder_caption(meta: dict[str, Any]) -> str:
    short = {
        "u": meta["uid"], "p": meta["path"],
        "d": int(meta.get("deleted", 0)), "c": meta.get("created", now_iso()),
    }
    return f"📁 NST Cloud folder • {meta['path']}\n{MARKER_FOLDER}{b64_json(short)}"


def extract_marker(text: str) -> tuple[str, dict[str, Any]] | None:
    if not text:
        return None
    for line in text.splitlines():
        if line.startswith(MARKER_FILE):
            data = decode_b64_json(line[len(MARKER_FILE):])
            return ("file", data) if data else None
        if line.startswith(MARKER_FOLDER):
            data = decode_b64_json(line[len(MARKER_FOLDER):])
            return ("folder", data) if data else None
    return None


def path_parts(path: str) -> tuple[str, str]:
    clean = path.strip("/")
    if "/" not in clean:
        return "", clean
    parent, name = clean.rsplit("/", 1)
    return parent, name


def upsert_folder(account_id: int, uid: str, path: str, message_id: int | None,
                  deleted: int = 0, created: str | None = None) -> None:
    parent, name = path_parts(path)
    if not name:
        return
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO folders(account_id, folder_uid, path, parent_path, name,
                   telegram_message_id, is_deleted, created_at)
               VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(account_id, path) DO UPDATE SET
                 folder_uid=excluded.folder_uid,
                 telegram_message_id=COALESCE(excluded.telegram_message_id, folders.telegram_message_id),
                 is_deleted=excluded.is_deleted""",
            (account_id, uid, path, parent, name, message_id, deleted, created or now_iso()),
        )


def upsert_file(account_id: int, meta: dict[str, Any], message_id: int, actual_size: int | None = None) -> None:
    name = str(meta.get("n", meta.get("name", "Untitled")))[:MAX_NAME_LENGTH]
    path = str(meta.get("p", meta.get("path", "")))[:MAX_PATH_LENGTH]
    size = int(actual_size if actual_size is not None else meta.get("s", meta.get("size", 0)) or 0)
    mime = str(meta.get("m", meta.get("mime", "application/octet-stream")))[:120]
    uid = str(meta.get("u", meta.get("uid", ""))) or f"recovered-{message_id}"
    digest = str(meta.get("h", meta.get("sha256", "")))[:64]
    deleted = int(meta.get("d", meta.get("deleted", 0)) or 0)
    created = str(meta.get("c", meta.get("created", now_iso())))[:64]
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO files(account_id, file_uid, telegram_message_id, name, folder_path,
                   size, mime_type, sha256, is_deleted, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(account_id, file_uid) DO UPDATE SET
                 telegram_message_id=excluded.telegram_message_id, name=excluded.name,
                 folder_path=excluded.folder_path, size=excluded.size, mime_type=excluded.mime_type,
                 sha256=excluded.sha256, is_deleted=excluded.is_deleted, updated_at=excluded.updated_at""",
            (account_id, uid, message_id, name, path, size, mime, digest, deleted, created, now_iso()),
        )


def ensure_implicit_folders(account_id: int) -> None:
    """Rebuild missing folder ancestors from file path metadata."""
    with db_connect() as conn:
        paths = [r[0] for r in conn.execute(
            "SELECT DISTINCT folder_path FROM files WHERE account_id=? AND folder_path<>'' AND is_deleted=0",
            (account_id,),
        ).fetchall()]
    for full in paths:
        bits = [p for p in full.split("/") if p]
        current = ""
        for bit in bits:
            current = f"{current}/{bit}".strip("/")
            with db_connect() as conn:
                existing = conn.execute(
                    "SELECT id FROM folders WHERE account_id=? AND path=? AND is_deleted=0",
                    (account_id, current),
                ).fetchone()
            if not existing:
                upsert_folder(account_id, f"recovered-folder-{hashlib.sha1(current.encode()).hexdigest()[:18]}",
                              current, None, 0)


def recover_from_telegram(account, progress=None) -> dict[str, int]:
    account_id = account["id"]
    seen_file_ids: set[int] = set()
    seen_folder_ids: set[int] = set()
    found_files = 0
    found_folders = 0
    with telegram_client(account) as client:
        for message in client.iter_messages("me", limit=None):
            marker = extract_marker(getattr(message, "message", "") or "")
            if not marker:
                continue
            kind, meta = marker
            if kind == "file":
                if not getattr(message, "media", None):
                    continue
                actual_size = None
                if getattr(message, "document", None):
                    actual_size = getattr(message.document, "size", None)
                upsert_file(account_id, meta, message.id, actual_size)
                seen_file_ids.add(message.id)
                found_files += 1
            else:
                path = str(meta.get("p", "")).strip("/")[:MAX_PATH_LENGTH]
                if not path:
                    continue
                upsert_folder(account_id, str(meta.get("u", f"recovered-folder-{message.id}")),
                              path, message.id, int(meta.get("d", 0) or 0), str(meta.get("c", now_iso())))
                seen_folder_ids.add(message.id)
                found_folders += 1
            if progress and (found_files + found_folders) % 100 == 0:
                progress(found_files + found_folders)

    # A complete history scan allows removal of stale local rows whose Telegram
    # messages no longer exist. The Telegram messages remain the source of truth.
    with db_connect() as conn:
        if seen_file_ids:
            placeholders = ",".join("?" for _ in seen_file_ids)
            conn.execute(
                f"DELETE FROM files WHERE account_id=? AND telegram_message_id NOT IN ({placeholders})",
                (account_id, *seen_file_ids),
            )
        else:
            conn.execute("DELETE FROM files WHERE account_id=?", (account_id,))
        if seen_folder_ids:
            placeholders = ",".join("?" for _ in seen_folder_ids)
            conn.execute(
                f"DELETE FROM folders WHERE account_id=? AND telegram_message_id IS NOT NULL "
                f"AND telegram_message_id NOT IN ({placeholders})",
                (account_id, *seen_folder_ids),
            )
        else:
            conn.execute("DELETE FROM folders WHERE account_id=? AND telegram_message_id IS NOT NULL", (account_id,))
    ensure_implicit_folders(account_id)
    return {"files": found_files, "folders": found_folders}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def safe_name(value: str) -> str:
    value = (value or "").replace("\\", " ").replace("/", " ").replace("\x00", "").strip()
    value = re.sub(r"\s+", " ", value)
    if not value or value in {".", ".."}:
        raise ValueError("একটি বৈধ নাম লিখুন।")
    return value[:MAX_NAME_LENGTH]


def safe_path(value: str) -> str:
    value = (value or "").strip().strip("/")
    if len(value) > MAX_PATH_LENGTH or ".." in value.split("/"):
        raise ValueError("Folder path সঠিক নয়।")
    parts = [p.strip() for p in value.split("/") if p.strip()]
    if any("\\" in p or "\x00" in p for p in parts):
        raise ValueError("Folder path সঠিক নয়।")
    return "/".join(parts)


def file_row_to_dict(row) -> dict[str, Any]:
    data = dict(row)
    size = int(data.get("size") or 0)
    data["size_label"] = format_bytes(size)
    data["extension"] = Path(data["name"]).suffix.lower().lstrip(".")
    data["date_label"] = (data.get("created_at") or "")[:10]
    return data


def format_bytes(size: int) -> str:
    size = max(0, int(size or 0))
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(size)
    for unit in units:
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"


def file_db_row(account_id: int, file_id: int, include_deleted: bool = False):
    with db_connect() as conn:
        sql = "SELECT * FROM files WHERE id=? AND account_id=?"
        params: list[Any] = [file_id, account_id]
        if not include_deleted:
            sql += " AND is_deleted=0"
        return conn.execute(sql, params).fetchone()


def folder_meta_from_db(folder) -> dict[str, Any]:
    return {
        "uid": folder["folder_uid"], "path": folder["path"],
        "deleted": int(folder["is_deleted"]), "created": folder["created_at"],
    }


def file_meta_from_db(file_row) -> dict[str, Any]:
    return {
        "uid": file_row["file_uid"], "name": file_row["name"],
        "path": file_row["folder_path"], "size": file_row["size"],
        "mime": file_row["mime_type"], "sha256": file_row["sha256"],
        "deleted": int(file_row["is_deleted"]), "created": file_row["created_at"],
    }


def telegram_message(client, message_id: int):
    message = client.get_messages("me", ids=int(message_id))
    if not message:
        abort(404, description="Telegram message পাওয়া যায়নি। Sync চালিয়ে আবার চেষ্টা করুন।")
    return message


def json_error(message: str, code: int = 400):
    return jsonify({"error": message}), code


def cleanup_file(path: str) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Page and security headers
# ---------------------------------------------------------------------------

@app.before_request
def protect_json_posts():
    if request.path.startswith("/api/") and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        expected = session.get("csrf_token")
        supplied = request.headers.get("X-CSRF-Token")
        if expected and supplied != expected:
            return jsonify({"error": "Security token mismatch. Page refresh করুন।"}), 403


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; font-src 'self'; connect-src 'self'; frame-ancestors 'none'",
    )
    return response


@app.get("/")
def index():
    session.setdefault("csrf_token", secrets.token_urlsafe(32))
    return render_template("index.html", csrf_token=session["csrf_token"], app_title=APP_TITLE)


@app.get("/_nst_health")
def nst_health():
    return jsonify({"ok": True, "app": APP_TITLE})


@app.post("/api/config/telegram")
def configure_telegram():
    body = request.get_json(silent=True) or {}
    raw_id = str(body.get("api_id", "")).strip()
    api_hash = str(body.get("api_hash", "")).strip()
    if not raw_id.isdigit():
        return json_error("Telegram API ID অবশ্যই সংখ্যায় দিতে হবে।")
    try:
        update_telegram_credentials(int(raw_id), api_hash)
    except ValueError as exc:
        return json_error(str(exc))
    except Exception as exc:
        return json_error("API credentials নিরাপদে সংরক্ষণ করা যায়নি: " + str(exc)[:180], 500)
    return jsonify({"ok": True, "api_configured": True, "message": "Telegram API settings সংরক্ষণ হয়েছে। এখন phone number দিয়ে login করুন।"})


@app.get("/api/bootstrap")
def bootstrap():
    account = current_account()
    result = {
        "authenticated": bool(account),
        "csrf_token": session.setdefault("csrf_token", secrets.token_urlsafe(32)),
        "api_configured": bool(API_ID and API_HASH),
        "app_title": APP_TITLE,
    }
    if account:
        result["profile"] = {
            "id": str(account["tg_id"]), "phone": account["phone"],
            "first_name": account["first_name"], "last_name": account["last_name"],
            "username": account["username"], "avatar_url": "/api/profile/avatar",
        }
        result["stats"] = get_stats(account["id"])
    return jsonify(result)


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

@app.post("/api/auth/start")
def auth_start():
    try:
        ensure_api_config()
    except RuntimeError as exc:
        return json_error(str(exc), 503)
    body = request.get_json(silent=True) or {}
    phone = re.sub(r"[\s()-]", "", str(body.get("phone", "")))
    if not re.fullmatch(r"\+[1-9]\d{7,14}", phone):
        return json_error("Country code-সহ ফোন নম্বর দিন। উদাহরণ: +8801XXXXXXXXX")
    client = TelegramClient(StringSession(), API_ID, API_HASH)
    try:
        client.connect()
        sent = client.send_code_request(phone)
        login_id = secrets.token_urlsafe(24)
        with _PENDING_LOCK:
            # Expire old in-memory login attempts.
            cutoff = time.time() - PENDING_TTL_SECONDS
            for key in list(_PENDING):
                if _PENDING[key].get("created", 0) < cutoff:
                    _PENDING.pop(key, None)
            _PENDING[login_id] = {
                "phone": phone,
                "phone_code_hash": sent.phone_code_hash,
                "session": client.session.save(),
                "created": time.time(),
                "need_password": False,
            }
        return jsonify({"ok": True, "login_id": login_id, "message": "Telegram login code পাঠানো হয়েছে।"})
    except errors.PhoneNumberInvalidError:
        return json_error("Telegram ফোন নম্বরটি গ্রহণ করেনি। Country code-সহ আবার লিখুন।")
    except errors.FloodWaitError as exc:
        return json_error(f"Telegram সাময়িক বিরতি চেয়েছে। {exc.seconds} সেকেন্ড পরে চেষ্টা করুন।", 429)
    except Exception as exc:
        return json_error(f"Telegram connection failed: {str(exc)[:220]}", 502)
    finally:
        client.disconnect()


@app.post("/api/auth/verify")
def auth_verify():
    body = request.get_json(silent=True) or {}
    login_id = str(body.get("login_id", ""))
    code = str(body.get("code", "")).strip()
    password = str(body.get("password", ""))
    with _PENDING_LOCK:
        state = _PENDING.get(login_id)
    if not state or time.time() - state.get("created", 0) > PENDING_TTL_SECONDS:
        return json_error("Login request expired. আবার code পাঠান।", 410)
    client = TelegramClient(StringSession(state["session"]), API_ID, API_HASH)
    try:
        client.connect()
        try:
            if state.get("need_password"):
                if not password:
                    return json_error("Telegram 2-Step Verification password লিখুন।")
                user = client.sign_in(password=password)
            else:
                if not code:
                    return json_error("Telegram login code লিখুন।")
                user = client.sign_in(
                    phone=state["phone"], code=code,
                    phone_code_hash=state["phone_code_hash"],
                )
        except errors.SessionPasswordNeededError:
            state["need_password"] = True
            state["session"] = client.session.save()
            with _PENDING_LOCK:
                _PENDING[login_id] = state
            return jsonify({"ok": True, "need_password": True, "message": "Telegram 2-Step Verification চালু আছে।"})
        except errors.PhoneCodeInvalidError:
            return json_error("Login code সঠিক নয়। আবার চেষ্টা করুন।")
        except errors.PhoneCodeExpiredError:
            with _PENDING_LOCK:
                _PENDING.pop(login_id, None)
            return json_error("Login code-এর মেয়াদ শেষ হয়েছে। নতুন code নিন।", 410)
        except errors.PasswordHashInvalidError:
            return json_error("2-Step Verification password সঠিক নয়।")

        user = user or client.get_me()
        session_string = client.session.save()
        display_phone = getattr(user, "phone", None) or state["phone"]
        first_name = getattr(user, "first_name", "") or ""
        last_name = getattr(user, "last_name", "") or ""
        username = getattr(user, "username", "") or ""
        with db_connect() as conn:
            conn.execute(
                """INSERT INTO accounts(tg_id, phone, first_name, last_name, username,
                       session_enc, created_at, last_seen)
                   VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(tg_id) DO UPDATE SET phone=excluded.phone,
                     first_name=excluded.first_name, last_name=excluded.last_name,
                     username=excluded.username, session_enc=excluded.session_enc,
                     last_seen=excluded.last_seen""",
                (int(user.id), display_phone, first_name, last_name, username,
                 encrypt_session(session_string), now_iso(), now_iso()),
            )
            row = conn.execute("SELECT id FROM accounts WHERE tg_id=?", (int(user.id),)).fetchone()
        session.clear()
        session["account_id"] = row["id"]
        session["csrf_token"] = secrets.token_urlsafe(32)
        session.permanent = True
        with _PENDING_LOCK:
            _PENDING.pop(login_id, None)
        return jsonify({"ok": True, "authenticated": True, "message": "Telegram account connected."})
    except errors.FloodWaitError as exc:
        return json_error(f"Telegram সাময়িক বিরতি চেয়েছে। {exc.seconds} সেকেন্ড পরে চেষ্টা করুন।", 429)
    except Exception as exc:
        return json_error(f"Login failed: {str(exc)[:220]}", 502)
    finally:
        client.disconnect()


@app.post("/api/auth/logout")
@require_account
def auth_logout(account):
    session.clear()
    return jsonify({"ok": True})


@app.post("/api/auth/remove-local")
@require_account
def auth_remove_local(account):
    """Remove only the locally saved encrypted login; Telegram messages remain intact."""
    with db_connect() as conn:
        conn.execute("DELETE FROM accounts WHERE id=?", (account["id"],))
    session.clear()
    return jsonify({"ok": True, "message": "Local account removed. Telegram files were not deleted."})


# ---------------------------------------------------------------------------
# Profile and dashboard
# ---------------------------------------------------------------------------

def get_stats(account_id: int) -> dict[str, Any]:
    with db_connect() as conn:
        files = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(size),0) AS bytes FROM files WHERE account_id=? AND is_deleted=0",
            (account_id,),
        ).fetchone()
        trash = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(size),0) AS bytes FROM files WHERE account_id=? AND is_deleted=1",
            (account_id,),
        ).fetchone()
        folders = conn.execute(
            "SELECT COUNT(*) AS n FROM folders WHERE account_id=? AND is_deleted=0", (account_id,)
        ).fetchone()["n"]
    used = int(files["bytes"] or 0)
    return {
        "files": int(files["n"]), "folders": int(folders),
        "used_bytes": used, "used_label": format_bytes(used),
        "trash_files": int(trash["n"]), "trash_bytes": int(trash["bytes"] or 0),
        "storage_percent": 0,
    }


@app.get("/api/profile")
@require_account
def profile(account):
    return jsonify({
        "id": str(account["tg_id"]), "phone": account["phone"],
        "first_name": account["first_name"], "last_name": account["last_name"],
        "username": account["username"], "avatar_url": "/api/profile/avatar",
    })


@app.get("/api/profile/avatar")
@require_account
def profile_avatar(account):
    try:
        from io import BytesIO
        target = BytesIO()
        with telegram_client(account) as client:
            client.download_profile_photo("me", file=target)
        data = target.getvalue()
        if not data:
            return Response(status=404)
        response = make_response(data)
        response.headers["Content-Type"] = "image/jpeg"
        response.headers["Cache-Control"] = "private, max-age=300"
        return response
    except Exception:
        return Response(status=404)


# ---------------------------------------------------------------------------
# Folder and file listing
# ---------------------------------------------------------------------------

@app.get("/api/list")
@require_account
def list_current_folder(account):
    path = safe_path(request.args.get("path", ""))
    with db_connect() as conn:
        folders = conn.execute(
            """SELECT f.*,
                      (SELECT COUNT(*) FROM files x WHERE x.account_id=f.account_id
                         AND x.folder_path=f.path AND x.is_deleted=0) AS file_count,
                      (SELECT COUNT(*) FROM folders y WHERE y.account_id=f.account_id
                         AND y.parent_path=f.path AND y.is_deleted=0) AS child_folder_count
               FROM folders f WHERE f.account_id=? AND f.parent_path=? AND f.is_deleted=0
               ORDER BY f.name COLLATE NOCASE""", (account["id"], path),
        ).fetchall()
        files = conn.execute(
            """SELECT * FROM files WHERE account_id=? AND folder_path=? AND is_deleted=0
               ORDER BY name COLLATE NOCASE""", (account["id"], path),
        ).fetchall()
    breadcrumbs = []
    current = ""
    for part in [p for p in path.split("/") if p]:
        current = f"{current}/{part}".strip("/")
        breadcrumbs.append({"name": part, "path": current})
    return jsonify({
        "path": path, "breadcrumbs": breadcrumbs,
        "folders": [dict(x) for x in folders],
        "files": [file_row_to_dict(x) for x in files],
    })


@app.get("/api/folders/all")
@require_account
def all_folders(account):
    with db_connect() as conn:
        rows = conn.execute(
            "SELECT * FROM folders WHERE account_id=? AND is_deleted=0 ORDER BY path COLLATE NOCASE",
            (account["id"],),
        ).fetchall()
    return jsonify({"folders": [dict(row) for row in rows]})


@app.get("/api/search")
@require_account
def search_files(account):
    q = request.args.get("q", "").strip()
    if len(q) < 1:
        return jsonify({"files": [], "folders": []})
    like = f"%{q[:100]}%"
    with db_connect() as conn:
        files = conn.execute(
            """SELECT * FROM files WHERE account_id=? AND is_deleted=0
               AND (name LIKE ? OR folder_path LIKE ?) ORDER BY updated_at DESC LIMIT 100""",
            (account["id"], like, like),
        ).fetchall()
        folders = conn.execute(
            """SELECT * FROM folders WHERE account_id=? AND is_deleted=0
               AND path LIKE ? ORDER BY path LIMIT 50""", (account["id"], like),
        ).fetchall()
    return jsonify({"files": [file_row_to_dict(x) for x in files], "folders": [dict(x) for x in folders]})


@app.post("/api/folders")
@require_account
def create_folder(account):
    body = request.get_json(silent=True) or {}
    try:
        name = safe_name(str(body.get("name", "")))
        parent = safe_path(str(body.get("parent", "")))
        path = f"{parent}/{name}".strip("/")
        if len(path) > MAX_PATH_LENGTH:
            return json_error("Folder path অনেক বড়।")
    except ValueError as exc:
        return json_error(str(exc))
    with db_connect() as conn:
        exists = conn.execute(
            "SELECT id FROM folders WHERE account_id=? AND path=? AND is_deleted=0",
            (account["id"], path),
        ).fetchone()
    if exists:
        return json_error("এই নামে Folder আগে থেকেই আছে।")
    uid = uuid.uuid4().hex
    meta = {"uid": uid, "path": path, "deleted": 0, "created": now_iso()}
    try:
        with telegram_client(account) as client:
            msg = client.send_message("me", folder_caption(meta))
        upsert_folder(account["id"], uid, path, msg.id, 0, meta["created"])
        return jsonify({"ok": True, "message": "Folder তৈরি হয়েছে।", "path": path})
    except Exception as exc:
        return json_error(f"Telegram-এ Folder marker তৈরি করা যায়নি: {str(exc)[:200]}", 502)


@app.post("/api/folders/rename")
@require_account
def rename_folder(account):
    body = request.get_json(silent=True) or {}
    try:
        old = safe_path(str(body.get("path", "")))
        new_name = safe_name(str(body.get("name", "")))
        parent, _ = path_parts(old)
        new = f"{parent}/{new_name}".strip("/")
    except ValueError as exc:
        return json_error(str(exc))
    if not old or old == new:
        return json_error("নতুন Folder name দিন।")
    with db_connect() as conn:
        conflict = conn.execute("SELECT id FROM folders WHERE account_id=? AND path=? AND is_deleted=0",
                                (account["id"], new)).fetchone()
        folder_rows = conn.execute("SELECT * FROM folders WHERE account_id=? AND (path=? OR path LIKE ?)",
                                   (account["id"], old, old + "/%")).fetchall()
        file_rows = conn.execute("SELECT * FROM files WHERE account_id=? AND (folder_path=? OR folder_path LIKE ?)",
                                 (account["id"], old, old + "/%")).fetchall()
    if conflict:
        return json_error("এই নামে Folder আগে থেকেই আছে।")
    # Update Telegram recovery markers first; only then update the local index.
    try:
        with telegram_client(account) as client:
            for f in folder_rows:
                prior = f["path"]
                updated_path = new + prior[len(old):]
                meta = folder_meta_from_db(f)
                meta["path"] = updated_path
                if f["telegram_message_id"]:
                    client.edit_message("me", f["telegram_message_id"], folder_caption(meta))
            for f in file_rows:
                prior = f["folder_path"]
                updated_path = new + prior[len(old):]
                meta = file_meta_from_db(f)
                meta["path"] = updated_path
                msg = telegram_message(client, f["telegram_message_id"])
                client.edit_message("me", msg, file_caption(meta))
        with db_connect() as conn:
            # longest paths first avoids accidental partial path replacement.
            for f in sorted(folder_rows, key=lambda x: len(x["path"]), reverse=True):
                prior = f["path"]
                updated_path = new + prior[len(old):]
                parent, name = path_parts(updated_path)
                conn.execute("UPDATE folders SET path=?, parent_path=?, name=? WHERE id=?",
                             (updated_path, parent, name, f["id"]))
            for f in file_rows:
                prior = f["folder_path"]
                updated_path = new + prior[len(old):]
                conn.execute("UPDATE files SET folder_path=?, updated_at=? WHERE id=?",
                             (updated_path, now_iso(), f["id"]))
        return jsonify({"ok": True, "message": "Folder rename complete."})
    except Exception as exc:
        return json_error(f"Folder rename পুরোপুরি সম্পন্ন হয়নি: {str(exc)[:200]}. Sync চালিয়ে অবস্থা মিলিয়ে নিন।", 502)


@app.post("/api/folders/delete")
@require_account
def delete_folder(account):
    body = request.get_json(silent=True) or {}
    try:
        path = safe_path(str(body.get("path", "")))
    except ValueError as exc:
        return json_error(str(exc))
    if not path:
        return json_error("Root folder delete করা যাবে না।")
    with db_connect() as conn:
        children = conn.execute(
            "SELECT COUNT(*) FROM files WHERE account_id=? AND is_deleted=0 AND (folder_path=? OR folder_path LIKE ?)",
            (account["id"], path, path + "/%"),
        ).fetchone()[0]
        subfolders = conn.execute(
            "SELECT COUNT(*) FROM folders WHERE account_id=? AND is_deleted=0 AND (path=? OR path LIKE ?)",
            (account["id"], path, path + "/%"),
        ).fetchone()[0]
    if children or subfolders > 1:
        return json_error("Folder খালি নয়। আগে ভেতরের file ও subfolder সরান বা delete করুন।")
    with db_connect() as conn:
        f = conn.execute("SELECT * FROM folders WHERE account_id=? AND path=?", (account["id"], path)).fetchone()
    try:
        if f and f["telegram_message_id"]:
            with telegram_client(account) as client:
                msg = telegram_message(client, f["telegram_message_id"])
                client.delete_messages("me", [msg.id])
        with db_connect() as conn:
            conn.execute("DELETE FROM folders WHERE account_id=? AND path=?", (account["id"], path))
        return jsonify({"ok": True})
    except Exception as exc:
        return json_error(f"Folder remove করা যায়নি: {str(exc)[:180]}", 502)


@app.post("/api/upload")
@require_account
def upload_files(account):
    folder = request.form.get("folder", "")
    try:
        folder = safe_path(folder)
    except ValueError as exc:
        return json_error(str(exc))
    uploads = request.files.getlist("files")
    if not uploads:
        return json_error("Upload করার file নির্বাচন করুন।")
    with db_connect() as conn:
        if folder:
            exists = conn.execute("SELECT id FROM folders WHERE account_id=? AND path=? AND is_deleted=0",
                                  (account["id"], folder)).fetchone()
            if not exists:
                return json_error("নির্বাচিত Folder পাওয়া যায়নি।")
    results = []
    try:
        with telegram_client(account) as client:
            for upload in uploads:
                if not upload or not upload.filename:
                    continue
                display_name = safe_name(Path(upload.filename).name)
                ext = Path(display_name).suffix
                mime = upload.mimetype or mimetypes.guess_type(display_name)[0] or "application/octet-stream"
                temp_path = None
                digest = hashlib.sha256()
                size = 0
                try:
                    fd, temp_name = tempfile.mkstemp(prefix="tv_", suffix=ext[:16], dir=TEMP_DIR)
                    temp_path = Path(temp_name)
                    with os.fdopen(fd, "wb") as target:
                        while True:
                            chunk = upload.stream.read(1024 * 1024)
                            if not chunk:
                                break
                            size += len(chunk)
                            digest.update(chunk)
                            target.write(chunk)
                    if size <= 0:
                        raise ValueError(f"{display_name}: empty file upload করা যাবে না।")
                    meta = {
                        "uid": uuid.uuid4().hex, "name": display_name, "path": folder,
                        "size": size, "mime": mime, "sha256": digest.hexdigest(),
                        "deleted": 0, "created": now_iso(),
                    }
                    msg = client.send_file(
                        "me", str(temp_path), force_document=True,
                        caption=file_caption(meta),
                        attributes=[types.DocumentAttributeFilename(display_name)],
                        mime_type=mime,
                    )
                    upsert_file(account["id"], {
                        "u": meta["uid"], "n": display_name, "p": folder, "s": size,
                        "m": mime, "h": meta["sha256"], "d": 0, "c": meta["created"],
                    }, msg.id, size)
                    results.append({"name": display_name, "size": format_bytes(size), "ok": True})
                finally:
                    if temp_path:
                        cleanup_file(str(temp_path))
        return jsonify({"ok": True, "uploaded": results, "message": f"{len(results)}টি file Telegram Saved Messages-এ upload হয়েছে।"})
    except errors.FloodWaitError as exc:
        return json_error(f"Telegram upload rate limit করেছে। {exc.seconds} সেকেন্ড পরে আবার চেষ্টা করুন।", 429)
    except Exception as exc:
        return json_error(f"Upload failed: {str(exc)[:260]}", 502)


@app.post("/api/files/<int:file_id>/rename")
@require_account
def rename_file(account, file_id):
    row = file_db_row(account["id"], file_id)
    if not row:
        return json_error("File পাওয়া যায়নি।", 404)
    body = request.get_json(silent=True) or {}
    try:
        name = safe_name(str(body.get("name", "")))
    except ValueError as exc:
        return json_error(str(exc))
    meta = file_meta_from_db(row)
    meta["name"] = name
    try:
        with telegram_client(account) as client:
            msg = telegram_message(client, row["telegram_message_id"])
            client.edit_message("me", msg, file_caption(meta))
        with db_connect() as conn:
            conn.execute("UPDATE files SET name=?, updated_at=? WHERE id=? AND account_id=?",
                         (name, now_iso(), file_id, account["id"]))
        return jsonify({"ok": True, "message": "File rename হয়েছে।"})
    except Exception as exc:
        return json_error(f"Rename failed: {str(exc)[:200]}", 502)


@app.post("/api/files/<int:file_id>/move")
@require_account
def move_file(account, file_id):
    row = file_db_row(account["id"], file_id)
    if not row:
        return json_error("File পাওয়া যায়নি।", 404)
    body = request.get_json(silent=True) or {}
    try:
        path = safe_path(str(body.get("path", "")))
    except ValueError as exc:
        return json_error(str(exc))
    if path:
        with db_connect() as conn:
            folder = conn.execute("SELECT id FROM folders WHERE account_id=? AND path=? AND is_deleted=0",
                                  (account["id"], path)).fetchone()
        if not folder:
            return json_error("Destination Folder পাওয়া যায়নি।")
    meta = file_meta_from_db(row)
    meta["path"] = path
    try:
        with telegram_client(account) as client:
            msg = telegram_message(client, row["telegram_message_id"])
            client.edit_message("me", msg, file_caption(meta))
        with db_connect() as conn:
            conn.execute("UPDATE files SET folder_path=?, updated_at=? WHERE id=?",
                         (path, now_iso(), file_id))
        return jsonify({"ok": True, "message": "File move হয়েছে।"})
    except Exception as exc:
        return json_error(f"Move failed: {str(exc)[:200]}", 502)


@app.post("/api/files/<int:file_id>/trash")
@require_account
def trash_file(account, file_id):
    row = file_db_row(account["id"], file_id)
    if not row:
        return json_error("File পাওয়া যায়নি।", 404)
    meta = file_meta_from_db(row)
    meta["deleted"] = 1
    try:
        with telegram_client(account) as client:
            msg = telegram_message(client, row["telegram_message_id"])
            client.edit_message("me", msg, file_caption(meta))
        with db_connect() as conn:
            conn.execute("UPDATE files SET is_deleted=1, updated_at=? WHERE id=?", (now_iso(), file_id))
        return jsonify({"ok": True, "message": "Recycle Bin-এ পাঠানো হয়েছে।"})
    except Exception as exc:
        return json_error(f"Recycle Bin-এ পাঠানো যায়নি: {str(exc)[:200]}", 502)


@app.post("/api/files/<int:file_id>/restore")
@require_account
def restore_file(account, file_id):
    row = file_db_row(account["id"], file_id, include_deleted=True)
    if not row or not row["is_deleted"]:
        return json_error("Recycle Bin-এ file পাওয়া যায়নি।", 404)
    meta = file_meta_from_db(row)
    meta["deleted"] = 0
    try:
        with telegram_client(account) as client:
            msg = telegram_message(client, row["telegram_message_id"])
            client.edit_message("me", msg, file_caption(meta))
        with db_connect() as conn:
            conn.execute("UPDATE files SET is_deleted=0, updated_at=? WHERE id=?", (now_iso(), file_id))
        return jsonify({"ok": True, "message": "File restore হয়েছে।"})
    except Exception as exc:
        return json_error(f"Restore failed: {str(exc)[:200]}", 502)


@app.delete("/api/files/<int:file_id>")
@require_account
def permanently_delete_file(account, file_id):
    row = file_db_row(account["id"], file_id, include_deleted=True)
    if not row:
        return json_error("File পাওয়া যায়নি।", 404)
    try:
        with telegram_client(account) as client:
            client.delete_messages("me", [int(row["telegram_message_id"])])
        with db_connect() as conn:
            conn.execute("DELETE FROM files WHERE id=? AND account_id=?", (file_id, account["id"]))
        return jsonify({"ok": True, "message": "Telegram থেকে file permanently delete হয়েছে।"})
    except Exception as exc:
        return json_error(f"Permanent delete failed: {str(exc)[:200]}", 502)


@app.get("/api/trash")
@require_account
def list_trash(account):
    with db_connect() as conn:
        rows = conn.execute("SELECT * FROM files WHERE account_id=? AND is_deleted=1 ORDER BY updated_at DESC",
                            (account["id"],)).fetchall()
    return jsonify({"files": [file_row_to_dict(x) for x in rows]})


def file_transfer(account, file_id: int, preview: bool):
    row = file_db_row(account["id"], file_id, include_deleted=False)
    if not row:
        abort(404, description="File পাওয়া যায়নি।")
    suffix = Path(row["name"]).suffix[:16]
    fd, temp_name = tempfile.mkstemp(prefix="tv_download_", suffix=suffix, dir=TEMP_DIR)
    os.close(fd)
    try:
        with telegram_client(account) as client:
            msg = telegram_message(client, row["telegram_message_id"])
            result_path = client.download_media(msg, file=temp_name)
        if not result_path or not Path(result_path).exists():
            cleanup_file(temp_name)
            abort(502, description="Telegram থেকে file download করা যায়নি।")
        mime = row["mime_type"] or mimetypes.guess_type(row["name"])[0] or "application/octet-stream"
        previewable = mime.startswith(("image/", "video/")) or mime == "application/pdf" or mime.startswith("text/")
        response = send_file(
            result_path, mimetype=mime,
            as_attachment=not (preview and previewable),
            download_name=row["name"], conditional=True,
            etag=False, max_age=0,
        )
        response.call_on_close(lambda: cleanup_file(result_path))
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
    except Exception:
        cleanup_file(temp_name)
        raise


@app.get("/api/files/<int:file_id>/download")
@require_account
def download_file(account, file_id):
    return file_transfer(account, file_id, preview=False)


@app.get("/api/files/<int:file_id>/preview")
@require_account
def preview_file(account, file_id):
    return file_transfer(account, file_id, preview=True)


@app.get("/api/tools/largest")
@require_account
def largest_files(account):
    with db_connect() as conn:
        rows = conn.execute("SELECT * FROM files WHERE account_id=? AND is_deleted=0 ORDER BY size DESC LIMIT 20",
                            (account["id"],)).fetchall()
    return jsonify({"files": [file_row_to_dict(x) for x in rows]})


@app.get("/api/tools/duplicates")
@require_account
def duplicate_files(account):
    with db_connect() as conn:
        rows = conn.execute(
            """SELECT sha256, COUNT(*) AS copies, SUM(size) AS total_bytes,
                      GROUP_CONCAT(id) AS ids
               FROM files WHERE account_id=? AND is_deleted=0 AND sha256<>''
               GROUP BY sha256 HAVING COUNT(*)>1 ORDER BY total_bytes DESC""",
            (account["id"],),
        ).fetchall()
    items = []
    with db_connect() as conn:
        for row in rows:
            ids = [int(x) for x in row["ids"].split(",") if x]
            if not ids:
                continue
            placeholders = ",".join("?" for _ in ids)
            files = conn.execute(f"SELECT * FROM files WHERE id IN ({placeholders})", ids).fetchall()
            items.append({"sha256": row["sha256"], "copies": row["copies"],
                          "total_bytes": row["total_bytes"], "files": [file_row_to_dict(f) for f in files]})
    return jsonify({"groups": items})


@app.post("/api/sync")
@require_account
def sync_now(account):
    try:
        result = recover_from_telegram(account)
        return jsonify({"ok": True, "files": result["files"], "folders": result["folders"],
                        "stats": get_stats(account["id"]),
                        "message": "Telegram Saved Messages scan সম্পন্ন হয়েছে।"})
    except errors.FloodWaitError as exc:
        return json_error(f"Telegram সাময়িক বিরতি চেয়েছে। {exc.seconds} সেকেন্ড পরে আবার sync করুন।", 429)
    except Exception as exc:
        return json_error(f"Sync failed: {str(exc)[:260]}", 502)


# ---------------------------------------------------------------------------
# Error responses and launch
# ---------------------------------------------------------------------------

@app.errorhandler(413)
def too_large(_error):
    return jsonify({"error": "Upload request অনেক বড়। কম সংখ্যক file দিয়ে আবার চেষ্টা করুন।"}), 413


@app.errorhandler(404)
def not_found(error):
    if request.path.startswith("/api/"):
        return jsonify({"error": getattr(error, "description", "Not found")}), 404
    return "Not found", 404


@app.errorhandler(500)
def internal_error(_error):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Server-side error হয়েছে। Terminal log দেখুন।"}), 500
    return "Server error", 500


if __name__ == "__main__":
    init_db()
    print("\n  NST Cloud is ready")
    print("  Open: http://127.0.0.1:5000")
    print("  Local only — do not expose this development server to the internet.\n")
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=False, threaded=True)
