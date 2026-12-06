"""Long-running worker: schedules portal syncs, backups and housekeeping."""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from .. import db
from .. import portal_access as PA
from .attachments import AttachmentSync
from ..config import Settings, get_settings, read_sph_credentials
from ..sph.client import LoginLocked, PortalDown, SPHClient, WrongCredentials
from .runner import Syncer

log = logging.getLogger("schulblick.worker")

FREQUENT = ("substitutions", "lessons", "messages", "attachments")
DAILY = ("lessons", "calendar", "messages", "attachments_full")
FULL = ("lessons", "timetables", "substitutions", "calendar", "messages")


class Worker:
    def __init__(self, settings: Settings) -> None:
        self.s = settings
        db.init_db(settings.db_path)
        self.conn = db.connect(settings.db_path)
        self.client: SPHClient | None = None
        self._creds_mtime: float | None = None
        from ..ai import AIClient

        try:
            self.key = PA.ensure_keypair(self.conn)  # for credentials entered in the web app
        except OSError as exc:
            log.warning("No state volume (%s): changing the portal credentials in the app is off", exc)
            self.key = None
        self.ai = AIClient(settings, self.conn)
        if self.ai.available:
            log.info("AI layer active (model %s, morning summary %s)", settings.ai.model, settings.ai.digest_time)
        else:
            log.info("AI layer off (no key in %s or [ai] enabled = false)", settings.ai.secret_path)

    # -- portal access: pause after rejections, requests from the web app ------------------

    def _client(self) -> SPHClient:
        path = PA.credentials_path(self.s.sph_secret_path)
        mtime = path.stat().st_mtime
        if self.client is None or mtime != self._creds_mtime:
            username, password = read_sph_credentials(path)
            if self.client:
                self.client.close()
            self.client = SPHClient(self.s.school_id, username, password)
            self._creds_mtime = mtime
        return self.client

    def handle_requests(self) -> None:
        """Every minute: new credentials or a manual retry asked for in the web app."""
        try:
            pending = PA.take_pending_credentials(self.conn, self.key) if self.key else None
        except Exception:  # noqa: BLE001 - a broken hand-over must not stop the scheduler
            log.exception("could not read new credentials from the web app")
            PA.set_result(self.conn, "error", "", "Die Eingabe konnte nicht gelesen werden. Bitte noch einmal.")
            pending = None
        if pending:
            username, password, by = pending
            test = SPHClient(self.s.school_id, username, password)
            try:
                test.login()
            except WrongCredentials:
                log.warning("New credentials from %s rejected by the portal", by)
                PA.set_result(self.conn, "rejected", by, "Das Schulportal hat diese Zugangsdaten abgelehnt.")
                return
            except Exception as exc:  # noqa: BLE001 - portal down, locked, network
                log.warning("New credentials from %s could not be tested: %s", by, exc)
                PA.set_result(self.conn, "error", by, f"Das Schulportal war nicht erreichbar ({type(exc).__name__}). "
                                                      "Bitte später noch einmal versuchen.")
                return
            finally:
                test.close()
            PA.write_override(username, password)
            PA.clear_block(self.conn)
            PA.set_result(self.conn, "ok", by, "Die neuen Zugangsdaten funktionieren und sind gespeichert.")
            log.info("New portal credentials from %s accepted and stored", by)
            PA.take_sync_request(self.conn)
            self.sync(FREQUENT)
            return
        if self.conn.execute("SELECT 1 FROM attachments WHERE state='requested' LIMIT 1").fetchone():
            log.info("Attachments requested in the app")
            self.sync(("attachments",))
        request = PA.take_sync_request(self.conn)
        if request is not None:
            log.info("Sync requested by %s", request.get("by") or "?")
            PA.clear_block(self.conn)
            self.sync(FREQUENT)

    # -- jobs ---------------------------------------------------------------------------

    def sync(self, areas: tuple[str, ...]) -> None:
        if not PA.may_try(self.conn, self.s.sph_secret_path, log):
            block = PA.parse_block(PA.get_meta(self.conn, PA.BLOCK)) or {}
            log.warning("Portal access paused (%s, next try %s) – skipping %s", block.get("kind"),
                        block.get("retry_at"), ",".join(areas))
            return
        try:
            ai = self.ai if self.ai.available else None
            results = Syncer(self.s, self.conn, self._client(), ai=ai).run(areas)
            log.info("sync %s", results)
        except WrongCredentials as exc:
            PA.block_credentials(self.conn, PA.credentials_mtime(self.s.sph_secret_path), str(exc))
            log.error("Parent credentials rejected. Next single attempt in %s, earlier if the credentials change "
                      "or a parent asks for it in the app.", PA.RETRY_AFTER)
        except LoginLocked as exc:
            until = datetime.now(timezone.utc) + timedelta(hours=1)
            PA.block_locked(self.conn, until, str(exc))
            log.error("Portal login locked: %s", exc)
        except PortalDown as exc:
            log.warning("Portal down: %s", exc)

    def sync_feeds(self) -> None:
        """Refresh subscribed calendars (Outlook etc.)."""
        from ..ics_import import sync_all_feeds

        try:
            sync_all_feeds(self.conn, self.s.tz)
        except Exception:  # noqa: BLE001 - never let a feed stop the scheduler
            log.exception("calendar feed sync failed")

    def morning_digest(self) -> None:
        """Fresh data first (unless a sync just ran), then one short summary per account."""
        from ..ai import build_digests

        if not self.ai.available:
            return
        recent = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
        if not self.conn.execute("SELECT 1 FROM sync_runs WHERE area='messages' AND ok=1 AND finished_at >= ?",
                                 (recent,)).fetchone():
            self.sync(FREQUENT)
        try:
            log.info("morning summary: %s", build_digests(self.conn, self.s, self.ai))
        except Exception:  # noqa: BLE001
            log.exception("morning summary failed")

    def backup(self) -> None:
        target_dir = self.s.db_path.parent / "backups"
        target_dir.mkdir(exist_ok=True)
        target = target_dir / f"schulblick-{datetime.now(self.s.tz):%Y%m%d}.db"
        dest = sqlite3.connect(target)
        try:
            self.conn.backup(dest)
        finally:
            dest.close()
        backups = sorted(target_dir.glob("schulblick-*.db"))
        for old in backups[:-7]:
            old.unlink()
        log.info("Backup written to %s", target)

    def housekeeping(self) -> None:
        now = db.utcnow()
        self.conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        day_ago = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
        self.conn.execute("DELETE FROM login_failures WHERE at < ?", (day_ago,))
        month_ago = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="seconds")
        self.conn.execute("DELETE FROM sync_runs WHERE started_at < ?", (month_ago,))
        quarter_ago = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat(timespec="seconds")
        self.conn.execute("DELETE FROM ai_usage WHERE at < ?", (quarter_ago,))
        removed = AttachmentSync(self.s, self.conn, None).cleanup()
        if removed:
            log.info("removed %s old attachments", removed)

    # -- schedule -----------------------------------------------------------------------

    def run_forever(self) -> None:
        tz = self.s.tz
        # one worker thread: jobs share the DB connection and the portal session, so run them one after another
        sched = BlockingScheduler(timezone=tz, executors={"default": ThreadPoolExecutor(1)}, job_defaults={"coalesce": True, "max_instances": 1,
                                                              "misfire_grace_time": 900})
        add = sched.add_job
        # school days: every 30 minutes 06:15–16:45
        add(self.sync, CronTrigger(day_of_week="mon-fri", hour="6-16", minute="15,45", timezone=tz),
            args=[FREQUENT], id="school-day")
        # evenings before a school day: tomorrow's plan, homework, messages
        add(self.sync, CronTrigger(day_of_week="mon-thu,sun", hour="19,21", minute="0", timezone=tz),
            args=[FREQUENT], id="evening")
        # weekends / holidays
        add(self.sync, CronTrigger(day_of_week="sat,sun", hour="8,18", minute="5", timezone=tz),
            args=[FREQUENT], id="weekend")
        # calendar and attendance once a day, timetables once a week
        add(self.sync, CronTrigger(hour="5", minute="30", timezone=tz), args=[DAILY], id="daily")
        add(self.sync, CronTrigger(day_of_week="sun", hour="17", minute="40", timezone=tz),
            args=[("timetables",)], id="weekly")
        add(self.sync_feeds, CronTrigger(minute="20", timezone=tz), id="calendar-feeds")
        add(self.handle_requests, CronTrigger(minute="*", timezone=tz), id="requests")
        hh, _, mm = self.s.ai.digest_time.partition(":")
        add(self.morning_digest, CronTrigger(hour=int(hh), minute=int(mm or 0), timezone=tz), id="morning-digest")
        add(self.backup, CronTrigger(hour="3", minute="30", timezone=tz), id="backup")
        add(self.housekeeping, CronTrigger(hour="3", minute="45", timezone=tz), id="housekeeping")

        log.info("Initial full sync")
        self.sync(FULL)
        self.sync_feeds()
        sched.start()


def main() -> None:
    logging.basicConfig(force=True, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    while not settings.sph_secret_path.exists():
        log.error("Secret file %s missing – waiting", settings.sph_secret_path)
        time.sleep(60)
    Worker(settings).run_forever()


if __name__ == "__main__":  # pragma: no cover
    main()
