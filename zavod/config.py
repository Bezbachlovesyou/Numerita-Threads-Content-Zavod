import os
import math
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from . import text_mode

DEFAULT_MODEL = "anthropic/claude-sonnet-5.5"  # посты; Opus вдвое дороже без заметной разницы в коротких постах
# Ответы на комментарии — короткие и массовые: Haiku 5.5 в 20 раз дешевле Sonnet. Часть — на Sonnet (A/B качества).
# 25.10.2026: ещё дешевле — DeepSeek V4 Flash (вход в 2,4 раза, выход в 3 раза дешевле Haiku); Haiku остаётся
# на трети людей как контроль качества — обе модели копеечные, A/B больше не съедает бюджет.
# 28.10.2026 (слово владельца: «ответы кривые, на нормальный вопрос про Луну во Льве и в Тельце — ерунда»):
# дешёвая DeepSeek Flash отвечала слабо — все ответы пишет Haiku, в прежнем дневном потолке расходов.
DEFAULT_REPLY_MODEL = "anthropic/claude-haiku-5.5"
WEAK_REPLY_MODELS = ("deepseek/",)


def reply_model(env: str) -> str:
    """Старое значение REPLY_MODEL на Railway (DeepSeek) больше не действует — владельцу ничего менять не нужно."""
    env = env.strip()
    return DEFAULT_REPLY_MODEL if not env or env.startswith(WEAK_REPLY_MODELS) else env
DEFAULT_REPLY_AB_MODEL = "anthropic/claude-haiku-5.5"
DEFAULT_KB_URL = "https://numerita.up.railway.app/kb.json"


def reply_budget(env: str) -> float:
    """06.12.2026: владелец снизил потолок вдвое; старые $0,30 в env его не повышают."""
    amount = float(env or "0.15")
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("REPLY_BUDGET_USD должен быть положительным конечным числом")
    return min(0.15, amount)


@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_ids: frozenset[int]
    openrouter_api_key: str
    openrouter_model: str
    zernio_api_key: str
    zernio_account_id: str
    timezone: ZoneInfo
    tts_voice: str
    tts_rate: str
    tts_auto: bool
    db_path: str
    database_url: str
    kb_url: str
    telegram_channel: str
    autopost: bool
    cards: bool
    autoreply: bool
    autoreply_per_hour: int
    reply_model: str
    reply_ab_model: str
    reply_ab_share: float
    reply_budget_usd: float
    fal_key: str = ""
    video: bool = True
    video_per_day: int = 1
    video_resolution: str = "720p"

    @property
    def threads_enabled(self) -> bool:
        return bool(self.zernio_api_key and self.zernio_account_id)


def channel_id(raw: str) -> str:
    """«t.me/name», «https://t.me/name», «name» → «@name»; числовой ID (-100…) оставляем как есть."""
    value = raw.strip().removeprefix("https://").removeprefix("http://").removeprefix("t.me/")
    if not value or value.startswith("@") or value.lstrip("-").isdigit():
        return value
    return "@" + value


def load_config() -> Config:
    load_dotenv()

    def required(name: str) -> str:
        value = os.getenv(name, "").strip()
        if not value:
            raise SystemExit(f"Не задана переменная окружения {name} (см. .env.example)")
        return value

    # Принимаем и привычные варианты названия переменной.
    raw_admins = next(
        (os.getenv(n, "").strip() for n in ("ADMIN_IDS", "ADMIN_ID", "ADMIN_TELEGRAM_ID", "TELEGRAM_ID") if os.getenv(n, "").strip()),
        "",
    )
    if not raw_admins:
        raise SystemExit("Не задана переменная окружения ADMIN_IDS — ваш Telegram ID из @userinfobot")
    try:
        admin_ids = frozenset(int(x) for x in raw_admins.replace(" ", "").split(",") if x)
    except ValueError:
        raise SystemExit(f"ADMIN_IDS должен содержать только цифры через запятую, сейчас: {raw_admins!r}")
    return Config(
        bot_token=required("TELEGRAM_BOT_TOKEN"),
        admin_ids=admin_ids,
        openrouter_api_key=required("OPENROUTER_API_KEY"),
        openrouter_model=os.getenv("OPENROUTER_MODEL", "").strip() or DEFAULT_MODEL,
        zernio_api_key=os.getenv("ZERNIO_API_KEY", "").strip(),
        zernio_account_id=os.getenv("ZERNIO_ACCOUNT_ID", "").strip(),
        timezone=ZoneInfo(os.getenv("TIMEZONE", "Europe/Moscow")),
        tts_voice=os.getenv("TTS_VOICE", "ru-RU-SvetlanaNeural"),
        tts_rate=os.getenv("TTS_RATE", "+100%"),
        tts_auto=os.getenv("TTS_AUTO", "1") == "1",
        db_path=os.getenv("DB_PATH", "zavod.db"),
        database_url=os.getenv("DATABASE_URL", "").strip(),
        # Пустое значение KB_URL отключает базу знаний.
        kb_url=os.getenv("KB_URL", DEFAULT_KB_URL).strip(),
        telegram_channel=channel_id(os.getenv("TELEGRAM_CHANNEL", "")),
        # Автопостинг: бот сам выбирает время и рубрику. AUTOPOST=off — выключить.
        # Картинки к постам (карточка Нумериты). CARDS=off — публиковать только текст.
        cards=not text_mode.enabled() and os.getenv("CARDS", "on").strip().lower() not in ("off", "0", "no", "нет"),
        autopost=os.getenv("AUTOPOST", "on").strip().lower() not in ("off", "0", "no", "нет"),
        # Автоответы на комментарии в Threads: включены по умолчанию, AUTOREPLY=0 — выключить.
        autoreply=os.getenv("AUTOREPLY", "1") != "0",
        autoreply_per_hour=int(os.getenv("AUTOREPLY_PER_HOUR", "90") or 90),
        reply_model=reply_model(os.getenv("REPLY_MODEL", "")),
        reply_ab_model=os.getenv("REPLY_AB_MODEL", "").strip() or DEFAULT_REPLY_AB_MODEL,
        reply_ab_share=0.0,  # A/B DeepSeek против Haiku закончен 28.10.2026: отвечает только Haiku
        # Потолок расходов на ответы и сводки диалогов в сутки, $ (закон «всегда в плюсе»).
        # 06.12.2026: новый потолок $0,15 на язык; меньшая переменная сохраняется.
        reply_budget_usd=reply_budget(os.getenv("REPLY_BUDGET_USD", "0.15")),
        # Видео с Нумеритой (fal.ai, Seedance 2.0). Без FAL_KEY видео не делаются, VIDEO=off — выключить.
        fal_key=os.getenv("FAL_KEY", "").strip(),
        video=not text_mode.enabled() and os.getenv("VIDEO", "on").strip().lower() not in ("off", "0", "no", "нет"),
        video_per_day=int(os.getenv("VIDEO_PER_DAY", "1") or 1),
        video_resolution=os.getenv("VIDEO_RESOLUTION", "720p").strip() or "720p",
    )
