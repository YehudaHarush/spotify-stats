"""Create a fake "Extended streaming history" ZIP. All names and plays are invented.

Usage: python -m scripts.make_sample_data sample/history.zip
"""
import argparse
import json
import random
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ARTISTS = {
    "Velvet Harbor": ["Low Tide Radio", "Paper Lanterns"],
    "The Quiet Engines": ["Idle", "Night Shift", "Night Shift (Deluxe)"],
    "Mira Solane": ["Glass Weather"],
    "Oslo Arcade": ["Player Two", "Continue?"],
    "Cardinal & Finch": ["Fieldnotes", "Small Hours"],
    "Noor Tamsin": ["Saffron Line"],
    "Third Floor Balcony": ["Lease"],
    "Juniper Falls": ["Evergreen", "Understory"],
    "להקת הגג": ["שקיעה בפלורנטין", "חורף בעיר"],
    "נועם ירקוני": ["מכתבים מהצפון"],
    "תזמורת החצר": ["ערב ראשון", "ערב שני (Live)"],
    "דנה אלמוג": ["אור קטן"],
}
WORDS_EN = ["Signal", "Harbor", "Static", "Copper", "Window", "Orbit", "Paper", "Silver", "Morning",
            "Undertow", "Lantern", "Gravity", "Postcard", "Mirror", "Satellite", "Ember", "Parade",
            "Thunder", "Quiet", "Velvet", "Compass", "Anchor", "Neon", "Marble"]
WORDS_HE = ["לילה", "חלון", "רכבת", "גשם", "מדבר", "רחוב", "מנגינה", "בוקר", "ירח", "גלים", "אבק",
            "מכתב", "שעון", "חול", "סערה", "זיכרון"]


def make_catalog(rng: random.Random) -> list[dict]:
    catalog, serial = [], 0
    for artist, albums in ARTISTS.items():
        hebrew = any("א" <= c <= "ת" for c in artist)
        for album in albums:
            words = rng.sample(WORDS_HE if hebrew else WORDS_EN, 9)
            for i in range(9):
                serial += 1
                title = words[i] if i % 3 else f"{words[i]} {words[(i + 4) % 9]}"
                if hebrew and i == 4:
                    title += " - Remix 2021"
                if album == "Night Shift (Deluxe)" and i < 6:
                    title = catalog[-9]["title"]  # same songs on two releases
                catalog.append({
                    "uri": f"spotify:track:sample{serial:016d}", "title": title, "artist": artist,
                    "album": album, "duration": rng.randint(125, 330) * 1000,
                    "weight": rng.paretovariate(0.9),
                })
    return catalog


def make_row(ts: datetime, ms: int, track: dict | None = None, **extra) -> dict:
    row = {
        "ts": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "platform": "android", "ms_played": ms,
        "conn_country": "IL", "ip_addr": "203.0.113.7",  # documentation address
        "master_metadata_track_name": None, "master_metadata_album_artist_name": None,
        "master_metadata_album_album_name": None, "spotify_track_uri": None,
        "episode_name": None, "episode_show_name": None, "spotify_episode_uri": None,
        "audiobook_title": None, "audiobook_uri": None, "audiobook_chapter_uri": None,
        "audiobook_chapter_title": None, "reason_start": "trackdone", "reason_end": "trackdone",
        "shuffle": True, "skipped": False, "offline": False, "offline_timestamp": None,
        "incognito_mode": False,
    }
    if track:
        row |= {"master_metadata_track_name": track["title"],
                "master_metadata_album_artist_name": track["artist"],
                "master_metadata_album_album_name": track["album"],
                "spotify_track_uri": track["uri"]}
    return row | extra


def make_history(start: datetime, end: datetime, seed: int = 7) -> list[dict]:
    rng = random.Random(seed)
    catalog = make_catalog(rng)
    rows, day = [], start
    hours = [7, 8, 9, 12, 13, 16, 17, 18, 19, 20, 21, 22, 23]
    while day < end:
        season = 1 + 0.5 * ((day.month % 12) in (0, 6, 7))
        sessions = rng.choice([0, 1, 1, 2, 2, 3])
        for hour in sorted(rng.sample(hours, sessions)):
            now = day.replace(hour=0) + timedelta(hours=hour - 2, minutes=rng.randint(0, 40))
            favourite = rng.choice(list(ARTISTS))
            for _ in range(int(rng.randint(3, 16) * season)):
                pool = [t for t in catalog if t["artist"] == favourite] if rng.random() < .5 else catalog
                track = rng.choices(pool, [t["weight"] for t in pool])[0]
                ms = rng.randint(0, 29_000) if rng.random() < .12 else track["duration"]
                now += timedelta(milliseconds=ms, seconds=1)
                if now >= end:
                    break
                rows.append(make_row(now, ms, track))
        if rng.random() < .1:
            rows.append(make_row(day + timedelta(hours=20, minutes=55), 1_500_000,
                                 episode_name="Episode 12", episode_show_name="Sample Podcast",
                                 spotify_episode_uri="spotify:episode:sample0001"))
        if rng.random() < .03:
            rows.append(make_row(day + timedelta(hours=20, minutes=57), 900_000,
                                 audiobook_title="Sample Book",
                                 audiobook_uri="spotify:show:sample0002"))
        day += timedelta(days=1)
    rows.sort(key=lambda r: r["ts"])
    return rows


def write_zip(path: Path, rows: list[dict], per_file: int = 12_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for i in range(0, len(rows), per_file):
            part = rows[i:i + per_file]
            years = f"{part[0]['ts'][:4]}-{part[-1]['ts'][:4]}"
            archive.writestr(
                f"Spotify Extended Streaming History/Streaming_History_Audio_{years}_{i // per_file}.json",
                json.dumps(part, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--years", type=int, default=6)
    args = parser.parse_args()
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    history = make_history(today - timedelta(days=365 * args.years), today - timedelta(days=2))
    write_zip(args.output, history)
    print(f"Wrote {len(history)} rows to {args.output}")
