"""End-to-end checks in Chromium. Skipped when Playwright or a browser is not available."""
import io
import json
import os
import socket
import threading
import time
import zipfile
from dataclasses import replace

import pytest

from app.main import create_app

from .conftest import TEST_URL, play
from .fake_spotify import SETTINGS, FakeSpotify

sync_api = pytest.importorskip("playwright.sync_api")
Image = pytest.importorskip("PIL.Image")
uvicorn = pytest.importorskip("uvicorn")


@pytest.fixture
def page(conn):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    fake = FakeSpotify()
    settings = replace(SETTINGS, database_url=TEST_URL, base_url=base, dev_login=True)
    server = uvicorn.Server(uvicorn.Config(create_app(settings, fake.client, outside_http=fake.http),
                                           port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH"))
        except sync_api.Error:
            pytest.skip("no browser: run `playwright install chromium` or set CHROME_PATH")
        page = browser.new_page(base_url=base, viewport={"width": 390, "height": 800},
                                accept_downloads=True)
        page.problems = []
        page.on("pageerror", lambda e: page.problems.append(str(e)))
        page.on("console", lambda m: page.problems.append(m.text) if m.type == "error" else None)
        page.goto("/login")
        page.click("text=Enter without Spotify")
        yield page
        browser.close()
    server.should_exit = True
    thread.join()


def upload(page, files):
    page.goto("/status")
    page.set_input_files("input[type=file]", files)
    page.click("#import button")


def test_browser_strips_private_fields_then_imports_and_makes_a_card(page, conn):
    rows = [play(f"2024-0{m}-05T14:00:00Z", title="שיר ארוך עם שם שלא נגמר " * 4, artist="להקה")
            for m in range(1, 9)]
    rows.append(play("2024-09-05T14:00:00Z", title=None, artist=None, album=None,
                     episode_name="Secret podcast", spotify_episode_uri="spotify:episode:1"))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Data/Streaming_History_Audio_2024_0.json", json.dumps(rows))

    sent = []

    def capture(route):
        sent.append(route.request.post_data_buffer)
        route.continue_()
    page.route("**/import", capture)
    upload(page, {"name": "my_spotify_data.zip", "mimeType": "application/zip", "buffer": buffer.getvalue()})
    page.wait_for_selector("text=Imported 8 new plays.")
    body = sent[0]
    with zipfile.ZipFile(io.BytesIO(body[body.index(b"PK\x03\x04"):body.rindex(b"\r\n--")])) as archive:
        content = "".join(archive.read(n).decode() for n in archive.namelist())
    assert "שיר" in content
    for private in ("203.0.113", "conn_country", "platform", "Secret podcast"):
        assert private not in content

    # Hebrew names read right-to-left, stay on the left edge and do not widen the page.
    page.goto("/?range=all")
    title = page.locator(".ledger .nm").first
    assert title.evaluate("e => getComputedStyle(e).direction") == "rtl"
    assert title.evaluate("e => getComputedStyle(e).textAlign") == "left"
    for path in ("/?range=all", "/top/tracks?range=all", "/rhythm?range=all", "/track/1", "/status"):
        page.goto(path)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), path

    page.goto("/share/track/1")
    page.wait_for_selector("#card[data-ready]")
    with page.expect_download() as download:
        page.click("#download")
    image = Image.open(download.value.path())
    assert (image.format, image.size) == ("PNG", (1080, 1350))
    assert download.value.suggested_filename.endswith(".png")
    assert page.problems == []


def test_import_problems_are_explained(page):
    upload(page, {"name": "a.json", "mimeType": "application/json", "buffer": b"{broken"})
    page.wait_for_selector("text=a.json is not valid JSON. Nothing was imported.")
    old = json.dumps([{"endTime": "2024-01-01 10:00", "msPlayed": 5}]).encode()
    upload(page, {"name": "StreamingHistory0.json", "mimeType": "application/json", "buffer": old})
    page.wait_for_selector("text=Request \"Extended streaming history\"")
