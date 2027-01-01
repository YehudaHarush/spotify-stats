"""Weekly copy of the listening data in a private Google Cloud Storage bucket, and its restore.

A backup is a ZIP with one CSV file per table and a manifest with the row counts. The saved
Spotify login is left out: after a restore you connect Spotify again.
"""
import base64
import hashlib
import json
import logging
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import BinaryIO, Callable

import httpx
import psycopg
from psycopg import sql

from . import alerts, records
from .config import Settings

log = logging.getLogger(__name__)

# Parents before children, so that a restore meets the foreign keys.
TABLES = ("artists", "artist_aliases", "albums", "tracks", "track_uris", "imports", "import_ranges", "sync_runs", "plays")
NOT_SAVED = ("spotify_auth", "backup_runs", "recap_views", "milestone_views", "schema_migrations")
ADDED_LATER = {"artist_aliases"}  # older backups do not have these
FORMAT = 1
OVERDUE = timedelta(days=8)
UPLOAD_URL = "https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o"


class BackupError(Exception):
    """A problem whose text is safe to show."""


@dataclass(frozen=True)
class BackupResult:
    ok: bool
    plays: int = 0
    error: str | None = None


def google_access_token() -> str:
    """A short-lived token of the service account that Cloud Run runs the app as."""
    import google.auth
    from google.auth.transport import requests as google_requests
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/devstorage.read_write"])
    credentials.refresh(google_requests.Request())
    return credentials.token


# --- writing and reading the file ---------------------------------------------------------

def _count(conn: psycopg.Connection, table: str) -> int:
    return conn.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(table))).fetchone()["n"]


def write_backup(conn: psycopg.Connection, target: BinaryIO, now: datetime) -> dict:
    """Write all tables as they were at one moment. Returns the row count of each."""
    with (conn.transaction(), conn.cursor() as cursor,
          zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive):
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        cursor.execute("SET LOCAL timezone = 'UTC'")
        rows = {}
        for table in TABLES:
            with archive.open(f"{table}.csv", "w") as file:
                with cursor.copy(sql.SQL("COPY {} TO STDOUT (FORMAT csv, HEADER)").format(
                        sql.Identifier(table))) as copy:
                    for data in copy:
                        file.write(data)
            rows[table] = _count(conn, table)
            if cursor.rowcount != rows[table]:
                raise BackupError(f"The copy of {table} is incomplete.")
        migrations = [r["name"] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY name")]
        archive.writestr("manifest.json", json.dumps(
            {"format": FORMAT, "created_at": now.isoformat(), "migrations": migrations, "rows": rows}, indent=2))
    return rows


def restore(conn: psycopg.Connection, source: BinaryIO) -> dict:
    """Load a backup into a database without listening data. All or nothing."""
    try:
        archive = zipfile.ZipFile(source)
        manifest = json.loads(archive.read("manifest.json"))
        if manifest["format"] != FORMAT or not set(TABLES) - ADDED_LATER <= set(manifest["rows"]) <= set(TABLES):
            raise KeyError
    except (zipfile.BadZipFile, KeyError, TypeError, ValueError):
        raise BackupError("This file is not a Tally backup.") from None
    known = {r["name"] for r in conn.execute("SELECT name FROM schema_migrations")}
    if not set(manifest["migrations"]) <= known:
        raise BackupError("This backup was made by a newer version of Tally. Update the code first.")

    with archive, conn.transaction(), conn.cursor() as cursor:
        cursor.execute(sql.SQL("LOCK TABLE {}").format(sql.SQL(", ").join(map(sql.Identifier, TABLES))))
        if any(_count(conn, table) for table in TABLES if table != "sync_runs"):
            raise BackupError("This database already has listening data. Restore into a new, empty one.")
        # An app that is already running on the new database may have recorded failed syncs.
        cursor.execute("DELETE FROM sync_runs")
        for table in (t for t in TABLES if t in manifest["rows"]):
            with archive.open(f"{table}.csv") as file:
                header = file.readline()
                columns = header.decode().strip().split(",")  # our own column names need no quoting
                with cursor.copy(sql.SQL("COPY {} ({}) FROM STDIN (FORMAT csv)").format(
                        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)))) as copy:
                    while data := file.read(1 << 16):
                        copy.write(data)
            if _count(conn, table) != manifest["rows"][table]:
                raise BackupError(f"The number of rows in {table} does not match the backup.")
        # New rows must continue after the restored numbers.
        for identity in cursor.execute(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND is_identity = 'YES' AND table_name = ANY(%s)",
                (list(TABLES),)).fetchall():
            cursor.execute(sql.SQL(
                "SELECT setval(pg_get_serial_sequence({name}, {column_name}), "
                "coalesce(max({column}), 0) + 1, false) FROM {table}").format(
                    name=identity["table_name"], column_name=identity["column_name"],
                    column=sql.Identifier(identity["column_name"]),
                    table=sql.Identifier(identity["table_name"])))
        records.settle(conn)
    return manifest["rows"]


