from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True, slots=True)
class Settings:
    telegram_bot_token: str
    contact_email: str = "research-bot@example.org"
    openalex_api_key: str | None = None
    request_timeout: float = 10.0
    cache_ttl_seconds: int = 900
    results_per_source: int = 20
    page_size: int = 5
    port: int | None = None
    webhook_base_url: str | None = None
    webhook_secret: str | None = None

    @property
    def user_agent(self) -> str:
        return f"RTMPaperBot/1.0 (mailto:{self.contact_email})"


def load_settings(*, require_token: bool = True) -> Settings:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if require_token and (not token or token == "your_telegram_bot_token_here"):
        raise RuntimeError(
            "Не задан TELEGRAM_BOT_TOKEN!\n"
            "1. Скопируйте .env.example в .env\n"
            "2. Получите токен у @BotFather в Telegram\n"
            "3. Укажите TELEGRAM_BOT_TOKEN=... в файле .env"
        )

    contact_email = (os.getenv("CONTACT_EMAIL") or "research-bot@example.org").strip()
    openalex_key = (os.getenv("OPENALEX_API_KEY") or "").strip() or None

    try:
        timeout = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "10"))
    except ValueError:
        timeout = 10.0

    raw_port = (os.getenv("PORT") or "").strip()
    port = int(raw_port) if raw_port.isdigit() else None

    webhook_base = (
        os.getenv("WEBHOOK_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or ""
    ).strip().rstrip("/") or None
    webhook_secret = (os.getenv("WEBHOOK_SECRET") or "").strip() or None

    return Settings(
        telegram_bot_token=token,
        contact_email=contact_email,
        openalex_api_key=openalex_key,
        request_timeout=max(3.0, min(timeout, 30.0)),
        port=port,
        webhook_base_url=webhook_base,
        webhook_secret=webhook_secret,
    )
