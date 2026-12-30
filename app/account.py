"""The saved Spotify connection. The refresh token is stored encrypted."""
from datetime import datetime, timedelta, timezone

import psycopg
from cryptography.fernet import Fernet, InvalidToken

from .config import Settings
from .spotify import ReauthNeeded, SpotifyClient, SpotifyError

# Spotify: refresh tokens stop working 180 days after the user authorized the app, and
# refreshing does not extend that.
TOKEN_LIFETIME = timedelta(days=180)


def save_login(conn: psycopg.Connection, settings: Settings, user_id: str, refresh_token: str,
               now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    encrypted = Fernet(settings.token_key).encrypt(refresh_token.encode())
    conn.execute(
        """
        INSERT INTO spotify_auth (spotify_user_id, refresh_token_enc, authorized_at, expires_at)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (only_row) DO UPDATE SET
            spotify_user_id = EXCLUDED.spotify_user_id,
            refresh_token_enc = EXCLUDED.refresh_token_enc,
            authorized_at = EXCLUDED.authorized_at, expires_at = EXCLUDED.expires_at,
            status = 'active', last_notice_days = NULL
        """, (user_id, encrypted, now, now + TOKEN_LIFETIME))


def get_access_token(conn: psycopg.Connection, settings: Settings, client: SpotifyClient) -> str:
    """Exchange the saved refresh token for an access token. The access token is never saved."""
    try:
        with conn.transaction():
            # The row lock stops two syncs from using the same refresh token at once, because
            # Spotify may replace it.
            row = conn.execute("SELECT * FROM spotify_auth FOR UPDATE").fetchone()
            if row is None or row["status"] == "disconnected":
                raise ReauthNeeded("Spotify is not connected yet. Log in to connect it.")
            if row["status"] == "expired" or not row["refresh_token_enc"]:
                raise ReauthNeeded("The Spotify login has expired. Connect Spotify again.")
            fernet = Fernet(settings.token_key)
            try:
                saved = fernet.decrypt(bytes(row["refresh_token_enc"])).decode()
            except InvalidToken:
                raise SpotifyError("The saved login cannot be decrypted. Was TOKEN_KEY changed? "
                                   "Connect Spotify again.") from None
            tokens = client.refresh(saved)
            replacement = tokens.get("refresh_token")
            if replacement and replacement != saved:
                conn.execute("UPDATE spotify_auth SET refresh_token_enc = %s",
                             (fernet.encrypt(replacement.encode()),))
            return tokens["access_token"]
    except ReauthNeeded:
        conn.execute("UPDATE spotify_auth SET status = 'expired', refresh_token_enc = NULL "
                     "WHERE status = 'active'")
        raise


def disconnect(conn: psycopg.Connection, delete_api_plays: bool) -> None:
    with conn.transaction():
        conn.execute("UPDATE spotify_auth SET status = 'disconnected', refresh_token_enc = NULL")
        if delete_api_plays:
            conn.execute("DELETE FROM plays WHERE source = 'api'")
