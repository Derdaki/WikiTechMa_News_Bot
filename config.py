
import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Africa/Casablanca")
ROOT = Path(__file__).resolve().parent
BOT_URL = "https://github.com/Derdaki/WikiTechMa_News_Bot"


def flag(name, default=False):
    return os.getenv(name, str(default)).strip().lower() not in {"", "0", "false", "no"}


def positive(name, default, *, minimum=1):
    raw = os.getenv(name, "").strip()
    value = int(raw) if raw else default
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


@dataclass(frozen=True)
class Config:
    dry_run: bool = True
    state_path: Path = ROOT / "seen.json"
    report_path: Path | None = None
    token: str = field(default="", repr=False)
    chat: str = ""
    admin_chat: str = ""
    user_agent: str = f"WikiTechMa-News-Bot/10.0 ({BOT_URL})"
    daily_limit: int = 6
    incident_minutes: int = 10
    news_minutes: int = 120
    event_minutes: int = 360
    reminder_hour: int = 9
    digest_hour: int = 18
    git_checkpoint: bool = False
    translation_file: Path | None = None
    translation_url: str = ""
    translation_key: str = field(default="", repr=False)
    source_caps: dict = field(default_factory=lambda: {
        "diff": 2, "foundation": 1, "toolforge": 2, "morocco": 2,
    })

    @classmethod
    def environment(cls, force_dry=False):
        def path(name):
            value = os.getenv(name, "").strip()
            return Path(value).resolve() if value else None

        dry = force_dry or flag("DRY_RUN", default=True)
        config = cls(
            dry_run=dry,
            state_path=path("STATE_FILE") or ROOT / "seen.json",
            report_path=path("REPORT_FILE"),
            token="" if dry else os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            chat="" if dry else os.getenv("TELEGRAM_CHAT_ID", "").strip(),
            admin_chat="" if dry else os.getenv("TELEGRAM_ADMIN_CHAT_ID", "").strip(),
            user_agent=os.getenv("WIKITECHMA_USER_AGENT") or cls.user_agent,
            daily_limit=positive("MAX_ITEMS_PER_DAY", 6, minimum=0),
            incident_minutes=positive("INCIDENT_INTERVAL_MINUTES", 10),
            news_minutes=positive("NEWS_INTERVAL_MINUTES", 120),
            event_minutes=positive("EVENT_INTERVAL_MINUTES", 360),
            reminder_hour=positive("REMINDER_HOUR", 9, minimum=0),
            digest_hour=positive("DIGEST_HOUR", 18, minimum=0),
            git_checkpoint=not dry and flag("GIT_CHECKPOINT"),
            translation_file=path("TRANSLATION_FILE"),
            translation_url=os.getenv("TRANSLATION_URL", "").strip(),
            translation_key=os.getenv("TRANSLATION_API_KEY", ""),
        )
        if max(config.reminder_hour, config.digest_hour) > 23:
            raise ValueError("Morocco scheduling hours must be between 0 and 23")
        if not dry and (not config.token or not config.chat):
            raise ValueError("Live runs require TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
        if config.admin_chat and config.chat.lstrip("@").casefold() == config.admin_chat.lstrip("@").casefold():
            raise ValueError("The Telegram administrator destination must be separate")
        return config
