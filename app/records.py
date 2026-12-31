"""Listening streaks, records and milestones, over the whole history. Days are Israeli days.

A streak is a run of days with at least one stream. One missed day ends it, but today does not
count as missed before it is over.
"""
from datetime import date, datetime, timedelta

import psycopg

from . import stats
from .config import LOCAL_TZ, LOCAL_TZ_NAME

LEVELS = {"track": (100, 75, 50, 25, 10), "artist": (1000, 500, 250, 100, 50)}
CARD_FROM = {"track": 25, "artist": 100}  # smaller milestones are never news on Home
CARD_DAYS = 14        # after this, an unopened milestone is no longer news
ACTIVE_DAYS = 28      # "coming up" is about what is played now
QUICK = 10            # streams that "fastest to" counts
STRIP_DAYS = 28
MAX_LISTED = 100      # per milestone; years of history can have thousands of tracks at 10

# One row per stream, with the local day.
_STREAMS = """
    SELECT p.play_id, p.played_at, (p.played_at AT TIME ZONE %(tz)s)::date AS day, u.track_id, t.artist_id
    FROM plays p JOIN track_uris u USING (track_uri) JOIN tracks t USING (track_id) WHERE p.is_stream"""


def local_today(now: datetime) -> date:
    return now.astimezone(LOCAL_TZ).date()


def _named(conn, kind: str, rows: list[dict]) -> list[dict]:
    """Adds names and pictures. The same track or artist may be in several rows."""
    known = {r["id"]: r for r in stats.details(conn, kind, {r["id"] for r in rows})}
    return [{**known[r["id"]], **r} for r in rows]


# --- streaks of days with music -------------------------------------------------------------

def runs(days: list[date]) -> list[dict]:
    """Groups sorted days into runs without a gap."""
    found = []
    for day in days:
        if found and day - found[-1]["to"] == timedelta(days=1):
            found[-1]["to"] = day
        else:
            found.append({"from": day, "to": day})
    return [{**r, "days": (r["to"] - r["from"]).days + 1} for r in found]


def by_day(conn: psycopg.Connection, now: datetime) -> dict | None:
    """The current and longest streak, the busiest day and the last four weeks."""
    rows = conn.execute(
        "SELECT (played_at AT TIME ZONE %(tz)s)::date AS day, count(*) FILTER (WHERE is_stream) AS streams, "
        "sum(ms_played) / 60000.0 AS minutes FROM plays GROUP BY 1 HAVING bool_or(is_stream) ORDER BY 1",
        {"tz": LOCAL_TZ_NAME}).fetchall()
    if not rows:
        return None
    today, found = local_today(now), runs([r["day"] for r in rows])
    current = found[-1] if found[-1]["to"] >= today - timedelta(days=1) else None
    streams = {r["day"]: r["streams"] for r in rows}
    strip = [today - timedelta(days=n) for n in reversed(range(STRIP_DAYS))]
    return {
        "since": rows[0]["day"], "current": current,
        # max() keeps the first of equals: a record stands until it is beaten.
        "longest": max(found, key=lambda r: r["days"]), "busiest": max(rows, key=lambda r: r["streams"]),
        "strip": [{"day": day, "streams": streams.get(day, 0),
                   "state": "run" if current and current["from"] <= day <= current["to"]
                   else "played" if day in streams
                   else "none" if day == today or day < rows[0]["day"] else "miss"} for day in strip]}


# --- records of one track or artist ---------------------------------------------------------

def _longest(conn, kind: str) -> dict | None:
    row = conn.execute(
        f"""
        WITH d AS (SELECT DISTINCT {kind}_id AS id, day FROM ({_STREAMS}) s),
        g AS (SELECT id, day, day - (row_number() OVER (PARTITION BY id ORDER BY day))::int AS run FROM d)
        SELECT id, min(day) AS "from", max(day) AS "to", count(*) AS days FROM g GROUP BY id, run
        HAVING count(*) > 1 ORDER BY days DESC, "from", id LIMIT 1
        """, {"tz": LOCAL_TZ_NAME}).fetchone()
    return _named(conn, kind, [row])[0] if row else None


def _most_in_a_day(conn) -> dict | None:
    row = conn.execute(
        f"SELECT track_id AS id, day, count(*) AS streams FROM ({_STREAMS}) s GROUP BY 1, 2 "
        "HAVING count(*) > 1 ORDER BY streams DESC, day, id LIMIT 1", {"tz": LOCAL_TZ_NAME}).fetchone()
    return _named(conn, "track", [row])[0] if row else None


def _fastest(conn) -> dict | None:
    """The track that needed the least time from its first stream to its tenth."""
    row = conn.execute(
        f"""
        WITH n AS (SELECT track_id AS id, day, played_at,
                          row_number() OVER (PARTITION BY track_id ORDER BY played_at, play_id) AS nth
                   FROM ({_STREAMS}) s),
        t AS (SELECT id, min(day) AS "from", max(day) AS "to", max(played_at) - min(played_at) AS took
              FROM n WHERE nth IN (1, %(quick)s) GROUP BY id HAVING count(*) = 2)
        SELECT id, "from", "to", "to" - "from" + 1 AS days FROM t ORDER BY days, took, "to", id LIMIT 1
        """, {"tz": LOCAL_TZ_NAME, "quick": QUICK}).fetchone()
    return _named(conn, "track", [row])[0] if row else None


