"""End-to-end checks in Chromium. Skipped when Playwright or a browser is not available."""
import io
import json
import os
import socket
import threading
import time
import zipfile
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from app.config import LOCAL_TZ
from app.importer import run_import
from app.main import create_app

from .conftest import TEST_URL, as_file, play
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
    app = create_app(settings, fake.client, outside_http=fake.http)
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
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
        page.set_default_timeout(8000)
        page.problems, page.app = [], app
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


def fill(page, conn):
    """Six plays, imported behind the app's back, so its memory is cleared like after an import."""
    run_import(conn, [as_file([play(f"2024-0{m}-05T14:00:00Z") for m in range(1, 7)])])
    page.app.state.cache.clear()


SAVED_PAGES = """const saved_pages = async () => {
  const found = [];
  for (const name of await caches.keys()) if (name.startsWith("pages-"))
    found.push(...(await (await caches.open(name)).keys()).map((request) => request.url));
  return found;
};"""


def until(page, check):
    """Waits for an async condition that is given as a JavaScript function."""
    for _ in range(80):
        if page.evaluate(f"async () => {{ {SAVED_PAGES} return !!(await ({check})()); }}"):
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"never true: {check}")


def test_tabs_change_without_a_reload_and_keep_the_chosen_view(page, conn):
    fill(page, conn)
    page.goto("/")
    page.evaluate("window.sameDocument = true")
    page.click(".filters >> text=All")
    page.wait_for_selector(".hero >> text=All time")
    page.click(".filters >> text=Minutes")
    page.click(".tabs >> text=Rhythm")
    page.wait_for_selector("text=Minutes by hour of day")
    page.click(".tabs >> text=Search")
    page.wait_for_selector("h1 >> text=Search")
    page.click(".tabs >> text=Top")
    page.wait_for_selector("h1 >> text=Top tracks")
    assert "range=all" in page.url and "by=minutes" in page.url
    page.click(".ledger a")
    page.wait_for_selector(".facts")
    page.go_back()
    page.wait_for_selector("h1 >> text=Top tracks")
    assert page.evaluate("window.sameDocument") is True
    page.goto("/")  # the next launch, from the home screen address
    page.wait_for_selector(".hero >> text=All time")
    assert page.problems == []


def test_next_launch_shows_the_saved_page_first_and_then_new_numbers(page, conn):
    fill(page, conn)
    page.goto("/?range=all&by=streams")
    until(page, """async () => (await navigator.serviceWorker.ready)
        && !!(await saved_pages()).find((address) => address.endsWith(":" + location.port + "/"))""")
    # Other views are loaded ahead of time, but "/" keeps the chosen one.
    until(page, "async () => (await saved_pages()).length >= 8")
    assert "<p class=\"over\">All time</p>\n  <h1><b>6</b> streams" in page.evaluate(
        "async () => (await caches.match('/')).text()")
    run_import(conn, [as_file([play("2024-09-05T14:00:00Z")], "Streaming_History_Audio_2024_1.json")])
    page.app.state.cache.clear()  # what a sync or import in the app does
    page.goto("/", wait_until="commit")
    page.wait_for_selector(".hero b")
    page.wait_for_function("() => document.querySelector('.hero b').textContent === '7'")

    page.goto("/status")
    page.click("text=Log out")
    page.wait_for_selector("text=Log in with Spotify")
    until(page, "async () => (await saved_pages()).length === 0")
    page.goto("/")
    page.wait_for_selector("text=Log in with Spotify")
    assert page.problems == []


def test_expired_login_never_leaves_the_old_page_on_screen(page, conn):
    fill(page, conn)
    page.goto("/?range=all")
    page.wait_for_function("() => navigator.serviceWorker.ready.then(() => true)")
    page.goto("/?range=all")  # now through the service worker
    assert page.evaluate("!!navigator.serviceWorker.controller")
    page.context.clear_cookies(name="tally")
    page.goto("/?range=all")
    page.wait_for_selector("text=Log in with Spotify")


