"""Portal access state shared by worker, web and CLI.

* **Pause after rejected credentials.** ``meta.portal_block`` holds
  ``credentials|<mtime of the credentials file>|<since, ISO>|<error>`` or ``locked|<until, ISO>|<error>``.
  The worker tries again by itself after ``RETRY_AFTER`` (one single login attempt), at once when the credentials
  file changes, and when a parent asks for it in the web app.
* **New credentials from the web app.** The web container never holds the portal password. A parent's input is
  encrypted with the worker's public key (RSA-OAEP + AES-GCM) and parked in ``meta.credentials_pending``; only the
  worker has the private key. It tests the login and, if the portal accepts it, stores the credentials in its own
  state volume, which the web container does not mount. The result goes to ``meta.credentials_result``.
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from Crypto.Cipher import AES, PKCS1_OAEP
from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA
from Crypto.Random import get_random_bytes

from . import db

RETRY_AFTER = timedelta(hours=4)

BLOCK = "portal_block"
SYNC_REQUEST = "sync_request"
PENDING = "credentials_pending"
RESULT = "credentials_result"
PUBKEY = "worker_pubkey"


# --------------------------------------------------------------------------- meta helpers


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    if value is None:
        conn.execute("DELETE FROM meta WHERE key=?", (key,))
    else:
        conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, value))


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- credentials file


def state_dir() -> Path:
    """Worker-only volume (``/state`` in the container)."""
    return Path(os.environ.get("SCHULBLICK_STATE", "/state"))


def override_path() -> Path:
    return state_dir() / "sph_credentials"


def credentials_path(secret_path: Path) -> Path:
    """Credentials set from the web app win over the Docker secret from the setup."""
    override = override_path()
    return override if override.exists() else secret_path


def credentials_mtime(secret_path: Path) -> float:
    path = credentials_path(secret_path)
    return path.stat().st_mtime if path.exists() else 0.0


def write_override(username: str, password: str) -> None:
    path = override_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"username={username}\npassword={password}\n")
    os.replace(tmp, path)


# --------------------------------------------------------------------------- pause after rejection


def block_credentials(conn: sqlite3.Connection, mtime: float, error: str) -> None:
    set_meta(conn, BLOCK, f"credentials|{mtime}|{now_utc().isoformat(timespec='seconds')}|{error}")


def block_locked(conn: sqlite3.Connection, until: datetime, error: str) -> None:
    set_meta(conn, BLOCK, f"locked|{until.isoformat(timespec='seconds')}|{error}")


def clear_block(conn: sqlite3.Connection) -> None:
    set_meta(conn, BLOCK, None)


def parse_block(value: str | None) -> dict | None:
    """{"kind", "since", "retry_at", "mtime", "error"}; tolerant of the older format without "since"."""
    if not value:
        return None
    kind, _, rest = value.partition("|")
    parts = rest.split("|")
    if kind == "credentials":
        since = None
        error = parts[-1] if parts else ""
        if len(parts) >= 3:
            try:
                since = datetime.fromisoformat(parts[1])
            except ValueError:
                since = None
        return {"kind": kind, "mtime": parts[0] if parts else "", "since": since,
                "retry_at": since + RETRY_AFTER if since else None, "error": error}
    if kind == "locked":
        try:
            until = datetime.fromisoformat(parts[0])
        except (ValueError, IndexError):
            until = None
        return {"kind": kind, "since": None, "retry_at": until, "mtime": "", "error": parts[-1] if parts else ""}
    return {"kind": kind, "since": None, "retry_at": None, "mtime": "", "error": rest}


def may_try(conn: sqlite3.Connection, secret_path: Path, log=None) -> bool:
    """False while paused. Lifts the pause when the credentials changed or the retry time has come."""
    block = parse_block(get_meta(conn, BLOCK))
    if block is None:
        return True
    if block["kind"] == "credentials":
        if str(credentials_mtime(secret_path)) != block["mtime"]:
            if log:
                log.info("Credentials changed, trying again")
            clear_block(conn)
            return True
    if block["retry_at"] is None or now_utc() >= block["retry_at"]:
        if log:
            log.info("Pause over (%s since %s), trying once more", block["kind"], block["since"])
        clear_block(conn)
        return True
    return False


# --------------------------------------------------------------------------- requests from the web app


def request_sync(conn: sqlite3.Connection, by: str) -> None:
    set_meta(conn, SYNC_REQUEST, json.dumps({"by": by, "at": now_utc().isoformat(timespec="seconds")}))


def take_sync_request(conn: sqlite3.Connection) -> dict | None:
    raw = get_meta(conn, SYNC_REQUEST)
    if raw is None:
        return None
    set_meta(conn, SYNC_REQUEST, None)
    return db.loads(raw, {}) or {}


def sync_requested(conn: sqlite3.Connection) -> bool:
    return get_meta(conn, SYNC_REQUEST) is not None


# --------------------------------------------------------------------------- key pair and sealed hand-over


def ensure_keypair(conn: sqlite3.Connection) -> RSA.RsaKey:
    """Worker side: load or create the private key in the state volume, publish the public key."""
    path = state_dir() / "worker_key.pem"
    if path.exists():
        key = RSA.import_key(path.read_bytes())
    else:
        key = RSA.generate(3072)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key.export_key())
    set_meta(conn, PUBKEY, key.publickey().export_key().decode())
    return key


def public_key_available(conn: sqlite3.Connection) -> bool:
    return get_meta(conn, PUBKEY) is not None


def seal_credentials(conn: sqlite3.Connection, username: str, password: str, by: str) -> None:
    """Web side: encrypt for the worker and park the result; the plaintext is not stored anywhere."""
    pem = get_meta(conn, PUBKEY)
    if pem is None:
        raise RuntimeError("worker public key missing")
    session_key = get_random_bytes(32)
    wrapped = PKCS1_OAEP.new(RSA.import_key(pem), hashAlgo=SHA256).encrypt(session_key)
    cipher = AES.new(session_key, AES.MODE_GCM)
    body, tag = cipher.encrypt_and_digest(json.dumps({"username": username, "password": password}).encode())
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    set_meta(conn, PENDING, json.dumps({"key": b64(wrapped), "nonce": b64(cipher.nonce), "body": b64(body),
                                        "tag": b64(tag), "by": by,
                                        "at": now_utc().isoformat(timespec="seconds")}))
    set_meta(conn, RESULT, json.dumps({"state": "pending", "by": by, "at": now_utc().isoformat(timespec="seconds")}))


def take_pending_credentials(conn: sqlite3.Connection, key: RSA.RsaKey) -> tuple[str, str, str] | None:
    """Worker side: (username, password, by) of a parked change, removed from the database at once."""
    raw = get_meta(conn, PENDING)
    if raw is None:
        return None
    set_meta(conn, PENDING, None)
    data = db.loads(raw, {})
    b = lambda k: base64.b64decode(data[k])  # noqa: E731
    session_key = PKCS1_OAEP.new(key, hashAlgo=SHA256).decrypt(b("key"))
    plain = AES.new(session_key, AES.MODE_GCM, nonce=b("nonce")).decrypt_and_verify(b("body"), b("tag"))
    creds = json.loads(plain)
    return creds["username"], creds["password"], data.get("by", "")


def set_result(conn: sqlite3.Connection, state: str, by: str, message: str = "") -> None:
    set_meta(conn, RESULT, json.dumps({"state": state, "by": by, "message": message,
                                       "at": now_utc().isoformat(timespec="seconds")}))


def get_result(conn: sqlite3.Connection) -> dict | None:
    raw = get_meta(conn, RESULT)
    return db.loads(raw, None) if raw else None
