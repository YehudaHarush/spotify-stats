import re
import traceback
from dataclasses import replace

import httpx
import pytest
from starlette.testclient import TestClient

from app.config import Settings
from app.importer import run_import
from app.main import create_app
from app.web import nice_max

from .conftest import TEST_URL, as_file, play, utc
from .fake_spotify import SETTINGS, FakeSpotify, api_item, api_items
from .test_backup import FakeStorage

ORIGIN = {"Origin": SETTINGS.base_url}
SCHEDULER = SETTINGS.scheduler_service_account


@pytest.fixture
def fake():
    return FakeSpotify()


@pytest.fixture
def make_client(conn, fake):
    clients = []

    def make(claims=None, http=None, clock=None, **changes):
        def verify(token, audience):
            assert audience == SETTINGS.base_url
            if token != "good":
                raise ValueError("bad signature")
            return claims or {"email": SCHEDULER, "email_verified": True}
        settings = replace(SETTINGS, database_url=TEST_URL, **changes)
        client = TestClient(create_app(settings, fake.client, verify, http or fake.http,
                                       lambda: "storage-token", *([clock] if clock else [])),
                            base_url=SETTINGS.base_url, follow_redirects=False)
        client.__enter__()
        clients.append(client)
        return client
    yield make
    for client in clients:
        client.__exit__(None, None, None)


def log_in(client):
    start = client.get("/auth/start")
    state = re.search(r"state=([^&]+)", start.headers["location"]).group(1)
    return client.get(f"/auth/callback?code=abc&state={state}")


PRIVATE = ["/", "/top/tracks", "/rhythm", "/search?q=a", "/status", "/track/1", "/share/track/1",
           "/art/track/1", "/nope"]


@pytest.mark.parametrize("path", PRIVATE)
def test_everything_is_closed_without_a_login(make_client, path):
    response = make_client().get(path)
    assert (response.status_code, response.headers["location"]) == (303, "/login")


@pytest.mark.parametrize("path", ["/import", "/sync", "/backup", "/disconnect"])
def test_actions_need_a_login_and_a_same_site_request(make_client, path):
    client = make_client()
    assert client.post(path, headers=ORIGIN).status_code == 401
    log_in(client)
    assert client.post(path).status_code == 403
    assert client.post(path, headers={"Origin": "https://evil.example"}).status_code == 403


def test_owner_login_asks_for_one_scope_and_saves_the_connection(make_client, conn, fake):
    client = make_client()
    location = client.get("/auth/start").headers["location"]
    assert "scope=user-read-recently-played&" in location and "show_dialog=true" in location
    assert log_in(client).headers["location"] == "/"
    assert client.get("/").status_code == 200
    assert conn.execute("SELECT status FROM spotify_auth").fetchone()["status"] == "active"
    client.post("/logout", headers=ORIGIN)
    assert client.get("/").status_code == 303


def test_another_spotify_account_is_refused(make_client, conn, fake):
    fake.user_id = "stranger"
    client = make_client()
    response = log_in(client)
    assert response.status_code == 403 and "stranger" in response.text
    assert client.get("/").status_code == 303
    assert conn.execute("SELECT count(*) AS n FROM spotify_auth").fetchone()["n"] == 0


def test_no_allowed_user_means_nobody(make_client):
    client = make_client(allowed_spotify_user_id="")
    assert log_in(client).status_code == 403


def test_login_state_must_match_and_works_once(make_client):
    client = make_client()
    assert client.get("/auth/callback?code=abc&state=").status_code == 400
    client.get("/auth/start")
    assert client.get("/auth/callback?code=abc&state=wrong").status_code == 400
    assert client.get("/").status_code == 303


def test_changing_the_allowed_user_ends_old_sessions(make_client):
    client = make_client()
    log_in(client)
    other = make_client(allowed_spotify_user_id="someone-else")
    other.cookies = client.cookies
    assert other.get("/").status_code == 303


def test_dev_login_is_off_by_default_and_impossible_in_production(make_client):
    assert make_client().post("/auth/dev", headers=ORIGIN).status_code == 404
    with pytest.raises(RuntimeError, match="DEV_LOGIN"):
        replace(SETTINGS, base_url="https://tally.example", dev_login=True).validate()
    with pytest.raises(RuntimeError, match="BASE_URL"):
        replace(SETTINGS, base_url="http://localhost:8000").validate()
    with pytest.raises(RuntimeError, match="SESSION_SECRET"):
        Settings(database_url="", dev_login=True).validate()


@pytest.mark.parametrize("url", ["", "s3cret", "psql 'postgresql://u:s3cret@h/db'",
                                 "'postgresql://u:s3cret@h/db'", "postgresql://u:s3cret x@h/db"])
