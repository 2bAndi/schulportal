"""Files attached to lesson entries: parsing the course folder, listing, downloading, limits, access."""

import os
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from schulblick import db
from schulblick.sph import parsers as P
from schulblick.sync import attachments as A

FIX = Path(__file__).parent / "fixtures"


def test_parse_course_folder():
    folder = P.parse_course_folder((FIX / "kursmappe_6565.html").read_text(encoding="utf-8"))
    assert folder.book_id == "6565" and folder.course.startswith("Chemie g8a")
    assert [e.entry_id for e in folder.entries] == ["8", "5"]  # entry 7 has no files
    first = folder.entries[0]
    assert first.lesson_date == date(2026, 11, 25) and first.topic == "Lernkontrolle"
    assert [(f.name, f.ext, f.size_label) for f in first.files] == [
        ("Arbeitsblatt_Saeuren.pdf", "pdf", "240,40 KB"), ("Tafelbild 25.11.png", "png", "1,20 MB")]
    assert first.files[0].size_est == int(240.40 * 1024)
    assert folder.entries[1].files[0].size_est > A.MAX_FILE
    assert folder.teachers == {"DEMI": "Demir, Selin"}


def test_folder_links_skip_previous_half_year():
    html = """<div class="tab-content"><div role="tabpanel" class="tab-pane active" id="p1000001">
      <div class="pupilbox"><h2>Muster, Max</h2></div>
      <div id="mappen1000001">
        <a href="meinunterricht.php?a=sus_view&amp;id=6565&amp;p=1000001"><span class="name">Chemie g8a</span></a>
        <a href="meinunterricht.php?a=sus_view&amp;id=6001&amp;p=1000001&amp;halb=1">Chemie (1. Halbjahr)</a>
      </div></div></div>"""
    child = P.parse_lessons(html)[0]
    assert child.folders == {"6565": "Chemie g8a"}


def _folder_html(book, entries):
    rows = []
    for entry_id, day, files in entries:
        divs = "".join(f'<div class="file" data-extension="{n.rsplit(".", 1)[-1]}" data-file="{n}">'
                       f'<a href="#">{n} <small>({size})</small></a></div>' for n, size in files)
        rows.append(f'<tr data-entry="{entry_id}"><td>{day:%d.%m.%Y}</td><td><b class="thema">Thema {entry_id}</b>'
                    f'<div class="files">{divs}</div></td></tr>')
    return f'<h1 data-book="{book}">Mathe</h1><table><tbody>{"".join(rows)}</tbody></table>'