def test_month_story_opens_once_as_new_and_makes_a_card(page, conn):
    today = datetime.now(LOCAL_TZ).date().replace(day=1)
    last = (today - timedelta(days=1)).replace(day=1)
    run_import(conn, [as_file([
        play(f"{last - timedelta(days=20)}T10:00:00Z", title="Earlier", artist="Earlier", album="Earlier"),
        *(play(f"{last:%Y-%m}-{1 + i % 25:02d}T{8 + i % 9:02d}:{i:02d}:00Z", title=f"שיר {i % 7}",
               artist=f"Artist {i % 6}", album=f"Album {i % 6}") for i in range(40))])])
    page.app.state.cache.clear()
    page.goto("/?range=all")
    page.click(".recap-row.new")
    page.click(".month:has(em)")
    for title in ("Your month in music", "In total", "Top tracks", "Top artists", "Top albums", "Busiest day",
                  "Peak hour", "New artists", "Compared with"):
        page.wait_for_selector(f".slide h2 >> text={title}")
        assert page.evaluate("(e => e.scrollHeight <= e.clientHeight)(document.querySelector('.slide .body'))"), title
        page.mouse.click(300, 400)
    page.wait_for_selector("canvas[data-ready]")
    with page.expect_download() as download:
        page.click("text=Download")
    image = Image.open(download.value.path())
    assert (image.format, image.size) == ("PNG", (1080, 1920))
    page.mouse.click(40, 400)
    page.wait_for_selector(".slide h2 >> text=Compared with")
    page.click(".shut")
    page.wait_for_selector(".month em", state="detached")
    assert page.locator("dialog").count() == 0 and page.url.endswith("/months")

    page.click(".month[data-month]")  # the back button closes the story and stays on the grid
    page.wait_for_selector("dialog")
    page.go_back()
    page.wait_for_selector("dialog", state="detached")
    assert page.url.endswith("/months")
    page.go_back()
    page.wait_for_selector(".three ~ .recap-row:not(.new)")
    assert page.problems == []


def test_milestone_card_leads_to_the_milestone_and_then_goes(page, conn):
    today = datetime.now(LOCAL_TZ).date()
    run_import(conn, [as_file([play(f"{today - timedelta(days=1 + i // 3)}T1{i % 3}:00:00Z", title=f"שיר {i % 2}",
                                    artist="להקה") for i in range(60)])])
    conn.execute("DELETE FROM milestone_views")  # as if the plays came from syncs
    last_month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    conn.execute("INSERT INTO recap_views (month) VALUES (%s)", (last_month,))
    page.app.state.cache.clear()
    page.goto("/?range=all")
    page.click(".recap-row.new")
    page.wait_for_selector("details[open] .when em")
    page.wait_for_function("() => document.querySelector('#milestones').getBoundingClientRect().top < 200")
    assert page.locator(".tabs [aria-current]").inner_text() == "Rhythm"
    page.click("#milestones .seg a >> text=Artists")
    page.wait_for_selector("#milestones .c >> text=1 artist")
    page.click(".tabs a >> text=Home")
    page.wait_for_selector(".hero b")
    page.wait_for_selector(".recap-row.new", state="detached")
    page.click(".tabs a >> text=Rhythm")
    page.click(".stat:has-text('Busiest day')")
    page.wait_for_selector("text=What you played")
    assert page.evaluate("document.documentElement.scrollWidth") == 390
    assert page.problems == []


