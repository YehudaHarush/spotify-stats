"""Hourly sync of the "recently played" list."""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
import psycopg

from . import account, alerts, aliases, backup, reconcile
from .catalog import TrackMeta, name_key, upsert_tracks
from .config import Settings
from .spotify import SpotifyClient, SpotifyError

log = logging.getLogger(__name__)

PAGE = 50                                  # the endpoint never returns more
NOTICE_DAYS = (14, 3)                      # when to warn that the login is about to expire
NEAR_DUPLICATE = timedelta(seconds=30)


@dataclass(frozen=True)
class SyncResult:
    ok: bool
    new: int = 0
    fetched: int = 0
    gap: tuple[datetime, datetime] | None = None
    error: str | None = None


def _parse_items(items: list[dict]) -> list[tuple[datetime, TrackMeta]]:
    plays = []
    for item in items:
        track = item.get("track") or {}
        uri = track.get("uri") or ""
        album = track.get("album") or {}
        artists = album.get("artists") or track.get("artists") or [{}]
        title, artist = track.get("name") or "", artists[0].get("name") or ""
        if not uri.startswith("spotify:track:") or not name_key(title) or not name_key(artist):
            continue  # local files and anything that is not a catalogue track
        played_at = datetime.fromisoformat(item["played_at"]).astimezone(timezone.utc)
        plays.append((played_at, TrackMeta(uri, title, artist, album.get("name") or "Unknown album",
                                           int(track.get("duration_ms") or 0))))
    return sorted(plays, key=lambda p: p[0])


def store_plays(conn: psycopg.Connection, items: list[dict], sync_run_id: int | None = None,
                ) -> tuple[int, tuple[datetime, datetime] | None]:
    """Save new plays. Returns (new rows, possible gap)."""
    plays = _parse_items(items)
    if not plays:
        return 0, None
    with conn.transaction():
        reconcile.lock(conn)
        upsert_tracks(conn, [meta for _, meta in plays])
        track_ids = {r["track_uri"]: r["track_id"] for r in conn.execute(
            "SELECT track_uri, track_id FROM track_uris WHERE track_uri = ANY(%s)",
            ([meta.uri for _, meta in plays],))}
        oldest, newest = plays[0][0], plays[-1][0]
        previous = conn.execute(
            "SELECT greatest((SELECT max(played_at) FROM plays WHERE played_at < %(oldest)s), "
            "(SELECT max(covered_to) FROM import_ranges WHERE covered_to < %(oldest)s)) AS at",
            {"oldest": oldest}).fetchone()["at"]

        covered = reconcile.is_covered(conn, [at for at, _ in plays])
        twins = reconcile.find_twins(
            [reconcile.ApiRow(i, at, track_ids[meta.uri], meta.duration_ms)
             for i, (at, meta) in enumerate(plays)],
            reconcile.export_rows_near(conn, oldest, newest))
        new = 0
        for i, (at, meta) in enumerate(plays):
            if at in covered or i in twins:
                continue
            # Spotify has been seen to shift played_at slightly between calls. The same track
            # cannot really have been played twice within half its own length.
            tolerance = min(NEAR_DUPLICATE, timedelta(milliseconds=meta.duration_ms / 2))
            new += conn.execute(
                """
                INSERT INTO plays (played_at, track_uri, ms_played, source, is_estimated, sync_run_id)
                SELECT %(at)s, %(uri)s, %(ms)s, 'api', true, %(run)s
                WHERE NOT EXISTS (
                    SELECT 1 FROM plays p JOIN track_uris u USING (track_uri)
                    WHERE p.source = 'api' AND u.track_id = %(track)s
                      AND p.played_at BETWEEN %(at)s - %(tol)s AND %(at)s + %(tol)s)
                ON CONFLICT DO NOTHING
                """, {"at": at, "uri": meta.uri, "ms": meta.duration_ms, "run": sync_run_id,
                      "track": track_ids[meta.uri], "tol": tolerance}).rowcount
        aliases.merge_renamed(conn, {(meta.uri, meta.artist) for _, meta in plays})
    # A full page of nothing but new plays means that older ones may have scrolled away.
    # With no earlier data at all there is nothing to have a gap with.
    gap = (previous, oldest) if len(items) >= PAGE and new == len(plays) and previous else None
    return new, gap


# --- artwork ----------------------------------------------------------------------------