class FakeClient:
    def __init__(self, folders):
        self.folders = folders
        self.downloads = []

    def course_folder_html(self, book_id, pupil_id):
        return self.folders[book_id]

    def download_file(self, book_id, pupil_id, entry_id, name, max_bytes):
        self.downloads.append((book_id, pupil_id, entry_id, name))
        return f"data of {name}".encode()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCHULBLICK_CONFIG", str(FIX / "family_test.toml"))
    monkeypatch.setenv("SCHULBLICK_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("SCHULBLICK_COOKIE_SECURE", "false")
    from schulblick.config import load_settings

    settings = load_settings(os.environ["SCHULBLICK_CONFIG"])
    db.init_db(settings.db_path)
    conn = db.connect(settings.db_path)
    conn.execute("INSERT INTO courses(child_id, book_id, name, norm, updated_at) VALUES('1000002', '700', "
                 "'Mathematik G5b', 'mathematik g5b', 'x')")
    return settings, conn


def test_list_download_request_and_cleanup(env):
    settings, conn = env
    from schulblick.sync.runner import Syncer

    today = date.today()
    client = FakeClient({"700": _folder_html("700", [
        ("41", today - timedelta(days=2), [("Blatt 1.pdf", "12 KB"), ("Foto.jpg", "1,5 MB")]),
        ("30", today - timedelta(days=60), [("Alt.pdf", "20 KB")]),
        ("12", today - timedelta(days=120), [("Uralt.pdf", "20 KB")]),
        ("29", today - timedelta(days=5), [("Riesig.mp4", "80 MB")]),
    ])})
    assert Syncer(settings, conn, client).run(("attachments_full",)) == {"attachments_full": True}
    rows = {r["name"]: r for r in conn.execute("SELECT * FROM attachments")}
    assert rows["Blatt 1.pdf"]["state"] == "stored" and rows["Foto.jpg"]["state"] == "stored"
    assert rows["Alt.pdf"]["state"] == "stored"  # within the three-month archive: stored too
    assert "Uralt.pdf" not in rows  # older than the archive: not even listed
    assert rows["Riesig.mp4"]["state"] == "too_big"
    assert rows["Blatt 1.pdf"]["course"] == "Mathematik G5b"
    path = A.stored_path(settings, rows["Blatt 1.pdf"])
    assert path.read_bytes() == b"data of Blatt 1.pdf"
    assert ("700", "1000002", "41", "Blatt 1.pdf") in client.downloads
    assert all(d[2] != "29" for d in client.downloads)  # too big: never fetched

    # a failed file can be asked for again; the next run serves it, even without new entries
    conn.execute("UPDATE attachments SET state='error' WHERE name='Alt.pdf'")
    assert A.request_download(conn, rows["Alt.pdf"]["id"])
    client.folders = {}
    Syncer(settings, conn, client).run(("attachments",))
    assert conn.execute("SELECT state FROM attachments WHERE name='Alt.pdf'").fetchone()[0] == "stored"

    # lessons that slid out of the three months go, with their files
    alt = A.stored_path(settings, conn.execute("SELECT * FROM attachments WHERE name='Alt.pdf'").fetchone())
    conn.execute("UPDATE attachments SET entry_date=? WHERE name='Alt.pdf'",
                 ((today - timedelta(days=A.KEEP_DAYS + 1)).isoformat(),))
    assert A.AttachmentSync(settings, conn, None).cleanup() == 1 and not alt.exists()

    # files of entries that disappeared from the folder go after 90 days
    conn.execute("UPDATE attachments SET last_seen='2000-01-01T00:00:00+00:00' WHERE name='Blatt 1.pdf'")
    assert A.AttachmentSync(settings, conn, None).cleanup() == 1
    assert not path.exists()


def test_new_entry_marks_folder_dirty(env):
    settings, conn = env
    from schulblick.fixtures import FixtureClient
    from schulblick.sync.runner import Syncer

    Syncer(settings, conn, FixtureClient(FIX)).run(("lessons",))
    dirty = conn.execute("SELECT value FROM meta WHERE key=?", (A.DIRTY,)).fetchone()
    assert dirty and "6565" in dirty["value"]
    Syncer(settings, conn, FixtureClient(FIX)).run(("attachments",))
    assert conn.execute("SELECT value FROM meta WHERE key=?", (A.DIRTY,)).fetchone() is None
    assert conn.execute("SELECT COUNT(*) FROM attachments WHERE book_id='6565'").fetchone()[0] == 3
    # the folder also names its teacher; the timetable uses it for codes without a current entry
    assert "Demir, Selin" in conn.execute("SELECT value FROM meta WHERE key='teacher_names'").fetchone()[0]
    # unchanged entries: nothing to read on the next run
    Syncer(settings, conn, FixtureClient(FIX)).run(("lessons",))
    assert conn.execute("SELECT value FROM meta WHERE key=?", (A.DIRTY,)).fetchone() is None


# --------------------------------------------------------------------------- web


@pytest.fixture()
def web(env):
    settings, conn = env
    from schulblick.fixtures import FixtureClient
    from schulblick.sync.runner import Syncer
    from schulblick.web import auth
    from schulblick.web.app import create_app

    auth.sync_users(conn, settings)
    auth.set_password(conn, "papa", "papa-passwort")
    auth.set_password(conn, "lena", "lena-passwort")
    Syncer(settings, conn, FixtureClient(FIX)).run(("lessons",))
    hw = conn.execute("SELECT id, child_id FROM entries WHERE homework IS NOT NULL AND homework != '' "
                      "AND homework_done IS NOT 1 LIMIT 1").fetchone()
    child, book, entry = hw["id"].split(":", 2)
    lena = conn.execute("SELECT id FROM children WHERE first_name='Lena'").fetchone()["id"]
    recent = (date.today() - timedelta(days=1)).isoformat()
    now = db.utcnow()
    ins = ("INSERT INTO attachments(child_id, book_id, entry_id, course, entry_date, topic, name, ext, size_label, "
           "state, first_seen, last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)")
    conn.execute(ins, (child, book, entry, "Kurs", recent, "Thema", "Blatt.pdf", "pdf", "1 KB", "stored", now, now))
    conn.execute(ins, (lena, "900", "1", "Bio", recent, "Zelle", "Zelle.png", "png", "2 KB", "listed", now, now))
    conn.execute(ins, (child, book, entry, "Kurs", recent, "Thema", "Seite.html", "html", "1 KB", "stored", now, now))
    older = (date.today() - timedelta(days=20)).isoformat()
    conn.execute(ins, (lena, "900", "2", "Bio", older, "Zellteilung", "Mitose.pdf", "pdf", "3 KB", "stored", now, now))
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM attachments")}
    A.files_dir(settings).mkdir(parents=True, exist_ok=True)
    for name in ("Blatt.pdf", "Seite.html"):
        row = conn.execute("SELECT * FROM attachments WHERE id=?", (ids[name],)).fetchone()
        A.stored_path(settings, row).write_bytes(b"%PDF-1.4 x" if name.endswith(".pdf") else b"<script>x</script>")
    with TestClient(create_app(settings), base_url="http://testserver") as client:
        yield client, conn, ids, child, lena


def login(client, user, pw):
    return client.post("/login", data={"username": user, "password": pw}, headers={"origin": "http://testserver"},
                       follow_redirects=False)


def test_parent_sees_files_block_and_homework_chip(web):
    client, conn, ids, child, lena = web
    assert login(client, "papa", "papa-passwort").status_code == 303
    html = client.get("/").text
    assert 'id="dateien"' in html and '<a href="#dateien" data-key="dateien">Dateien' in html
    assert f'href="/datei/{ids["Blatt.pdf"]}"' in html and "Zelle.png · laden" in html
    hw = html[html.index('id="hausaufgaben"'):html.index('id="hausaufgaben"') + 6000]
    assert "Blatt.pdf" in hw  # shown right at the homework
    r = client.get(f"/datei/{ids['Blatt.pdf']}")
    assert r.status_code == 200 and r.content == b"%PDF-1.4 x"
    assert r.headers["content-type"].startswith("application/pdf")
    assert r.headers["content-disposition"].startswith("inline")
    r = client.get(f"/datei/{ids['Seite.html']}")
    assert r.headers["content-disposition"].startswith("attachment")  # never rendered as a page
    assert r.headers["content-type"] == "application/octet-stream" and r.headers["x-content-type-options"] == "nosniff"


def test_child_only_own_files_and_request(web):
    client, conn, ids, child, lena = web
    assert login(client, "lena", "lena-passwort").status_code == 303
    assert client.get(f"/datei/{ids['Blatt.pdf']}").status_code == 404  # Max's file
    html = client.get("/").text
    assert "Blatt.pdf" not in html and "Zelle.png" in html
    H = {"origin": "http://testserver"}
    client.post(f"/datei/{ids['Blatt.pdf']}/laden", headers=H)
    client.post(f"/datei/{ids['Zelle.png']}/laden", headers=H)
    states = {r["name"]: r["state"] for r in conn.execute("SELECT name, state FROM attachments")}
    assert states["Zelle.png"] == "requested" and states["Blatt.pdf"] == "stored"
    assert "wird geladen" in client.get("/").text


def test_files_need_login(web):
    client, conn, ids, child, lena = web
    r = client.get(f"/datei/{ids['Blatt.pdf']}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_overview_shows_ten_days_archive_shows_all(web):
    client, conn, ids, child, lena = web
    assert login(client, "papa", "papa-passwort").status_code == 303
    html = client.get("/").text
    files_block = html[html.index('id="dateien"'):html.index('id="dateien"') + 4000]
    assert "Zelle.png" in files_block and "Mitose.pdf" not in files_block
    assert 'href="/dateien"' in html
    archive = client.get("/dateien").text
    assert "Mitose.pdf" in archive and "Zelle.png" in archive and "Blatt.pdf" in archive
    assert archive.index("Zelle.png") < archive.index("Mitose.pdf")  # newest first
    only_lena = client.get(f"/dateien?kind={lena}").text
    assert "Mitose.pdf" in only_lena and "Blatt.pdf" not in only_lena


def test_archive_respects_rights(web):
    client, conn, ids, child, lena = web
    assert login(client, "lena", "lena-passwort").status_code == 303
    archive = client.get("/dateien").text
    assert "Mitose.pdf" in archive and "Blatt.pdf" not in archive
    assert "Blatt.pdf" not in client.get(f"/dateien?kind={child}").text  # someone else's child: ignored
