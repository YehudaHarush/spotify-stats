"""HTTP routes. Run with: uvicorn app.main:create_app --factory"""
import hmac
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from typing import Annotated, Callable
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import account, backup, db, recap, records, stats
from .cache import ResultCache
from .config import Settings, load_settings
from .importer import BadImport, run_import
from .spotify import SpotifyClient, SpotifyError
from .sync import run_sync, status as sync_status
from .web import HERE, VERSION, flash, hour_chart, month_chart, plural, render

log = logging.getLogger("app")

INTERNAL = {"/internal/sync", "/internal/backup"}  # called by Cloud Scheduler, which proves who it is
PUBLIC = INTERNAL | {"/login", "/auth/start", "/auth/callback", "/auth/dev", "/sw.js"}
SESSION_DAYS = 30
VIEW_COOKIE = "tally_view"  # the last time range and metric, written by app.js
PAGE_SIZE = 50
MAX_SONGS = 1000
IMAGE_HOSTS = (".scdn.co", ".spotifycdn.com")
MAX_IMAGE_BYTES = 5 * 1024 * 1024
KIND_OF = {"tracks": "track", "artists": "artist", "albums": "album"}
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' blob: data: https://*.scdn.co https://*.spotifycdn.com; "
        "style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'self'"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


def verify_google_token(token: str, audience: str) -> dict:
    """Check the signature, issuer, expiry and audience of a Google-signed OIDC token."""
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token
    return id_token.verify_oauth2_token(token, google_requests.Request(), audience)