def test_back_skips_filters_and_returns_to_the_same_place_without_a_fade(page, conn):
    today = datetime.now(LOCAL_TZ).date()
    run_import(conn, [as_file([play(f"{today - timedelta(days=1 + i % 9)}T10:{i:02d}:00Z", title=f"Song {i}",
                                    artist=f"Artist {i % 9}") for i in range(40)])])
    page.app.state.cache.clear()
    page.goto("/rhythm?range=all")
    page.evaluate("scrollTo(0, 60)")
    page.click(".more")
    page.wait_for_selector("#milestones")
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    place = page.evaluate("scrollY")
    assert place > 200
    for label in ("Artists", "Tracks", "Artists"):
        page.click(f"#milestones .seg a >> text={label}")
        page.wait_for_selector(f"#milestones .seg [aria-current] >> text={label}")
    assert page.evaluate("scrollY") > 200 and page.url.endswith("/records?kind=artist")
    page.evaluate("""() => { window.fades = 0; const real = Element.prototype.animate;
        Element.prototype.animate = function (...a) { window.fades++; return real.apply(this, a); }; }""")
    page.go_back()  # one step, not one for each tap
    page.wait_for_selector("h1 >> text=Rhythm")
    page.wait_for_function("() => scrollY === 60")
    assert page.evaluate("[window.fades, history.scrollRestoration]") == [0, "auto"]
    page.go_forward()
    page.wait_for_selector("#milestones .seg [aria-current] >> text=Artists")
    assert page.problems == []


def test_a_slow_filter_keeps_the_page_and_the_place(page, conn):
    today = datetime.now(LOCAL_TZ).date()
    run_import(conn, [as_file([play(f"{today - timedelta(days=1 + i % 9)}T10:{i:02d}:00Z", title=f"Song {i}",
                                    artist=f"Artist {i % 9}") for i in range(40)])])
    page.app.state.cache.clear()
    page.goto("/records")
    page.evaluate("scrollTo(0, 300)")
    page.route("**/records?kind=artist", lambda route: (time.sleep(0.5), route.continue_()))
    page.evaluate("""() => { window.seen = []; const look = () => {
        seen.push([scrollY, !!document.querySelector('.skeleton')]); requestAnimationFrame(look); }; look(); }""")
    page.click("#milestones .seg a >> text=Artists")
    page.wait_for_selector("main.waiting")
    page.wait_for_selector("#milestones .seg [aria-current] >> text=Artists")
    assert page.locator("main.waiting").count() == 0
    place = page.evaluate("seen[0][0]")
    assert place > 200
    assert page.evaluate("seen.every(([y, blank]) => y === seen[0][0] && !blank)")
    assert page.problems == []


def test_month_tiles_with_covers_are_square_and_iphone_saves_through_the_share_sheet(page, conn):
    last = (datetime.now(LOCAL_TZ).date().replace(day=1) - timedelta(days=1)).replace(day=1)
    run_import(conn, [as_file([play(f"{last:%Y-%m}-{1 + i % 25:02d}T10:{i:02d}:00Z") for i in range(31)])])
    conn.execute("UPDATE albums SET cover_url = %(u)s, cover_large_url = %(u)s", {"u": "https://i.scdn.co/image/a"})
    page.app.state.cache.clear()
    cover = io.BytesIO()
    Image.new("RGB", (640, 640), "purple").save(cover, "PNG")
    for address in ("https://i.scdn.co/**", "**/art/**"):
        page.route(address, lambda route: route.fulfill(body=cover.getvalue(), content_type="image/png"))
    page.add_init_script("""Object.defineProperty(navigator, "userAgent", { value: "iPhone" });
        navigator.canShare = () => true;
        navigator.share = async ({ files }) => { window.shared = files[0].name; };""")
    page.goto("/months")
    page.wait_for_function("() => document.querySelector('img.pic')?.naturalWidth === 640")
    width, height = page.evaluate("(({ width, height }) => [width, height])(document.querySelector('img.pic').getBoundingClientRect())")
    assert abs(width - height) < 1
    page.click(".month:has(em)")
    page.wait_for_selector(".slide")
    for _ in range(2):
        page.mouse.click(300, 400)
    assert page.inner_text(".first .count").split() == ["31", "streams"]
    while not page.locator("canvas").count():
        page.mouse.click(300, 400)
    page.click("text=Save or share")
    assert page.evaluate("window.shared") == f"Tally {last:%B %Y}.png"
    assert not page.locator("[data-save]").is_visible()

    page.goto("/share/track/1")
    page.click("text=Save or share")
    page.wait_for_function("() => window.shared === 'Song A.png'")
    assert page.problems == []
