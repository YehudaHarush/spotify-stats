from datetime import timedelta

import httpx
import pytest

from app import account, stats
from app.importer import run_import
from app.sync import run_sync, status

from .conftest import as_file, play, utc
from .fake_spotify import SETTINGS, FakeSpotify, api_item, api_items

T0 = utc("2026-03-01T10:00:00")


@pytest.fixture
def fake(conn):
    fake = FakeSpotify()
    account.save_login(conn, SETTINGS, "owner", fake.refresh_token)
    return fake


def sync(conn, fake, **kwargs):
    return run_sync(conn, SETTINGS, fake.client, "manual", fake.http, **kwargs)


def sources(conn):
    rows = conn.execute("SELECT source, count(*) AS n FROM plays GROUP BY source")
    return {r["source"]: r["n"] for r in rows}


# --- idempotency and estimates ----------------------------------------------------------

def test_sync_stores_estimated_rows_once(conn, fake):
    fake.items = api_items(T0, 5)
    assert sync(conn, fake).new == 5
    assert sync(conn, fake).new == 0
    row = conn.execute("SELECT DISTINCT is_estimated, ms_played, source FROM plays").fetchall()
    assert row == [{"is_estimated": True, "ms_played": 180_000, "source": "api"}]


def test_overlapping_pages_add_only_the_new_plays(conn, fake):
    fake.items = api_items(T0, 30)
    sync(conn, fake)
    fake.items = api_items(T0, 40)
    assert sync(conn, fake).new == 10


def test_shifted_api_timestamp_is_not_a_second_play_but_a_repeat_is(conn, fake):
    fake.items = [api_item(T0)]
    sync(conn, fake)
    fake.items = [api_item(T0 + timedelta(milliseconds=700)), api_item(T0 + timedelta(minutes=3))]
    assert sync(conn, fake).new == 1


def test_short_tracks_and_local_files(conn, fake):
    fake.items = [api_item(T0, duration_ms=20_000),
                  api_item(T0 + timedelta(minutes=5), uri="spotify:local:x")]
    assert sync(conn, fake).new == 1
    assert stats.totals(conn)["streams"] == 0


# --- export versus API ------------------------------------------------------------------