def _pick_images(images: list[dict] | None) -> tuple[str | None, str | None]:
    """(list size, large size) from Spotify's image list."""
    sized = sorted((i for i in images or [] if i.get("url")), key=lambda i: i.get("width") or 0)
    if not sized:
        return None, None
    small = next((i for i in sized if (i.get("width") or 0) >= 160), sized[-1])
    return small["url"], sized[-1]["url"]


def store_track_details(conn: psycopg.Connection, tracks: list[dict]) -> None:
    for track in tracks:
        album = track.get("album") or {}
        small, large = _pick_images(album.get("images"))
        artists = album.get("artists") or [{}]
        with conn.transaction():
            row = conn.execute(
                "UPDATE track_uris SET enriched_at = now(), "
                "duration_ms = coalesce(%s, duration_ms) WHERE track_uri = %s "
                "RETURNING album_id, track_id",
                (track.get("duration_ms"), track.get("uri"))).fetchone()
            if row is None:
                continue
            conn.execute(
                "UPDATE albums SET spotify_id = coalesce(spotify_id, %s), "
                "cover_url = coalesce(%s, cover_url), cover_large_url = coalesce(%s, cover_large_url) "
                "WHERE album_id = %s", (album.get("id"), small, large, row["album_id"]))
            conn.execute(
                "UPDATE artists SET spotify_id = coalesce(spotify_id, %s) "
                "WHERE artist_id = (SELECT artist_id FROM tracks WHERE track_id = %s)",
                (artists[0].get("id"), row["track_id"]))


def fetch_artwork(conn: psycopg.Connection, client: SpotifyClient, access_token: str,
                  batches: int = 10) -> None:
    """Fill in missing pictures, most played first, 50 per request. Spread over many syncs to stay
    below Spotify's (unpublished) limits."""
    for _ in range(batches):
        uris = [r["track_uri"] for r in conn.execute(
            """
            SELECT track_uri FROM (
                SELECT DISTINCT ON (al.album_id) u.track_uri,
                       (SELECT count(*) FROM plays p JOIN track_uris x USING (track_uri)
                        WHERE x.album_id = al.album_id) AS n
                FROM albums al JOIN track_uris u USING (album_id)
                WHERE al.cover_url IS NULL
                  AND (u.enriched_at IS NULL OR u.enriched_at < now() - interval '30 days')
                ORDER BY al.album_id, u.track_uri) one_per_album
            ORDER BY n DESC LIMIT 50
            """)]
        if not uris:
            break
        store_track_details(conn, client.tracks(access_token, [u.rsplit(":", 1)[1] for u in uris]))
        conn.execute("UPDATE track_uris SET enriched_at = now() WHERE track_uri = ANY(%s)", (uris,))

    for _ in range(batches):
        artists = conn.execute(
            """
            SELECT a.artist_id, a.spotify_id FROM artists a
            WHERE a.spotify_id IS NOT NULL AND a.image_url IS NULL
              AND (a.enriched_at IS NULL OR a.enriched_at < now() - interval '30 days')
            ORDER BY (SELECT count(*) FROM v_plays v WHERE v.artist_id = a.artist_id) DESC LIMIT 50
            """).fetchall()
        if not artists:
            break
        for artist in client.artists(access_token, [a["spotify_id"] for a in artists]):
            conn.execute("UPDATE artists SET image_url = %s, image_large_url = %s "
                         "WHERE spotify_id = %s", (*_pick_images(artist.get("images")), artist["id"]))
        conn.execute("UPDATE artists SET enriched_at = now() WHERE artist_id = ANY(%s)",
                     ([a["artist_id"] for a in artists],))


# --- the whole run ----------------------------------------------------------------------

def _expiry_notice(conn: psycopg.Connection, now: datetime) -> str | None:
    """A reminder at 14 and at 3 days before the login expires, each sent once."""
    row = conn.execute("SELECT expires_at, last_notice_days FROM spotify_auth "
                       "WHERE status = 'active'").fetchone()
    if not row:
        return None
    due = [d for d in NOTICE_DAYS if row["expires_at"] - now <= timedelta(days=d)]
    if not due or (row["last_notice_days"] is not None and row["last_notice_days"] <= min(due)):
        return None
    conn.execute("UPDATE spotify_auth SET last_notice_days = %s", (min(due),))
    return (f"The Spotify login expires on {row['expires_at']:%d %b %Y}. "
            "Open the Status page and connect Spotify again to restart the six months.")


