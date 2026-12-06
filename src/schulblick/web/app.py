"""FastAPI application: login and the family overview."""

from __future__ import annotations

import hashlib
import urllib.parse
import logging
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import __version__, db, ics_import
from ..config import Settings, get_settings
from . import auth, calendar, family, views
from .. import portal_access
from ..sync import attachments
from .views import OverviewBuilder

log = logging.getLogger("schulblick.web")
HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))

THEME_COOKIE = "schulblick_theme"
THEMES = ("auto", "light", "dark")
NEXT_THEME = {"auto": "light", "light": "dark", "dark": "auto"}
THEME_LABEL = {"auto": "Farbe: automatisch", "light": "Farbe: hell", "dark": "Farbe: dunkel"}


def _theme(request) -> str:
    value = request.cookies.get(THEME_COOKIE, "auto")
    return value if value in THEMES else "auto"


def _asset_version() -> str:
    """Short hash over the static files, so browsers fetch new CSS/JS after every update."""
    h = hashlib.sha1()
    for f in sorted((HERE / "static").glob("*")):
        if f.is_file():
            h.update(f.name.encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:10]


templates.env.globals.update(theme_of=_theme, next_theme=NEXT_THEME, theme_label=THEME_LABEL,
                             asset_version=_asset_version())

CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        db.init_db(settings.db_path)
        conn = db.connect(settings.db_path)
        try:
            auth.sync_users(conn, settings)
        finally:
            conn.close()
        yield

    app = FastAPI(title="Schulblick", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    @app.middleware("http")
    async def security(request: Request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin") or request.headers.get("referer")
            host = request.headers.get("host", "")
            if not origin or urlparse(origin).netloc != host:
                return PlainTextResponse("Anfrage abgelehnt.", status_code=403)
        response: Response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if not request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def get_conn():
        conn = db.connect(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz() -> str:
        return "ok"

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots() -> str:
        return "User-agent: *\nDisallow: /\n"

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        return templates.TemplateResponse(request, "login.html", {"error": None, "username": "", "needs_totp": False})

    @app.post("/login", response_class=HTMLResponse)
    def login(request: Request, username: str = Form(""), password: str = Form(""), code: str = Form(""),
              conn=Depends(get_conn)):
        ip = client_ip(request)
        username = username.strip().lower()
        ctx = {"username": username, "needs_totp": False, "error": None}
        if auth.is_throttled(conn, username, ip):
            ctx["error"] = "Zu viele Fehlversuche. Bitte in 15 Minuten noch einmal versuchen."
            return templates.TemplateResponse(request, "login.html", ctx, status_code=429)
        result = auth.check_credentials(conn, settings, username, password, code or None)
        if result.user is None:
            if result.needs_totp and not result.error:
                ctx.update(needs_totp=True, error="Bitte zusätzlich den 6-stelligen Code aus der Authenticator-App eingeben.")
                return templates.TemplateResponse(request, "login.html", ctx, status_code=401)
            auth.record_failure(conn, username, ip)
            ctx.update(error=result.error, needs_totp=result.needs_totp)
            return templates.TemplateResponse(request, "login.html", ctx, status_code=401)
        auth.clear_failures(conn, username)
        token = auth.create_session(conn, settings, result.user, request.headers.get("user-agent", ""))
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(auth.COOKIE_NAME, token, max_age=settings.session_days * 86400, httponly=True,
                            secure=settings.cookie_secure, samesite="lax")
        log.info("login %s from %s", username, ip)
        return response

    @app.post("/logout")
    def logout(request: Request, conn=Depends(get_conn)):
        auth.end_session(conn, request.cookies.get(auth.COOKIE_NAME))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(auth.COOKIE_NAME)
        return response

    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request, conn=Depends(get_conn)):
        user = auth.user_for_token(conn, request.cookies.get(auth.COOKIE_NAME))
        if user is None:
            return RedirectResponse("/login", status_code=303)
        since = auth.touch_visit(conn, user)
        ov = OverviewBuilder(conn, settings, user, since).build()
        return templates.TemplateResponse(request, "overview.html", {"ov": ov, "version": __version__,
                                                                         "active": "uebersicht"})

    # -- files attached to lesson entries ----------------------------------------------------

    def attachment_for(conn, user, att_id: int):
        """The attachment if this account may see it: parents all, children and tutors their own children's."""
        row = conn.execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
        if row is None:
            return None
        if not user.is_parent and row["child_id"] not in family.scope_ids(conn, user):
            return None
        return row

    @app.get("/datei/{att_id}")
    def attachment_file(att_id: int, request: Request, conn=Depends(get_conn)):
        user = current_user(request, conn)
        if user is None:
            return RedirectResponse("/login", status_code=303)
        row = attachment_for(conn, user, att_id)
        path = attachments.stored_path(settings, row) if row is not None and row["state"] == "stored" else None
        if path is None or not path.exists():
            return PlainTextResponse("Datei nicht vorhanden.", status_code=404)
        ext = (row["ext"] or "").lower()
        inline = ext in attachments.INLINE_TYPES
        media = attachments.INLINE_TYPES.get(ext) or attachments.DOWNLOAD_TYPES.get(ext) or "application/octet-stream"
        quoted = urllib.parse.quote(row["name"])
        ascii_name = row["name"].encode("ascii", "replace").decode().replace('"', "'")
        disposition = f'{"inline" if inline else "attachment"}; filename="{ascii_name}"; filename*=UTF-8\'\'{quoted}'
        return FileResponse(path, media_type=media, headers={
            "Content-Disposition": disposition, "Cache-Control": "private, max-age=3600"})

    @app.post("/datei/{att_id}/laden")
    async def attachment_request(att_id: int, request: Request, conn=Depends(get_conn)):
        user = current_user(request, conn)
        if user is None:
            return RedirectResponse("/login", status_code=303)
        if attachment_for(conn, user, att_id) is not None:
            attachments.request_download(conn, att_id)
        back = str((await request.form()).get("next") or "")
        back = back if back.startswith("/dateien") else "/#dateien"
        return RedirectResponse(back, status_code=303)

    @app.get("/dateien", response_class=HTMLResponse)
    def attachment_archive(request: Request, conn=Depends(get_conn)):
        user = current_user(request, conn)
        if user is None:
            return RedirectResponse("/login", status_code=303)
        archive = OverviewBuilder(conn, settings, user, None).archive(request.query_params.get("kind"))
        return templates.TemplateResponse(request, "dateien.html", {
            "user": user, "ar": archive, "version": __version__, "active": "dateien"})

    # -- portal access: retry and new credentials (parents only) ---------------------------

    @app.post("/abruf/erneut")
    def retry_portal(request: Request, conn=Depends(get_conn)):
        user = parent_or_none(request, conn)
        if user is None:
            return RedirectResponse("/", status_code=303)
        portal_access.request_sync(conn, user.username)
        return RedirectResponse("/", status_code=303)

    def access_page(request, conn, user, errors=None, values=None, status_code=200):
        return templates.TemplateResponse(request, "zugang.html", {
            "user": user, "errors": errors or [], "values": values or {},
            "result": portal_access.get_result(conn),
            "pending": portal_access.get_meta(conn, portal_access.PENDING) is not None,
            "ready": portal_access.public_key_available(conn),
            "block": views.describe_block(portal_access.get_meta(conn, portal_access.BLOCK), settings.tz)
            if portal_access.get_meta(conn, portal_access.BLOCK) else None,
            "version": __version__}, status_code=status_code)

    @app.get("/zugang", response_class=HTMLResponse)
    def access_form(request: Request, conn=Depends(get_conn)):
        user = parent_or_none(request, conn)
        if user is None:
            return RedirectResponse("/", status_code=303)
        return access_page(request, conn, user)

    @app.post("/zugang", response_class=HTMLResponse)
    async def access_save(request: Request, conn=Depends(get_conn)):
        user = parent_or_none(request, conn)
        if user is None:
            return RedirectResponse("/", status_code=303)
        form = await request.form()
        username = str(form.get("username") or "").strip().lower()
        password = str(form.get("password") or "")
        confirm = str(form.get("confirm") or "")
        ip = request.client.host if request.client else ""
        errors = []
        if auth.is_throttled(conn, user.username, ip):
            errors.append("Zu viele Versuche. Bitte in ein paar Minuten noch einmal.")
        elif not auth.verify_password(conn, user.id, confirm):
            auth.record_failure(conn, user.username, ip)
            errors.append("Dein Schulblick-Passwort stimmt nicht.")
        if not username or any(c.isspace() for c in username) or "\n" in password or not password:
            errors.append("Bitte Benutzername und Passwort des Elternkontos angeben (Benutzername ohne Leerzeichen).")
        if not portal_access.public_key_available(conn):
            errors.append("Der Abrufdienst ist dafür noch nicht bereit. Bitte das Update auf dem Server einspielen.")
        if errors:
            return access_page(request, conn, user, errors, {"username": username}, status_code=400)
        portal_access.seal_credentials(conn, username, password, user.username)
        return RedirectResponse("/zugang", status_code=303)

    # -- overview layout (order and collapsed blocks, per user) ----------------------------

    @app.post("/ansicht")
    async def save_layout(request: Request, conn=Depends(get_conn)):
        user = auth.user_for_token(conn, request.cookies.get(auth.COOKIE_NAME))
        if user is None:
            return PlainTextResponse("Bitte anmelden.", status_code=401)
        form = await request.form()
        layout = views.load_layout(conn, user.id)
        if "order" in form:
            raw = str(form.get("order") or "")
            layout["order"] = views.reorder(layout["order"], views.clean_keys(raw)) if raw else []
        key = str(form.get("block") or "")
        if key in views.BLOCK_KEYS and "open" in form:
            collapsed = [k for k in layout["collapsed"] if k != key]
            if form.get("open") == "0":
                collapsed.append(key)
            layout["collapsed"] = collapsed
        conn.execute("UPDATE users SET layout=? WHERE id=?", (db.dumps(layout), user.id))
        if request.headers.get("x-requested-with") == "fetch":
            return Response(status_code=204)
        return RedirectResponse("/", status_code=303)

    # -- colour scheme (per device, cookie) ------------------------------------------------

    @app.post("/farbe")
    async def set_theme(request: Request):
        form = await request.form()
        theme = form.get("theme") if form.get("theme") in THEMES else "auto"
        back = form.get("next") or "/"
        if not back.startswith("/") or back.startswith("//"):
            back = "/"
        response = RedirectResponse(back, status_code=303)
        if theme == "auto":
            response.delete_cookie(THEME_COOKIE)
        else:
            response.set_cookie(THEME_COOKIE, theme, max_age=400 * 86400, httponly=True,
                                secure=settings.cookie_secure, samesite="lax")
        return response

    # -- family calendar -----------------------------------------------------------------

    def current_user(request: Request, conn):
        return auth.user_for_token(conn, request.cookies.get(auth.COOKIE_NAME))

    def today() -> date:
        return datetime.now(settings.tz).date()

    def parse_day(value: str | None) -> date | None:
        try:
            return date.fromisoformat(value) if value else None
        except ValueError:
            return None

    def kids_for_form(conn) -> list:
        return OverviewBuilder(conn, settings, auth_parent_view, None).kids()

    def form_kids(conn, user) -> list:
        """Children offered in the event form: all for parents, the assigned ones for a tutor."""
        if user.is_parent:
            return kids_for_form(conn)
        if user.is_tutor:
            return OverviewBuilder(conn, settings, user, None).kids()
        return []

    def tutor_ids(conn, user) -> set[str] | None:
        return family.scope_ids(conn, user) if user.is_tutor else None

    # a pseudo parent used only to list all children for the parent form
    auth_parent_view = auth.User(id=0, username="", display_name="", role="parent", child_first_name=None,
                                 has_totp=False, prev_visit=None)

    def form_page(request, conn, user, values, errors, event=None, status=200, occurrence=None):
        own = family.child_id_for(conn, user)
        return templates.TemplateResponse(request, "event_form.html", {
            "user": user, "values": values, "errors": errors, "event": event, "own_child_id": own,
            "occurrence": occurrence, "repeats": family.REPEATS,
            "kids": form_kids(conn, user), "version": __version__,
            "active": "kalender",
        }, status_code=status)

    @app.get("/kalender", response_class=HTMLResponse)
    def calendar_page(request: Request, von: str | None = None, conn=Depends(get_conn)):
        user = current_user(request, conn)
        if user is None:
            return RedirectResponse("/login", status_code=303)
        start = family.week_start(parse_day(von) or today())
        agenda = calendar.build_agenda(conn, settings, user, start, today=today())
        return templates.TemplateResponse(request, "calendar.html", {
            "user": user, "a": agenda, "version": __version__, "active": "kalender",
            "saved": request.query_params.get("ok")})

    @app.get("/kalender/neu", response_class=HTMLResponse)
    def new_event_form(request: Request, datum: str | None = None, conn=Depends(get_conn)):
        user = current_user(request, conn)
        if user is None:
            return RedirectResponse("/login", status_code=303)
        own = family.child_id_for(conn, user)
        return form_page(request, conn, user, family.form_values(None, parse_day(datum) or today(), own,
                                                                  user.is_parent, tutor_ids(conn, user)), [])

    @app.post("/kalender/neu", response_class=HTMLResponse)
    async def create_event(request: Request, conn=Depends(get_conn)):
        user = current_user(request, conn)
        if user is None:
            return RedirectResponse("/login", status_code=303)
        form = await request.form()
        data = {k: form.get(k) for k in form.keys()}
        data["audience"] = form.getlist("audience")
        own = family.child_id_for(conn, user)
        valid = {k.id for k in form_kids(conn, user)}
        res = family.parse_form(data, user, own, valid)
        if res.errors:
            return form_page(request, conn, user, res.values, res.errors, status=400)
        family.save_event(conn, user, res.data)
        return RedirectResponse(f"/kalender?von={res.data['start'][:10]}&ok=1", status_code=303)

    @app.get("/kalender/abo", response_class=HTMLResponse)
    def subscribe_page(request: Request, conn=Depends(get_conn)):
        user = current_user(request, conn)
        if user is None:
            return RedirectResponse("/login", status_code=303)
        token = calendar.ics_token(conn, user)
        host = request.headers.get("host", "")
        https_url = f"https://{host}/ics/{token}.ics"
        return templates.TemplateResponse(request, "subscribe.html", {
            "user": user, "https_url": https_url, "webcal_url": "webcal://" + https_url[len("https://"):],
            "version": __version__, "active": "kalender", "rotated": request.query_params.get("neu")})

    @app.post("/kalender/abo/neu")
    def rotate_token(request: Request, conn=Depends(get_conn)):
        user = current_user(request, conn)
        if user is None:
            return RedirectResponse("/login", status_code=303)
        calendar.ics_token(conn, user, rotate=True)
        return RedirectResponse("/kalender/abo?neu=1", status_code=303)

    @app.get("/kalender/{event_id:int}", response_class=HTMLResponse)
    def edit_event_form(request: Request, event_id: int, am: str | None = None, conn=Depends(get_conn)):
        user = current_user(request, conn)
        if user is None:
            return RedirectResponse("/login", status_code=303)
        ev = family.get_event(conn, user, event_id)
        if ev is None or not ev.can_edit:
            return PlainTextResponse("Diesen Termin gibt es nicht oder du darfst ihn nicht bearbeiten.", status_code=404)
        own = family.child_id_for(conn, user)
        occurrence = parse_day(am) if ev.is_series else None
        return form_page(request, conn, user, family.form_values(ev, None, own, user.is_parent), [], event=ev,
                         occurrence=occurrence)

    @app.post("/kalender/{event_id:int}", response_class=HTMLResponse)
    async def update_event(request: Request, event_id: int, conn=Depends(get_conn)):
        user = current_user(request, conn)
        if user is None:
            return RedirectResponse("/login", status_code=303)
        ev = family.get_event(conn, user, event_id)
        if ev is None or not ev.can_edit:
            return PlainTextResponse("Diesen Termin gibt es nicht oder du darfst ihn nicht bearbeiten.", status_code=404)
        form = await request.form()
        data = {k: form.get(k) for k in form.keys()}
        data["audience"] = form.getlist("audience")
        own = family.child_id_for(conn, user)
        res = family.parse_form(data, user, own, {k.id for k in form_kids(conn, user)})
        if res.errors:
            return form_page(request, conn, user, res.values, res.errors, event=ev, status=400)
        family.save_event(conn, user, res.data, event_id=event_id)
        return RedirectResponse(f"/kalender?von={res.data['start'][:10]}&ok=1", status_code=303)

    @app.post("/kalender/{event_id:int}/loeschen")
    async def remove_event(request: Request, event_id: int, conn=Depends(get_conn)):
        user = current_user(request, conn)
        if user is None:
            return RedirectResponse("/login", status_code=303)
        ev = family.get_event(conn, user, event_id)
        if ev is None or not ev.can_edit:
            return PlainTextResponse("Diesen Termin gibt es nicht oder du darfst ihn nicht löschen.", status_code=404)
        form = await request.form()
        day = parse_day(form.get("am"))
        if form.get("confirm") != "ja":
            return RedirectResponse(f"/kalender/{event_id}" + (f"?am={day.isoformat()}" if day else ""),
                                    status_code=303)
        if ev.is_series and form.get("scope") == "one" and day is not None:
            family.cancel_occurrence(conn, event_id, day)
            return RedirectResponse(f"/kalender?von={day.isoformat()}&ok=3", status_code=303)
        family.delete_event(conn, event_id)
        return RedirectResponse(f"/kalender?von={(day or ev.first_day).isoformat()}&ok=2", status_code=303)

    # -- Outlook / iCalendar import (parents only) -------------------------------------------

    def import_page(request, conn, user, message=None, error=None, status=200):
        feeds = conn.execute("SELECT * FROM calendar_feeds ORDER BY id").fetchall()
        counts = {r["source"]: r["n"] for r in conn.execute(
            "SELECT source, COUNT(*) AS n FROM family_events WHERE source IS NOT NULL GROUP BY source")}
        return templates.TemplateResponse(request, "import.html", {
            "user": user, "kids": kids_for_form(conn), "feeds": feeds, "counts": counts, "message": message,
            "error": error, "version": __version__, "active": "kalender"}, status_code=status)

    def import_audience(form, conn) -> list[str]:
        raw = [a for a in form.getlist("audience") if a]
        if family.EVERYONE in raw:
            return [family.EVERYONE]
        kids = sorted({a for a in raw if a in {k.id for k in kids_for_form(conn)}})
        return kids or [family.PARENTS]

    def parent_or_none(request, conn):
        user = current_user(request, conn)
        return user if user is not None and user.is_parent else None

    @app.get("/kalender/import", response_class=HTMLResponse)
    def import_form(request: Request, conn=Depends(get_conn)):
        user = parent_or_none(request, conn)
        if user is None:
            return RedirectResponse("/kalender", status_code=303)
        return import_page(request, conn, user, message=request.query_params.get("msg"))

    @app.post("/kalender/import/datei", response_class=HTMLResponse)
    async def import_file(request: Request, conn=Depends(get_conn)):
        user = parent_or_none(request, conn)
        if user is None:
            return RedirectResponse("/kalender", status_code=303)
        form = await request.form()
        upload = form.get("file")
        if upload is None or not getattr(upload, "filename", ""):
            return import_page(request, conn, user, error="Bitte eine .ics-Datei auswählen.", status=400)
        data = await upload.read(ics_import.MAX_BYTES + 1)
        try:
            items = ics_import.parse_file(data, settings.tz, today(), form.get("private_mode") or "hide")
        except ics_import.ImportError_ as exc:
            return import_page(request, conn, user, error=str(exc), status=400)
        if not items:
            return import_page(request, conn, user, error="In der Datei wurden keine Termine gefunden.", status=400)
        new, updated = ics_import.import_items(conn, items, import_audience(form, conn), user.id, user.display_name)
        msg = f"{new} Termine übernommen" + (f", {updated} aktualisiert" if updated else "") + "."
        return RedirectResponse("/kalender/import?msg=" + msg.replace(" ", "+"), status_code=303)

    @app.post("/kalender/import/abo", response_class=HTMLResponse)
    async def add_feed(request: Request, conn=Depends(get_conn)):
        user = parent_or_none(request, conn)
        if user is None:
            return RedirectResponse("/kalender", status_code=303)
        form = await request.form()
        name = (form.get("name") or "").strip()[:60] or "Outlook"
        try:
            url = ics_import.normalise_url(form.get("url") or "")
        except ics_import.ImportError_ as exc:
            return import_page(request, conn, user, error=str(exc), status=400)
        private_mode = form.get("private_mode") if form.get("private_mode") in ("hide", "show", "skip") else "hide"
        cur = conn.execute(
            "INSERT INTO calendar_feeds(name, url, audience, private_mode, created_by, created_at) VALUES(?,?,?,?,?,?)",
            (name, url, db.dumps(import_audience(form, conn)), private_mode, user.id, db.utcnow()))
        ok, msg = ics_import.sync_feed(conn, cur.lastrowid, settings.tz, today())
        text = f"Kalender „{name}“ verbunden: {msg}." if ok else f"Kalender „{name}“ gespeichert, aber der Abruf klappte nicht: {msg}"
        return RedirectResponse("/kalender/import?msg=" + text.replace(" ", "+"), status_code=303)

    @app.post("/kalender/import/abo/{feed_id}/abrufen")
    def refresh_feed(request: Request, feed_id: int, conn=Depends(get_conn)):
        user = parent_or_none(request, conn)
        if user is None:
            return RedirectResponse("/kalender", status_code=303)
        ok, msg = ics_import.sync_feed(conn, feed_id, settings.tz, today())
        return RedirectResponse("/kalender/import?msg=" + (("Abgerufen: " if ok else "Fehler: ") + msg).replace(" ", "+"),
                                status_code=303)

    @app.post("/kalender/import/abo/{feed_id}/loeschen")
    async def remove_feed(request: Request, feed_id: int, conn=Depends(get_conn)):
        user = parent_or_none(request, conn)
        if user is None:
            return RedirectResponse("/kalender", status_code=303)
        form = await request.form()
        if form.get("confirm") == "ja":
            with db.transaction(conn):
                conn.execute("DELETE FROM family_events WHERE source=?", (f"feed:{feed_id}",))
                conn.execute("DELETE FROM calendar_feeds WHERE id=?", (feed_id,))
            return RedirectResponse("/kalender/import?msg=Verbindung+und+ihre+Termine+entfernt.", status_code=303)
        return RedirectResponse("/kalender/import", status_code=303)

    @app.post("/kalender/import/datei/loeschen")
    async def remove_file_import(request: Request, conn=Depends(get_conn)):
        user = parent_or_none(request, conn)
        if user is None:
            return RedirectResponse("/kalender", status_code=303)
        form = await request.form()
        if form.get("confirm") == "ja":
            n = conn.execute("DELETE FROM family_events WHERE source='file'").rowcount
            return RedirectResponse(f"/kalender/import?msg={n}+importierte+Termine+gelöscht.", status_code=303)
        return RedirectResponse("/kalender/import", status_code=303)

    @app.get("/ics/{token}.ics")
    def ics_feed(token: str, conn=Depends(get_conn)):
        user = calendar.user_for_ics_token(conn, token)
        if user is None:
            return PlainTextResponse("Unbekannter Kalender-Link.", status_code=404)
        body = calendar.build_ics(conn, settings, user, today=today())
        return Response(body, media_type="text/calendar; charset=utf-8",
                        headers={"Content-Disposition": 'inline; filename="schulblick.ics"'})

    return app


def run() -> None:  # pragma: no cover - container entry point
    import uvicorn

    logging.basicConfig(force=True, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run("schulblick.web.app:create_app", factory=True, host="0.0.0.0", port=8000, proxy_headers=True,
                forwarded_allow_ips="*", access_log=False)
