"""Turning Spotify metadata into artist / album / track rows, for both sources."""
import unicodedata
from dataclasses import dataclass

import psycopg


def name_key(text: str) -> str:
    """Key for matching names: Unicode-normalised, case-folded, single-spaced."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


@dataclass(frozen=True, slots=True)
class TrackMeta:
    uri: str
    title: str
    artist: str
    album: str
    duration_ms: int | None = None


def upsert_tracks(conn: psycopg.Connection, metas: list[TrackMeta]) -> None:
    """Create missing artists, albums, tracks and URIs. A URI that is already known keeps
    its mapping, so a later rename on Spotify does not split a song's history."""
    if not metas:
        return
    conn.execute(
        "CREATE TEMP TABLE IF NOT EXISTS stage_tracks (uri text, title text, title_key text, "
        "artist text, artist_key text, album text, album_key text, duration_ms int) ON COMMIT DROP"
    )
    conn.execute("TRUNCATE stage_tracks")
    unique = {m.uri: m for m in metas}
    with conn.cursor().copy("COPY stage_tracks FROM STDIN") as copy:
        for m in unique.values():
            copy.write_row((m.uri, m.title, name_key(m.title), m.artist, name_key(m.artist),
                            m.album, name_key(m.album), m.duration_ms))
    # A name that is known as another spelling counts as the artist it belongs to.
    conn.execute("UPDATE stage_tracks s SET artist_key = a.name_key FROM artist_aliases l "
                 "JOIN artists a USING (artist_id) WHERE l.name_key = s.artist_key")
    conn.execute(
        """
        INSERT INTO artists (name, name_key)
        SELECT DISTINCT ON (artist_key) artist, artist_key FROM stage_tracks s
        WHERE NOT EXISTS (SELECT 1 FROM artists a WHERE a.name_key = s.artist_key)
          AND NOT EXISTS (SELECT 1 FROM track_uris u WHERE u.track_uri = s.uri)
        ORDER BY artist_key, artist
        ON CONFLICT DO NOTHING
        """
    )
    conn.execute(
        """
        INSERT INTO albums (artist_id, name, name_key)
        SELECT DISTINCT ON (a.artist_id, s.album_key) a.artist_id, s.album, s.album_key
        FROM stage_tracks s JOIN artists a ON a.name_key = s.artist_key
        WHERE NOT EXISTS (SELECT 1 FROM track_uris u WHERE u.track_uri = s.uri)
        ORDER BY a.artist_id, s.album_key, s.album
        ON CONFLICT DO NOTHING
        """
    )
    conn.execute(
        """
        INSERT INTO tracks (artist_id, title, title_key)
        SELECT DISTINCT ON (a.artist_id, s.title_key) a.artist_id, s.title, s.title_key
        FROM stage_tracks s JOIN artists a ON a.name_key = s.artist_key
        WHERE NOT EXISTS (SELECT 1 FROM track_uris u WHERE u.track_uri = s.uri)
        ORDER BY a.artist_id, s.title_key, s.title
        ON CONFLICT DO NOTHING
        """
    )
    conn.execute(
        """
        INSERT INTO track_uris (track_uri, track_id, album_id, duration_ms)
        SELECT s.uri, t.track_id, al.album_id, s.duration_ms
        FROM stage_tracks s
        JOIN artists a ON a.name_key = s.artist_key
        JOIN tracks t ON t.artist_id = a.artist_id AND t.title_key = s.title_key
        JOIN albums al ON al.artist_id = a.artist_id AND al.name_key = s.album_key
        ON CONFLICT (track_uri) DO UPDATE
            SET duration_ms = coalesce(EXCLUDED.duration_ms, track_uris.duration_ms)
        """
    )
