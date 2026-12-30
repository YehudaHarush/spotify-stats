import io
import json
import zipfile

import pytest

from app import stats
from app.importer import BadImport, run_import
from scripts.make_sample_data import make_history

from .conftest import as_file, play, utc


def count(conn, where="true"):
    return conn.execute(f"SELECT count(*) AS n FROM plays WHERE {where}").fetchone()["n"]


def test_basic_import_and_utc_storage(conn):
    result = run_import(conn, [as_file([play("2024-01-05T14:03:22Z", 200_000)])])
    assert (result.rows_read, result.rows_inserted, result.rows_duplicate) == (1, 1, 0)
    row = conn.execute("SELECT * FROM plays").fetchone()
    assert row["played_at"] == utc("2024-01-05T14:03:22")
    assert (row["ms_played"], row["source"], row["is_estimated"]) == (200_000, "export", False)


def test_same_file_twice_adds_nothing(conn):
    rows = [play(f"2024-01-05T14:{m:02d}:00Z") for m in range(10)]
    run_import(conn, [as_file(rows)])
    again = run_import(conn, [as_file(rows)])
    assert (again.rows_inserted, again.rows_duplicate) == (0, 10)
    assert count(conn) == 10


def test_overlapping_files_and_repeated_rows(conn):
    rows = [play(f"2024-01-05T14:{m:02d}:00Z") for m in range(10)]
    result = run_import(conn, [as_file(rows[:7] + rows[:1]), as_file(rows[4:], "b.json")])
    assert result.rows_inserted == 10 and count(conn) == 10


def test_different_tracks_at_the_same_second_are_kept(conn):
    ts = "2024-01-05T14:00:00Z"
    run_import(conn, [as_file([play(ts), play(ts, title="Song B"), play(ts, 0)])])
    assert count(conn) == 3


def test_podcasts_audiobooks_and_bad_rows_are_skipped(conn):
    result = run_import(conn, [as_file([
        play("2024-01-05T14:00:00Z"),
        play("2024-01-05T15:00:00Z", title=None, artist=None, album=None,
             episode_name="Ep", spotify_episode_uri="spotify:episode:1"),
        play("2024-01-05T16:00:00Z", title=None, artist=None, album=None,
             audiobook_title="Book", audiobook_uri="spotify:show:1"),
        play("2024-01-05T17:00:00Z", title=None, artist=None, album=None),
        play("not a date"), play("2024-01-05T18:00:00Z", ms=-5), "garbage",
    ])])
    assert result.rows_inserted == 1
    assert result.rows_skipped == {"podcast": 1, "audiobook": 1, "no track details": 1,
                                   "invalid row": 3}


def test_zip_with_folders_and_unrelated_json(conn):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("My Data/Streaming_History_Audio_2024_0.json",
                         json.dumps([play("2024-01-05T14:00:00Z")]))
        archive.writestr("My Data/Userdata.json", json.dumps({"email": "x"}))
        archive.writestr("__MACOSX/My Data/._Streaming_History_Audio_2024_0.json", b"\x00\x05")
        archive.writestr("My Data/ReadMe.pdf", b"%PDF")
    assert run_import(conn, [("my.zip", buffer.getvalue())]).rows_inserted == 1


def test_helpful_errors_and_nothing_written(conn):
    with pytest.raises(BadImport, match="Account data"):
        run_import(conn, [as_file([{"endTime": "2024-01-01 10:00", "artistName": "A",
                                    "trackName": "B", "msPlayed": 1}])])
    with pytest.raises(BadImport, match="not valid JSON"):
        run_import(conn, [("x.json", b"{oops")])
    with pytest.raises(BadImport, match="No extended"):
        run_import(conn, [as_file([])])
    assert conn.execute("SELECT count(*) AS n FROM imports").fetchone()["n"] == 0


def test_no_ip_or_other_private_fields_reach_the_database(conn):
    run_import(conn, [as_file([play("2024-01-05T14:00:00Z")])])
    tables = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()
    dump = ""
    for t in tables:
        dump += str(conn.execute(f'SELECT * FROM "{t["tablename"]}"').fetchall())
    assert "Song A" in dump and "203.0.113" not in dump and "ios" not in dump


def test_same_song_on_single_and_album_is_one_track(conn):
    run_import(conn, [as_file([
        play("2024-01-05T14:00:00Z", album="Single"),
        play("2024-01-05T15:00:00Z", album="LP", title="SONG  a"),
        play("2024-01-05T16:00:00Z", album="LP", artist="Someone Else"),
    ])])
    assert conn.execute("SELECT count(*) AS n FROM tracks").fetchone()["n"] == 2
    assert conn.execute("SELECT count(*) AS n FROM albums").fetchone()["n"] == 3
    assert stats.top(conn, "track", "streams")[0]["streams"] == 2


def test_known_uri_keeps_its_track_after_a_rename(conn):
    uri = "spotify:track:1"
    run_import(conn, [as_file([play("2024-01-05T14:00:00Z", title="Old", uri=uri)])])
    run_import(conn, [as_file([play("2024-02-05T14:00:00Z", title="New", artist="New", uri=uri)])])
    (row,) = stats.top(conn, "track", "streams")
    assert (row["name"], row["streams"]) == ("Old", 2)
    assert conn.execute("SELECT count(*) AS n FROM artists").fetchone()["n"] == 1


def test_large_generated_history_matches_an_independent_count(conn):
    history = make_history(utc("2023-01-01T00:00:00"), utc("2024-06-01T00:00:00"))
    run_import(conn, [as_file(history)])
    music = {(r["ts"], r["spotify_track_uri"], r["ms_played"])
             for r in history if r["spotify_track_uri"]}
    totals = stats.totals(conn)
    assert totals["plays"] == len(music) > 3000
    assert totals["streams"] == sum(ms >= 30_000 for _, _, ms in music)
    assert totals["ms"] == sum(ms for _, _, ms in music)
