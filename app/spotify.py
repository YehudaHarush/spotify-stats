"""Small Spotify client: login, token refresh, recently played, artwork.

Error messages never include tokens, codes or response bodies.
"""
import logging
import time
from urllib.parse import urlencode

import httpx

from .config import Settings

log = logging.getLogger(__name__)

ACCOUNTS = "https://accounts.spotify.com"
API = "https://api.spotify.com/v1"
SCOPE = "user-read-recently-played"  # the only permission the app asks for
MAX_WAIT_SECONDS = 20


class SpotifyError(Exception):
    """A temporary or unexpected problem. The next sync tries again."""


class ReauthNeeded(SpotifyError):
    """The refresh token no longer works. Only a new login fixes this."""


class SpotifyClient:
    def __init__(self, settings: Settings, http: httpx.Client | None = None, sleep=time.sleep):
        self.settings = settings
        self.http = http or httpx.Client(timeout=15)
        self.sleep = sleep

    # --- login ---------------------------------------------------------------------------

    def authorize_url(self, state: str) -> str:
        # show_dialog makes every login a fresh authorization, which restarts the six-month
        # lifetime of the refresh token.
        return f"{ACCOUNTS}/authorize?" + urlencode({
            "client_id": self.settings.spotify_client_id, "response_type": "code",
            "redirect_uri": self.settings.redirect_uri, "scope": SCOPE, "state": state,
            "show_dialog": "true",
        })

    def exchange_code(self, code: str) -> dict:
        return self._token({"grant_type": "authorization_code", "code": code,
                            "redirect_uri": self.settings.redirect_uri})

    def refresh(self, refresh_token: str) -> dict:
        return self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def _token(self, form: dict) -> dict:
        response = self._send(
            "POST", f"{ACCOUNTS}/api/token", data=form,
            auth=(self.settings.spotify_client_id, self.settings.spotify_client_secret))
        body = _json(response)
        if response.status_code == 200 and body.get("access_token"):
            return body
        if body.get("error") == "invalid_grant":
            raise ReauthNeeded("Spotify no longer accepts the saved login. Connect Spotify again.")
        if body.get("error") == "invalid_client":
            raise SpotifyError("Spotify rejected the client ID or secret. Check the app's secrets.")
        raise SpotifyError(f"Spotify token request failed (HTTP {response.status_code})")

    # --- data ----------------------------------------------------------------------------

    def me(self, access_token: str) -> str:
        return self._get("/me", access_token)["id"]

    def recently_played(self, access_token: str) -> list[dict]:
        return self._get("/me/player/recently-played", access_token, limit=50)["items"]

    def tracks(self, access_token: str, ids: list[str]) -> list[dict]:
        return [t for t in self._get("/tracks", access_token, ids=",".join(ids))["tracks"] if t]

    def artists(self, access_token: str, ids: list[str]) -> list[dict]:
        return [a for a in self._get("/artists", access_token, ids=",".join(ids))["artists"] if a]

    def _get(self, path: str, access_token: str, **params) -> dict:
        response = self._send("GET", API + path, params=params,
                              headers={"Authorization": f"Bearer {access_token}"})
        if response.status_code == 200:
            return _json(response)
        if response.status_code == 403:
            raise SpotifyError(
                "Spotify refused the request (HTTP 403). Check that the account is Premium and is "
                "listed under User Management in the Developer Dashboard.")
        raise SpotifyError(f"Spotify request {path} failed (HTTP {response.status_code})")

    def _send(self, method: str, url: str, **kwargs) -> httpx.Response:
        """Send with up to two retries for network errors, 5xx and short rate limits."""
        for attempt in range(3):
            wait = 2 ** attempt
            try:
                response = self.http.request(method, url, **kwargs)
            except httpx.HTTPError as error:
                problem = f"Could not reach Spotify ({type(error).__name__})"
            else:
                if response.status_code == 429:
                    header = response.headers.get("Retry-After", "")
                    wait = int(header) if header.isdigit() else wait
                    problem = "Spotify rate limit reached"
                    if wait > MAX_WAIT_SECONDS:
                        raise SpotifyError(f"{problem}. Spotify asked to wait {wait} seconds.")
                elif response.status_code >= 500:
                    problem = f"Spotify is having problems (HTTP {response.status_code})"
                else:
                    return response
            if attempt < 2:
                self.sleep(wait)
        raise SpotifyError(problem)


def _json(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
