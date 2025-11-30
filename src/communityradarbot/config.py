from functools import lru_cache

from pydantic import BaseModel, SecretStr
from pydantic.networks import PostgresDsn
from pydantic_settings import BaseSettings, SettingsConfigDict


class TelegramSettings(BaseModel):
    bot_token: SecretStr
    chat_id: str
    thread_id: int
    parse_mode: str
    disable_web_page_preview: bool
    disable_notification: bool


class TelegramSourceSettings(BaseModel):
    channel_username: str
    bot_token: SecretStr


class VKSettings(BaseModel):
    group_id: int
    secret: SecretStr
    confirmation_code: str
    token: SecretStr
    api_version: str


class YouTubeSettings(BaseModel):
    channel_id: str
    api_key: SecretStr
    poll_interval_seconds: int
    max_results: int


class SteamSettings(BaseModel):
    api_key: SecretStr
    steamid64: str
    poll_interval_seconds: int


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "community-radar-bot"
    database_url: PostgresDsn
    http_timeout_seconds: float = 20.0
    telegram: TelegramSettings
    telegram_source: TelegramSourceSettings
    vk: VKSettings
    youtube: YouTubeSettings
    steam: SteamSettings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