def test_bad_connection_string_is_refused_without_quoting_it(url):
    with pytest.raises(RuntimeError, match="DATABASE_URL") as caught:
        replace(SETTINGS, database_url=url).validate()
    shown = "".join(traceback.format_exception(caught.value))
    assert "s3cret" not in shown


def test_production_cookie_flags(make_client):
    client = make_client(base_url="https://tally.example")
    cookie = client.get("/auth/start").headers["set-cookie"].lower()
    assert cookie.startswith("__host-tally=")
    assert all(flag in cookie for flag in ("secure", "httponly", "samesite=lax", "path=/"))


# --- scheduled sync -----------------------------------------------------------------------

def test_scheduled_sync(make_client, fake):
    client = make_client()
    log_in(client)
    fake.items = api_items(utc("2026-03-01T10:00:00"), 3)
    call = lambda token: client.post("/internal/sync", headers={"Authorization": f"Bearer {token}"})
    assert call("bad").status_code == 403
    assert client.post("/internal/sync").status_code == 403
    assert call("good").json() == {"ok": True, "new": 3, "possible_gap": False}
    assert call("good").json()["new"] == 0
    fake.token_error = "invalid_grant"
    assert call("good").status_code == 500
    assert "Reconnect Spotify" in client.get("/").text


@pytest.mark.parametrize("claims", [{"email": "other@example.com", "email_verified": True},
                                    {"email": SCHEDULER}, {"email": SCHEDULER, "email_verified": False}])
def test_only_the_scheduler_account_may_trigger_the_sync(make_client, claims):
    client = make_client(claims)
    for path in ("/internal/sync", "/internal/backup"):
        assert client.post(path, headers={"Authorization": "Bearer good"}).status_code == 403


def test_scheduled_sync_is_closed_when_not_configured(make_client):
    client = make_client(scheduler_service_account="")
    assert client.post("/internal/sync", headers={"Authorization": "Bearer good"}).status_code == 403


# --- pages --------------------------------------------------------------------------------

def test_import_through_the_form_and_every_page(make_client, conn):
    client = make_client()
    log_in(client)
    assert "Nothing counted yet" in client.get("/").text
    rows = [play(f"202{y}-0{m}-05T14:00:00Z", title="שיר <b>&", artist="להקה")
            for y in range(1, 6) for m in range(1, 9)]
    upload = client.post("/import", headers=ORIGIN, files=[("files", as_file(rows))])
    assert upload.headers["location"] == "/status"
    assert "Imported 40 new plays." in client.get("/status").text
    assert "Imported 40" not in client.get("/status").text  # the message is shown once
    for path in ("/?range=all", "/?range=all&by=minutes", "/top/tracks?range=all", "/top/artists?range=all",
                 "/top/albums?range=custom&from=2021-01-01&to=2025-12-31", "/rhythm?range=all",
                 "/rhythm?range=custom&from=2024-01-01&to=2024-12-31", "/search?q=שיר",
                 "/track/1", "/artist/1", "/album/1", "/share/track/1", "/share/artist/1", "/share/album/1"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "<b>&" not in response.text, path
    page = client.get("/track/1").text
    assert ">40</dd>" in page and ">120</dd>" in page and "5 Jan 2021, 16:00" in page
    for path in ("/track/999", "/genre/1", "/top/genres", "/share/x/1", "/track/abc"):
        assert client.get(path).status_code == 404, path
    assert client.get("/top/tracks?page_number=x").status_code == 400


def test_bad_upload_and_bad_range_are_explained(make_client, conn):
    client = make_client()
    log_in(client)
    client.post("/import", headers=ORIGIN, files=[("files", ("a.json", b"nope"))])
    assert "a.json is not valid JSON" in client.get("/status").text
    run_import(conn, [as_file([play("2024-01-05T14:00:00Z")])])
    assert "The start date is after the end date" in client.get(
        "/?range=custom&from=2024-02-02&to=2024-01-01").text


def test_art_is_proxied_only_from_spotify_hosts(make_client, conn, fake):
    client = make_client()
    log_in(client)
    fake.items = [api_item(utc("2026-03-01T10:00:00"))]
    client.post("/sync", headers=ORIGIN)
    fake.responses = [httpx.Response(200, content=b"\xff\xd8", headers={"content-type": "image/jpeg"})]
    assert client.get("/art/track/1").content == b"\xff\xd8"
    fake.responses = [httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"})]
    assert client.get("/art/track/1").status_code == 502
    before = len(fake.requests)
    for url in ("https://evil.example/x", "http://i.scdn.co/x", "https://i.scdn.co.evil.example/x"):
        conn.execute("UPDATE albums SET cover_large_url = %s", (url,))
        assert client.get("/art/track/1").status_code == 404
    assert len(fake.requests) == before


def test_backup_by_button_and_by_scheduler(make_client, conn):
    client = make_client()
    log_in(client)
    assert "Weekly backup" not in client.get("/status").text  # hidden until it is set up
    storage = FakeStorage()
    client = make_client(backup_bucket="my-backups", http=storage.http)
    log_in(client)
    assert "No backup yet" in client.get("/status").text
    assert client.post("/backup", headers=ORIGIN).status_code == 303
    page = client.get("/status").text
    assert "Backup saved: 0 plays." in page and "Last backup:" in page
    good = {"Authorization": "Bearer good"}
    assert client.post("/internal/backup").status_code == 403
    assert client.post("/internal/backup", headers=good).json() == {"ok": True, "plays": 0}
    storage.status = 503
    assert client.post("/internal/backup", headers=good).status_code == 500
    assert "The last backup failed" in client.get("/").text


def test_disconnect_button(make_client, conn, fake):
    client = make_client()
    log_in(client)
    fake.items = api_items(utc("2026-03-01T10:00:00"), 3)
    client.post("/sync", headers=ORIGIN)
    client.post("/disconnect", headers=ORIGIN, data={"delete_api_plays": "true"})
    assert conn.execute("SELECT count(*) AS n FROM plays").fetchone()["n"] == 0
    assert "not connected" in client.get("/status").text


def test_security_headers(make_client):
    headers = make_client().get("/login").headers
    assert "default-src 'self'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("value,expected", [(0, 1), (1, 1), (1.4, 2), (3, 3), (7, 8), (9.5, 10), (11, 12),
                                            (10_641, 12_000), (99, 100), (999.5, 1000)])
