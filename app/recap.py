"""Monthly recaps: the grid of months and the numbers behind one month's story.

A recap opens when its month is over, in Israel time. Ranking is always by streams.
"""
import calendar
from datetime import date, datetime, timedelta

import psycopg

from . import stats
from .config import LOCAL_TZ, LOCAL_TZ_NAME

SPARSE = 30  # a month with fewer streams gets one summary screen instead of a story


def month_of(moment: datetime) -> date:
    return moment.astimezone(LOCAL_TZ).date().replace(day=1)


def add_months(month: date, count: int) -> date:
    index = month.year * 12 + month.month - 1 + count
    return date(index // 12, index % 12 + 1, 1)


def parse_month(text: str) -> date | None:
    """The first day of a month written as 2026-11."""
    try:
        return date.fromisoformat(f"{text}-01") if len(text) == 7 else None
    except ValueError:
        return None


def period_of(month: date) -> stats.Period:
    last = add_months(month, 1) - timedelta(days=1)
    return stats.make_period("custom", month.isoformat(), last.isoformat())


def months(conn: psycopg.Connection, now: datetime) -> dict:
    """Streams and the most streamed album of every month, and which recap is new."""
    rows = conn.execute(
        """
        WITH uris AS (
            SELECT date_trunc('month', played_at AT TIME ZONE %(tz)s)::date AS month, track_uri,
                   count(*) FILTER (WHERE is_stream) AS streams, sum(ms_played) AS ms
            FROM plays GROUP BY 1, 2),
        by_album AS (
            SELECT month, album_id, sum(streams)::bigint AS streams, sum(ms) AS ms
            FROM uris JOIN track_uris USING (track_uri) GROUP BY 1, 2),
        best AS (
            SELECT DISTINCT ON (month) month, album_id, sum(streams) OVER (PARTITION BY month)::bigint AS streams
            FROM by_album ORDER BY month, by_album.streams DESC, ms DESC, album_id)
        SELECT month, streams, al.name AS album, coalesce(al.cover_large_url, al.cover_url) AS image_url
        FROM best JOIN albums al USING (album_id) ORDER BY month
        """, {"tz": LOCAL_TZ_NAME}).fetchall()
    current = month_of(now)
    finished = [r for r in rows if r["month"] < current and r["streams"]]
    latest = finished[-1] if finished else None
    is_new = bool(latest) and latest["month"] == add_months(current, -1) and not conn.execute(
        "SELECT EXISTS (SELECT 1 FROM recap_views WHERE month = %s) AS x", (latest["month"],)).fetchone()["x"]
    return {"by_month": {r["month"]: r for r in rows}, "current": current, "ready": add_months(current, 1),
            "latest": latest, "is_new": is_new, "first_year": rows[0]["month"].year if rows else current.year}


def year_grid(seen: dict, year: int | None) -> dict:
    """The twelve tiles of one year. Without a year: the one that has the latest recap."""
    years = seen["first_year"], seen["current"].year
    if year is None:
        year = seen["latest"]["month"].year if seen["latest"] else years[1]
    year = min(max(year, years[0]), years[1])
    tiles = []
    for number in range(1, 13):
        month = date(year, number, 1)
        found = seen["by_month"].get(month)
        state = ("ahead" if month > seen["current"] else "locked" if month == seen["current"]
                 else "open" if found and found["streams"] else "empty")
        tiles.append({"month": month, "state": state, "found": found,
                      "is_new": seen["is_new"] and month == seen["latest"]["month"]})
    return {"year": year, "tiles": tiles, "ready": seen["ready"],
            "older": year - 1 if year > years[0] else None, "newer": year + 1 if year < years[1] else None}


def mark_opened(conn: psycopg.Connection, month: date) -> None:
    conn.execute("INSERT INTO recap_views (month) VALUES (%s) ON CONFLICT DO NOTHING", (month,))


def _by_day(conn, period: stats.Period, length: int) -> list[int]:
    rows = conn.execute(
        """
        SELECT extract(day FROM played_at AT TIME ZONE %(tz)s)::int AS day, count(*) AS streams
        FROM plays WHERE is_stream AND played_at >= %(start)s AND played_at < %(end)s GROUP BY 1
        """, {"tz": LOCAL_TZ_NAME, "start": period.start, "end": period.end}).fetchall()
    streams = {r["day"]: r["streams"] for r in rows}
    return [streams.get(day, 0) for day in range(1, length + 1)]


def _new_artists(conn, period: stats.Period) -> list[dict]:
    """Artists whose first stream ever is in the period, most streamed first."""
    return conn.execute(
        """
        WITH inside AS (
            SELECT artist_id, count(*) AS streams, sum(ms_played) AS ms FROM v_plays
            WHERE is_stream AND played_at >= %(start)s AND played_at < %(end)s GROUP BY 1)
        SELECT a.artist_id AS id, a.name, i.streams, a.image_url, a.image_large_url
        FROM inside i JOIN artists a USING (artist_id)
        WHERE NOT EXISTS (SELECT 1 FROM v_plays e WHERE e.artist_id = i.artist_id
                          AND e.is_stream AND e.played_at < %(start)s)
        ORDER BY i.streams DESC, i.ms DESC, a.artist_id
        """, {"start": period.start, "end": period.end}).fetchall()


def _item(row: dict) -> dict:
    return {"name": row["name"], "artist": row.get("artist"), "streams": row["streams"],
            "img": row["image_url"], "big": row["image_large_url"] or row["image_url"]}


def story(conn: psycopg.Connection, month: date) -> dict | None:
    """Everything the story of one month shows, or None for a month without streams."""
    period = period_of(month)
    seen = stats.overview(conn, "streams", period)
    totals, tops = seen["totals"], seen["tops"]
    if not totals["streams"]:
        return None
    before = add_months(month, -1)
    previous = period_of(before)
    history = conn.execute(
        "SELECT min(played_at) AS first, min(played_at) FILTER (WHERE source = 'export') AS first_export "
        "FROM plays").fetchone()
    data = {
        "name": f"{month:%B}", "year": month.year, "streams": totals["streams"], "minutes": totals["minutes"],
        "trackCount": totals["tracks"], "artistCount": totals["artists"],
        "sparse": totals["streams"] < SPARSE,
        "firstWeekday": (month.weekday() + 1) % 7,  # weeks start on Sunday
        "days": _by_day(conn, period, calendar.monthrange(month.year, month.month)[1]),
        "hours": [r["streams"] for r in stats.by_hour(conn, period)],
        "tracks": [_item(r) for r in tops["track"]], "artists": [_item(r) for r in tops["artist"]],
        "albums": [_item(r) for r in tops["album"]],
        "since": None, "fresh": [], "freshCount": 0, "prev": None,
    }
    data["albums"][0]["art"] = f"/art/album/{tops['album'][0]['id']}" if tops["album"][0]["image_large_url"] else None
    # The app started counting during this month, so the numbers do not cover all of it.
    if history["first"] >= period.start and not history["first_export"]:
        first = history["first"].astimezone(LOCAL_TZ)
        data["since"] = f"{first.day} {first:%B}"
    # Without imported history, nearly every artist would look new.
    if history["first_export"] and history["first_export"] < period.start:
        fresh = _new_artists(conn, period)
        data |= {"fresh": [_item(r) for r in fresh[:4]], "freshCount": len(fresh)}
    # Only a month that was counted from its first day is a fair comparison.
    if history["first_export"] and history["first_export"] < period.start or history["first"] < previous.start:
        old = stats.totals(conn, previous)
        if old["streams"]:
            data["prev"] = {"name": f"{before:%B}", "streams": old["streams"], "minutes": old["minutes"],
                            "artistCount": old["artists"]}
    return data
