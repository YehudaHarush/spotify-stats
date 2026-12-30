from datetime import date, datetime, timedelta, timezone

import pytest

from app import stats
from app.importer import run_import

from .conftest import as_file, play, utc


def load(conn, *rows):
    run_import(conn, [as_file(list(rows))])


def test_stream_needs_30_seconds_but_minutes_use_every_play(conn):
    load(conn, play("2024-01-05T14:00:00Z", 30_000), play("2024-01-05T14:01:00Z", 29_999),
         play("2024-01-05T14:02:00Z", 0), play("2024-01-05T14:09:00Z", 240_001))
    t = stats.totals(conn)
    assert (t["streams"], t["plays"], t["ms"]) == (2, 4, 300_000)
    assert (t["minutes"], t["hours"], t["days"]) == (5, 5 / 60, 5 / 1440)


def test_first_and_last_play_and_entity_totals(conn):
    load(conn, play("2024-01-05T14:00:00Z"), play("2024-03-05T14:00:00Z", 1000),
         play("2024-04-05T14:00:00Z", title="Song B", artist="Artist B", album="B"))
    (artist,) = [a for a in stats.top(conn, "artist", "streams") if a["name"] == "Artist A"]
    t = stats.totals(conn, stats.ALL_TIME, "artist", artist["id"])
    assert t["first_play"] == utc("2024-01-05T14:00:00")
    assert t["last_play"] == utc("2024-03-05T14:00:00")
    assert t["streams"] == 1


def test_ranking_by_streams_and_by_minutes_can_differ(conn):
    load(conn, play("2024-01-05T14:00:00Z", 40_000), play("2024-01-05T14:05:00Z", 40_000),
         play("2024-01-05T14:20:00Z", 600_000, title="Long"),
         play("2024-01-05T14:30:00Z", 5_000, title="Skipped"))
    assert [r["name"] for r in stats.top(conn, "track", "streams")] == ["Song A", "Long"]
    assert [r["name"] for r in stats.top(conn, "track", "minutes")] == ["Long", "Song A", "Skipped"]
    assert stats.top(conn, "track", "streams", offset=1)[0]["rank"] == 2


def test_top_within_an_artist(conn):
    load(conn, play("2024-01-05T14:00:00Z"), play("2024-01-05T14:05:00Z", title="Song B", artist="Artist B"))
    artist_id = stats.search(conn, "artist b")["artist"][0]["id"]
    (row,) = stats.top(conn, "track", "streams", within=("artist", artist_id))
    assert row["artist"] == "Artist B"


# --- time zones -------------------------------------------------------------------------

def test_hours_are_israeli_in_winter_and_summer(conn):
    load(conn, play("2024-01-15T22:30:00Z"),   # UTC+2 -> 00:30 the next day
         play("2024-07-15T22:30:00Z"))         # UTC+3 -> 01:30 the next day
    assert {h["hour"]: h["streams"] for h in stats.by_hour(conn) if h["streams"]} == {0: 1, 1: 1}
    assert len(stats.by_hour(conn)) == 24


def test_month_boundary_is_local_and_empty_months_are_listed(conn):
    load(conn, play("2024-01-31T21:59:00Z"), play("2024-01-31T22:00:00Z"),
         play("2024-04-10T10:00:00Z"))
    assert [(m["month"], m["streams"]) for m in stats.by_month(conn)] == [
        (date(2024, 1, 1), 1), (date(2024, 2, 1), 1), (date(2024, 3, 1), 0), (date(2024, 4, 1), 1)]


def test_custom_range_is_inclusive_local_days(conn):
    load(conn, play("2024-03-28T21:59:59Z"), play("2024-03-28T22:00:00Z", title="In 1"),
         play("2024-03-29T20:59:59Z", title="In 2"), play("2024-03-29T21:00:00Z", title="Out"))
    # 29 March 2024 is the day Israel moved to summer time, so it is 23 hours long.
    period = stats.make_period("custom", "2024-03-29", "2024-03-29")
    assert period.end - period.start == timedelta(hours=23)
    assert {r["name"] for r in stats.top(conn, "track", "streams", period)} == {"In 1", "In 2"}


def test_preset_ranges():
    now = datetime(2026, 8, 31, 12, tzinfo=timezone.utc)
    assert stats.make_period("4w", now=now).start == now - timedelta(days=28)
    # Six months before 31 August is 28 February; 15:00 local stays 15:00 across the clock change.
    assert stats.make_period("6m", now=now).start == datetime(2026, 2, 28, 13, tzinfo=timezone.utc)
    assert stats.make_period("1y", now=now).start == datetime(2025, 8, 31, 12, tzinfo=timezone.utc)
    assert stats.months_back(datetime(2026, 12, 15), 12) == datetime(2025, 12, 15)
    assert stats.months_back(datetime(2026, 6, 15), 6) == datetime(2025, 12, 15)


@pytest.mark.parametrize("args", [("custom", "", ""), ("custom", "2024-02-02", "2024-02-01"),
                                  ("custom", "x", "2024-02-01"), ("custom", "2024-01-01", "9999-12-31"),
                                  ("nope",)])
def test_bad_ranges(args):
    with pytest.raises(stats.BadPeriod):
        stats.make_period(*args)


# --- search -----------------------------------------------------------------------------

def test_search_hebrew_words_and_wildcards(conn):
    load(conn, play("2024-01-05T14:00:00Z", title="שיר לשלום", artist="להקה", album="אלבום 100%"),
         play("2024-01-05T15:00:00Z", title="Quiet Harbor", artist="Mira"))
    assert stats.search(conn, "לשלום")["track"][0]["name"] == "שיר לשלום"
    assert stats.search(conn, "mira HARBOR")["track"][0]["name"] == "Quiet Harbor"
    assert [a["name"] for a in stats.search(conn, "%")["album"]] == ["אלבום 100%"]
    assert stats.search(conn, "  ") == {"track": [], "artist": [], "album": []}


def test_empty_database(conn):
    assert stats.totals(conn)["streams"] == 0
    assert stats.by_month(conn) == [] and stats.top(conn, "album", "minutes") == []
    assert stats.entity(conn, "track", 999) is None


@pytest.mark.parametrize("metric", stats.METRICS)
def test_home_overview_equals_the_separate_queries(conn, metric):
    load(conn, *[play(f"2024-01-{d:02d}T14:{m:02d}:00Z", 20_000 + 7_000 * (d * m % 9), title=f"Song {d * m % 7}",
                      artist=f"Artist {m % 3}", album=f"Album {d % 2}") for d in range(1, 9) for m in range(1, 9)])
    period = stats.make_period("custom", "2024-01-02", "2024-01-07")
    seen = stats.overview(conn, metric, period)
    assert seen["totals"] == stats.totals(conn, period)
    for kind in stats.KINDS:
        rows = [{k: v for k, v in r.items() if k != "kind"} for r in seen["tops"][kind]]
        assert rows == stats.top(conn, kind, metric, period, 5)
