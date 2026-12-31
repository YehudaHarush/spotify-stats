from datetime import date, timedelta

from app import records
from app.importer import run_import

from .conftest import as_file, play, utc
from .fake_spotify import api_item
from .test_web import ORIGIN, fake, log_in, make_client  # noqa: F401 (fixtures)

NOW = utc("2026-12-20T18:00:00")


def load(conn, *rows):
    run_import(conn, [as_file(list(rows))])


def days(first: str, count: int, **extra) -> list[dict]:
    start = date.fromisoformat(first)
    return [play(f"{start + timedelta(days=n)}T10:00:00Z", **extra) for n in range(count)]


def test_streaks_follow_israeli_days_and_break_after_one_missed_day(conn):
    load(conn,
         play("2026-11-30T22:30:00Z"),            # 1 December, 00:30 in Israel
         play("2026-12-01T21:59:00Z"),            # still 1 December
         play("2026-12-01T22:00:00Z"),            # 2 December
         play("2026-12-03T10:00:00Z", 29_999),    # too short for a stream, so 3 December is missed
         *days("2026-12-04", 5), *days("2026-12-15", 5))
    seen = records.by_day(conn, NOW)              # nothing played yet on the 20th
    assert (seen["current"]["from"], seen["current"]["days"]) == (date(2026, 12, 15), 5)
    # Equal to the older streak, which keeps the record.
    assert (seen["longest"]["from"], seen["longest"]["to"]) == (date(2026, 12, 4), date(2026, 12, 8))
    assert (seen["busiest"]["day"], seen["busiest"]["streams"]) == (date(2026, 12, 1), 2)
    assert seen["since"] == date(2026, 12, 1)
    strip = {d["day"].day: d["state"] for d in seen["strip"] if d["day"].month == 12}
    assert [strip[n] for n in (2, 3, 4, 14, 15, 19, 20)] == [
        "played", "miss", "played", "miss", "run", "run", "none"]
    assert seen["strip"][0]["state"] == "none"    # before the first play nothing was missed

    assert records.by_day(conn, utc("2026-12-20T21:59:00"))["current"]["days"] == 5
    assert records.by_day(conn, utc("2026-12-20T22:00:00"))["current"] is None


def test_no_plays(conn):
    assert records.by_day(conn, NOW) is None
    assert records.news(conn, NOW) is None


def test_records_of_tracks_and_artists(conn):
    load(conn,
         *days("2026-01-01", 4, title="A", artist="One"),
         # The same artist goes on with another song: a longer streak for the artist only.
         *days("2026-01-05", 3, title="B", artist="One"),
         *(play(f"2026-03-0{1 + n // 4}T1{n % 4}:00:00Z", title="Quick", artist="Two") for n in range(10)),
         *(play(f"2026-02-{1 + n:02d}T10:00:00Z", title="Slow", artist="Three") for n in range(0, 24, 2)))
    found = records.bests(conn)
    assert (found["artist_streak"]["name"], found["artist_streak"]["days"]) == ("One", 7)
    assert (found["track_streak"]["name"], found["track_streak"]["days"]) == ("A", 4)
    assert (found["repeat"]["name"], found["repeat"]["day"], found["repeat"]["streams"]) == (
        "Quick", date(2026, 3, 1), 4)
    assert (found["fastest"]["name"], found["fastest"]["days"], found["fastest"]["to"]) == (
        "Quick", 3, date(2026, 3, 3))


def test_milestones_and_what_is_coming_up(conn):
    load(conn, *(play(f"2026-12-{1 + n // 3:02d}T1{n % 3}:00:00Z", title="Now", artist="A") for n in range(48)),
         *(play(f"2026-12-01T1{n % 10}:{n % 60:02d}:30Z", title="Few", artist="B") for n in range(12)),
         *(play(f"2025-01-{1 + n:02d}T10:00:00Z", title="Forgotten", artist="C") for n in range(24)))
    seen = records.milestones(conn, "track", NOW)
    levels = {x["level"]: [(r["name"], r["day"]) for r in x["reached"]] for x in seen["levels"]}
    assert list(levels) == [100, 75, 50, 25, 10]
    assert levels[25] == [("Now", date(2026, 12, 9))] and levels[50] == []
    assert [name for name, _ in levels[10]] == ["Now", "Few", "Forgotten"]  # newest first
    # Not "Few" (under half way), and not "Forgotten" (not played lately).
    assert [(r["name"], r["left"]) for r in seen["near"]] == [("Now", 2)]


def sync(client, fake, *items):  # noqa: F811
    fake.items = list(items)
    assert client.post("/sync", headers=ORIGIN).status_code == 303


