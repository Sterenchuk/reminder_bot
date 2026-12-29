import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Settings:
    bot_token: str
    allowed_chat_ids: frozenset
    db_path: str
    tz: ZoneInfo
    tick_seconds: float
    enable_bot: bool
    inbox_url: str = ""
    inbox_key: str = ""
    whisper_url: str = ""
    whisper_key: str = ""
    whisper_language: str = ""
    calendar_url: str = ""
    calendar_user: str = ""
    calendar_password: str = ""
    calendar_chat_id: int | None = None  # the calendar is one person's: only this chat gets its events

    @property
    def assistant_enabled(self) -> bool:
        return bool(self.inbox_url and self.inbox_key)

    @property
    def voice_enabled(self) -> bool:
        return self.assistant_enabled and bool(self.whisper_url and self.whisper_key)

    @property
    def calendar_enabled(self) -> bool:
        """The assistant keeps the todos, so without it there is nothing to sync with."""
        return self.assistant_enabled and bool(self.calendar_url and self.calendar_user and self.calendar_password)

    @property
    def calendar_sync_url(self) -> str:
        return self.inbox_url.rsplit("/", 1)[0] + "/calendar"


def get_settings() -> Settings:
    """Read settings from environment variables (12-factor style)."""
    ids = [int(x) for x in os.getenv("ALLOWED_CHAT_IDS", "").split(",") if x.strip()]
    return Settings(
        bot_token=os.getenv("BOT_TOKEN", ""),
        allowed_chat_ids=frozenset(ids),
        db_path=os.getenv("DB_PATH", "data/reminders.db"),
        tz=ZoneInfo(os.getenv("TIMEZONE", "Europe/Vienna")),
        tick_seconds=float(os.getenv("TICK_SECONDS", "15")),
        enable_bot=os.getenv("ENABLE_BOT", "1") == "1",
        inbox_url=os.getenv("INBOX_URL", ""),
        inbox_key=os.getenv("INBOX_KEY", ""),
        whisper_url=os.getenv("WHISPER_URL", ""),
        whisper_key=os.getenv("WHISPER_KEY", ""),
        whisper_language=os.getenv("WHISPER_LANGUAGE", ""),
        calendar_url=os.getenv("CALENDAR_URL", ""),
        calendar_user=os.getenv("CALENDAR_USER", ""),
        calendar_password=os.getenv("CALENDAR_PASSWORD", ""),
        calendar_chat_id=ids[0] if ids else None,
    )
