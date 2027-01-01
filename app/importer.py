"""Import of Spotify "Extended streaming history" files (ZIP or JSON).

Only six fields are read from each row. IP address, country, user agent, platform and
everything else in the file are never stored or logged.
"""
import io
import json
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

import psycopg

from . import aliases, reconcile, records
from .catalog import TrackMeta, name_key, upsert_tracks

MAX_JSON_BYTES = 200 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024


class BadImport(ValueError):
    """A problem worth showing to the user as is."""


@dataclass
class Parsed:
    plays: list[tuple[datetime, str, int]] = field(default_factory=list)
    metas: dict[str, TrackMeta] = field(default_factory=dict)
    artist_names: set[tuple[str, str]] = field(default_factory=set)  # (track URI, name), every spelling
    ranges: list[reconcile.Range] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    file_names: list[str] = field(default_factory=list)
    rows_read: int = 0
    saw_account_data: bool = False


@dataclass(frozen=True)
class ImportResult:
    import_id: int
    rows_read: int
    rows_inserted: int
    rows_duplicate: int
    rows_skipped: dict[str, int]
    api_rows_replaced: int
    covered: list[reconcile.Range]
    artists_merged: int


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _text(row: dict, key: str) -> str:
    value = row.get(key)
    # PostgreSQL text cannot hold NUL characters.
    return value.replace("\x00", "").strip() if isinstance(value, str) else ""


def _parse_rows(name: str, rows: object, out: Parsed) -> bool:
    """Add one JSON document to `out`. Returns False if it is not an extended history file."""
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        return False
    if "ts" not in rows[0] or "ms_played" not in rows[0]:
        if "msPlayed" in rows[0]:
            out.saw_account_data = True
        return False

    first = last = None
    music_rows = 0
    for row in rows:
        out.rows_read += 1
        ts = _parse_ts(row.get("ts")) if isinstance(row, dict) else None
        ms = row.get("ms_played") if ts else None
        if ts is None or not isinstance(ms, int) or isinstance(ms, bool) or not 0 <= ms < 2**31:
            out.skipped["invalid row"] += 1
            continue
        first = ts if first is None or ts < first else first
        last = ts if last is None or ts > last else last

        uri = _text(row, "spotify_track_uri")
        if row.get("spotify_episode_uri") or row.get("episode_name"):
            out.skipped["podcast"] += 1
            continue
        if row.get("audiobook_uri") or row.get("audiobook_title"):
            out.skipped["audiobook"] += 1
            continue
        title = _text(row, "master_metadata_track_name")
        artist = _text(row, "master_metadata_album_artist_name")
        if not uri.startswith("spotify:track:") or not name_key(title) or not name_key(artist):
            out.skipped["no track details"] += 1
            continue
        album = _text(row, "master_metadata_album_album_name") or "Unknown album"
        music_rows += 1
        out.plays.append((ts, uri, ms))
        out.artist_names.add((uri, artist))
        if uri not in out.metas:
            out.metas[uri] = TrackMeta(uri, title, artist, album)

    out.file_names.append(name)
    # The "Video" file is a thin slice of a long period, so it proves nothing about the
    # music plays in that period and must not replace API rows.
    if music_rows and "video" not in name.lower():
        out.ranges.append((first, last))
    return True


def _load_json(name: str, raw: bytes) -> object:
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise BadImport(f"{name} is not valid JSON") from None


def parse_files(files: list[tuple[str, bytes]]) -> Parsed:
    out = Parsed()
    for name, raw in files:
        if not zipfile.is_zipfile(io.BytesIO(raw)):
            _parse_rows(name, _load_json(name, raw), out)
            continue
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = [m for m in archive.infolist()
                       if m.filename.lower().endswith(".json") and "__MACOSX" not in m.filename]
            if (any(m.file_size > MAX_JSON_BYTES for m in members)
                    or sum(m.file_size for m in members) > MAX_TOTAL_BYTES):
                raise BadImport(f"{name} is too large when unpacked")
            for member in members:
                short = member.filename.rsplit("/", 1)[-1]
                _parse_rows(short, _load_json(short, archive.read(member)), out)
    if not out.file_names:
        if out.saw_account_data:
            raise BadImport(
                'This is the "Account data" package. Request "Extended streaming history" '
                "from Spotify instead: it has the full history and the track IDs."
            )
        raise BadImport("No extended streaming history was found in this upload")
    return out


def run_import(conn: psycopg.Connection, files: list[tuple[str, bytes]]) -> ImportResult:
    parsed = parse_files(files)
    covered = reconcile.merge_ranges(parsed.ranges)
    with conn.transaction():
        reconcile.lock(conn)
        upsert_tracks(conn, list(parsed.metas.values()))
        import_id = conn.execute(
            "INSERT INTO imports (file_names, rows_read, rows_inserted, rows_duplicate, "
            "rows_skipped, api_rows_replaced) VALUES (%s, %s, 0, 0, %s, 0) RETURNING import_id",
            (parsed.file_names, parsed.rows_read, json.dumps(parsed.skipped)),
        ).fetchone()["import_id"]
        conn.execute(
            "CREATE TEMP TABLE stage_plays (played_at timestamptz, uri text, ms int) ON COMMIT DROP")
        with conn.cursor().copy("COPY stage_plays FROM STDIN") as copy:
            for play in parsed.plays:
                copy.write_row(play)
        inserted = conn.execute(
            "INSERT INTO plays (played_at, track_uri, ms_played, source, is_estimated, import_id) "
            "SELECT DISTINCT played_at, uri, ms, 'export', false, %s::bigint FROM stage_plays "
            "ON CONFLICT DO NOTHING",
            (import_id,),
        ).rowcount
        conn.execute("DROP TABLE stage_plays")
        for start, end in covered:
            conn.execute("INSERT INTO import_ranges VALUES (%s, %s, %s)", (import_id, start, end))
        replaced = reconcile.drop_replaced_api_rows(conn, covered)
        duplicate = len(parsed.plays) - inserted
        conn.execute(
            "UPDATE imports SET rows_inserted = %s, rows_duplicate = %s, api_rows_replaced = %s "
            "WHERE import_id = %s", (inserted, duplicate, replaced, import_id))
        merged = aliases.merge_renamed(conn, parsed.artist_names)
        records.settle(conn)
    conn.execute("ANALYZE plays, track_uris, tracks")
    return ImportResult(import_id, parsed.rows_read, inserted, duplicate,
                        dict(parsed.skipped), replaced, covered, merged)
