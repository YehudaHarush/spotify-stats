"""Fill a throwaway local database with invented plays, to measure speed.

Usage: python -m scripts.make_load_data postgresql://.../stats_perf 150000

It refuses any database whose name does not end in _perf, and any that already has plays, so it
can never touch real data.
"""
import sys

from app import db

SQL = """
SELECT setseed(0.42);
INSERT INTO artists (name, name_key)
  SELECT n, lower(n) FROM (SELECT CASE WHEN i % 4 = 0 THEN 'להקת הדגמה ' ELSE 'Sample Artist ' END || i AS n
                           FROM generate_series(1, 1500) i) s;
INSERT INTO albums (artist_id, name, name_key)
  SELECT artist_id, n, lower(n) FROM artists, generate_series(1, 4) k,
  LATERAL (SELECT CASE WHEN artist_id % 4 = 0 THEN 'אלבום ' ELSE 'Album ' END || k AS n) s;
INSERT INTO tracks (artist_id, title, title_key)
  SELECT artist_id, n, lower(n) FROM artists, generate_series(1, 8) k,
  LATERAL (SELECT CASE WHEN artist_id % 4 = 0 THEN 'שיר לדוגמה ארוך במיוחד ' ELSE 'Signal and Static ' END
                  || artist_id || '-' || k AS n) s;
INSERT INTO track_uris (track_uri, track_id, album_id, duration_ms)
  SELECT 'spotify:track:load' || lpad(t.track_id::text, 18, '0'), t.track_id, al.album_id, 200000
  FROM tracks t JOIN LATERAL (SELECT album_id FROM albums WHERE artist_id = t.artist_id
                              ORDER BY album_id OFFSET t.track_id % 4 LIMIT 1) al ON true;
INSERT INTO imports (file_names, rows_read, rows_inserted, rows_duplicate, rows_skipped, api_rows_replaced)
  VALUES ('{load}', 0, 0, 0, '{}', 0);
-- A few favourites take most of the plays, as in real listening.
INSERT INTO plays (played_at, track_uri, ms_played, source, is_estimated, import_id)
  SELECT now() - random() * interval '9 years',
         'spotify:track:load' || lpad((1 + floor(power(random(), 3) * (SELECT count(*) FROM tracks)))::int::text, 18, '0'),
         (CASE WHEN random() < 0.2 THEN random() * 29000 ELSE 60000 + random() * 200000 END)::int,
         'export', false, 1
  FROM generate_series(1, {rows})
ON CONFLICT DO NOTHING;
"""


def main(url: str, rows: int) -> None:
    with db.connect(url) as conn:
        name = conn.execute("SELECT current_database() AS n").fetchone()["n"]
        if not name.endswith("_perf"):
            raise SystemExit(f"Refusing: {name} does not end in _perf")
        db.migrate(conn)
        if conn.execute("SELECT EXISTS (SELECT 1 FROM plays) AS x").fetchone()["x"]:
            raise SystemExit("Refusing: this database already has plays")
        conn.execute(SQL.replace("{rows}", str(int(rows))))
        conn.execute("VACUUM ANALYZE")
        print(conn.execute("SELECT count(*) AS plays FROM plays").fetchone())


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
