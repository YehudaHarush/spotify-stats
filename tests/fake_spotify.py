"""An in-memory stand-in for Spotify's accounts service, Web API and the alert service."""
import base64
from datetime import datetime, timedelta
from urllib.parse import parse_qs

import httpx
from cryptography.fernet import Fernet

from app.config import Settings
from app.spotify import SpotifyClient

SETTINGS = Settings(
    database_url="", base_url="http://127.0.0.1:8000", session_secret="s" * 40,
    token_key=Fernet.generate_key().decode(), spotify_client_id="client-id",
    spotify_client_secret="client-secret", allowed_spotify_user_id="owner",
    scheduler_service_account="scheduler@example.iam.gserviceaccount.com",
    healthcheck_url="https://alerts.example/ping-key",
)


def api_item(played_at: datetime, title="Song A", artist="Artist A", album="Album A",
             duration_ms=180_000, uri=None) -> dict:
    uri = uri or "spotify:track:" + f"{title}{album}".replace(" ", "")
    return {
        "played_at": played_at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{played_at.microsecond // 1000:03d}Z",
        "context": None,
        "track": {
            "uri": uri, "id": uri.rsplit(":", 1)[1], "name": title, "duration_ms": duration_ms,
            "artists": [{"id": f"id-{artist}", "name": artist}, {"id": "guest", "name": "Guest"}],
            "album": {"id": f"id-{album}", "name": album,
                      "artists": [{"id": f"id-{artist}", "name": artist}],
                      "images": [{"url": f"https://i.scdn.co/image/{album}-{w}".replace(" ", ""), "width": w}
                                 for w in (640, 300, 64)]},
        },
    }


def api_items(start: datetime, count: int, step=timedelta(minutes=4), prefix="Song") -> list[dict]:
    """Newest first, like the real endpoint."""
    return [api_item(start + i * step, title=f"{prefix} {i}") for i in range(count)][::-1]


class FakeSpotify:
    def __init__(self):
        self.items: list[dict] = []
        self.user_id = "owner"
        self.refresh_token = "refresh-1"
        self.rotate_to: str | None = None
        self.token_error: str | None = None
        self.responses: list[httpx.Response] = []   # served first, to simulate failures
        self.requests: list[httpx.Request] = []
        self.pings: list[tuple[str, str]] = []
        self.sleeps: list[float] = []
        self.http = httpx.Client(transport=httpx.MockTransport(self.handle))
        self.client = SpotifyClient(SETTINGS, self.http, self.sleeps.append)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "alerts.example":
            self.pings.append((request.url.path, request.content.decode()))
            return httpx.Response(200)
        self.requests.append(request)
        if self.responses:
            return self.responses.pop(0)
        if request.url.path == "/api/token":
            return self.token(request)
        if request.headers.get("Authorization") != "Bearer access-1":
            return httpx.Response(401)
        path = request.url.path.removeprefix("/v1")
        if path == "/me":
            return httpx.Response(200, json={"id": self.user_id})
        if path == "/me/player/recently-played":
            return httpx.Response(200, json={"items": self.items[:int(request.url.params["limit"])]})
        ids = request.url.params["ids"].split(",")
        assert len(ids) <= 50
        if path == "/tracks":
            return httpx.Response(200, json={"tracks": [
                {"uri": f"spotify:track:{i}", "duration_ms": 200_000,
                 "album": {"id": f"al-{i}", "artists": [{"id": f"ar-{i}"}],
                           "images": [{"url": f"https://i.scdn.co/image/{i}", "width": 640}]}}
                for i in ids]})
        if path == "/artists":
            return httpx.Response(200, json={"artists": [
                {"id": i, "images": [{"url": "https://i.scdn.co/image/artist", "width": 320}]}
                for i in ids]})
        return httpx.Response(404)

    def token(self, request: httpx.Request) -> httpx.Response:
        expected = "Basic " + base64.b64encode(b"client-id:client-secret").decode()
        if request.headers["Authorization"] != expected:
            return httpx.Response(400, json={"error": "invalid_client"})
        if self.token_error:
            return httpx.Response(400, json={"error": self.token_error})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        body = {"access_token": "access-1", "token_type": "Bearer", "expires_in": 3600}
        if form["grant_type"] == "authorization_code":
            return httpx.Response(200, json={**body, "refresh_token": self.refresh_token})
        if form["refresh_token"] != self.refresh_token:
            return httpx.Response(400, json={"error": "invalid_grant"})
        if self.rotate_to:
            self.refresh_token, self.rotate_to = self.rotate_to, None
            body["refresh_token"] = self.refresh_token
        return httpx.Response(200, json=body)
