"""Files attached to lesson entries ("Kursmappen").

The portal shows attachments only inside a course folder, not under "Aktuelle Einträge". So:

* after each lessons sync, the folders of courses with a new or changed entry are read ("dirty" courses);
* once a night all folders of the current half-year are read, slowly;
* the archive covers lessons of the last ``KEEP_DAYS`` days (three months): their files are downloaded at once;
  a file that failed can be asked for again in the app (state "requested"; the worker looks every minute);
* files are kept in ``<data>/files/<id>.<ext>``, at most ``MAX_FILE`` per file and ``MAX_TOTAL`` in all;
* older lessons are neither listed nor kept: their files are deleted, as are files of entries that vanished from
  the folders.
* the overview shows the last ``SHOW_DAYS`` days; the archive page (/dateien) all of them.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .. import db
from ..sph import parsers as P
from ..sph.client import FileTooLarge, LoginLocked, PortalDown, WrongCredentials

log = logging.getLogger(__name__)

KEEP_DAYS = 92        # archive: about three months of lessons
AUTO_DAYS = KEEP_DAYS  # everything in the archive is stored
SHOW_DAYS = 10        # shown in the overview
MAX_FILE = 25 * 1024 * 1024
MAX_TOTAL = 1024 * 1024 * 1024
MAX_DOWNLOADS_PER_RUN = 40

DIRTY = "attachments_dirty"

# shown in the browser; everything else is offered as a download
INLINE_TYPES = {
    "pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "gif": "image/gif", "webp": "image/webp",
}
DOWNLOAD_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "doc": "application/msword",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "ppt": "application/vnd.ms-powerpoint",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "odt": "application/vnd.oasis.opendocument.text",
    "mp3": "audio/mpeg", "m4a": "audio/mp4", "mp4": "video/mp4", "zip": "application/zip", "txt": "text/plain",
}


def files_dir(settings) -> Path:
    return Path(settings.db_path).parent / "files"


def stored_path(settings, row) -> Path:
    ext = re.sub(r"[^a-z0-9]", "", (row["ext"] or "").lower())[:8]
    return files_dir(settings) / (f"{row['id']}.{ext}" if ext else str(row["id"]))


def mark_dirty(conn: sqlite3.Connection, child_id: str, book_id: str) -> None:
    if not book_id or not book_id.isdigit():
        return
    row = conn.execute("SELECT value FROM meta WHERE key=?", (DIRTY,)).fetchone()
    items = set(map(tuple, json.loads(row["value"]))) if row else set()
    items.add((child_id, book_id))
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (DIRTY, json.dumps(sorted(items))))


def _take_dirty(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (DIRTY,)).fetchone()
    conn.execute("DELETE FROM meta WHERE key=?", (DIRTY,))
    return [tuple(x) for x in json.loads(row["value"])] if row else []


def all_folders(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Every course folder of the current half-year: (child id, book id)."""
    rows = conn.execute("SELECT child_id, book_id FROM courses WHERE book_id GLOB '[0-9]*'").fetchall()
    out = {(r["child_id"], r["book_id"]) for r in rows}
    meta = conn.execute("SELECT value FROM meta WHERE key='course_folders'").fetchone()
    if meta:
        out |= {tuple(x) for x in json.loads(meta["value"])}
    return sorted(out)


def remember_folders(conn: sqlite3.Connection, folders: list[tuple[str, str]]) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES('course_folders', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(sorted(set(folders))),))