def create_app(settings: Settings | None = None, client: SpotifyClient | None = None,
               verify_token: Callable[[str, str], dict] = verify_google_token,
               outside_http: httpx.Client | None = None,
               storage_token: Callable[[], str] = backup.google_access_token,
               clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> FastAPI:
    settings = settings or load_settings()
    settings.validate()
    client = client or SpotifyClient(settings)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # httpx logs full URLs at INFO, and the alert URL is a secret.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pool = db.make_pool(settings.database_url)
        with app.state.pool.connection() as conn:
            for name in db.migrate(conn):
                log.info("Applied migration %s", name)
        yield
        app.state.pool.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    cache = app.state.cache = ResultCache()

    def database():
        return app.state.pool.connection()

    def all_problems(conn) -> list[str]:
        saved = backup.status(conn, settings)["problem"]
        return sync_status(conn)["problems"] + ([saved] if saved else [])

    def cached(key: tuple, compute: Callable) -> dict:
        """The data of one page, from memory when nothing has changed since it was read."""
        def read() -> dict:
            with database() as conn:
                problems = cache.get(("problems",), lambda: all_problems(conn))
                return {"problems": problems, **compute(conn)}
        return cache.get(key, read)

    def is_owner(user: str | None) -> bool:
        if settings.dev_login and user == "dev":
            return True
        return bool(user and settings.allowed_spotify_user_id
                    and hmac.compare_digest(user.encode(), settings.allowed_spotify_user_id.encode()))

    # --- access control: every path needs the owner's session unless listed in PUBLIC --------

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        public = path in PUBLIC or path.startswith("/static/")
        if (request.method not in ("GET", "HEAD") and path not in INTERNAL
                and request.headers.get("origin") != settings.base_url):
            response = JSONResponse({"detail": "Cross-site request refused"}, 403)
        elif not public and not is_owner(request.session.get("user")):
            response = (RedirectResponse("/login", 303) if request.method == "GET"
                        else JSONResponse({"detail": "Log in first"}, 401))
        else:
            response = await call_next(request)
            if request.method not in ("GET", "HEAD") or path == "/auth/callback":
                cache.clear()  # syncs, imports and logins change what the pages show
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        if path.startswith("/static/") and response.status_code == 200 and (
                request.query_params.get("v") == VERSION or path.startswith("/static/fonts/")):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        response.headers.setdefault(
            "Cache-Control", "no-cache" if path.startswith("/static/") else "private, no-store")
        return response

    app.add_middleware(SessionMiddleware, secret_key=settings.session_secret, https_only=settings.is_https,
                       same_site="lax", max_age=SESSION_DAYS * 86400,
                       session_cookie="__Host-tally" if settings.is_https else "tally")

    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException):
        text = "That page does not exist." if error.status_code == 404 else str(error.detail)
        return render(request, "message.html", error.status_code, title="Nothing here"
                      if error.status_code == 404 else "That did not work", text=text)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, error: RequestValidationError):
        return render(request, "message.html", 400, title="That did not work",
                      text="The address or form has a value the app does not understand.")

    # --- login ---------------------------------------------------------------------------

    @app.get("/login")
    def login(request: Request):
        return render(request, "login.html", dev=settings.dev_login)

    @app.get("/auth/start")
    def auth_start(request: Request):
        state = secrets.token_urlsafe(24)
        request.session["oauth_state"] = state
        return RedirectResponse(client.authorize_url(state), 303)

    @app.get("/auth/callback")
    def auth_callback(request: Request, state: str = "", code: str = "", error: str = ""):
        expected = request.session.pop("oauth_state", "")
        if not expected or not hmac.compare_digest(expected.encode(), state.encode()):
            raise HTTPException(400, "The login attempt has expired. Start again from the login page.")
        if error or not code:
            raise HTTPException(400, "Spotify did not complete the login.")
        try:
            tokens = client.exchange_code(code)
            user_id = client.me(tokens["access_token"])
        except SpotifyError as problem:
            raise HTTPException(502, str(problem)) from None
        if not is_owner(user_id):
            # Shows people their own ID only. The owner needs it once, for the setup.
            raise HTTPException(403, f"This app is private. The Spotify user ID {user_id} is not "
                                     "the one set in ALLOWED_SPOTIFY_USER_ID.")
        with database() as conn:
            account.save_login(conn, settings, user_id, tokens["refresh_token"])
        request.session.clear()
        request.session["user"] = user_id
        return RedirectResponse("/", 303)

    @app.post("/auth/dev")
    def dev_login(request: Request):
        if not settings.dev_login:
            raise HTTPException(404)
        request.session["user"] = "dev"
        return RedirectResponse("/", 303)

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login", 303)

    @app.get("/sw.js")
    def service_worker():
        """Served from the root, because a service worker only controls paths below its own."""
        script = (HERE / "static" / "sw.js").read_text().replace("__VERSION__", VERSION)
        return Response(script, media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    # --- pages ---------------------------------------------------------------------------

    def read_filters(request: Request) -> dict:
        """Time range and metric, plus what the filter bar needs. They come from the address, or
        from the last choice when the address does not say."""
        q = dict(request.query_params)
        remembered = not {"range", "by"} & q.keys()
        if remembered:
            q |= dict(parse_qsl(unquote(request.cookies.get(VIEW_COOKIE, ""))[:200]))
        metric = q.get("by") if q.get("by") in stats.METRICS else "streams"
        problem = None
        try:
            period = stats.make_period(q.get("range", "4w"), q.get("from", ""), q.get("to", ""))
        except stats.BadPeriod as error:
            period, problem = stats.make_period("4w"), None if remembered else str(error)
        keep = {"range": period.key, "by": metric}
        if period.key == "custom":
            keep |= {"from": period.date_from.isoformat(), "to": period.date_to.isoformat()}
        return {"period": period, "metric": metric, "problem": problem, "ranges": stats.RANGES,
                "key": tuple(keep.values()),
                "query": lambda **change: "?" + urlencode({**keep, **change})}

    def recap_months(conn) -> dict:
        now = clock()
        return cache.get(("months", recap.month_of(now)), lambda: recap.months(conn, now))

    @app.get("/")
    def home(request: Request):
        f = read_filters(request)

        def read(conn):
            seen = stats.overview(conn, f["metric"], f["period"])
            recaps = recap_months(conn)
            return {"totals": seen["totals"], "recaps": recaps,
                    # One card at a time, and a new monthly recap goes first.
                    "milestone": None if recaps["is_new"] else cache.get(
                        ("news",), lambda: records.news(conn, clock())),
                    "tops": {plural_name: seen["tops"][kind] for plural_name, kind in KIND_OF.items()},
                    "has_data": bool(seen["totals"]["plays"]) or conn.execute(
                        "SELECT EXISTS (SELECT 1 FROM plays) AS x").fetchone()["x"]}
        return render(request, "home.html", nav="home", f=f, **cached(("home", *f["key"]), read))

    @app.get("/top/{plural_name}")
    def top(request: Request, plural_name: str, page_number: int = 1):
        if plural_name not in KIND_OF:
            raise HTTPException(404)
        f, kind = read_filters(request), KIND_OF[plural_name]
        page_number = min(max(page_number, 1), 10_000)

        def read(conn):
            rows = stats.top(conn, kind, f["metric"], f["period"], PAGE_SIZE + 1, (page_number - 1) * PAGE_SIZE)
            best = rows if page_number == 1 else stats.top(conn, kind, f["metric"], f["period"], 1)
            return {"rows": rows[:PAGE_SIZE], "best": best[0] if best else None,
                    "has_more": len(rows) > PAGE_SIZE}
        return render(request, "top.html", nav="top", f=f, kind=kind, plural_name=plural_name,
                      page_number=page_number, **cached(("top", kind, page_number, *f["key"]), read))

    def daily(conn) -> dict | None:
        now = clock()  # the day is part of the key, because a streak can end at midnight
        return cache.get(("daily", records.local_today(now)), lambda: records.by_day(conn, now))

    @app.get("/rhythm")
    def rhythm(request: Request):
        f = read_filters(request)
        return render(request, "rhythm.html", nav="rhythm", f=f, **cached(("rhythm", records.local_today(clock()), *f["key"]), lambda conn: {
            "daily": daily(conn),
            "hours": hour_chart(stats.by_hour(conn, f["period"]), f["metric"]),
            "months": month_chart(stats.by_month(conn, f["period"]), f["metric"])}))

    @app.get("/records")
    def records_page(request: Request, kind: str = "track", new: int | None = None):
        if kind not in records.LEVELS:
            raise HTTPException(404)
        now = clock()
        return render(request, "records.html", nav="rhythm", kind=kind, new=new, **cached(
            ("records", records.local_today(now), kind), lambda conn: {
                "daily": daily(conn), "bests": cache.get(("bests",), lambda: records.bests(conn)),
                "milestones": records.milestones(conn, kind, now)}))

    @app.post("/records/opened/{play_id:int}")
    def milestone_opened(play_id: int):
        if play_id >= 2**63:
            raise HTTPException(404)
        with database() as conn:
            records.mark_opened(conn, play_id)
        return Response(status_code=204)

    @app.get("/days/{text}")
    def day(request: Request, text: str):
        try:
            when = date.fromisoformat(text)
        except ValueError:
            raise HTTPException(404) from None
        if not 2000 < when.year < 2200:  # the time zone shift fails at the ends of the calendar
            raise HTTPException(404)
        found = cached(("day", when), lambda conn: {"found": records.day_page(conn, when)})
        if not found["found"]:
            raise HTTPException(404)
        return render(request, "day.html", nav="rhythm", day=when, **found)

    @app.get("/months")
    def months(request: Request, year: int | None = None):
        # The month is part of the key, so a recap opens at midnight and not when the cache expires.
        return render(request, "months.html", **cached(
            ("months page", recap.month_of(clock()), year), lambda conn: recap.year_grid(recap_months(conn), year)))

    def finished_month(text: str):
        month = recap.parse_month(text)
        if not month or month >= recap.month_of(clock()):
            raise HTTPException(404)
        return month

    @app.get("/months/{text}")
    def month_story(text: str):
        month = finished_month(text)
        with database() as conn:
            data = cache.get(("story", month), lambda: recap.story(conn, month))
        if not data:
            raise HTTPException(404)
        return JSONResponse(data)

    @app.post("/months/{text}/opened")
    def month_opened(text: str):
        with database() as conn:
            recap.mark_opened(conn, finished_month(text))
        return Response(status_code=204)

    @app.get("/search")
    def search(request: Request, q: str = ""):
        q = q.strip()[:200]
        return render(request, "search.html", nav="search", q=q, **cached(
            ("search", q), lambda conn: {"found": stats.search(conn, q) if q else None}))

    def load_entity(conn, kind: str, entity_id: int) -> dict:
        found = stats.entity(conn, kind, entity_id) if kind in stats.KINDS else None
        if not found:
            raise HTTPException(404)
        return found

    @app.get("/{kind}/{entity_id:int}")
    def entity(request: Request, kind: str, entity_id: int, songs: int = 10):
        shown, me, metric = min(max(songs, 10), MAX_SONGS), (kind, entity_id), "streams"

        def read(conn):
            item = load_entity(conn, kind, entity_id)
            tracks = stats.top(conn, "track", metric, limit=shown + 1, within=me) if kind != "track" else []
            return {
                "item": item, "totals": stats.totals(conn, stats.ALL_TIME, *me),
                "hours": hour_chart(stats.by_hour(conn, stats.ALL_TIME, *me), metric),
                "months": month_chart(stats.by_month(conn, stats.ALL_TIME, *me), metric),
                "tracks": tracks[:shown],
                "more_songs": shown + PAGE_SIZE if len(tracks) > shown and shown < MAX_SONGS else None,
                "albums": stats.top(conn, "album", metric, limit=100, within=me) if kind == "artist" else [],
                "on_albums": stats.track_albums(conn, entity_id) if kind == "track" else []}
        return render(request, "entity.html", kind=kind, **cached(("entity", kind, entity_id, shown), read))

    @app.get("/share/{kind}/{entity_id:int}")
    def share(request: Request, kind: str, entity_id: int):
        return render(request, "share.html", kind=kind, **cached(("share", kind, entity_id), lambda conn: {
            "item": load_entity(conn, kind, entity_id),
            "totals": stats.totals(conn, stats.ALL_TIME, kind, entity_id)}))

    @app.get("/art/{kind}/{entity_id:int}")
    def art(kind: str, entity_id: int):
        """The cover, served from this origin so that the share card canvas may export it."""
        with database() as conn:
            url = load_entity(conn, kind, entity_id)["image_large_url"]
        parts = urlsplit(url or "")
        if parts.scheme != "https" or not (parts.hostname or "").endswith(IMAGE_HOSTS):
            raise HTTPException(404)
        try:
            image = (outside_http or httpx).get(url, timeout=10)
        except httpx.HTTPError:
            raise HTTPException(502, "The cover could not be loaded.") from None
        media_type = image.headers.get("content-type", "").split(";")[0]
        if (image.status_code != 200 or media_type not in ("image/jpeg", "image/png", "image/webp")
                or len(image.content) > MAX_IMAGE_BYTES):
            raise HTTPException(502, "The cover could not be loaded.")
        return Response(image.content, media_type=media_type,
                        headers={"Cache-Control": "private, max-age=3600"})

    # --- status, import and sync -----------------------------------------------------------

    @app.get("/status")
    def status_page(request: Request):
        with database() as conn:
            state = sync_status(conn)
            saved = backup.status(conn, settings)
            state["problems"] = all_problems(conn)
            imports = conn.execute(
                "SELECT i.*, r.covered_from, r.covered_to FROM imports i LEFT JOIN LATERAL "
                "(SELECT min(covered_from) AS covered_from, max(covered_to) AS covered_to "
                " FROM import_ranges WHERE import_id = i.import_id) r ON true "
                "ORDER BY import_id DESC LIMIT 5").fetchall()
        return render(request, "status.html", nav="status", state=state, backup=saved, imports=imports, problems=[])

    @app.post("/import")
    def import_history(request: Request, files: Annotated[list[UploadFile], File()]):
        try:
            with database() as conn:
                result = run_import(conn, [(f.filename or "upload", f.file.read()) for f in files])
        except BadImport as problem:
            flash(request, str(problem), "bad")
        else:
            message = f"Imported {plural(result.rows_inserted, 'new play')}."
            if result.rows_duplicate:
                message += f" {plural(result.rows_duplicate, 'play')} already known."
            if result.api_rows_replaced:
                message += f" Replaced {plural(result.api_rows_replaced, 'estimated play')}."
            if result.artists_merged:
                message += f" Merged {plural(result.artists_merged, 'artist')} listed under two spellings."
            flash(request, message)
        return RedirectResponse("/status", 303)

    @app.post("/sync")
    def sync_now(request: Request):
        with database() as conn:
            result = run_sync(conn, settings, client, "manual", outside_http)
        flash(request, f"Sync finished: {plural(result.new, 'new play')}." if result.ok else result.error,
              "ok" if result.ok else "bad")
        return RedirectResponse("/status", 303)

    @app.post("/backup")
    def backup_now(request: Request):
        with database() as conn:
            result = backup.run_backup(conn, settings, storage_token, outside_http)
        flash(request, f"Backup saved: {plural(result.plays, 'play')}." if result.ok else result.error,
              "ok" if result.ok else "bad")
        return RedirectResponse("/status", 303)

    def from_scheduler(request: Request) -> bool:
        """Whether the request has a Google-signed token of the scheduler's own service account."""
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if not settings.scheduler_service_account or scheme.lower() != "bearer":
            return False
        try:
            claims = verify_token(token, settings.base_url)
        except Exception as error:
            log.warning("Scheduler token refused (%s)", type(error).__name__)
            return False
        return (claims.get("email") == settings.scheduler_service_account
                and claims.get("email_verified") is True)

    @app.post("/internal/sync")
    def scheduled_sync(request: Request):
        if not from_scheduler(request):
            return JSONResponse({"detail": "Forbidden"}, 403)
        with database() as conn:
            result = run_sync(conn, settings, client, "schedule", outside_http)
        return JSONResponse({"ok": result.ok, "new": result.new, "possible_gap": bool(result.gap)},
                            200 if result.ok else 500)

    @app.post("/internal/backup")
    def scheduled_backup(request: Request):
        if not from_scheduler(request):
            return JSONResponse({"detail": "Forbidden"}, 403)
        with database() as conn:
            result = backup.run_backup(conn, settings, storage_token, outside_http)
        return JSONResponse({"ok": result.ok, "plays": result.plays}, 200 if result.ok else 500)

    @app.post("/disconnect")
    def disconnect(request: Request, delete_api_plays: Annotated[bool, Form()] = False):
        with database() as conn:
            account.disconnect(conn, delete_api_plays)
        flash(request, "Spotify is disconnected and the saved login is deleted.")
        return RedirectResponse("/status", 303)

    return app
