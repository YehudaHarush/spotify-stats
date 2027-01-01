"""One artist under two spellings, usually Hebrew and English, is kept as one artist.

Spotify renames artists, so older plays can carry another spelling than newer ones. Two names
are merged only when both hold:
1. Spotify itself links them: the same track URI came with both names, or both have the same
   Spotify artist ID.
2. They sound alike. A link alone is not enough, because a track can move from a solo artist
   to a duo.
"""
import re
import unicodedata
from itertools import product

import psycopg

from .catalog import name_key

# Consonants that are written with one letter in both alphabets. Vowels, and letters that English
# spelling often drops or swaps (alef, he, vav, het, yod, ayin), are left out.
_HEBREW = str.maketrans({**dict(zip("בגדזטכךלמםנןסקרשתפףצץ", "bgdztkklmmnnskrstppzz")),
                         **dict.fromkeys("אהוחיע'׳\"״", "")})
_DIGRAPHS = (("sh", "s"), ("tz", "z"), ("ts", "z"), ("ph", "p"))
_LATIN = str.maketrans({"f": "p", "q": "k", "c": "k", "j": "g", **dict.fromkeys("aeiouywhx", "")})


def _sounds(name: str) -> set[str]:
    """Consonant skeletons of a name, one per way to read its ambiguous letters."""
    # Decomposing and dropping the marks turns é into e, and removes Hebrew vowel points.
    plain = "".join(c for c in unicodedata.normalize("NFKD", name_key(name)) if not unicodedata.combining(c))
    found = set()
    for v, ch in product(("b", ""), ("k", "")):  # v is ב or ו, ch is כ or ח
        text = re.sub("[ck]h", ch, plain).replace("v", v)
        for pair, letter in _DIGRAPHS:
            text = text.replace(pair, letter)
        words = [re.sub(r"(.)\1+", r"\1", re.sub(r"[\W_]", "", w.translate(_LATIN).translate(_HEBREW)))
                 for w in text.split()]
        found.add(" ".join(w for w in words if w))
    return found - {""}


def sound_alike(one: str, other: str) -> bool:
    return bool(_sounds(one) & _sounds(other))


def _merge(conn: psycopg.Connection, one: int, other: int) -> None:
    """Move everything to the artist with more streams, whose name stays."""
    keep, drop = [r["artist_id"] for r in conn.execute(
        "SELECT a.artist_id FROM artists a LEFT JOIN v_plays v ON v.artist_id = a.artist_id AND v.is_stream "
        "WHERE a.artist_id = ANY(%s) GROUP BY 1 ORDER BY count(v.play_id) DESC, 1", ([one, other],))]
    ids = {"keep": keep, "drop": drop}
    for table, key, name in (("albums", "album_id", "name_key"), ("tracks", "track_id", "title_key")):
        # The same album or track under both spellings becomes one.
        same = f"{table} k JOIN {table} d USING ({name}) WHERE k.artist_id = %(keep)s AND d.artist_id = %(drop)s"
        if table == "albums":
            conn.execute(
                "UPDATE albums a SET spotify_id = d.spotify_id, cover_url = d.cover_url, "
                "cover_large_url = d.cover_large_url FROM albums d WHERE a.artist_id = %(keep)s "
                "AND d.artist_id = %(drop)s AND a.name_key = d.name_key AND a.cover_url IS NULL", ids)
        conn.execute(f"UPDATE track_uris u SET {key} = s.k FROM (SELECT k.{key} AS k, d.{key} AS d FROM {same}) s "
                     f"WHERE u.{key} = s.d", ids)
        conn.execute(f"DELETE FROM {table} WHERE {key} IN (SELECT d.{key} FROM {same})", ids)
        conn.execute(f"UPDATE {table} SET artist_id = %(keep)s WHERE artist_id = %(drop)s", ids)
    conn.execute("UPDATE artist_aliases SET artist_id = %(keep)s WHERE artist_id = %(drop)s", ids)
    conn.execute("WITH gone AS (DELETE FROM artists WHERE artist_id = %(drop)s RETURNING name_key) "
                 "INSERT INTO artist_aliases SELECT name_key, %(keep)s FROM gone", ids)


def merge_renamed(conn: psycopg.Connection, seen: set[tuple[str, str]]) -> int:
    """`seen` has (track URI, artist name) pairs. Learns other spellings of the artists of those
    tracks and merges artists that were split by them. Returns how many artists were merged.
    Call inside a transaction, after the plays are stored."""
    names = {(uri, name_key(name)): name for uri, name in seen}
    links = conn.execute(
        "SELECT DISTINCT s.key, a.name_key AS known FROM unnest(%s::text[], %s::text[]) AS s(uri, key) "
        "JOIN track_uris u ON u.track_uri = s.uri JOIN tracks t USING (track_id) JOIN artists a USING (artist_id) "
        "WHERE a.name_key <> s.key AND NOT EXISTS "
        "(SELECT 1 FROM artist_aliases l WHERE l.name_key = s.key AND l.artist_id = a.artist_id) ORDER BY 1, 2",
        ([uri for uri, _ in names], [key for _, key in names])).fetchall()
    return sum(_link(conn, r["key"], r["known"]) for r in links if sound_alike(r["key"], r["known"]))


def merge_same_id(conn: psycopg.Connection) -> int:
    """Merge artists that turned out to have the same Spotify ID. Call inside a transaction."""
    pairs = conn.execute(
        "SELECT a.name_key AS one, b.name_key AS other FROM artists a JOIN artists b "
        "ON a.spotify_id = b.spotify_id AND a.artist_id < b.artist_id ORDER BY a.artist_id, b.artist_id").fetchall()
    return sum(_link(conn, r["one"], r["other"]) for r in pairs if sound_alike(r["one"], r["other"]))


def _find(conn: psycopg.Connection, key: str) -> int | None:
    row = conn.execute("SELECT artist_id FROM artists WHERE name_key = %(key)s UNION ALL "
                       "SELECT artist_id FROM artist_aliases WHERE name_key = %(key)s", {"key": key}).fetchone()
    return row["artist_id"] if row else None


def _link(conn: psycopg.Connection, key: str, known: str) -> bool:
    """Make two names one artist. `known` exists; `key` may be a spelling without own tracks."""
    # Looked up each time: an earlier merge may have moved either name.
    one, other = _find(conn, key), _find(conn, known)
    if one is None:
        conn.execute("INSERT INTO artist_aliases VALUES (%s, %s)", (key, other))
        return False
    if one == other:
        return False
    _merge(conn, one, other)
    return True
