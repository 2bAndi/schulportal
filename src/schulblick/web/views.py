"""Build the overview for one user (parent: all children, child: only themselves)."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from .. import db
from ..config import Settings
from ..sph.parsers import normalize_course
from . import family as fam
from .auth import User

WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
WEEKDAYS_LONG = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember"]

SUBJECTS = {
    "D": "Deutsch", "E": "Englisch", "M": "Mathe", "Frz": "Französisch", "F": "Französisch", "L": "Latein",
    "Bio": "Biologie", "Che": "Chemie", "Ch": "Chemie", "Phy": "Physik", "Ph": "Physik", "Geo": "Erdkunde",
    "Ek": "Erdkunde", "G": "Geschichte", "Ge": "Geschichte", "PoWi": "PoWi", "Ku": "Kunst", "Mu": "Musik",
    "Sp": "Sport", "Schw": "Schwimmen", "SoLe": "Soziales Lernen", "RK": "Religion kath.", "RE": "Religion ev.",
    "Eth": "Ethik", "Inf": "Informatik", "NaWi": "NaWi", "Na": "NaWi", "LRS": "LRS-Kurs", "Chor": "Chor",
    "LZ": "Lernzeit", "LZR": "Lernzeit", "DW": "Digitale Welt",
}
# timetable code prefix -> course name prefix, used to pick the child's own option in a slot
CHOICE_HINTS = {
    "RK": "religion - katholisch", "RE": "religion - evangelisch", "Eth": "ethik", "Frz": "französisch",
    "L": "latein", "Spa": "spanisch",
}


# Blocks of the overview in their default order: key (= anchor id) and label of the jump link.
BLOCKS: list[tuple[str, str]] = [
    ("neu", "Neu"), ("tage", "Nächste Tage"), ("hausaufgaben", "Hausaufgaben"), ("dateien", "Dateien"),
    ("arbeiten", "Arbeiten"),
    ("vertretungsplan", "Vertretungsplan"), ("nachrichten", "Nachrichten"), ("anwesenheit", "Anwesenheit"),
    ("stundenplan", "Stundenplan"), ("status", "Abrufstatus"),
]
BLOCK_KEYS = [k for k, _ in BLOCKS]


def describe_block(value: str, tz) -> dict:
    """Parents' notice for meta.portal_block: text, next automatic try and the kind of pause."""
    from ..portal_access import parse_block

    block = parse_block(value) or {"kind": "", "retry_at": None, "since": None}

    def local(dt):
        if dt is None:
            return None
        loc = dt.astimezone(tz)
        today = datetime.now(tz).date()
        day = "heute" if loc.date() == today else ("morgen" if loc.date() == today + timedelta(days=1)
                                                   else loc.strftime("am %d.%m."))
        return f"{day} um {loc:%H:%M} Uhr"

    if block["kind"] == "credentials":
        text = "Das Schulportal hat die Zugangsdaten des Elternkontos abgelehnt, deshalb ist der Abruf angehalten."
        if block["since"]:
            text = (f"Das Schulportal hat die Zugangsdaten des Elternkontos {local(block['since'])} abgelehnt, "
                    "deshalb ist der Abruf angehalten.")
    elif block["kind"] == "locked":
        text = "Das Elternkonto ist im Schulportal vorübergehend gesperrt."
    else:
        text = "Der Abruf aus dem Schulportal ist angehalten."
    retry = block["retry_at"]
    if retry is not None and retry <= datetime.now(timezone.utc):
        retry_text = "beim nächsten planmäßigen Abruf"  # due; the worker tries at its next run
    else:
        retry_text = local(retry)
    return {"kind": block["kind"], "text": text, "retry_at": retry_text}


def load_layout(conn: sqlite3.Connection, user_id: int) -> dict:
    """Saved overview layout of one user: {"order": [...], "collapsed": [...]}, both lists of block keys."""
    row = conn.execute("SELECT layout FROM users WHERE id=?", (user_id,)).fetchone()
    data = db.loads(row["layout"], {}) if row and row["layout"] else {}
    if not isinstance(data, dict):
        data = {}
    return {"order": clean_keys(data.get("order")), "collapsed": clean_keys(data.get("collapsed"))}


def clean_keys(value) -> list[str]:
    """Known block keys only, without duplicates; accepts a list or a comma-separated string."""
    if isinstance(value, str):
        value = value.split(",")
    out: list[str] = []
    for k in value or []:
        k = str(k).strip()
        if k in BLOCK_KEYS and k not in out:
            out.append(k)
    return out