def test_import_replaces_api_rows_even_when_timestamps_differ(conn, fake):
    fake.items = api_items(T0, 10)
    sync(conn, fake)
    # The export has the same ten plays, a few seconds off, with the real listening time.
    rows = [play((T0 + i * timedelta(minutes=4, seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 95_000, title=f"Song {i}") for i in range(10)]
    result = run_import(conn, [as_file(rows)])
    assert result.api_rows_replaced == 10
    assert sources(conn) == {"export": 10}
    assert stats.totals(conn)["minutes"] == 950 / 60


@pytest.mark.parametrize("offset", [timedelta(minutes=-3), timedelta(seconds=-2), timedelta(0),
                                    timedelta(seconds=2)])
def test_edge_plays_are_matched_for_any_timestamp_meaning(conn, fake, offset):
    """offset -3 min: the API reports the start of the play and the export its end."""
    times = [T0 + i * timedelta(minutes=4) for i in range(6)]
    fake.items = [api_item(t + offset, title=f"Song {i}") for i, t in enumerate(times)]
    sync(conn, fake)
    rows = [play(t.strftime("%Y-%m-%dT%H:%M:%SZ"), title=f"Song {i}") for i, t in enumerate(times)]
    run_import(conn, [as_file(rows[1:5])])
    assert sources(conn) == {"export": 4, "api": 2}
    # Syncing the same page again must not bring the replaced rows back.
    assert sync(conn, fake).new == 0
    assert stats.totals(conn)["plays"] == 6


def test_import_first_then_sync(conn, fake):
    times = [T0 + i * timedelta(minutes=4) for i in range(6)]
    run_import(conn, [as_file([play(t.strftime("%Y-%m-%dT%H:%M:%SZ"), title=f"Song {i}")
                               for i, t in enumerate(times[:4])])])
    fake.items = [api_item(t + timedelta(seconds=1), title=f"Song {i}") for i, t in enumerate(times)]
    assert sync(conn, fake).new == 2


def test_repeats_after_the_covered_period_are_kept(conn, fake):
    """The same song on repeat across the edge: one API row per real play."""
    times = [T0 + i * timedelta(minutes=3) for i in range(5)]
    fake.items = [api_item(t + timedelta(seconds=1)) for t in times]
    sync(conn, fake)
    run_import(conn, [as_file([play(t.strftime("%Y-%m-%dT%H:%M:%SZ")) for t in times[:3]])])
    assert sources(conn) == {"export": 3, "api": 2}
    sync(conn, fake)
    assert stats.totals(conn)["plays"] == 5


def test_api_rows_match_a_different_release_of_the_same_song(conn, fake):
    fake.items = [api_item(T0 + timedelta(seconds=2), album="Single")]
    sync(conn, fake)
    run_import(conn, [as_file([play("2026-03-01T10:00:00Z", album="Album A")])])
    assert sources(conn) == {"export": 1}


def test_period_between_two_files_is_not_covered(conn, fake):
    fake.items = [api_item(T0)]
    sync(conn, fake)
    run_import(conn, [as_file([play("2025-01-01T10:00:00Z"), play("2025-06-01T10:00:00Z")]),
                      as_file([play("2026-05-01T10:00:00Z"), play("2026-06-01T10:00:00Z")], "b.json")])
    assert sources(conn) == {"api": 1, "export": 4}


def test_video_file_does_not_replace_api_rows(conn, fake):
    fake.items = [api_item(T0)]
    sync(conn, fake)
    result = run_import(conn, [as_file([play("2026-01-01T10:00:00Z"), play("2026-06-01T10:00:00Z")],
                                       "Streaming_History_Video_2018-2026.json")])
    assert result.rows_inserted == 2 and sources(conn) == {"api": 1, "export": 2}


# --- gaps -------------------------------------------------------------------------------

def test_first_sync_of_an_empty_database_is_not_a_gap(conn, fake):
    fake.items = api_items(T0, 50)
    assert sync(conn, fake).gap is None


def test_fifty_new_plays_raise_a_gap_that_an_import_closes(conn, fake):
    fake.items = api_items(T0, 5)
    sync(conn, fake)
    later = T0 + timedelta(days=2)
    fake.items = api_items(later, 50, prefix="Later")
    result = sync(conn, fake)
    assert result.gap == (T0 + timedelta(minutes=16), later)
    assert fake.pings[-1][0].endswith("/fail") and "gap" in fake.pings[-1][1]
    assert status(conn)["gaps"]
    run_import(conn, [as_file([play("2026-02-01T10:00:00Z"), play("2026-04-01T10:00:00Z")])])
    assert status(conn)["gaps"] == []


def test_forty_nine_new_plays_are_not_a_gap(conn, fake):
    fake.items = api_items(T0, 1)
    sync(conn, fake)
    fake.items = api_items(T0, 50)
    result = sync(conn, fake)
    assert (result.new, result.gap) == (49, None)


# --- failures, tokens and alerts ----------------------------------------------------------

def test_success_and_failure_are_pinged_and_recorded(conn, fake):
    fake.items = api_items(T0, 1)
    sync(conn, fake)
    assert fake.pings == [("/ping-key", "ok")]
    fake.responses = [httpx.Response(503)] * 3
    result = sync(conn, fake)
    assert not result.ok and fake.sleeps == [1, 2]
    assert fake.pings[-1][0] == "/ping-key/fail"
    state = status(conn)
    assert state["runs"][0]["status"] == "failed" and state["problems"]
    assert state["last_ok"] is not None
    sync(conn, fake)
    assert status(conn)["problems"] == []


def test_short_outage_is_retried_and_long_rate_limit_is_not(conn, fake):
    fake.items = api_items(T0, 1)
    fake.responses = [httpx.Response(502), httpx.Response(429, headers={"Retry-After": "7"})]
    assert sync(conn, fake).ok and fake.sleeps == [1, 7]
    fake.responses = [httpx.Response(429, headers={"Retry-After": "3600"})]
    assert "3600" in sync(conn, fake).error
    assert fake.sleeps == [1, 7]


def test_expired_login_is_reported_and_not_retried(conn, fake):
    fake.token_error = "invalid_grant"
    result = sync(conn, fake)
    assert not result.ok and "Connect Spotify again" in result.error
    row = conn.execute("SELECT status, refresh_token_enc FROM spotify_auth").fetchone()
    assert row == {"status": "expired", "refresh_token_enc": None}
    before = len(fake.requests)
    sync(conn, fake)
    assert len(fake.requests) == before
    assert any("expired" in p for p in status(conn)["problems"])


def test_token_is_encrypted_and_rotation_is_saved(conn, fake):
    stored = conn.execute("SELECT refresh_token_enc FROM spotify_auth").fetchone()
    assert b"refresh-1" not in bytes(stored["refresh_token_enc"])
    fake.rotate_to = "refresh-2"
    assert sync(conn, fake).ok
    assert sync(conn, fake).ok  # only works if refresh-2 was saved


def test_errors_and_logs_never_contain_secrets(conn, fake, caplog):
    caplog.set_level("DEBUG")
    fake.items = api_items(T0, 1)
    sync(conn, fake)
    fake.responses = [httpx.Response(400, json={"error": "x", "echo": "client-secret refresh-1"})]
    result = sync(conn, fake)
    text = caplog.text + result.error
    for secret in ("client-secret", "refresh-1", "access-1", SETTINGS.token_key):
        assert secret not in text


def test_expiry_reminders_are_sent_once_each(conn, fake):
    start = conn.execute("SELECT authorized_at AS at FROM spotify_auth").fetchone()["at"]
    for day in (100, 167, 168, 178, 179):
        sync(conn, fake, now=start + timedelta(days=day))
    assert [path.endswith("/fail") for path, _ in fake.pings] == [False, True, False, True, False]


def test_unexpected_payload_is_a_recorded_failure(conn, fake):
    fake.items = [{"track": {"uri": "spotify:track:1", "name": "x", "artists": [{"name": "y"}]}}]
    result = sync(conn, fake)
    assert not result.ok and "KeyError" in result.error


def test_silence_is_detected(conn, fake):
    sync(conn, fake)
    now = conn.execute("SELECT now() AS n").fetchone()["n"]
    assert status(conn, now + timedelta(hours=2))["problems"] == []
    assert "3 hours" in status(conn, now + timedelta(hours=4))["problems"][0]


# --- artwork ----------------------------------------------------------------------------

def test_artwork_for_synced_and_imported_music(conn, fake):
    run_import(conn, [as_file([play("2025-01-01T10:00:00Z", title="Old", artist="Old", album="Old")])])
    fake.items = [api_item(T0)]
    sync(conn, fake)
    covers = {r["name"]: (r["cover_url"], r["cover_large_url"])
              for r in conn.execute("SELECT name, cover_url, cover_large_url FROM albums")}
    assert covers["Album A"] == ("https://i.scdn.co/image/AlbumA-300", "https://i.scdn.co/image/AlbumA-640")
    assert covers["Old"][0] == "https://i.scdn.co/image/OldOld"
    assert conn.execute("SELECT count(image_url) AS n FROM artists").fetchone()["n"] == 2


def test_artwork_failure_does_not_fail_the_sync(conn, fake):
    run_import(conn, [as_file([play("2025-01-01T10:00:00Z", title="Old", artist="Old", album="Old")])])
    original = fake.client.tracks
    fake.client.tracks = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))
    assert sync(conn, fake).ok and fake.pings[-1][1] == "ok"
    fake.client.tracks = original


def test_disconnect_forgets_the_token_and_optionally_the_api_plays(conn, fake):
    fake.items = api_items(T0, 3)
    sync(conn, fake)
    account.disconnect(conn, delete_api_plays=False)
    assert sources(conn) == {"api": 3}
    assert conn.execute("SELECT refresh_token_enc AS t FROM spotify_auth").fetchone()["t"] is None
    account.disconnect(conn, delete_api_plays=True)
    assert sources(conn) == {}
