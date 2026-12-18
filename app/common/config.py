"""Налаштування з env-змінних (12-factor): однаково в Compose, k8s і локально."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    bot_token: str = ""          # потрібен боту; API шле ним відповіді користувачам
    api_key: str = ""            # ключ для X-API-Key; порожній = API без авторизації (лише dev)
    log_level: str = "INFO"
    bot_heartbeat_file: str = "/tmp/bot-heartbeat"


@lru_cache
def get_settings() -> Settings:
    return Settings()