def full_order(saved: list[str]) -> list[str]:
    """Saved order completed with the remaining blocks; new blocks keep their place after their default neighbour."""
    order = [k for k in saved if k in BLOCK_KEYS]
    for i, k in enumerate(BLOCK_KEYS):
        if k in order:
            continue
        before = next((p for p in reversed(BLOCK_KEYS[:i]) if p in order), None)
        order.insert(order.index(before) + 1 if before else 0, k)
    return order


def reorder(saved: list[str], visible: list[str]) -> list[str]:
    """Put the visible blocks into the new sequence; blocks not on the page keep their slots."""
    order = full_order(saved)
    visible = [k for k in clean_keys(visible) if k in order]
    slots = [i for i, k in enumerate(order) if k in visible]
    for i, k in zip(slots, visible):
        order[i] = k
    return order


def _parse_dt(value: str | None) -> datetime | date | None:
    if not value:
        return None
    if len(value) == 10:
        return date.fromisoformat(value)
    return datetime.fromisoformat(value)


def _day_of(value: datetime | date) -> date:
    return value.date() if isinstance(value, datetime) else value


def fmt_day(d: date, today: date) -> str:
    label = f"{WEEKDAYS[d.weekday()]} {d:%d.%m.}"
    if d == today:
        return f"Heute · {label}"
    if d == today + timedelta(days=1):
        return f"Morgen · {label}"
    return label


def fmt_short(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]} {d:%d.%m.}"


def fmt_time(value: datetime | date | None) -> str:
    if isinstance(value, datetime):
        return f"{value:%H:%M}"
    return ""


def _ids(text: str | None) -> list[str]:
    return db.loads(text, []) or []


@dataclass
class Kid:
    id: str
    name: str
    slot: int
    class_name: str | None
    first_name: str


@dataclass
class Overview:
    user: User
    kids: list[Kid]
    kid_by_id: dict[str, Kid]
    today: date
    week: str | None
    new_items: list[dict] = field(default_factory=list)
    days: list[dict] = field(default_factory=list)
    homework: list[dict] = field(default_factory=list)
    exams: list[dict] = field(default_factory=list)
    plan: list[dict] = field(default_factory=list)
    messages: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    family: list = field(default_factory=list)
    attendance: list[dict] = field(default_factory=list)
    timetables: list[dict] = field(default_factory=list)
    status: list[dict] = field(default_factory=list)
    todos: list[dict] = field(default_factory=list)
    digest: dict | None = None
    ai_status: dict | None = None
    portal_block: dict | None = None
    sync_requested: bool = False
    last_sync: str | None = None
    show_attendance: bool = True
    first_visit: bool = False
    message_days: int = 5
    stale_weeks: int = 3
    limited: bool = False  # tutor view: homework, exams, timetables and calendar only
    blocks: list[dict] = field(default_factory=list)  # visible blocks in the user's order
    files: list[dict] = field(default_factory=list)  # attachments of the last SHOW_DAYS days


