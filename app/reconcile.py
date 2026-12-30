"""Deciding which API rows describe a play that an export already contains.

The export is authoritative, so inside a covered period every API row is redundant.
The two sources may timestamp the same play differently (by up to one track length if one
of them reports the start and the other the end), so a play at the very edge of a period can
have its API twin just outside it. Those twins are found by pairing rows of the same track.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg

LOCK_ID = 727002                      # one import or sync at a time
EDGE_WINDOW = timedelta(hours=2)
EDGE_SLACK = timedelta(minutes=2)
DEFAULT_DURATION = timedelta(minutes=10)
MAX_FILE_HOLE = timedelta(hours=72)

Range = tuple[datetime, datetime]


@dataclass(frozen=True, slots=True)
class ApiRow:
    key: object
    played_at: datetime
    track_id: int
    duration_ms: int | None


def lock(conn: psycopg.Connection) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))


def merge_ranges(ranges: list[Range]) -> list[Range]:
    """Join the ranges of consecutive export files. A long hole means a file is missing,
    and that period must not be treated as covered."""
    merged: list[Range] = []
    for start, end in sorted(ranges):
        if merged and start - merged[-1][1] <= MAX_FILE_HOLE:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def find_twins(api_rows: list[ApiRow], export_rows: list[tuple[datetime, int]]) -> set[object]:
    """Pair API and export rows of the same track one-to-one, closest first, and return the
    keys of the paired API rows. One-to-one pairing keeps real repeats of a song."""
    by_track = defaultdict(list)
    for i, (played_at, track_id) in enumerate(export_rows):
        by_track[track_id].append((i, played_at))
    pairs = []
    for row in api_rows:
        duration = timedelta(milliseconds=row.duration_ms) if row.duration_ms else DEFAULT_DURATION
        for i, played_at in by_track.get(row.track_id, ()):
            distance = abs(row.played_at - played_at)
            if distance <= duration + EDGE_SLACK:
                pairs.append((distance, row.played_at, i, row.key))
    used_export, matched = set(), set()
    for _, _, i, key in sorted(pairs, key=lambda p: p[:3]):
        if i not in used_export and key not in matched:
            used_export.add(i)
            matched.add(key)
    return matched


def export_rows_near(conn: psycopg.Connection, start: datetime, end: datetime):
    rows = conn.execute(
        "SELECT p.played_at, u.track_id FROM plays p JOIN track_uris u USING (track_uri) "
        "WHERE p.source = 'export' AND p.played_at BETWEEN %s AND %s",
        (start - EDGE_WINDOW, end + EDGE_WINDOW),
    )
    return [(r["played_at"], r["track_id"]) for r in rows]


def is_covered(conn: psycopg.Connection, moments: list[datetime]) -> set[datetime]:
    rows = conn.execute(
        "SELECT m FROM unnest(%s::timestamptz[]) AS m WHERE EXISTS "
        "(SELECT 1 FROM import_ranges r WHERE m BETWEEN r.covered_from AND r.covered_to)",
        (moments,),
    )
    return {r["m"] for r in rows}


def drop_replaced_api_rows(conn: psycopg.Connection, ranges: list[Range]) -> int:
    """Delete API rows that the given export ranges replace. Returns how many."""
    doomed: set[int] = set()
    for start, end in ranges:
        for edge in (start, end):
            rows = conn.execute(
                "SELECT p.play_id, p.played_at, u.track_id, u.duration_ms "
                "FROM plays p JOIN track_uris u USING (track_uri) "
                "WHERE p.source = 'api' AND p.played_at BETWEEN %s AND %s",
                (edge - EDGE_WINDOW, edge + EDGE_WINDOW),
            )
            api_rows = [ApiRow(r["play_id"], r["played_at"], r["track_id"], r["duration_ms"])
                        for r in rows]
            if api_rows:
                doomed |= find_twins(api_rows, export_rows_near(conn, edge, edge))
        rows = conn.execute(
            "SELECT play_id FROM plays WHERE source = 'api' AND played_at BETWEEN %s AND %s",
            (start, end),
        )
        doomed |= {r["play_id"] for r in rows}
    if doomed:
        conn.execute("DELETE FROM plays WHERE play_id = ANY(%s)", (list(doomed),))
    return len(doomed)
