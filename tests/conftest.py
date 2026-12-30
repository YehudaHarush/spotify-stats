import json
import os
from datetime import datetime, timezone

import psycopg
import pytest

from app import db

TEST_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://app@127.0.0.1:5433/stats_test")


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def play(ts: str, ms: int = 180_000, title: str | None = "Song A", artist: str | None = "Artist A",
         album: str | None = "Album A", uri: str | None = None, **extra) -> dict:
    """One export row. The URI defaults to one derived from the title and album."""
    if uri is None and title:
        uri = "spotify:track:" + f"{title}{album}".replace(" ", "")
    return {"ts": ts, "ms_played": ms, "master_metadata_track_name": title,
            "master_metadata_album_artist_name": artist,
            "master_metadata_album_album_name": album, "spotify_track_uri": uri,
            "ip_addr": "203.0.113.7", "conn_country": "IL", "platform": "ios", **extra}


def as_file(rows: list, name: str = "Streaming_History_Audio_2024_0.json") -> tuple[str, bytes]:
    return name, json.dumps(rows, ensure_ascii=False).encode()


@pytest.fixture(scope="session")
def _schema():
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        name = conn.execute("SELECT current_database()").fetchone()[0]
        assert name.endswith("_test"), "refusing to wipe a database not named *_test"
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    with db.connect(TEST_URL) as conn:
        assert db.migrate(conn) and not db.migrate(conn)


@pytest.fixture
def conn(_schema):
    with db.connect(TEST_URL) as c:
        c.execute("TRUNCATE artists, albums, tracks, track_uris, imports, import_ranges, "
                  "sync_runs, plays, spotify_auth RESTART IDENTITY CASCADE")
        c.commit()
        c.autocommit = True
        yield c
