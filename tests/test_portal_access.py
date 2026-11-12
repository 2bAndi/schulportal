"""Pause after rejected credentials, automatic retry, web hand-over of new credentials."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from schulblick import db
from schulblick import portal_access as PA


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCHULBLICK_STATE", str(tmp_path / "state"))
    db.init_db(tmp_path / "t.db")
    conn = db.connect(tmp_path / "t.db")
    secret = tmp_path / "sph_credentials"
    secret.write_text("username=alt\npassword=alt\n")
    return conn, secret


def test_retry_after_four_hours(env):
    conn, secret = env
    PA.block_credentials(conn, PA.credentials_mtime(secret), "rejected")
    assert not PA.may_try(conn, secret)
    # three hours later: still paused
    old = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(timespec="seconds")
    PA.set_meta(conn, PA.BLOCK, f"credentials|{PA.credentials_mtime(secret)}|{old}|rejected")
    assert not PA.may_try(conn, secret)
    # four hours: one more attempt, the pause is lifted
    old = (datetime.now(timezone.utc) - timedelta(hours=4, minutes=1)).isoformat(timespec="seconds")
    PA.set_meta(conn, PA.BLOCK, f"credentials|{PA.credentials_mtime(secret)}|{old}|rejected")
    assert PA.may_try(conn, secret)
    assert PA.get_meta(conn, PA.BLOCK) is None


def test_old_block_format_retries(env):
    conn, secret = env
    PA.set_meta(conn, PA.BLOCK, f"credentials|{PA.credentials_mtime(secret)}|portal rejected the parent credentials")
    assert PA.may_try(conn, secret)


def test_changed_credentials_lift_pause(env):
    conn, secret = env
    PA.block_credentials(conn, 1.0, "rejected")  # recorded mtime differs from the file
    assert PA.may_try(conn, secret)


def test_sealed_handover_and_override(env):
    conn, secret = env
    key = PA.ensure_keypair(conn)
    PA.seal_credentials(conn, "neu.name", "geheim", "papa")
    raw = PA.get_meta(conn, PA.PENDING)
    assert "geheim" not in raw and "neu.name" not in raw  # nothing readable for the web container
    assert PA.get_result(conn)["state"] == "pending"
    assert PA.take_pending_credentials(conn, key) == ("neu.name", "geheim", "papa")
    assert PA.get_meta(conn, PA.PENDING) is None
    assert PA.credentials_path(secret) == secret
    PA.write_override("neu.name", "geheim")
    assert PA.credentials_path(secret) == PA.override_path()
    assert (PA.override_path().stat().st_mode & 0o777) == 0o600


def test_worker_handles_requests(env, monkeypatch):
    from schulblick.sync import worker as W

    conn, secret = env
    calls = []

    class FakeClient:
        def __init__(self, school, user, pw):
            self.user, self.pw = user, pw

        def login(self):
            if self.pw != "richtig":
                raise W.WrongCredentials("portal rejected the parent credentials")

        def close(self):
            pass

    w = W.Worker.__new__(W.Worker)
    w.conn, w.key, w.client, w._creds_mtime = conn, PA.ensure_keypair(conn), None, None
    w.s = type("S", (), {"school_id": "1", "sph_secret_path": secret})()
    w.sync = lambda areas: calls.append(areas)
    monkeypatch.setattr(W, "SPHClient", FakeClient)

    PA.block_credentials(conn, PA.credentials_mtime(secret), "rejected")
    PA.seal_credentials(conn, "neu", "falsch", "mama")
    w.handle_requests()
    assert PA.get_result(conn)["state"] == "rejected" and not PA.override_path().exists() and calls == []

    PA.seal_credentials(conn, "neu", "richtig", "mama")
    w.handle_requests()
    assert PA.get_result(conn)["state"] == "ok" and PA.override_path().exists()
    assert PA.get_meta(conn, PA.BLOCK) is None and len(calls) == 1

    PA.block_credentials(conn, PA.credentials_mtime(secret), "rejected")
    PA.request_sync(conn, "papa")
    w.handle_requests()
    assert PA.get_meta(conn, PA.BLOCK) is None and len(calls) == 2 and PA.get_meta(conn, PA.SYNC_REQUEST) is None
