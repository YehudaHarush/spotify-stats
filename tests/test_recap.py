from datetime import date

import pytest

from app import recap
from app.importer import run_import

from .conftest import as_file, play, utc
from .fake_spotify import api_items
from .test_web import ORIGIN, fake, log_in, make_client  # noqa: F401 (fixtures)

NOW = utc("2026-12-31T21:59:00")  # 23:59 in Israel, the last minute of December


def load(conn, *rows):
    run_import(conn, [as_file(list(rows))])


def test_story_numbers_and_month_borders_are_in_israel_time(conn):
    load(conn,
         play("2026-09-10T10:00:00Z", artist="Old", title="Old", album="Old"),
         play("2026-10-31T21:59:59Z", title="Before"),                 # still October in Israel
         play("2026-10-31T22:00:00Z", 60_000),                         # 1 November, 00:00
         play("2026-11-14T18:10:00Z"), play("2026-11-14T18:20:00Z"),
         play("2026-11-20T10:00:00Z", artist="Fresh", title="F", album="F"),
         play("2026-11-20T10:01:00Z", 5_000, artist="Skipped", title="S", album="S"),
         play("2026-11-21T10:00:00Z", artist="Old", title="Old", album="Old"),
         play("2026-11-30T22:00:00Z", title="After"))                  # 1 December, 00:00
    m = recap.story(conn, date(2026, 11, 1))
    assert (m["name"], m["year"], m["streams"], m["sparse"]) == ("November", 2026, 5, True)
    assert m["minutes"] == pytest.approx((60 + 4 * 180 + 5) / 60)
    assert len(m["days"]) == 30 and (m["days"][0], m["days"][13], sum(m["days"])) == (1, 2, 5)
    assert (m["hours"][0], m["hours"][20], sum(m["hours"])) == (1, 2, 5)
    assert m["firstWeekday"] == 0  # 1 November 2026 is a Sunday
    assert (m["tracks"][0]["name"], m["tracks"][0]["streams"]) == ("Song A", 3)
    assert ([a["name"] for a in m["fresh"]], m["freshCount"]) == (["Fresh"], 1)  # a skip is not a stream
    assert m["prev"] == {"name": "October", "streams": 1, "minutes": 3, "artistCount": 1}
    assert m["since"] is None
    assert recap.story(conn, date(2026, 8, 1)) is None


def test_without_imported_history_nothing_unfair_is_claimed(make_client, conn, fake):  # noqa: F811
    client = make_client()
    log_in(client)
    for start in ("2026-12-30T10:00:00", "2027-01-05T10:00:00", "2027-02-05T10:00:00"):
        fake.items = api_items(utc(start), 3)
        client.post("/sync", headers=ORIGIN)
    december, january, february = (recap.story(conn, d) for d in
                                   (date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)))
    assert (december["since"], december["prev"], december["fresh"]) == ("30 December", None, [])
    assert (january["since"], january["prev"], january["fresh"]) == (None, None, [])
    assert february["prev"]["name"] == "January" and february["fresh"] == []


def test_grid_states_and_new(conn):
    load(conn, play("2025-03-10T10:00:00Z"), play("2026-10-10T10:00:00Z"), play("2026-11-10T10:00:00Z", 1000),
         play("2026-12-10T10:00:00Z"), play("2026-12-10T11:00:00Z", album="Best", title="B"),
         play("2026-12-10T12:00:00Z", album="Best", title="C"))
    seen = recap.months(conn, NOW)
    assert (seen["latest"]["month"], seen["is_new"]) == (date(2026, 10, 1), False)
    grid = recap.year_grid(seen, None)
    assert [t["state"] for t in grid["tiles"]] == ["empty"] * 9 + ["open", "empty", "locked"]
    assert (grid["year"], grid["older"], grid["newer"], grid["ready"]) == (2026, 2025, None, date(2027, 1, 1))

    seen = recap.months(conn, utc("2026-12-31T22:00:00"))  # midnight: December opens
    assert seen["is_new"] and seen["latest"]["month"] == date(2026, 12, 1)
    assert (seen["latest"]["album"], seen["latest"]["streams"]) == ("Best", 3)
    grid = recap.year_grid(seen, None)
    assert grid["year"] == 2026 and grid["newer"] == 2027 and grid["tiles"][11]["is_new"]
    assert [t["state"] for t in recap.year_grid(seen, 2027)["tiles"]] == ["locked"] + ["ahead"] * 11
    assert recap.year_grid(seen, 1)["year"] == 2025
    recap.mark_opened(conn, date(2026, 12, 1))
    recap.mark_opened(conn, date(2026, 12, 1))
    assert not recap.months(conn, utc("2026-12-31T22:00:00"))["is_new"]


def test_pages_open_at_midnight_and_the_home_card_moves_after_opening(make_client, conn):  # noqa: F811
    moment = [NOW]
    client = make_client(clock=lambda: moment[0])
    assert client.get("/months").headers["location"] == "/login"
    assert client.get("/months/2026-11").status_code == 303
    assert client.post("/months/2026-11/opened", headers=ORIGIN).status_code == 401
    log_in(client)
    assert client.get("/months").status_code == 200  # no plays at all
    load(conn, play("2026-12-10T10:00:00Z"))
    client.app.state.cache.clear()
    assert "December is ready on Jan 1" in client.get("/?range=all").text
    assert "Ready on Jan 1" in client.get("/months").text
    assert client.get("/months/2026-12").status_code == 404
    assert client.post("/months/2026-12/opened", headers=ORIGIN).status_code == 404

    moment[0] = utc("2026-12-31T22:00:00")
    assert "<em>New</em>" in client.get("/months").text
    client.app.state.cache.clear()
    home = client.get("/?range=all").text
    assert "December is ready" in home and home.index("recap-row new") < home.index('class="filters"')
    assert client.get("/months/2026-12").json()["streams"] == 1
    assert client.post("/months/2026-12/opened", headers=ORIGIN).status_code == 204
    home = client.get("/?range=all").text
    assert "Latest: December 2026" in home and home.index('class="recap-row"') > home.index('class="hero"')
    for bad in ("2026-13", "2026-1", "nope", "2026-10", "2027-01"):
        assert client.get(f"/months/{bad}").status_code == 404, bad