# --- the weekly run -----------------------------------------------------------------------

def _upload(bucket: str, name: str, data: bytes, token: str, http: httpx.Client | None) -> None:
    try:
        response = (http or httpx).post(
            UPLOAD_URL.format(bucket=bucket),
            params={"uploadType": "media", "name": name, "ifGenerationMatch": "0"},
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/zip"},
            content=data, timeout=120)
    except httpx.HTTPError as error:
        raise BackupError(f"Cloud Storage could not be reached ({type(error).__name__}).") from None
    if response.status_code != 200:
        raise BackupError(f"Cloud Storage refused the backup (HTTP {response.status_code}).")
    if response.json().get("md5Hash") != base64.b64encode(hashlib.md5(data).digest()).decode():
        raise BackupError("The uploaded backup differs from the original.")


def run_backup(conn: psycopg.Connection, settings: Settings, get_token: Callable[[], str] = google_access_token,
               http: httpx.Client | None = None, now: datetime | None = None) -> BackupResult:
    """`conn` must be in autocommit mode, so that a failed run is still recorded."""
    now = now or datetime.now(timezone.utc)
    run_id = conn.execute("INSERT INTO backup_runs (started_at) VALUES (%s) RETURNING backup_run_id",
                          (now,)).fetchone()["backup_run_id"]
    name, size = f"tally-{now:%Y%m%dT%H%M%SZ}.zip", None
    try:
        if not settings.backup_bucket:
            raise BackupError("Backups are not set up. Run deploy/gcp.sh.")
        with tempfile.TemporaryFile() as file:
            rows = write_backup(conn, file, now)
            file.seek(0)
            data = file.read()
        _upload(settings.backup_bucket, name, data, get_token(), http)
        size = len(data)
        result = BackupResult(True, rows["plays"])
    except BackupError as error:
        result = BackupResult(False, error=str(error))
    except Exception as error:
        log.exception("Backup failed")
        result = BackupResult(False, error=f"Unexpected error ({type(error).__name__}). See the logs.")
    conn.execute(
        "UPDATE backup_runs SET finished_at = now(), status = %s, file_name = %s, file_bytes = %s, "
        "plays = %s, error = %s WHERE backup_run_id = %s",
        ("ok" if result.ok else "failed", name if result.ok else None, size,
         result.plays if result.ok else None, result.error, run_id))
    if not result.ok:  # success stays silent: the hourly sync owns the "all is well" ping
        alerts.ping(settings.healthcheck_url, f"The weekly backup failed. {result.error}", http)
    log.info("Backup %s: plays=%s bytes=%s", "ok" if result.ok else "failed", result.plays, size)
    return result


def missed_notice(conn: psycopg.Connection, settings: Settings, now: datetime) -> str | None:
    """An alert when the weekly job has stopped coming. Recording it as a failed run means it is
    sent once per missed week and not every hour."""
    if not settings.backup_bucket:
        return None
    latest = conn.execute("SELECT max(started_at) AS at FROM backup_runs").fetchone()["at"]
    if latest is None or latest > now - OVERDUE:
        return None
    error = "The weekly backup did not run. Check the job tally-backup in Cloud Scheduler."
    conn.execute("INSERT INTO backup_runs (started_at, finished_at, status, error) "
                 "VALUES (%s, %s, 'failed', %s)", (now, now, error))
    return error


def status(conn: psycopg.Connection, settings: Settings, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    last_ok = conn.execute("SELECT * FROM backup_runs WHERE status = 'ok' "
                           "ORDER BY backup_run_id DESC LIMIT 1").fetchone()
    latest = conn.execute("SELECT * FROM backup_runs WHERE status <> 'running' "
                          "ORDER BY backup_run_id DESC LIMIT 1").fetchone()
    problem = None
    if settings.backup_bucket:
        if latest and latest["status"] == "failed":
            problem = f"The last backup failed. {latest['error']}"
        elif last_ok and last_ok["started_at"] < now - OVERDUE:
            problem = "No backup has succeeded in the last 8 days."
    return {"enabled": bool(settings.backup_bucket), "last_ok": last_ok, "problem": problem}