def remember_teachers(conn: sqlite3.Connection, found: dict[str, str]) -> None:
    """Teacher names seen in course folders (code -> "Surname, First name"); used for the timetable."""
    row = conn.execute("SELECT value FROM meta WHERE key='teacher_names'").fetchone()
    known = json.loads(row["value"]) if row else {}
    known.update(found)
    conn.execute("INSERT INTO meta(key, value) VALUES('teacher_names', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(known, ensure_ascii=False),))


class AttachmentSync:
    def __init__(self, settings, conn: sqlite3.Connection, client) -> None:
        self.s = settings
        self.conn = conn
        self.client = client

    # -- listing ------------------------------------------------------------------------

    def scan(self, folders: list[tuple[str, str]], today: date | None = None) -> tuple[int, int]:
        """Read the given course folders; returns (folders read, files listed). Lessons older than the archive
        window are skipped."""
        oldest = (today or date.today()) - timedelta(days=KEEP_DAYS)
        now = db.utcnow()
        n_files = 0
        names = {(r["child_id"], r["book_id"]): r["name"]
                 for r in self.conn.execute("SELECT child_id, book_id, name FROM courses")}
        teachers: dict[str, str] = {}
        for child_id, book_id in folders:
            folder = P.parse_course_folder(self.client.course_folder_html(book_id, child_id))
            teachers.update(folder.teachers)
            course = names.get((child_id, book_id)) or folder.course
            for entry in folder.entries:
                if entry.lesson_date and entry.lesson_date < oldest:
                    continue
                for f in entry.files:
                    n_files += 1
                    self.conn.execute(
                        "INSERT INTO attachments(child_id, book_id, entry_id, course, entry_date, topic, name, ext, "
                        "size_label, size_est, first_seen, last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(child_id, book_id, entry_id, name) DO UPDATE SET course=excluded.course, "
                        "entry_date=COALESCE(excluded.entry_date, attachments.entry_date), topic=excluded.topic, "
                        "ext=excluded.ext, size_label=excluded.size_label, size_est=excluded.size_est, "
                        "last_seen=excluded.last_seen",
                        (child_id, book_id, entry.entry_id, course, P.iso(entry.lesson_date), entry.topic, f.name,
                         f.ext, f.size_label, f.size_est, now, now),
                    )
        if teachers:
            remember_teachers(self.conn, teachers)
        return len(folders), n_files

    # -- downloading --------------------------------------------------------------------

    def _used_bytes(self) -> int:
        return self.conn.execute("SELECT COALESCE(SUM(size), 0) FROM attachments WHERE state='stored'").fetchone()[0]

    def download_due(self, today: date, limit: int = MAX_DOWNLOADS_PER_RUN) -> tuple[int, int]:
        """Requested files first, then those of the last AUTO_DAYS days. Returns (stored, failed)."""
        since = (today - timedelta(days=AUTO_DAYS)).isoformat()
        rows = self.conn.execute(
            "SELECT * FROM attachments WHERE state='requested' OR (state='listed' AND "
            "COALESCE(entry_date, substr(first_seen, 1, 10)) >= ?) "
            "ORDER BY state='requested' DESC, COALESCE(entry_date, first_seen) DESC LIMIT ?", (since, limit),
        ).fetchall()
        stored = failed = 0
        used = self._used_bytes()
        folder = files_dir(self.s)
        for r in rows:
            if r["size_est"] and r["size_est"] > MAX_FILE:
                self._set(r["id"], "too_big", error="größer als 25 MB")
                continue
            if used + (r["size_est"] or 0) > MAX_TOTAL:
                log.warning("attachment storage full (%s bytes), not downloading more", used)
                self._set(r["id"], "listed" if r["state"] == "listed" else "error", error="Speicher voll")
                break
            try:
                data = self.client.download_file(r["book_id"], r["child_id"], r["entry_id"], r["name"], MAX_FILE)
            except FileTooLarge:
                self._set(r["id"], "too_big", error="größer als 25 MB")
                continue
            except (WrongCredentials, LoginLocked, PortalDown):
                raise
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the others
                log.warning("download of attachment %s failed: %s", r["id"], exc)
                self._set(r["id"], "error", error=f"{type(exc).__name__}")
                failed += 1
                continue
            folder.mkdir(parents=True, exist_ok=True)
            path = stored_path(self.s, r)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
            used += len(data)
            self.conn.execute("UPDATE attachments SET state='stored', size=?, stored_at=?, error=NULL WHERE id=?",
                              (len(data), db.utcnow(), r["id"]))
            stored += 1
        return stored, failed

    def _set(self, att_id: int, state: str, error: str | None = None) -> None:
        self.conn.execute("UPDATE attachments SET state=?, error=? WHERE id=?", (state, error, att_id))

    # -- housekeeping -------------------------------------------------------------------

    def cleanup(self, now: datetime | None = None) -> int:
        """Remove attachments of lessons older than the archive window, and those of entries that have not
        been listed for as long, with their files."""
        now = now or datetime.now(timezone.utc)
        cutoff = (now - timedelta(days=KEEP_DAYS)).isoformat()
        rows = self.conn.execute(
            "SELECT * FROM attachments WHERE last_seen < ? OR COALESCE(entry_date, substr(first_seen, 1, 10)) < ?",
            (cutoff, cutoff[:10])).fetchall()
        for r in rows:
            try:
                stored_path(self.s, r).unlink(missing_ok=True)
            except OSError as exc:
                log.warning("could not delete attachment file %s: %s", r["id"], exc)
            self.conn.execute("DELETE FROM attachments WHERE id=?", (r["id"],))
        return len(rows)


def request_download(conn: sqlite3.Connection, att_id: int) -> bool:
    cur = conn.execute("UPDATE attachments SET state='requested', error=NULL "
                       "WHERE id=? AND state IN ('listed', 'error')", (att_id,))
    return cur.rowcount > 0
