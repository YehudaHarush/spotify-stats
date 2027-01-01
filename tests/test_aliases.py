import io
import json
import zipfile

import pytest

from app import aliases, backup, stats
from app.importer import run_import
from app.sync import store_plays, store_track_details

from .conftest import as_file, play, utc
from .fake_spotify import api_item

URI = "spotify:track:shared"


def artists(conn):
    return {r["name"]: r["streams"] for r in stats.top(conn, "artist", "streams")}


def split_rows():
    """One artist as two: three streams in English, two in Hebrew, and one track under both."""
    return [
        play("2024-01-01T10:00:00Z", title="One", artist="Dana Levi", album="First", uri=URI),
        play("2024-01-01T11:00:00Z", title="One", artist="Dana Levi", album="First", uri=URI),
        play("2024-01-01T12:00:00Z", title="Two", artist="Dana Levi", album="First", uri="spotify:track:two"),
        play("2025-01-01T10:00:00Z", title="One", artist="דנה לוי", album="First", uri=URI),
        play("2025-01-01T11:00:00Z", title="Two", artist="דנה לוי", album="First", uri="spotify:track:two-b"),
        play("2025-01-01T12:00:00Z", title="שלוש", artist="דנה לוי", album="Second", uri="spotify:track:three"),
    ]


@pytest.mark.parametrize("one, other", [
    ("Dana Levi", "דנה לוי"), ("Aviv Katz", "אביב כץ"), ("Michael Cohen", "מיכאל כהן"), ("Yossi Shemesh", "יוסי שמש"),
    ("Gil Peretz", "Gil Perez"), ("Zoë Band", "ZOE BAND"), ("Tsvika Pik", "צביקה פיק"), ("Efrat Gosh", "אפרת גוש"),
])
def test_spellings_of_one_name(one, other):
    assert aliases.sound_alike(one, other)


@pytest.mark.parametrize("one, other", [
    ("Dana Levi", "Dana Levi & Ron Katz"), ("Dana Levi", "רון כץ"), ("Various Artists", "דנה לוי"), ("藤井", "宇多田"),
])
def test_different_names(one, other):
    assert not aliases.sound_alike(one, other)


def test_import_merges_an_artist_with_two_spellings(conn):
    result = run_import(conn, [as_file(split_rows())])
    assert (result.rows_inserted, result.artists_merged) == (6, 1)
    assert artists(conn) == {"Dana Levi": 6}
    # The same track and album under both spellings are one as well.
    assert {r["name"]: r["streams"] for r in stats.top(conn, "track", "streams")} == {"One": 3, "Two": 2, "שלוש": 1}
    assert {r["name"]: r["streams"] for r in stats.top(conn, "album", "streams")} == {"First": 5, "Second": 1}
    for query in ("dana", "דנה"):
        found = stats.search(conn, query)
        assert [len(found[kind]) for kind in ("artist", "track", "album")] == [1, 3, 2], query
    assert run_import(conn, [as_file(split_rows())]).artists_merged == 0


def test_importing_again_repairs_a_split_from_before(conn):
    """What a database looks like that imported the file before spellings were merged."""
    rows = split_rows()
    run_import(conn, [as_file(rows[:3] + rows[4:])])
    assert artists(conn) == {"Dana Levi": 3, "דנה לוי": 2}
    result = run_import(conn, [as_file(rows)])
    assert (result.rows_inserted, result.artists_merged) == (1, 1)
    assert artists(conn) == {"Dana Levi": 6}


def test_unrelated_artists_of_one_track_stay_apart(conn):
    run_import(conn, [as_file([play("2024-01-01T10:00:00Z", artist="Dana Levi", uri=URI),
                               play("2024-01-02T10:00:00Z", artist="Dana Levi & Ron Katz", uri=URI),
                               play("2024-01-03T10:00:00Z", title="B", artist="Dana Levi & Ron Katz")])])
    assert artists(conn) == {"Dana Levi": 2, "Dana Levi & Ron Katz": 1}


def test_same_sounding_artists_without_a_link_stay_apart(conn):
    run_import(conn, [as_file([play("2024-01-01T10:00:00Z", artist="Dana Levi"),
                               play("2024-01-02T10:00:00Z", title="B", artist="דנה לוי")])])
    assert len(artists(conn)) == 2


def test_synced_plays_follow_the_merge(conn):
    run_import(conn, [as_file(split_rows())])
    store_plays(conn, [api_item(utc("2026-01-01T10:00:00"), title="New", artist="דנה לוי", album="New")])
    assert artists(conn) == {"Dana Levi": 7}


def test_a_shared_spotify_id_links_two_artists(conn):
    run_import(conn, [as_file([play("2024-01-01T10:00:00Z", artist="Dana Levi"),
                               play("2024-01-02T10:00:00Z", title="B", artist="דנה לוי"),
                               play("2024-01-02T11:00:00Z", title="C", artist="Ron Katz")])])
    store_track_details(conn, [{"uri": f"spotify:track:{t}AlbumA", "album": {"artists": [{"id": "same"}]}}
                               for t in ("SongA", "B", "C")])
    assert aliases.merge_same_id(conn) == 1
    assert artists(conn) == {"Dana Levi": 2, "Ron Katz": 1}


def test_backup_from_before_aliases_can_be_restored(conn):
    run_import(conn, [as_file([play("2024-01-01T10:00:00Z")])])
    new, old = io.BytesIO(), io.BytesIO()
    backup.write_backup(conn, new, utc("2026-01-01T10:00:00"))
    with zipfile.ZipFile(new) as source, zipfile.ZipFile(old, "w") as target:
        for name in source.namelist():
            if name == "manifest.json":
                manifest = json.loads(source.read(name))
                del manifest["rows"]["artist_aliases"]
                target.writestr(name, json.dumps(manifest))
            elif name != "artist_aliases.csv":
                target.writestr(name, source.read(name))
    conn.execute(f"TRUNCATE {', '.join(backup.TABLES)} RESTART IDENTITY CASCADE")
    backup.restore(conn, old)
    assert artists(conn) == {"Artist A": 1}