def run_sync(conn: psycopg.Connection, settings: Settings, client: SpotifyClient, trigger: str,
             alert_http: httpx.Client | None = None, now: datetime | None = None) -> SyncResult:
    """`conn` must be in autocommit mode, so that a failed run is still recorded."""
    run_id = conn.execute("INSERT INTO sync_runs (trigger) VALUES (%s) RETURNING sync_run_id",
                          (trigger,)).fetchone()["sync_run_id"]
    try:
        access_token = account.get_access_token(conn, settings, client)
        items = client.recently_played(access_token)
        new, gap = store_plays(conn, items, run_id)
        result = SyncResult(True, new, len(items), gap)
    except SpotifyError as error:
        result = SyncResult(False, error=str(error))
    except Exception as error:
        # Keep details that might hold personal data out of the page; the type is enough to
        # find the traceback in the host's log.
        log.exception("Sync failed")
        result = SyncResult(False, error=f"Unexpected error ({type(error).__name__}). See the logs.")

    conn.execute(
        "UPDATE sync_runs SET finished_at = now(), status = %s, rows_fetched = %s, rows_new = %s, "
        "gap_from = %s, gap_to = %s, error = %s WHERE sync_run_id = %s",
        ("ok" if result.ok else "failed", result.fetched if result.ok else None,
         result.new if result.ok else None, *(result.gap or (None, None)), result.error, run_id))

    problem = result.error
    if result.ok:
        try:
            store_track_details(conn, [i["track"] for i in items if i.get("track")])
            try:
                fetch_artwork(conn, client, access_token)
            finally:  # the IDs that arrived with the artwork can show that two artists are one
                with conn.transaction():
                    reconcile.lock(conn)
                    aliases.merge_same_id(conn)
        except Exception as error:  # covers are decoration: never fail a sync over them
            log.warning("Artwork update stopped: %s", error if isinstance(error, SpotifyError)
                        else type(error).__name__)
        if result.gap:
            problem = ("Possible gap: all 50 plays in the last sync were new, so older ones may be "
                       "missing. Importing a newer Spotify export fills the gap.")
        else:
            at = now or datetime.now(timezone.utc)
            problem = _expiry_notice(conn, at) or backup.missed_notice(conn, settings, at)
    alerts.ping(settings.healthcheck_url, problem, alert_http)
    log.info("Sync %s: fetched=%s new=%s gap=%s", "ok" if result.ok else "failed",
             result.fetched, result.new, bool(result.gap))
    return result


def status(conn: psycopg.Connection, now: datetime | None = None) -> dict:
    """Everything the Status page and the warning banner need."""
    now = now or datetime.now(timezone.utc)
    auth = conn.execute("SELECT spotify_user_id, authorized_at, expires_at, status "
                        "FROM spotify_auth").fetchone()
    runs = conn.execute("SELECT * FROM sync_runs ORDER BY sync_run_id DESC LIMIT 10").fetchall()
    last_ok = conn.execute("SELECT max(finished_at) AS at FROM sync_runs WHERE status = 'ok'"
                           ).fetchone()["at"]
    # A gap is closed once an imported export covers it.
    gaps = conn.execute(
        """
        SELECT gap_from, gap_to FROM sync_runs s WHERE gap_from IS NOT NULL AND NOT (
            coalesce((SELECT range_agg(tstzrange(covered_from, covered_to, '[]'))
                      FROM import_ranges), '{}'::tstzmultirange)
            @> tstzrange(s.gap_from, s.gap_to, '[)'))
        ORDER BY gap_from
        """).fetchall()

    problems = []
    if auth and auth["status"] == "active":
        latest = next((r for r in runs if r["status"] != "running"), None)
        if latest and latest["status"] == "failed":
            problems.append(f"The last sync failed. {latest['error']}")
        elif (last_ok or auth["authorized_at"]) < now - timedelta(hours=3):
            problems.append("No sync has succeeded in the last 3 hours. Check the scheduled job.")
        days_left = (auth["expires_at"] - now).days
        if days_left < NOTICE_DAYS[0]:
            problems.append(f"The Spotify login expires in {max(days_left, 0)} days. Reconnect Spotify.")
    elif auth and auth["status"] == "expired":
        problems.append("The Spotify login has expired, so new plays are not being saved. "
                        "Reconnect Spotify.")
    if gaps:
        problems.append("Some plays may be missing. Importing a newer Spotify export fills the gap.")
    return {"auth": auth, "runs": runs, "last_ok": last_ok, "gaps": gaps, "problems": problems}
