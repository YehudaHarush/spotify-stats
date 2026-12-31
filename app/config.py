"""Settings come only from environment variables."""
import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import psycopg
from psycopg.conninfo import conninfo_to_dict

LOCAL_TZ_NAME = "Asia/Jerusalem"
LOCAL_TZ = ZoneInfo(LOCAL_TZ_NAME)
MIN_STREAM_MS = 30_000  # keep in step with plays.is_stream in the schema


@dataclass(frozen=True)
class Settings:
    database_url: str
    base_url: str = "http://127.0.0.1:8000"
    session_secret: str = ""
    token_key: str = ""
    spotify_client_id: str = ""
    spotify_client_secret: str = ""
    allowed_spotify_user_id: str = ""
    scheduler_service_account: str = ""
    healthcheck_url: str = ""
    backup_bucket: str = ""
    dev_login: bool = False

    @property
    def is_https(self) -> bool:
        return self.base_url.startswith("https://")

    @property
    def redirect_uri(self) -> str:
        return f"{self.base_url}/auth/callback"

    def validate(self) -> None:
        if len(self.session_secret) < 32:
            raise RuntimeError("SESSION_SECRET must be at least 32 characters")
        local = self.base_url.startswith("http://127.0.0.1:")
        if not (self.is_https or local):
            raise RuntimeError("BASE_URL must be https://... or http://127.0.0.1:PORT")
        if self.dev_login and not local:
            raise RuntimeError("DEV_LOGIN is only allowed with a http://127.0.0.1 BASE_URL")
        if not self.dev_login:
            for name in ("token_key", "spotify_client_id", "spotify_client_secret"):
                if not getattr(self, name):
                    raise RuntimeError(f"{name.upper()} is not set")
        try:
            valid = bool(conninfo_to_dict(self.database_url).get("host"))
        except psycopg.ProgrammingError:
            valid = False
        if not valid:  # raised outside the handler: psycopg's own message can quote the password
            raise RuntimeError("DATABASE_URL is not a valid PostgreSQL connection string")


def load_settings() -> Settings:
    env = os.environ
    return Settings(
        database_url=env.get("DATABASE_URL", "").strip(),
        base_url=env.get("BASE_URL", "http://127.0.0.1:8000").strip().rstrip("/"),
        session_secret=env.get("SESSION_SECRET", "").strip(),
        token_key=env.get("TOKEN_KEY", "").strip(),
        spotify_client_id=env.get("SPOTIFY_CLIENT_ID", "").strip(),
        spotify_client_secret=env.get("SPOTIFY_CLIENT_SECRET", "").strip(),
        allowed_spotify_user_id=env.get("ALLOWED_SPOTIFY_USER_ID", "").strip(),
        scheduler_service_account=env.get("SCHEDULER_SERVICE_ACCOUNT", "").strip(),
        healthcheck_url=env.get("HEALTHCHECK_URL", "").strip().rstrip("/"),
        backup_bucket=env.get("BACKUP_BUCKET", "").strip(),
        dev_login=env.get("DEV_LOGIN", "") == "1",
    )