# --- milestones -----------------------------------------------------------------------------

def _reached(conn, kind: str) -> list[dict]:
    """Milestones with the play that reached each, newest first, and how many there are."""
    return _named(conn, kind, conn.execute(
        f"""
        SELECT * FROM (SELECT id, nth AS level, day, play_id, played_at, count(*) OVER (PARTITION BY nth) AS total,
                              row_number() OVER (PARTITION BY nth ORDER BY played_at DESC, play_id DESC) AS place
        FROM (
            SELECT {kind}_id AS id, day, play_id, played_at,
                   row_number() OVER (PARTITION BY {kind}_id ORDER BY played_at, play_id) AS nth
            FROM ({_STREAMS}) s) n
        WHERE nth = ANY(%(levels)s)) r WHERE place <= %(limit)s ORDER BY place
        """, {"tz": LOCAL_TZ_NAME, "levels": list(LEVELS[kind]), "limit": MAX_LISTED}).fetchall())


def _coming_up(conn, kind: str, now: datetime) -> list[dict]:
    """The three that are nearest to their next milestone, if at least half way there."""
    rows = conn.execute(
        f"SELECT {kind}_id AS id, count(*) AS streams FROM ({_STREAMS}) s GROUP BY 1 "
        "HAVING max(played_at) >= %(active)s",
        {"tz": LOCAL_TZ_NAME, "active": now - timedelta(days=ACTIVE_DAYS)}).fetchall()
    near = []
    for row in rows:
        level = min((n for n in LEVELS[kind] if n > row["streams"]), default=None)
        if level and level >= CARD_FROM[kind] and row["streams"] * 2 >= level:
            near.append({**row, "level": level, "left": level - row["streams"],
                         "share": 100 * row["streams"] / level})
    near.sort(key=lambda r: (-r["share"], r["id"]))
    return _named(conn, kind, near[:3])


def milestones(conn: psycopg.Connection, kind: str, now: datetime) -> dict:
    reached = _reached(conn, kind)
    return {"near": _coming_up(conn, kind, now),
            "levels": [{"level": n, "reached": [r for r in reached if r["level"] == n]} for n in LEVELS[kind]]}


def bests(conn: psycopg.Connection) -> dict:
    return {"artist_streak": _longest(conn, "artist"), "track_streak": _longest(conn, "track"),
            "repeat": _most_in_a_day(conn), "fastest": _fastest(conn)}


def news(conn: psycopg.Connection, now: datetime) -> dict | None:
    """The latest milestone worth a card on Home, unless it was opened or is old.

    Counts back from the totals, so that only the last two weeks of plays are looked at one by one.
    """
    found = []
    for kind in ("artist", "track"):
        found += [{**r, "kind": kind} for r in conn.execute(
            f"""
            WITH recent AS (
                SELECT {kind}_id AS id, play_id, played_at,
                       row_number() OVER (PARTITION BY {kind}_id ORDER BY played_at DESC, play_id DESC) - 1 AS later
                FROM ({_STREAMS} AND p.played_at >= %(after)s) s),
            totals AS (
                SELECT {kind}_id AS id, sum(n) AS streams
                FROM (SELECT track_uri, count(*) AS n FROM plays WHERE is_stream GROUP BY 1) p
                JOIN track_uris USING (track_uri) JOIN tracks USING (track_id) GROUP BY 1)
            SELECT id, play_id, played_at, (streams - later)::int AS level
            FROM recent JOIN totals USING (id)
            WHERE streams - later = ANY(%(levels)s)
              AND play_id > (SELECT coalesce(max(through_play_id), 0) FROM milestone_views)
            """, {"tz": LOCAL_TZ_NAME, "after": now - timedelta(days=CARD_DAYS),
                  "levels": [n for n in LEVELS[kind] if n >= CARD_FROM[kind]]})]
    if not found:
        return None
    latest = max(found, key=lambda r: (r["played_at"], r["play_id"], r["kind"] == "track"))
    return _named(conn, latest["kind"], [latest])[0]


def mark_opened(conn: psycopg.Connection, play_id: int) -> None:
    """Opening one card also settles everything from the same sync and before it."""
    conn.execute(
        """
        INSERT INTO milestone_views (through_play_id)
        SELECT max(p.play_id) FROM plays o JOIN plays p
          ON p.play_id = o.play_id OR p.play_id < o.play_id OR p.sync_run_id = o.sync_run_id
        WHERE o.play_id = %s HAVING max(p.play_id) IS NOT NULL
        ON CONFLICT DO NOTHING
        """, (play_id,))


def settle(conn: psycopg.Connection) -> None:
    """After an import or a restore, milestones of the past are not news."""
    conn.execute("INSERT INTO milestone_views (through_play_id) SELECT max(play_id) FROM plays "
                 "HAVING max(play_id) IS NOT NULL ON CONFLICT DO NOTHING")


# --- one day --------------------------------------------------------------------------------

def day_page(conn: psycopg.Connection, day: date) -> dict | None:
    period = stats.make_period("custom", day.isoformat(), day.isoformat())
    rows = stats.top(conn, "track", "streams", period, limit=2000)
    if not rows:
        return None
    return {"rows": rows, "totals": stats.totals(conn, period), "artists": len({r["artist_id"] for r in rows})}