class OverviewBuilder:
    def __init__(self, conn: sqlite3.Connection, settings: Settings, user: User, since: str | None,
                 now: datetime | None = None) -> None:
        self.conn = conn
        self.s = settings
        self.user = user
        self.since = since
        self.now = now or datetime.now(settings.tz)
        self.today = self.now.date()

    # -- scope -------------------------------------------------------------------------

    def kids(self) -> list[Kid]:
        out = []
        rows = self.conn.execute("SELECT * FROM children ORDER BY class_name DESC, id").fetchall()
        for idx, r in enumerate(rows):
            cfg = self.s.child_by_first_name(r["first_name"])
            out.append(Kid(id=r["id"], name=cfg.display_name if cfg else r["first_name"],
                           slot=cfg.slot if cfg else idx + 1, class_name=r["class_name"],
                           first_name=r["first_name"]))
        out.sort(key=lambda k: k.slot)
        if not self.user.is_parent:
            allowed = {n.lower() for n in self.user.child_first_names}
            out = [k for k in out if k.first_name.lower() in allowed]
        return out

    def _visible(self, ids: list[str], scope: set[str]) -> list[str]:
        if "*" in ids:
            return sorted(scope)
        return [i for i in ids if i in scope]

    def _is_new(self, *timestamps: str | None) -> bool:
        if not self.since:
            return False
        return any(t and t > self.since for t in timestamps)

    # -- build -------------------------------------------------------------------------

    def build(self) -> Overview:
        ov = self._build()
        ov.blocks = self._blocks(ov)
        return ov

    def _blocks(self, ov: Overview) -> list[dict]:
        available = {
            "neu": bool(ov.new_items), "tage": True, "hausaufgaben": True, "dateien": True,
            "arbeiten": True,
            "vertretungsplan": not ov.limited, "nachrichten": not ov.limited, "anwesenheit": ov.show_attendance,
            "stundenplan": True, "status": self.user.is_parent,
        }
        counts = {"neu": len(ov.new_items), "nachrichten": len(ov.messages), "dateien": len(ov.files)}
        labels = dict(BLOCKS)
        layout = load_layout(self.conn, self.user.id)
        collapsed = set(layout["collapsed"])
        return [{"key": k, "label": labels[k], "count": counts.get(k, 0), "open": k not in collapsed}
                for k in full_order(layout["order"]) if available[k]]

    def archive(self, child_id: str | None = None) -> dict:
        """Archive page: every attachment this account may see (about three months), grouped by month."""
        from ..sync.attachments import KEEP_DAYS

        kids = self.kids()
        scope = {k.id for k in kids}
        files = self._attachments(scope, days=KEEP_DAYS + 1)
        if child_id in scope:
            files = [f for f in files if f["child_id"] == child_id]
        else:
            child_id = None
        months: list[dict] = []
        for f in files:
            label = f"{MONTHS[f['date'].month - 1]} {f['date'].year}" if f["date"] else "ohne Datum"
            if not months or months[-1]["label"] != label:
                months.append({"label": label, "files": []})
            months[-1]["files"].append(f)
        return {"kids": kids, "kid_by_id": {k.id: k for k in kids}, "months": months, "count": len(files),
                "child_id": child_id, "keep_days": KEEP_DAYS,
                "stored_mb": round(sum(r[0] or 0 for r in self.conn.execute(
                    "SELECT size FROM attachments WHERE state='stored'")) / 1024 / 1024)}

    def _build(self) -> Overview:
        kids = self.kids()
        scope = {k.id for k in kids}
        ov = Overview(user=self.user, kids=kids, kid_by_id={k.id: k for k in kids}, today=self.today,
                      week=self._week(self.today), first_visit=self.since is None,
                      show_attendance=self.user.is_parent or (self.s.kids_see_attendance and not self.user.is_tutor),
                      limited=self.user.is_tutor,
                      message_days=self.s.message_window_days, stale_weeks=max(1, self.s.homework_stale_days // 7))
        if not kids:
            ov.status = self._status()
            ov.family = fam.list_events(self.conn, self.user, self.today,
                                        self.today + timedelta(days=self.s.upcoming_days))
            ov.days = self._upcoming(ov)
            return ov
        ov.homework = self._homework(scope)
        ov.files = self._attachments(scope)
        exams_all = self._events(scope, kinds=("exam", "test"), horizon=self.s.exams_horizon_days)
        ov.exams = exams_all
        ov.events = self._events(scope, kinds=("general", "holiday"), horizon=self.s.events_horizon_days)
        if ov.limited:
            # tutor: timetables yes; no substitutions, messages, attendance or AI summaries
            ov.timetables = self._timetables(kids)
            ov.family = fam.list_events(self.conn, self.user, self.today,
                                        self.today + timedelta(days=self.s.upcoming_days))
            ov.days = self._upcoming(ov)
            ov.new_items = self._new_items(ov)
            return ov
        ov.plan = self._plan(scope)
        ov.family = fam.list_events(self.conn, self.user, self.today,
                                    self.today + timedelta(days=self.s.upcoming_days))
        ov.messages = self._messages(scope)
        ov.todos = self._todos(scope)
        if ov.show_attendance:
            ov.attendance = self._attendance(scope)
        ov.timetables = self._timetables(kids)
        ov.days = self._upcoming(ov)
        ov.new_items = self._new_items(ov)
        ov.digest = self._digest(kids)
        if self.user.is_parent:
            ov.status = self._status()
            ov.ai_status = self._ai_status()
            row = self.conn.execute("SELECT value FROM meta WHERE key='portal_block'").fetchone()
            ov.portal_block = describe_block(row["value"], self.s.tz) if row else None
            ov.sync_requested = self.conn.execute(
                "SELECT 1 FROM meta WHERE key IN ('sync_request', 'credentials_pending')").fetchone() is not None
        row = self.conn.execute("SELECT MAX(finished_at) FROM sync_runs WHERE ok=1").fetchone()
        if row[0]:
            local = datetime.fromisoformat(row[0]).astimezone(self.s.tz)
            ov.last_sync = f"{local:%H:%M}" if local.date() == self.today else f"{local:%d.%m. %H:%M}"
        return ov

    def _week(self, day: date) -> str | None:
        row = self.conn.execute("SELECT week FROM plan_days WHERE day=?", (day.isoformat(),)).fetchone()
        if row and row["week"]:
            return row["week"]
        for r in self.conn.execute("SELECT title, start, end FROM events WHERE kind='week' AND active=1"):
            start, end = date.fromisoformat(r["start"][:10]), date.fromisoformat((r["end"] or r["start"])[:10])
            if start <= day < end:
                m = re.match(r"([AB])-Woche", r["title"])
                return m.group(1) if m else None
        return None

    def _homework(self, scope: set[str]) -> list[dict]:
        out = []
        stale = self.today - timedelta(days=self.s.homework_stale_days)
        rows = self.conn.execute(
            "SELECT * FROM entries WHERE active=1 AND homework IS NOT NULL AND homework != '' "
            "ORDER BY lesson_date DESC, course"
        ).fetchall()
        files = self._files_by_entry(scope)
        for r in rows:
            if r["child_id"] not in scope:
                continue
            d = date.fromisoformat(r["lesson_date"]) if r["lesson_date"] else None
            done = r["homework_done"] == 1
            if done and d and d < self.today - timedelta(days=3):
                continue
            out.append({
                "child_id": r["child_id"], "course": r["course"], "topic": r["topic"], "text": r["homework"],
                "date": d, "date_label": fmt_short(d) if d else "", "done": done,
                "stale": bool(d and d < stale and not done), "new": self._is_new(r["first_seen"], r["changed_at"]),
                "files": files.get(tuple(r["id"].split(":", 2)), []),
            })
        return out

    # -- attachments ---------------------------------------------------------------------

    @staticmethod
    def _file(r) -> dict:
        d = date.fromisoformat(r["entry_date"]) if r["entry_date"] else None
        return {"id": r["id"], "child_id": r["child_id"], "course": r["course"] or "", "topic": r["topic"] or "",
                "name": r["name"], "ext": (r["ext"] or "").lower(), "size_label": r["size_label"] or "",
                "state": r["state"], "date": d, "date_label": fmt_short(d) if d else ""}

    def _files_by_entry(self, scope: set[str]) -> dict[tuple, list[dict]]:
        out: dict[tuple, list[dict]] = {}
        for r in self.conn.execute("SELECT * FROM attachments ORDER BY name"):
            if r["child_id"] in scope:
                out.setdefault((r["child_id"], r["book_id"], r["entry_id"]), []).append(self._file(r))
        return out

    def _attachments(self, scope: set[str], days: int | None = None) -> list[dict]:
        """Attachments of the last `days` days (default: the overview's SHOW_DAYS), newest lesson first."""
        from ..sync.attachments import SHOW_DAYS

        since = (self.today - timedelta(days=SHOW_DAYS if days is None else days)).isoformat()
        rows = self.conn.execute(
            "SELECT * FROM attachments WHERE COALESCE(entry_date, substr(first_seen, 1, 10)) >= ? "
            "ORDER BY COALESCE(entry_date, first_seen) DESC, course, entry_id, name", (since,)).fetchall()
        return [self._file(r) for r in rows if r["child_id"] in scope]

    def _events(self, scope: set[str], kinds: tuple[str, ...], horizon: int) -> list[dict]:
        out = []
        start = self.today.isoformat()
        end = (self.today + timedelta(days=horizon)).isoformat()
        q = ",".join("?" * len(kinds))
        rows = self.conn.execute(
            f"SELECT * FROM events WHERE active=1 AND kind IN ({q}) AND substr(COALESCE(end, start),1,10) >= ? "
            f"AND substr(start,1,10) <= ? ORDER BY start", (*kinds, start, end),
        ).fetchall()
        for r in rows:
            ids = self._visible(_ids(r["child_ids"]), scope)
            if not ids:
                continue
            if r["parents_only"] and not self.user.is_parent:
                continue
            st, en = _parse_dt(r["start"]), _parse_dt(r["end"])
            first_day = _day_of(st)
            last_day = _day_of(en) if en else first_day
            if r["all_day"] and en and isinstance(en, date) and not isinstance(en, datetime):
                last_day = last_day - timedelta(days=1)  # all-day end dates are exclusive
            if last_day < self.today:
                continue
            everyone = "*" in _ids(r["child_ids"])
            out.append({
                "id": r["id"], "title": r["title"], "kind": r["kind"], "child_ids": [] if everyone else ids,
                "everyone": everyone, "start": st, "end": en, "all_day": bool(r["all_day"]),
                "first_day": first_day, "last_day": last_day,
                "time": "" if r["all_day"] else fmt_time(st),
                "range": (f"{fmt_short(first_day)} – {fmt_short(last_day)}" if last_day != first_day else ""),
                "location": r["location"], "description": r["description"], "group": r["group_name"],
                "course": re.sub(r"\s*\([^)]*\)\s*$", "", r["group_name"] or "").strip(),
                "parents_only": bool(r["parents_only"]),
                "new": self._is_new(r["first_seen"], r["changed_at"]),
            })
        return out

    def _plan(self, scope: set[str]) -> list[dict]:
        days = []
        for d in self.conn.execute("SELECT * FROM plan_days WHERE day >= ? ORDER BY day",
                                   (self.today.isoformat(),)).fetchall():
            rows = []
            for r in self.conn.execute("SELECT * FROM substitutions WHERE day=? AND active=1 ORDER BY hours",
                                       (d["day"],)):
                certainty = db.loads(r["certainty"], {})
                ids = [i for i in certainty if i in scope]
                if not ids:
                    continue
                rows.append({
                    "hours": r["hours"], "classes": r["classes"], "kind": r["kind"], "subject": r["subject"],
                    "subject_long": SUBJECTS.get(r["subject"], ""), "room": r["room"], "teacher": r["teacher"],
                    "substitute": r["substitute"], "note": r["note"], "child_ids": ids,
                    "maybe": all(certainty[i] == "maybe" for i in ids),
                    "new": self._is_new(r["first_seen"]),
                })
            day = date.fromisoformat(d["day"])
            days.append({"day": day, "label": fmt_day(day, self.today), "week": d["week"], "rows": rows,
                         "infos": db.loads(d["infos"], [])})
        return days

    def _messages(self, scope: set[str]) -> list[dict]:
        since = (self.now - timedelta(days=self.s.message_window_days)).isoformat()
        out = []
        for r in self.conn.execute(
                "SELECT m.*, a.summary AS ai_summary, a.todos AS ai_todos FROM messages m "
                "LEFT JOIN message_ai a ON a.message_id = m.id WHERE m.sent_at >= ? ORDER BY m.sent_at DESC", (since,)):
            concerns = _ids(r["child_ids"])
            if self.user.is_parent:
                ids = self._visible(concerns, scope)
            else:
                ids = self._visible(_ids(r["kid_ids"]), scope)
                if not ids:
                    continue
            sent = datetime.fromisoformat(r["sent_at"])
            out.append({
                "id": r["id"], "subject": r["subject"], "sender": r["sender"], "sent": sent,
                "when": f"{fmt_short(sent.date())} {sent:%H:%M}", "groups": r["groups"],
                "recipients": r["recipients"] if self.user.is_parent else "",
                "body": r["body"], "child_ids": [] if "*" in concerns else ids, "everyone": "*" in concerns,
                "new": self._is_new(r["first_seen"], r["changed_at"]),
                "summary": r["ai_summary"] or "",
                "todos": [self._todo_label(t) for t in db.loads(r["ai_todos"], [])],
            })
        return out

    @staticmethod
    def _todo_label(t: dict) -> dict:
        due = None
        try:
            due = date.fromisoformat(t["due"]) if t.get("due") else None
        except (TypeError, ValueError):
            pass
        return {"text": t.get("text", ""), "due": due, "due_label": fmt_short(due) if due else "",
                "kind": t.get("kind", "sonstiges")}

    def _todos(self, scope: set[str]) -> list[dict]:
        """To-dos the AI pulled out of messages (last 30 days), with the same visibility as the message."""
        since = (self.now - timedelta(days=30)).isoformat()
        window = (self.now - timedelta(days=self.s.message_window_days)).isoformat()
        out = []
        rows = self.conn.execute(
            "SELECT m.id, m.subject, m.sent_at, m.child_ids, m.kid_ids, a.todos FROM messages m "
            "JOIN message_ai a ON a.message_id = m.id WHERE m.sent_at >= ? AND a.todos IS NOT NULL "
            "ORDER BY m.sent_at DESC", (since,)).fetchall()
        for r in rows:
            concerns = _ids(r["child_ids"]) if self.user.is_parent else _ids(r["kid_ids"])
            ids = self._visible(concerns, scope)
            if not self.user.is_parent and not ids:
                continue
            for t in db.loads(r["todos"], []):
                item = self._todo_label(t)
                if item["due"] is None and r["sent_at"] < window:
                    continue  # undated to-dos disappear together with the message
                if item["due"] is not None and item["due"] < self.today:
                    continue
                own = [i for i in t.get("children", []) if i in scope]
                child_ids = own or ([] if "*" in concerns else ids)
                if not self.user.is_parent and t.get("children") and not own:
                    continue  # to-do is explicitly for a sibling
                out.append({**item, "child_ids": child_ids, "message_id": r["id"], "subject": r["subject"]})
        return out

    def _digest(self, kids: list[Kid] | None = None) -> dict | None:
        """{headline, sections:[{name, slot, items}]} or {headline, text} for older plain-text summaries."""
        row = self.conn.execute("SELECT text FROM daily_digests WHERE user_id=? AND day=?",
                                (self.user.id, self.today.isoformat())).fetchone()
        if not row:
            return None
        data = db.loads(row["text"], None) if row["text"].lstrip().startswith("{") else None
        if not isinstance(data, dict):
            return {"headline": "", "sections": [], "text": row["text"]}
        by_name = {}
        for k in kids or []:
            by_name[k.name.lower()] = k
            by_name[k.first_name.lower()] = k
        sections = []
        for sec in data.get("sections") or []:
            k = by_name.get(str(sec.get("name", "")).lower())
            sections.append({"name": k.name if k else sec.get("name", ""), "slot": k.slot if k else None,
                             "items": sec.get("items") or []})
        return {"headline": data.get("headline", ""), "sections": sections, "text": ""}

    def _ai_status(self) -> dict | None:
        start = datetime.combine(self.today, datetime.min.time(), self.s.tz).astimezone(timezone.utc)
        row = self.conn.execute(
            "SELECT COUNT(*) AS n, SUM(ok) AS ok, SUM(COALESCE(input_tokens,0)) AS tin, "
            "SUM(COALESCE(output_tokens,0)) AS tout FROM ai_usage WHERE at >= ?",
            (start.isoformat(timespec="seconds"),)).fetchone()
        err = self.conn.execute("SELECT at, error FROM ai_usage WHERE ok=0 ORDER BY id DESC LIMIT 1").fetchone()
        last_ok = self.conn.execute("SELECT at FROM ai_usage WHERE ok=1 ORDER BY id DESC LIMIT 1").fetchone()
        if not row["n"] and not err and not last_ok:
            return None
        return {"calls": row["n"] or 0, "ok": row["ok"] or 0, "tokens_in": row["tin"] or 0,
                "tokens_out": row["tout"] or 0, "limit": self.s.ai.max_calls_per_day,
                "last_ok": _ago(last_ok["at"], self.now) if last_ok else "nie",
                "error": err["error"] if err and (not last_ok or err["at"] > last_ok["at"]) else None}

    def _attendance(self, scope: set[str]) -> list[dict]:
        out = []
        for r in self.conn.execute("SELECT * FROM attendance ORDER BY child_id"):
            if r["child_id"] not in scope:
                continue
            data = db.loads(r["data"], {})
            totals = data.get("totals", {})
            occ = data.get("occurrences", {})
            late_key = next((k for k in totals if k.lower().startswith("verspätet")), None)
            # open excuses per course come from "Mein Unterricht" (badges), not from the attendance table
            open_by_norm = {c["norm"]: c["open_excuses"] for c in self.conn.execute(
                "SELECT norm, name, open_excuses FROM courses WHERE child_id=?", (r["child_id"],))}
            names = {c["norm"]: c["name"] for c in self.conn.execute(
                "SELECT norm, name FROM courses WHERE child_id=?", (r["child_id"],))}
            rows = []
            matched = set()
            for row in data.get("rows", []):
                norm = normalize_course(row.get("course", ""))
                matched.add(norm)
                rows.append({**row, "open": open_by_norm.get(norm, 0)})
            for norm, n in open_by_norm.items():  # courses with open excuses but no attendance row
                if n and norm not in matched:
                    rows.append({"course": names.get(norm, norm), "teacher": "", "values": {}, "open": n})
            out.append({
                "child_id": r["child_id"],
                "excused": totals.get("entschuldigt", 0),
                "missing": totals.get("fehlend", 0),
                "late_times": occ.get(late_key, 0) if late_key else 0,
                "late_minutes": data.get("minutes_late", 0),
                "open_excuses": sum(open_by_norm.values()) if open_by_norm else data.get("open_excuses", 0),
                "rows": rows,
                "columns": data.get("columns", []),
                "new": self._is_new(r["changed_at"]),
            })
        return out

    def _teacher_names(self) -> dict[str, tuple[str, str]]:
        """Teacher code (lower case) -> (surname, "Surname, First name"), from the courses in "Mein Unterricht"
        of all children; the timetable itself only carries the code."""
        out: dict[str, tuple[str, str]] = {}
        meta = self.conn.execute("SELECT value FROM meta WHERE key='teacher_names'").fetchone()
        for code, full in (db.loads(meta["value"], {}) if meta else {}).items():  # from the course folders
            out[code.strip().lower()] = (full.split(",")[0].strip(), full.strip())
        for r in self.conn.execute("SELECT teacher_code, teacher_name FROM courses "
                                   "WHERE teacher_code != '' AND teacher_name != ''"):
            full = r["teacher_name"].strip()
            out[r["teacher_code"].strip().lower()] = (full.split(",")[0].strip(), full)
        return out

    def _timetables(self, kids: list[Kid]) -> list[dict]:
        out = []
        teachers = self._teacher_names()
        for kid in kids:
            row = self.conn.execute("SELECT * FROM timetables WHERE child_id=?", (kid.id,)).fetchone()
            if not row:
                continue
            data = db.loads(row["data"], {})
            norms = {r["norm"] for r in self.conn.execute("SELECT norm FROM courses WHERE child_id=?", (kid.id,))}
            rows = []
            for hour, cells in zip(data.get("hours", []), data.get("grid", [])):
                rendered = [self._cell(cell, norms, teachers) for cell in cells]
                rows.append({"hour": hour, "cells": rendered})
            # merge consecutive identical hours into double lessons for display
            merged: list[dict] = []
            for r in rows:
                if merged and [c["key"] for c in merged[-1]["cells"]] == [c["key"] for c in r["cells"]] \
                        and merged[-1]["hours"][-1]["no"] + 1 == r["hour"]["no"]:
                    merged[-1]["hours"].append(r["hour"])
                else:
                    merged.append({"hours": [r["hour"]], "cells": r["cells"]})
            out.append({"kid": kid, "days": [d[:2] for d in data.get("days", [])], "rows": merged,
                        "week": row["week"]})
        return out

    @staticmethod
    def _cell(cell: list[dict], norms: set[str], teachers: dict[str, tuple[str, str]] | None = None) -> dict:
        lessons = []
        for lesson in cell:
            code = lesson.get("code", "")
            prefix = re.match(r"[A-Za-zÄÖÜäöü]+", code)
            prefix_s = prefix.group(0) if prefix else code
            hint = CHOICE_HINTS.get(prefix_s)
            mine = bool(hint and any(n.startswith(hint) for n in norms))
            t_code = (lesson.get("teacher") or "").strip()
            surname, full = (teachers or {}).get(t_code.lower(), (t_code, ""))
            lessons.append({"code": code, "name": SUBJECTS.get(prefix_s, code), "room": lesson.get("room", ""),
                            "teacher": t_code, "teacher_name": surname,
                            "teacher_full": f"{full} ({t_code.upper()})" if full else t_code, "mine": mine})
        if len(lessons) > 1 and any(l["mine"] for l in lessons):
            lessons = [l for l in lessons if l["mine"]]
            options = False
        else:
            options = len(lessons) > 1
        key = "|".join(f"{l['code']}/{l['room']}" for l in lessons)
        return {"lessons": lessons, "options": options, "key": key}

    def _upcoming(self, ov: Overview) -> list[dict]:
        horizon = self.today + timedelta(days=self.s.upcoming_days)
        buckets: dict[date, list[dict]] = {}

        def add(day: date, item: dict) -> None:
            if self.today <= day <= horizon:
                buckets.setdefault(day, []).append(item)

        for e in ov.exams:
            add(e["first_day"], {"type": e["kind"], "time": e["time"], "title": _exam_title(e["title"]),
                                 "child_ids": e["child_ids"], "note": "", "new": e["new"]})
        for e in ov.events:
            day = max(e["first_day"], self.today)
            if e["kind"] == "holiday" and e["first_day"] < self.today:
                day = self.today
            add(day, {"type": e["kind"], "time": e["time"], "title": e["title"], "child_ids": e["child_ids"],
                      "note": e["range"] or e["location"] or "", "new": e["new"]})
        for ev in ov.family:
            rng = f"bis {fmt_short(ev.last_day)}" if ev.last_day != ev.first_day else ""
            add(max(ev.first_day, self.today), {
                "type": "family", "time": ev.time_label, "title": ev.title,
                "child_ids": [] if ev.everyone or ev.parents_only else ev.child_ids,
                "parents_only": ev.parents_only,
                "note": " · ".join(x for x in (rng, ev.location) if x),
                "new": self._is_new(ev.created_at, ev.updated_at) and ev.created_by != self.user.id})
        for t in ov.todos:
            if t["due"]:
                add(t["due"], {"type": "todo", "time": "", "title": t["text"], "child_ids": t["child_ids"],
                               "note": f"aus: {t['subject']}", "new": False})
        for d in ov.plan:
            for r in d["rows"]:
                title = f"{r['subject_long'] or r['subject']}: {r['kind']}"
                note = f"{r['hours']}. Std." + (f" · {r['room']}" if r["room"] else "")
                if r["maybe"]:
                    note += " · falls belegt"
                add(d["day"], {"type": "plan", "time": "", "title": title, "child_ids": r["child_ids"],
                               "note": note, "new": r["new"]})
        days = []
        for day in sorted(buckets):
            items = sorted(buckets[day], key=lambda i: (i["time"] or "99", i["type"]))
            days.append({"day": day, "label": fmt_day(day, self.today), "week": self._week(day), "items": items})
        return days

    def _new_items(self, ov: Overview) -> list[dict]:
        if not self.since:
            return []
        items = []
        for m in ov.messages:
            if m["new"]:
                items.append({"type": "message", "title": m["subject"], "child_ids": m["child_ids"],
                              "note": m["sender"], "anchor": "nachrichten", "summary": m["summary"]})
        for h in ov.homework:
            if h["new"] and not h["done"]:
                items.append({"type": "homework", "title": f"{h['course']}: {h['text'][:80]}",
                              "child_ids": [h["child_id"]], "note": "Hausaufgabe", "anchor": "hausaufgaben"})
        for e in ov.exams:
            if e["new"]:
                items.append({"type": e["kind"], "title": _exam_title(e["title"]), "child_ids": e["child_ids"],
                              "note": fmt_short(e["first_day"]), "anchor": "arbeiten"})
        for d in ov.plan:
            for r in d["rows"]:
                if r["new"]:
                    items.append({"type": "plan", "title": f"{r['subject_long'] or r['subject']}: {r['kind']}",
                                  "child_ids": r["child_ids"], "note": d["label"], "anchor": "vertretungsplan"})
        seen_series: set[int] = set()
        for ev in ov.family:
            if ev.id in seen_series:
                continue
            seen_series.add(ev.id)
            if ev.created_by != self.user.id and self._is_new(ev.created_at, ev.updated_at):
                items.append({"type": "family", "title": ev.title,
                              "child_ids": [] if ev.everyone or ev.parents_only else ev.child_ids,
                              "note": f"{fmt_short(ev.first_day)} · von {ev.created_by_name}", "anchor": "tage"})
        for a in ov.attendance:
            if a["new"]:
                items.append({"type": "attendance", "title": "Anwesenheit aktualisiert", "child_ids": [a["child_id"]],
                              "note": "", "anchor": "anwesenheit"})
        return items[:15]

    def _status(self) -> list[dict]:
        out = []
        for area, label in (("lessons", "Mein Unterricht"), ("substitutions", "Vertretungsplan"),
                            ("calendar", "Kalender"), ("messages", "Nachrichten"), ("timetables", "Stundenpläne")):
            row = self.conn.execute(
                "SELECT * FROM sync_runs WHERE area=? AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1", (area,)
            ).fetchone()
            last_ok = self.conn.execute(
                "SELECT finished_at FROM sync_runs WHERE area=? AND ok=1 ORDER BY id DESC LIMIT 1", (area,)
            ).fetchone()
            out.append({
                "area": label,
                "ok": bool(row and row["ok"]),
                "message": row["message"] if row else "noch nie abgerufen",
                "last_ok": _ago(last_ok[0], self.now) if last_ok else "nie",
            })
        return out


def _exam_title(title: str) -> str:
    m = re.match(r"^(.*?)\s+(Arbeit|Lernkontrolle|Klausur|Test)$", title)
    if not m:
        return title
    course = re.sub(r"\s*\([^)]*\)", "", m.group(1))
    course = re.sub(r"\s+[gGrR]\d{1,2}[a-d]?$", "", course).strip()
    return f"{m.group(2)} {course}"


def _ago(iso: str | None, now: datetime) -> str:
    if not iso:
        return "nie"
    then = datetime.fromisoformat(iso)
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    minutes = int((now - then).total_seconds() // 60)
    if minutes < 1:
        return "gerade eben"
    if minutes < 60:
        return f"vor {minutes} Min."
    hours = minutes // 60
    if hours < 48:
        return f"vor {hours} Std."
    return f"vor {hours // 24} Tagen"


def course_short(name: str) -> str:
    return re.sub(r"\s+[gGrR]\d{1,2}[a-d]?\b.*$", "", normalize_course(name)).strip().title()
