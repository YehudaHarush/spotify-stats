"""Read-only queries behind every page. Hours, days and months are in Asia/Jerusalem."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

import psycopg

from .catalog import name_key
from .config import LOCAL_TZ, LOCAL_TZ_NAME

KINDS = ("track", "artist", "album")
METRICS = ("streams", "minutes")
RANGES = {"4w": "4 weeks", "6m": "6 months", "1y": "Year", "all": "All time", "custom": "Custom"}

_DETAILS = {
    "track": "SELECT t.track_id AS id, t.title AS name, a.name AS artist, a.artist_id, "
             "pic.cover_url AS image_url, pic.cover_large_url AS image_large_url, pic.track_uri AS uri "
             "FROM tracks t JOIN artists a USING (artist_id) "
             # Several releases may exist: show the one that was played most.
             "LEFT JOIN LATERAL (SELECT al.cover_url, al.cover_large_url, u.track_uri FROM track_uris u "
             "  JOIN albums al USING (album_id) WHERE u.track_id = t.track_id "
             "  ORDER BY (SELECT count(*) FROM plays p WHERE p.track_uri = u.track_uri) DESC, "
             "  u.track_uri LIMIT 1) pic ON true WHERE t.track_id = ANY(%(ids)s)",
    "artist": "SELECT a.artist_id AS id, a.name, NULL AS artist, a.artist_id, a.image_url, a.image_large_url, "
              "'spotify:artist:' || a.spotify_id AS uri "
              "FROM artists a WHERE a.artist_id = ANY(%(ids)s)",
    "album": "SELECT al.album_id AS id, al.name, a.name AS artist, a.artist_id, "
             "al.cover_url AS image_url, al.cover_large_url AS image_large_url, "
             "'spotify:album:' || al.spotify_id AS uri "
             "FROM albums al JOIN artists a USING (artist_id) WHERE al.album_id = ANY(%(ids)s)",
}


class BadPeriod(ValueError):
    pass


@dataclass(frozen=True)
class Period:
    key: str
    start: datetime | None = None   # inclusive, UTC
    end: datetime | None = None     # exclusive, UTC
    date_from: date | None = None   # as typed by the user, for custom ranges
    date_to: date | None = None

    @property
    def label(self) -> str:
        if self.key == "custom":
            return f"{self.date_from:%d %b %Y} – {self.date_to:%d %b %Y}"
        return {"4w": "Last 4 weeks", "6m": "Last 6 months", "1y": "Last 12 months",
                "all": "All time"}[self.key]


ALL_TIME = Period("all")


def months_back(moment: datetime, months: int) -> datetime:
    index = moment.year * 12 + moment.month - 1 - months
    year, month = index // 12, index % 12 + 1
    next_month = date(year + month // 12, month % 12 + 1, 1)
    last_day = (next_month - timedelta(days=1)).day
    return moment.replace(year=year, month=month, day=min(moment.day, last_day))


def make_period(key: str, date_from: str = "", date_to: str = "",
                now: datetime | None = None) -> Period:
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(LOCAL_TZ)
    if key == "4w":
        return Period(key, now - timedelta(weeks=4))
    if key == "6m":
        return Period(key, months_back(local, 6).astimezone(timezone.utc))
    if key == "1y":
        return Period(key, months_back(local, 12).astimezone(timezone.utc))
    if key == "all":
        return ALL_TIME
    if key != "custom":
        raise BadPeriod("Unknown time range")
    try:
        first, last = date.fromisoformat(date_from), date.fromisoformat(date_to)
        after_last = last + timedelta(days=1)
    except (ValueError, OverflowError):
        raise BadPeriod("Pick a start date and an end date") from None
    if first > last:
        raise BadPeriod("The start date is after the end date")
    # Local midnights, so days are Israeli days also when the clock changes.
    return Period(
        key,
        datetime.combine(first, time.min, LOCAL_TZ).astimezone(timezone.utc),
        datetime.combine(after_last, time.min, LOCAL_TZ).astimezone(timezone.utc),
        first, last,
    )


def _where(period: Period, kind: str | None = None, entity_id: int | None = None):
    clauses, params = ["true"], {"tz": LOCAL_TZ_NAME}
    if period.start:
        clauses.append("played_at >= %(start)s")
        params["start"] = period.start
    if period.end:
        clauses.append("played_at < %(end)s")
        params["end"] = period.end
    if kind:
        if kind not in KINDS:
            raise ValueError(kind)
        clauses.append(f"{kind}_id = %(entity)s")
        params["entity"] = entity_id
    return " AND ".join(clauses), params


def _with_details(conn, kind: str, rows: list[dict]) -> list[dict]:
    details = {r["id"]: r for r in conn.execute(_DETAILS[kind], {"ids": [r["id"] for r in rows]})}
    return [{**r, **details[r["id"]]} for r in rows]


def totals(conn: psycopg.Connection, period: Period = ALL_TIME,
           kind: str | None = None, entity_id: int | None = None) -> dict:
    where, params = _where(period, kind, entity_id)
    row = conn.execute(
        f"""
        SELECT count(*) FILTER (WHERE is_stream) AS streams,
               count(*) AS plays,
               coalesce(sum(ms_played), 0)::bigint AS ms,
               count(*) FILTER (WHERE is_estimated) AS estimated_plays,
               min(played_at) AS first_play, max(played_at) AS last_play,
               count(DISTINCT track_id) AS tracks,
               count(DISTINCT album_id) AS albums,
               count(DISTINCT artist_id) AS artists
        FROM v_plays WHERE {where}
        """, params).fetchone()
    row["minutes"] = row["ms"] / 60_000
    row["hours"] = row["ms"] / 3_600_000
    row["days"] = row["ms"] / 86_400_000
    return row


def top(conn: psycopg.Connection, kind: str, metric: str, period: Period = ALL_TIME,
        limit: int = 50, offset: int = 0,
        within: tuple[str, int] | None = None) -> list[dict]:
    """Ranking of tracks, artists or albums. `within` limits it to one artist or album."""
    if kind not in KINDS or metric not in METRICS:
        raise ValueError((kind, metric))
    where, params = _where(period, *(within or (None, None)))
    order = "streams DESC, ms DESC" if metric == "streams" else "ms DESC, streams DESC"
    rows = conn.execute(
        f"""
        SELECT {kind}_id AS id, count(*) FILTER (WHERE is_stream) AS streams,
               sum(ms_played)::bigint AS ms
        FROM v_plays WHERE {where}
        GROUP BY {kind}_id
        HAVING {'count(*) FILTER (WHERE is_stream)' if metric == 'streams' else 'sum(ms_played)'} > 0
        ORDER BY {order}, id LIMIT %(limit)s OFFSET %(offset)s
        """, {**params, "limit": limit, "offset": offset}).fetchall()
    for rank, row in enumerate(rows, offset + 1):
        row["rank"] = rank
        row["minutes"] = row["ms"] / 60_000
    return _with_details(conn, kind, rows)


def by_hour(conn: psycopg.Connection, period: Period = ALL_TIME,
            kind: str | None = None, entity_id: int | None = None) -> list[dict]:
    where, params = _where(period, kind, entity_id)
    rows = conn.execute(
        f"""
        SELECT h AS hour, coalesce(streams, 0) AS streams, coalesce(ms, 0)::bigint AS ms
        FROM generate_series(0, 23) AS h
        LEFT JOIN (SELECT extract(hour FROM played_at AT TIME ZONE %(tz)s)::int AS h,
                          count(*) FILTER (WHERE is_stream) AS streams, sum(ms_played) AS ms
                   FROM v_plays WHERE {where} GROUP BY 1) p USING (h)
        ORDER BY h
        """, params).fetchall()
    return [{**r, "minutes": r["ms"] / 60_000} for r in rows]


def by_month(conn: psycopg.Connection, period: Period = ALL_TIME,
             kind: str | None = None, entity_id: int | None = None) -> list[dict]:
    """Every month from the first play to the last one, including silent months."""
    where, params = _where(period, kind, entity_id)
    rows = conn.execute(
        f"""
        WITH m AS (
            SELECT date_trunc('month', played_at AT TIME ZONE %(tz)s) AS month,
                   count(*) FILTER (WHERE is_stream) AS streams, sum(ms_played) AS ms
            FROM v_plays WHERE {where} GROUP BY 1)
        SELECT g::date AS month, coalesce(streams, 0) AS streams, coalesce(ms, 0)::bigint AS ms
        FROM generate_series((SELECT min(month) FROM m), (SELECT max(month) FROM m),
                             interval '1 month') AS g
        LEFT JOIN m ON m.month = g ORDER BY g
        """, params).fetchall()
    return [{**r, "minutes": r["ms"] / 60_000} for r in rows]


def entity(conn: psycopg.Connection, kind: str, entity_id: int) -> dict | None:
    if kind not in KINDS:
        raise ValueError(kind)
    return conn.execute(_DETAILS[kind], {"ids": [entity_id]}).fetchone()


def track_albums(conn: psycopg.Connection, track_id: int) -> list[dict]:
    return conn.execute(
        "SELECT DISTINCT al.album_id AS id, al.name FROM track_uris u JOIN albums al USING (album_id) "
        "WHERE u.track_id = %s ORDER BY al.name", (track_id,)).fetchall()


def search(conn: psycopg.Connection, query: str, limit: int = 20) -> dict[str, list[dict]]:
    """Every word must appear in the name or, for tracks and albums, in the artist's name."""
    words = name_key(query).split()[:8]
    if not words:
        return {kind: [] for kind in KINDS}
    escaped = [w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for w in words]
    params = {"patterns": [f"%{w}%" for w in escaped], "limit": limit}
    sources = {
        "track": ("tracks e JOIN artists a USING (artist_id)", "e.title_key || ' ' || a.name_key"),
        "artist": ("artists e", "e.name_key"),
        "album": ("albums e JOIN artists a USING (artist_id)", "e.name_key || ' ' || a.name_key"),
    }
    found = {}
    for kind, (source, text) in sources.items():
        rows = conn.execute(
            f"""
            SELECT hit.id, count(p.play_id) FILTER (WHERE p.is_stream) AS streams,
                   coalesce(sum(p.ms_played), 0)::bigint AS ms
            FROM (SELECT e.{kind}_id AS id FROM {source} WHERE {text} LIKE ALL(%(patterns)s)) hit
            JOIN v_plays p ON p.{kind}_id = hit.id
            GROUP BY hit.id ORDER BY streams DESC, ms DESC, hit.id LIMIT %(limit)s
            """, params).fetchall()
        for row in rows:
            row["minutes"] = row["ms"] / 60_000
        found[kind] = _with_details(conn, kind, rows)
    return found