def test_nice_max(value, expected):
    assert nice_max(value) == expected


def test_home_screen_files_load_without_a_login(make_client):
    client = make_client()
    assert "/static/app.webmanifest" in client.get("/login").text
    manifest = client.get("/static/app.webmanifest")
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    for icon in manifest.json()["icons"]:
        image = client.get(icon["src"])
        assert image.status_code == 200 and image.content.startswith(b"\x89PNG")


def test_the_last_view_is_remembered_but_the_address_wins(make_client):
    client = make_client()
    log_in(client)
    client.cookies.set("tally_view", "range%3Dall%26by%3Dminutes")
    chosen = re.findall(r'aria-current="true">([^<]+)<', client.get("/rhythm").text)
    assert chosen == ["All", "Minutes"]
    assert re.findall(r'aria-current="true">([^<]+)<', client.get("/rhythm?range=6m").text) == ["6M", "Streams"]
    client.cookies.set("tally_view", "range%3Dcustom%26from%3Dnonsense")
    page = client.get("/rhythm")
    assert page.status_code == 200 and "Pick a start date" not in page.text


def test_new_plays_show_at_once_although_results_are_cached(make_client, fake):
    client = make_client()
    log_in(client)
    assert "Nothing counted yet" in client.get("/").text
    fake.items = api_items(utc("2024-01-05T14:00:00"), 3)
    client.post("/internal/sync", headers={"Authorization": "Bearer good"})
    assert "<b>3</b> streams" in client.get("/?range=all").text


def test_versioned_files_are_kept_and_others_are_checked(make_client):
    client = make_client()
    page = client.get("/login").text
    versioned = re.search(r'href="(/static/app\.css\?v=[0-9a-f]+)"', page).group(1)
    assert "immutable" in client.get(versioned).headers["cache-control"]
    assert client.get("/static/app.css").headers["cache-control"] == "no-cache"
    assert client.get("/static/app.css?v=old").headers["cache-control"] == "no-cache"
    worker = client.get("/sw.js")
    assert versioned.split("=")[1] in worker.text and "__VERSION__" not in worker.text


def test_long_song_lists_grow_in_steps(make_client, conn):
    rows = [play(f"2024-01-05T{i // 60:02d}:{i % 60:02d}:00Z", title=f"Song {i}") for i in range(130)]
    run_import(conn, [as_file(rows)])
    client = make_client()
    log_in(client)
    artist = conn.execute("SELECT artist_id FROM artists").fetchone()["artist_id"]
    for address, count, more in ((f"/artist/{artist}", 10, "songs=60"), (f"/artist/{artist}?songs=60", 60, "songs=110"),
                                 (f"/artist/{artist}?songs=160", 130, None)):
        page = client.get(address).text
        assert page.count('href="/track/') == count
        assert (more in page) if more else "Show 50 more" not in page