def test_home_card_is_for_new_plays_only_and_goes_after_opening(make_client, conn, fake):  # noqa: F811
    moment = [NOW]
    client = make_client(clock=lambda: moment[0])
    log_in(client)
    sync(client, fake, api_item(utc("2026-12-01T09:00:00")))
    # An import that passes 10 and 25 streams is history, not news.
    load(conn, *(play(f"2026-12-{2 + n // 4:02d}T1{n % 4}:00:00Z") for n in range(48)))
    client.app.state.cache.clear()
    conn.execute("INSERT INTO recap_views (month) VALUES ('2026-11-01')")
    assert 'recap-row new' not in client.get("/?range=all").text
    total = conn.execute("SELECT count(*) AS n FROM plays").fetchone()["n"]
    needed = 50 - total
    assert needed > 0
    sync(client, fake, *(api_item(utc(f"2026-12-19T{8 + n:02d}:00:00")) for n in range(needed + 1)))
    home = client.get("/?range=all").text
    assert "<b>50 streams</b>" in home and home.count("recap-row new") == 1
    link = home.split('class="recap-row new" href="')[1].split('"')[0].replace("&amp;", "&")
    page = client.get(link).text
    assert page.count("<em>New</em>") == 2 and "19 Dec 2026" in page
    play_id = link.rsplit("=", 1)[1]
    assert client.post(f"/records/opened/{play_id}").status_code == 403
    assert client.post(f"/records/opened/{play_id}", headers=ORIGIN).status_code == 204
    assert client.post(f"/records/opened/{play_id}", headers=ORIGIN).status_code == 204
    assert "recap-row new" not in client.get("/?range=all").text

    conn.execute("DELETE FROM milestone_views")  # never opened: gone after two weeks
    assert records.news(conn, NOW)["level"] == 50
    assert records.news(conn, NOW + timedelta(days=14)) is None


def test_one_card_and_a_new_recap_goes_first(make_client, conn, fake):  # noqa: F811
    client = make_client(clock=lambda: utc("2027-01-01T10:00:00"))
    log_in(client)
    items = [api_item(utc(f"2026-12-{27 + n // 10}T{8 + n % 10:02d}:00:00")) for n in range(25)]
    sync(client, fake, *items)
    assert records.news(conn, utc("2027-01-01T10:00:00"))["level"] == 25
    home = client.get("/?range=all").text
    assert "December is ready" in home and home.count("recap-row new") == 1
    client.post("/months/2026-12/opened", headers=ORIGIN)
    assert "<b>25 streams</b>" in client.get("/?range=all").text


def test_pages(make_client, conn):  # noqa: F811
    client = make_client(clock=lambda: NOW)
    for path in ("/records", "/days/2026-12-19"):
        assert client.get(path).headers["location"] == "/login"
    assert client.post("/records/opened/1", headers=ORIGIN).status_code == 401
    log_in(client)
    assert "Nothing counted yet" in client.get("/records").text
    assert "Current streak" not in client.get("/rhythm").text
    load(conn, *days("2026-12-17", 3, title="שיר", artist="להקה"), play("2026-12-19T12:00:00Z"),
         play("2026-12-19T13:00:00Z", 6_000, title="Skipped"))
    client.app.state.cache.clear()
    rhythm = client.get("/rhythm?range=4w").text
    assert "<b>3 <i>days</i></b>" in rhythm and 'href="/days/2026-12-19"' in rhythm
    for kind in ("track", "artist"):
        page = client.get(f"/records?kind={kind}")
        assert page.status_code == 200 and "17 Dec – 19 Dec 2026" in page.text
    day = client.get("/days/2026-12-19").text
    assert "Saturday" in day and "6 minutes. 2 songs from 2 artists." in day and "Skipped" not in day
    for bad in ("/days/2026-12-18x", "/days/nope", "/days/2026-02-30", "/days/2026-12-16", "/days/0001-01-01",
                "/days/9999-12-31", "/records?kind=album"):
        assert client.get(bad).status_code == 404, bad
    assert client.get("/records?new=x").status_code == 400


def test_long_lists_show_the_latest_and_the_full_count(conn, monkeypatch):
    monkeypatch.setattr(records, "MAX_LISTED", 2)
    load(conn, *(play(f"2026-0{song}-{1 + n:02d}T10:00:00Z", title=f"S{song}") for song in (1, 2, 3) for n in range(10)))
    ten = records.milestones(conn, "track", NOW)["levels"][-1]["reached"]
    assert [(r["name"], r["total"]) for r in ten] == [("S3", 3), ("S2", 3)]
