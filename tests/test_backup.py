import base64
import hashlib
import io
import json
import zipfile
from dataclasses import replace
from datetime import timedelta

import httpx
import pytest

from app import backup, db
from app.importer import run_import
from app.sync import run_sync, store_plays

from .conftest import TEST_URL, as_file, play, utc
from .fake_spotify import SETTINGS, FakeSpotify, api_items

NOW = utc("2026-03-08T02:20:00")
ON = replace(SETTINGS, backup_bucket="my-backups")


class FakeStorage:
    """Cloud Storage and the alert service."""
    def __init__(self, status=200, damage=False):
        self.files, self.pings, self.status, self.damage = {}, [], status, damage
        self.http = httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        if request.url.host == "alerts.example":
            self.pings.append((request.url.path, request.content.decode()))
            return httpx.Response(200)
        assert request.url.path == "/upload/storage/v1/b/my-backups/o"
        assert request.headers["Authorization"] == "Bearer storage-token"
        assert request.url.params["ifGenerationMatch"] == "0"
        if self.status != 200:
            return httpx.Response(self.status)
        data = b"x" if self.damage else request.content
        self.files[request.url.params["name"]] = data
        return httpx.Response(200, json={"md5Hash": base64.b64encode(hashlib.md5(data).digest()).decode()})


def save(conn, storage, settings=ON, now=NOW):
    return backup.run_backup(conn, settings, lambda: "storage-token", storage.http, now)


def fill(conn):
    run_import(conn, [as_file([
        play("2024-01-01T10:00:00Z", title='שיר, "מיוחד"\nשורה', artist="אמן", album="NULL"),
        play("2024-01-01T10:05:00Z", 12_000, title="\\N", artist="Artist, A")])])
    run = conn.execute("INSERT INTO sync_runs (trigger, status) VALUES ('manual', 'ok') "
                       "RETURNING sync_run_id").fetchone()["sync_run_id"]
    store_plays(conn, api_items(utc("2026-03-01T10:00:00"), 3), run)


def contents(conn):
    return {t: sorted(map(repr, conn.execute(f"SELECT * FROM {t}").fetchall())) for t in backup.TABLES}


def wipe(conn):
    conn.execute(f"TRUNCATE {', '.join(backup.TABLES)} RESTART IDENTITY CASCADE")


def test_every_table_is_saved_or_left_out_on_purpose(conn):
    tables = {r["tablename"] for r in conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    assert tables == {*backup.TABLES, *backup.NOT_SAVED}


def test_backup_and_restore_bring_everything_back(conn):
    fill(conn)
    conn.execute("INSERT INTO spotify_auth VALUES (true, 'owner', 'cipher', now(), now())")
    before, storage = contents(conn), FakeStorage()
    assert save(conn, storage) == backup.BackupResult(True, 5)
    data = storage.files["tally-20260308T022000Z.zip"]
    files = zipfile.ZipFile(io.BytesIO(data))
    assert set(files.namelist()) == {*(f"{t}.csv" for t in backup.TABLES), "manifest.json"}
    assert storage.pings == []

    wipe(conn)
    conn.execute("INSERT INTO sync_runs (trigger, status) VALUES ('schedule', 'failed')")
    assert backup.restore(conn, io.BytesIO(data))["plays"] == 5
    assert contents(conn) == before

    # The app goes on from there: known plays are recognised and new rows get free numbers.
    new, _ = store_plays(conn, api_items(utc("2026-03-01T10:00:00"), 4))
    assert new == 1
    run_import(conn, [as_file([play("2025-01-01T10:00:00Z", title="New", artist="New", album="New")])])


def test_restore_refuses_a_database_with_data_and_wrong_files(conn):
    fill(conn)
    storage = FakeStorage()
    save(conn, storage)
    data, before = next(iter(storage.files.values())), contents(conn)
    with pytest.raises(backup.BackupError, match="already has listening data"):
        backup.restore(conn, io.BytesIO(data))
    assert contents(conn) == before
    with pytest.raises(backup.BackupError, match="not a Tally backup"):
        backup.restore(conn, io.BytesIO(b"nothing"))

    def edited(change):
        source, target = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
        with zipfile.ZipFile(target, "w") as out:
            for name in source.namelist():
                text = source.read(name)
                if name == "manifest.json":
                    text = json.dumps(change(json.loads(text)))
                out.writestr(name, text)
        return target
    wipe(conn)
    with pytest.raises(backup.BackupError, match="newer version"):
        backup.restore(conn, edited(lambda m: {**m, "migrations": ["999_future.sql"]}))
    with pytest.raises(backup.BackupError, match="does not match"):
        backup.restore(conn, edited(lambda m: {**m, "rows": {**m["rows"], "plays": 6}}))
    assert not any(contents(conn).values())  # a failed restore leaves nothing behind


@pytest.mark.parametrize("storage, text", [(FakeStorage(403), "HTTP 403"), (FakeStorage(damage=True), "differs")])
def test_failure_is_recorded_shown_and_mailed(conn, storage, text):
    assert text in save(conn, storage).error
    assert [path for path, _ in storage.pings] == ["/ping-key/fail"]
    assert text in backup.status(conn, ON, NOW)["problem"]
    assert save(conn, FakeStorage()).ok
    assert backup.status(conn, ON, NOW)["problem"] is None


def test_token_failure_does_not_leak(conn):
    def broken():
        raise RuntimeError("secret detail")
    result = backup.run_backup(conn, ON, broken, FakeStorage().http, NOW)
    assert "RuntimeError" in result.error and "secret" not in result.error


def test_a_missing_weekly_run_is_mailed_once_by_the_hourly_sync(conn):
    from app.account import save_login
    fake = FakeSpotify()
    save_login(conn, ON, "owner", "refresh-1", NOW)
    save(conn, FakeStorage())
    sync = lambda days, settings=ON: run_sync(conn, settings, fake.client, "schedule", fake.http, NOW + timedelta(days=days))
    sync(7.9)
    sync(8.1, SETTINGS)  # nothing to miss when backups are not set up
    assert [path for path, _ in fake.pings] == ["/ping-key"] * 2
    sync(8.1)
    sync(8.2)
    assert [path for path, _ in fake.pings[2:]] == ["/ping-key/fail", "/ping-key"]
    assert "tally-backup" in backup.status(conn, ON, NOW + timedelta(days=8.2))["problem"]


def test_a_running_write_does_not_split_the_backup(conn):
    """Every table is read as of the same moment."""
    fill(conn)
    target = io.BytesIO()
    original = backup._count

    def count_and_disturb(c, table):
        if table == "artists":
            with db.connect(TEST_URL) as other:
                store_plays(other, api_items(utc("2026-03-02T10:00:00"), 5, prefix="Later"))
        return original(c, table)
    backup._count = count_and_disturb
    try:
        rows = backup.write_backup(conn, target, NOW)
    finally:
        backup._count = original
    assert rows["plays"] == 5
