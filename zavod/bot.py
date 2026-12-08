import asyncio
import contextlib
import os
import hashlib
import html
from pathlib import Path
import json
import logging
import random
import re
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.filters.callback_data import CallbackData
from aiogram.types import BufferedInputFile, CallbackQuery, InputMediaPhoto, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from . import autopost
from .autopost import BOT_LINK, strip_credits, MIN_GAP, min_gap, ContentPlan, ScriptedPost, Slot, topic_tag_for
from .cards import (
    GRID_TITLES, PLANETS, Card, birth_days, card_from_text, carousel_from_json, carousel_json, grid_json, make_grid, render_card,
    render_grid, soul_carousel, GRID_STYLES, SHAPES,
)
from .autoreply import answer_comments, finish_reply
from . import digest, deepseries, c2b, hottopics
from . import autoreply
from . import text_mode
from . import lang
from .optimizer import optimize
from .dialogue import walk_comments
from . import pdfpost, skyguard, art, attribution, gitaqualities, fromcomments, pairweek, rework, series, physics, postmatrix, costs, constraint, funnel, profit, reminders, performance, approved_post, zero_research, api_budget, tgchannel, brandvideo, instagram, sketch, zero_cleanup
from .config import Config
from .generator import GenerationError, Generator
from .storage import PgStorage, Post, Storage
from .threads_api import MAX_LENGTH, ThreadsClient, ThreadsError
from .tts import synthesize
from . import video as vid
from .knowledge import reduce_number
from .news import GoodNews, HypeNews

log = logging.getLogger(__name__)

STATUS_LABELS = {
    "draft": "📝 Черновик",
    "scheduled": "🕒 Запланирован",
    "published": "✅ Опубликован",
    "failed": "⚠️ Ошибка публикации",
    "deleted": "🗑 Удалён",
}

COMMANDS = [
    ("new", "новый пост: /new <тема>"),
    ("queue", "черновики и запланированные посты"),
    ("stats", "статистика в Threads"),
    ("performance", "лайки и комментарии каждого поста"),
    ("daily", "подписчики и посты без реакций"),
    ("costs3", "расходы на нейросеть за 3 дня по статьям"),
    ("humans", "живые ли люди нас комментируют"),
    ("openrouter", "аналитика OpenRouter: ключи и модели"),
    ("safety", "квоты API и ограничения автоответов"),
    ("reviews", "квитанции трёх ежедневных обходов"),
    ("cleanup", "квитанции удаления нулевых постов"),
    ("costs", "расходы на нейросеть за сегодня"),
    ("compare", "сравнить ответы двух нейросетей"),
    ("status", "модель, база знаний, подключения"),
    ("plan", "контент-план: ближайшие автопосты"),
    ("replies", "последние автоответы на комментарии"),
    ("help", "справка"),
]

POST_PREFIX = re.compile(r"^\s*(?:пост|тема)\s*[:—-]\s*", re.IGNORECASE)
OWNER_Q = re.compile(r"лимит|ссылк|как\s+работ|настро|расход|бюджет|статист|переход|оплат|"
                     r"ответ(?:ы|ов|ах)?\b|можешь|умеешь|увелич|уменьш|включ|выключ|отключ|ключ|ошибк|завод|бот", re.I)


def is_owner_question(text: str) -> bool:
    return "?" in text and bool(OWNER_Q.search(text))


def owner_facts() -> str:
    a = autoreply
    return (
        f"Ответы на комментарии: не больше {a.HOUR_REPLY_CAP} в час и {a.DAILY_REPLY_CAP} в сутки, пауза "
        f"{a.PAUSE[0]}–{a.PAUSE[1]} с, до {a.MAX_GENERATIONS_PER_RUN} генераций за проход. Ссылка на бота в ответе: "
        f"не больше {a.LINKS_PER_HOUR} в час и {a.LINKS_PER_DAY} в сутки на всех; с 26.10 по слову владельца — только "
        f"когда человек сам просит ссылку; плюс на последнем бесплатном ответе. Бесплатных ответов человеку в сутки — "
        f"{a.FREE_PER_DAY} (при расходе бюджета больше {int(a.TIGHT_SPEND * 100)}% — {a.TIGHT_PER_DAY}). Ответы пишет "
        f"Haiku, дневной потолок расходов на ответы REPLY_BUDGET_USD (обычно $1). Постов ≈6–8 в сутки, не чаще раза "
        f"в {int(MIN_GAP.total_seconds() // 60)} мин. Лимиты снижены после отказов Threads 403/80016 (28.10), чтобы "
        f"не приближаться к ограничениям. Текстовый режим, кроме матрицы «Угадай число». Ответы с матом и тяжёлыми "
        f"темами фильтруются. Команды: /costs, /performance, /safety, /threads, /reviews, /cleanup."
    )


async def answer_owner(question: str, db: Storage, generator: Generator) -> str:
    system = ("Ты — контент-завод Нумериты в Threads и отвечаешь своему владельцу. Он не программист: по-русски, "
              "2–5 строк, без жаргона и английских ключей. Отвечай только по фактам ниже; чего нет в фактах — честно "
              "скажи, что не знаешь. Если он хочет что-то изменить (например, увеличить лимит) — скажи, что изменение "
              "делается в коде (через Claude), назови риск и предложи безопасный вариант. Не выдумывай цифр.")
    try:
        text = await generator.improve(system, f"Факты:\n{owner_facts()}\n\nВопрос владельца: {question}",
                                       max_tokens=500, kind="owner")
    except GenerationError:
        text = owner_facts()
    return text.strip() + "\n\n(Нужен пост на эту тему — начни сообщение с «пост:».)"


EN_PRECLAIM = ["owner note margarita", "owner names kindness 2026-10-28", "toc summary", "cost report 2026-10-24",
               "venus rose 2026-10-29", "note8 2026-10-29", "baza6 2026-10-29", "pair star 2026-10-29",
               "grid tonight 2026-10-28", "heart grid now 2026-10-28", "day review 2026-10-28", "ig first post",
               "priority:neural-back-2026-10-28", "grid dna first 2026-10-28", "grid new shapes first 2026-10-28",
               "funnel key check 2026-10-29", "en connect link 2026-10-30"]


HELP = (
    "Я контент-завод Numerita для Threads.\n\n"
    "Просто напишите тему, и я пришлю готовый пост с кнопками:\n"
    "✅ опубликовать сейчас в Threads и Telegram-канал, 🕒 запланировать, 🔄 переписать, 🔊 озвучить, 🗑 удалить.\n\n"
    "Команды:\n"
    "/performance — лайки и комментарии каждого поста\n"
    "/safety — наблюдаемые квоты API и ограничения автоответов\n"
    "/new <тема> — новый пост\n"
    "/queue — черновики и запланированные посты\n"
    "/stats — статистика аккаунта в Threads\n"
    "/status — какая модель, база знаний и подключения\n"
    "/plan — расписание и темы ближайших автопостов\n"
    "/replies — последние автоответы на комментарии в Threads\n"
    "/help — эта справка"
)


class PostAction(CallbackData, prefix="post"):
    action: str  # publish | in1h | tomorrow | redo | voice | delete | stats
    post_id: int


class EnPostAction(CallbackData, prefix="enpost"):
    """Кнопки под английским постом: нажатие принимает русский процесс (он читает Telegram) и передаёт английскому заводу через его схему «en»."""
    action: str  # publish | in1h | tomorrow | redo | delete
    post_id: int


def post_card(post: Post, cfg: Config) -> str:
    header = f"{STATUS_LABELS[post.status]} #{post.id}"
    if post.status == "scheduled" and post.scheduled_at:
        local = post.scheduled_at.astimezone(cfg.timezone)
        header += f" на {local:%d.%m %H:%M}"
    lines = [header, f"Тема: {post.topic}", "", post.text, "", f"{len(post.text)}/{MAX_LENGTH} символов"]
    targets = [name for name, done in (("Threads", post.threads_id), ("Telegram-канал", post.tg_message_id)) if done]
    if targets:
        lines.append("Опубликовано: " + ", ".join(targets))
    if post.status == "failed" and post.error:
        lines.append(f"Причина: {post.error}")
    return "\n".join(lines)


METRICS = [
    ("views", "👁"),
    ("impressions", "👁"),
    ("reach", "охват"),
    ("likes", "❤️"),
    ("comments", "💬"),
    ("shares", "🔁"),
    ("saves", "🔖"),
    ("clicks", "клики"),
]


def format_metrics(analytics: dict | None) -> str:
    """Строка вида «👁 120 · ❤️ 5 · 💬 2 · ER 3.1%» из того, что вернул Zernio."""
    if not isinstance(analytics, dict):
        return "нет данных"
    parts = [
        f"{label} {analytics[key]}"
        for key, label in METRICS
        if isinstance(analytics.get(key), (int, float))
    ]
    rate = analytics.get("engagementRate")
    if isinstance(rate, (int, float)):
        parts.append(f"ER {rate:.1f}%")
    return " · ".join(parts) or "нет данных"


def format_account_stats(payload: dict) -> str:
    lines = ["📊 Статистика Threads"]
    overview = payload.get("overview")
    if isinstance(overview, dict):
        lines += ["", f"Всего: {format_metrics(overview)}"]
    posts = payload.get("posts") or []
    if not posts:
        lines += ["", "Опубликованных постов пока нет."]
    for item in posts:
        content = (item.get("content") or "").replace("\n", " ")
        if len(content) > 60:
            content = content[:60] + "…"
        date = (item.get("publishedAt") or "")[:10]
        lines += ["", f"{date} {content}".strip(), format_metrics(item.get("analytics"))]
    return "\n".join(lines)


def post_keyboard(post: Post, action_cls=PostAction):
    kb = InlineKeyboardBuilder()

    def button(text: str, action: str) -> None:
        kb.button(text=text, callback_data=action_cls(action=action, post_id=post.id))

    if post.status in ("draft", "failed"):
        button("✅ Опубликовать", "publish")
        button("🕒 Через час", "in1h")
        button("🕒 Завтра 10:00", "tomorrow")
        button("🔄 Переписать", "redo")
    if action_cls is PostAction:  # у английского поста статистики и озвучки в кнопках нет
        if post.status == "published" and post.threads_id:
            button("📊 Статистика", "stats")
        button("🔊 Озвучить", "voice")
    if post.status in ("draft", "failed", "scheduled"):
        button("🗑 Удалить", "delete")
    kb.adjust(1, 2, 2, 1)
    return kb.as_markup()


async def ensure_images(post: Post, db: Storage, threads: ThreadsClient) -> list[str]:
    """Рисует карточку (или карусель) к посту и загружает в Zernio. При ошибке пост выйдет без картинок."""
    if post.image_url:
        return post.image_url.split("\n")
    if post.rubric == "text_pdf":  # настоящая страница демо-PDF с нашего сайта (17.11.2026); не скачалась — пост выйдет текстом
        try:
            url = await threads.upload_image(await pdfpost.hero_bytes(), f"numerita_{post.id}_pdf.jpg")
        except Exception:
            log.exception("Превью PDF к посту #%s не загружено, публикую без него", post.id)
            return []
        await db.set_image(post.id, url)
        return [url]
    try:
        puzzle = json.loads(post.card) if post.card else None
        if puzzle and "grid" in puzzle:  # головоломка «какие числа ты видишь первыми»
            data = await asyncio.to_thread(
                render_grid, puzzle["grid"], puzzle["title"], puzzle["palette"], f"{post.id}-grid"
            )
            urls = [await threads.upload_image(data, f"numerita_{post.id}_grid.jpg")]
            await db.set_image(post.id, urls[0])
            return urls
        cards = carousel_from_json(post.card) or [Card.from_json(post.card) or card_from_text(post.text)]
        urls = []
        for i, card in enumerate(cards):
            data = await asyncio.to_thread(render_card, card, f"{post.id}-{i}-{post.text[:20]}")
            urls.append(await threads.upload_image(data, f"numerita_{post.id}_{i}.jpg"))
    except Exception:
        log.exception("Картинки к посту #%s не сделаны, публикую без них", post.id)
        return []
    await db.set_image(post.id, "\n".join(urls))
    return urls


async def heart_now(db: Storage, threads: ThreadsClient, bot: Bot, cfg: Config) -> None:
    """Однократно: живая матрица-сердце с хуком и интригой, вне очереди."""
    grid = make_grid(random.Random(3), style="heart")
    text = (f"В этом сердце {len(grid['digits'])} цифр. И одно сочетание ждёт именно тебя.\n"
            "Не ищи — смотри. Первые три секунды честнее любых раздумий.\n"
            "Увидел? Теперь главное: в нумерологии первое замеченное число читают как послание дня. "
            "И у каждого оно своё.\n"
            "Напиши в ответах, что показало тебе сердце, — расскажу, о чём оно 🤍")
    card = json.dumps({**json.loads(grid_json(grid, SHAPES["heart"][0], 2)), "anim": True}, ensure_ascii=False)
    post_id = await db.add_draft("heart-grid-now-2026-10-28", text, "grid", None, card)
    post = await publish(await db.get(post_id), db, threads, bot, "", True)
    await db.kv_set("heart:post", str(post_id))
    if not post.threads_id:
        await notify_admins(bot, cfg, f"⚠️ Сердце не вышло: {post.error}")


async def confirm_heart(db: Storage, threads: ThreadsClient, bot: Bot, cfg: Config) -> None:
    """Владельцу — только квитанция Threads: ссылка на вышедший пост или причина отказа. Если Threads не принял
    видео — тот же пост один раз выходит картинкой (живое сердце остаётся в канале владельца отдельно)."""
    raw = await db.kv_get("heart:post")
    if not raw:  # пост выложила прежняя версия бота — находим его по теме
        rows = await db._rows("SELECT id FROM posts WHERE topic = 'heart-grid-now-2026-10-28' ORDER BY id LIMIT 1")
        raw = str(rows[0]["id"]) if rows else "done:none"
        await db.kv_set("heart:post", raw)
    if raw.startswith("done"):
        return
    post = await db.get(int(raw))
    if not post:
        return
    remote = post.threads_id if post.threads_id not in (None, "published") else None
    if not remote:  # номера нет — ищем в самом Zernio; не нашли — пост не вышел
        found = await threads.find_posts("В этом сердце", datetime.now(timezone.utc) - timedelta(days=2))
        remote = found[0].get("_id") if found else None
    status, url, error = await threads.post_status(remote) if remote else ("failed", None, post.error)
    if status == "published":
        await db.kv_set("heart:post", "done:" + raw)
        await notify_admins(bot, cfg, f"💗 Живое сердце в Threads: {url or 'вышло, ссылку Zernio не дал'}")
    elif status in ("failed", "partial", "cancelled"):
        # Слово владельца: сначала ДНК, «а за ним сердце» — ждём, пока выйдет матрица-ДНК.
        dna = await db._rows("SELECT id FROM posts WHERE rubric = 'grid' AND status = 'published' "
                             "AND card LIKE ?", ('%"style": "dna"%',))
        if not dna:
            return
        await db.kv_set("heart:post", "done:" + raw)
        card = json.loads(post.card)
        if not card.get("anim"):
            await notify_admins(bot, cfg, f"⚠️ Сердце картинкой Threads тоже не принял: {error or status}.")
            return
        card["anim"] = False
        retry = await db.add_draft("heart-grid-image-2026-10-28", post.text, "grid", None,
                                   json.dumps(card, ensure_ascii=False))
        again = await publish(await db.get(retry), db, threads, bot, "", True)
        await db.kv_set("heart:post", str(retry) if again.threads_id else "done:" + raw)
        await notify_admins(bot, cfg, f"⚠️ Threads не принял видео-сердце ({error or status}). "
                                      "Выкладываю то же сердце картинкой — пришлю ссылку, когда Threads подтвердит.")


VENUS_TEXT = (
    "Венера сейчас идёт назад — так это видно с Земли.\n"
    "24 октября она прошла между нами и Солнцем, а до 14 ноября «пятится» из Скорпиона в Весы. Так же было осенью "
    "2018-го и будет в 2034-м: за 8 лет её путь складывается в розу с пятью лепестками — на видео настоящие положения "
    "планеты.\nА пройти по диску Солнца она сможет только 11 декабря 2117 года.\n"
    "В языке чисел Венера — шестёрка. Рождённые 6, 15, 24, это ваша осень: кого из прошлого вы бы сейчас поблагодарили?")


async def venus_post(db: Storage, threads: ThreadsClient, bot: Bot, cfg: Config) -> None:
    """Однократно 29.10: «Роза Венеры» — видео из настоящих положений планеты (venusrose.py) и пост. Владельцу —
    только квитанция Threads со ссылкой."""
    from .venusrose import render_video
    data = await asyncio.to_thread(render_video)
    url = await threads.upload_image(data, "numerita_venus_rose.mp4", "video/mp4")
    post_id = await db.add_draft("venus-rose-2026-10-29", VENUS_TEXT, "text_sky")
    remote = await threads.publish_text(VENUS_TEXT, topic_tag_for("text_sky"), None, None, url, media_kind="sky_video")
    await db.set_threads_id(post_id, remote or "published")
    await db.mark_published(post_id)
    status, link, error = ("unknown", None, None)
    for _ in range(12):  # Threads обрабатывает видео не сразу — ждём квитанцию до ~6 минут
        await asyncio.sleep(30)
        status, link, error = await threads.post_status(remote) if remote else ("unknown", None, None)
        if status in ("published", "failed", "partial"):
            break
    await notify_admins(bot, cfg, f"🌹 Роза Венеры в Threads: {link}" if status == "published"
                        else f"⚠️ Роза Венеры: Threads ответил «{status}» {error or ''}")


PAIR_STAR_TEXT = (
    "Звезда вашей пары ✨\n"
    "Две окружности встречаются — и в пересечении рождается третья энергия, общая на двоих. Нумерология считает её "
    "просто: число души одного + число души другого, сведённые к одной цифре.\n"
    "6 + 8 = 14 → 5. Шестёрка сажает сад, восьмёрка строит забор. А вместе — Меркурий: лёгкость, свобода и внезапное "
    "«поехали на море».\n"
    "Сложи свой день рождения и день рождения любимого человека — какая звезда родилась у вас? Напиши — расскажу, "
    "что она светит вам двоим 🤍")


async def pair_star_post(db: Storage, threads: ThreadsClient, bot: Bot, cfg: Config) -> None:
    """Однократно 29.10 (слово владельца): «Звезда пары» — два кольца цифр, в пересечении рождается звезда союза
    (pairstar.py), пост под музыку. Владельцу — только квитанция Threads со ссылкой."""
    from .pairstar import render_video
    data = await asyncio.to_thread(render_video, 6, 8)
    url = await threads.upload_image(data, "numerita_pair_star.mp4", "video/mp4")
    post_id = await db.add_draft("pair-star-2026-10-29", PAIR_STAR_TEXT, "text_heaven_pairs")
    remote = await threads.publish_text(PAIR_STAR_TEXT, topic_tag_for("text_heaven_pairs"), None, None, url,
                                        media_kind="pair_video")
    await db.set_threads_id(post_id, remote or "published")
    await db.mark_published(post_id)
    status, link, error = ("unknown", None, None)
    for _ in range(12):
        await asyncio.sleep(30)
        status, link, error = await threads.post_status(remote) if remote else ("unknown", None, None)
        if status in ("published", "failed", "partial"):
            break
    await notify_admins(bot, cfg, f"✨ Звезда пары в Threads: {link}" if status == "published"
                        else f"⚠️ Звезда пары: Threads ответил «{status}» {error or ''}")


async def baza6_post(db: Storage, threads: ThreadsClient, generator: Generator, bot: Bot, cfg: Config) -> None:
    """Однократно 29.10 (слово владельца: «золотые правила рождённых 6, 15, 24 — подтверждаю, делай огонь»).
    Владельцу — квитанция Threads со ссылкой."""
    from pathlib import Path as _Path
    from .autopost import load_rubrics
    rubric = next(r for r in load_rubrics(_Path(__file__).parent.parent / "prompts" / "content_plan.md")
                  if r.key == "text_baza")
    topic = rubric.text.replace("{group}", "6, 15, 24").replace("{digit}", "6")
    text, _ = split_card_hook(await generator.write_post(f"{topic}\n\n{text_mode.STYLE}"))
    text = await antidupe_gate(db, generator, await hook_gate(generator, text), datetime.now(timezone.utc))
    if not text:
        await notify_admins(bot, cfg, "⚠️ «Золотые правила 6, 15, 24» не прошли контролёр текста — перепишу в следующий раз.")
        return
    post_id = await db.add_draft("Золотые правила рождённых 6, 15, 24", text, "text_baza")
    post = await publish(await db.get(post_id), db, threads, bot, "", False)
    status, link, error = ("unknown", None, None)
    for _ in range(10):
        await asyncio.sleep(30)
        if not post.threads_id or post.threads_id == "published":
            break
        status, link, error = await threads.post_status(post.threads_id)
        if status in ("published", "failed", "partial"):
            break
    await notify_admins(bot, cfg, f"🔥 Золотые правила 6, 15, 24 в Threads: {link}" if status == "published"
                        else f"⚠️ Золотые правила 6, 15, 24: Threads ответил «{status}» {error or ''}")


async def run_stories(db: Storage, threads: ThreadsClient, generator: Generator, bot: Bot, cfg: Config,
                      now: datetime, batch: list[dict]) -> None:
    """Одна история в день (если есть) и приглашение присылать истории раз в 2 дня."""
    from . import stories
    async def out(topic: str, text: str, rubric: str) -> Post | None:
        text = await antidupe_gate(db, generator, await hook_gate(generator, await coherence_gate(generator, text)), now)
        if not text:
            return None
        post = await publish(await db.get(await db.add_draft(topic, text, rubric)), db, threads, bot, "", False)
        return post if post.status != "failed" else None
    # 30.10.2026, слово владельца: «непонятно, выдумка — такое больше не выпускай». История идёт в Threads только
    # с числами хотя бы двух участников (иначе нумерологии нет и пост превращается в пересказ чужой драмы) и проходит
    # редактора цельности; без чисел — отклоняем, без «реальная история» в тексте.
    batch = [s for s in batch if sum(1 for p in s.get("people", []) if p.get("soul") or p.get("destiny")) >= 2]
    if batch and not await db.kv_get(f"stories:day:{now:%Y-%m-%d}"):
        story = batch[0]
        text, _ = split_card_hook(await generator.write_post(
            stories.STORY_RULES.format(text=story.get("text", "")[:2500], numbers=stories.numbers_line(story))
            + "\n\n" + text_mode.STYLE))
        post = await out("История подписчицы", text, "text_story")
        await db.kv_set(f"stories:day:{now:%Y-%m-%d}", "1")
        status, link = ("unknown", None)
        if post and post.threads_id and post.threads_id != "published":
            await asyncio.sleep(60)
            status, link, _ = await threads.post_status(post.threads_id)
        await stories.mark(story.get("id"), "used" if post else "rejected", link if status == "published" else None)
        if post:
            await notify_admins(bot, cfg, f"📖 История подписчицы в Threads: {link or 'ждём квитанцию'}")
    elif await stories.due_call(db, now):
        text, _ = split_card_hook(await generator.write_post(stories.CALL_RULES + "\n\n" + text_mode.STYLE))
        if await out("Присылайте истории", text, "text_story_call"):
            await db.kv_set("stories:last_call", now.isoformat())


NOTES_ENABLED = False  # слово владельца 02.11.2026: «объяснительные» больше не делаем — людям не нравится, видно, что писал ИИ
BANNED_FORMAT = re.compile(r"^\W*(объяснительная|жалоба|заявление|расписка|претензия|характеристика|записка от|explanatory note|letter of explanation|complaint from|statement from|memo from)", re.I)


COMPAT_PERCENT = re.compile(r"(совместим\w*|compatib\w*)[^.\n]{0,60}\d{1,3}\s?%|\d{1,3}\s?%[^.\n]{0,40}(совместим|compatib)", re.I)


def has_compat_percent(text: str) -> bool:
    """Слово владельца 03.11.2026: проценты совместимости не рисуем нигде — совместимость образ, а не измерение."""
    return bool(COMPAT_PERCENT.search(text or ""))


def banned_format(text: str) -> bool:
    """Первая строка поста — «Объяснительная от шестёрки», «Жалоба от…» и подобное: формат снят по слову владельца 02.11.2026."""
    first = next((line for line in (text or "").splitlines() if line.strip()), "")
    return bool(BANNED_FORMAT.match(first))


async def retire_banned(db: Storage, threads: ThreadsClient, bot: Bot, cfg: Config, now: datetime) -> None:
    """Снять уже вышедшие посты снятого формата, у которых подтверждённо нет реакции (0–2 лайка, без комментариев). «Снят» — только по статусу площадки.
    Посты с реакцией (3+ лайков или комментарий) не трогаем. Каждый пост — один раз."""
    from . import zero_cleanup
    for post in await db.recent_published(now - timedelta(days=3)):
        if not banned_format(post.text) or await db.kv_get(f"retire:{post.id}") == "done":
            continue
        try:
            metrics = await threads.post_stats(post.threads_id)
            if not zero_cleanup.fresh_zero(metrics, now):
                continue  # данных нет или есть реакция — не трогаем
            _, comments = await threads._request("GET", f"/inbox/comments/{post.threads_id}", params={"accountId": threads.account_id, "limit": 50})
            if comments.get("comments"):
                continue
            await threads.unpublish(post.threads_id)
            status, _, _ = await threads.post_status(post.threads_id)
        except ThreadsError as e:
            log.warning("Снятие формата-«объяснительной» %s не удалось: %s", post.id, e)
            continue
        if status not in ("published", "publishing", "partial"):
            await db.kv_set(f"retire:{post.id}", "done")
            await db.delete(post.id)
            await notify_admins(bot, cfg, f"🗑 Снят пост #{post.id} («{post.text.strip().splitlines()[0][:70]}») — формат-объяснительная без реакции. Статус площадки: {status}.")
        else:
            await notify_admins(bot, cfg, f"⚠️ Пост #{post.id} не снялся: Threads всё ещё показывает «{status}». Пробую ещё.")


def is_english_text(text: str) -> bool:
    """Слово владельца 03.11.2026: написал по-английски — пост по-английски в английский Threads; по-русски — по-русски. Латиница есть, кириллицы нет."""
    return bool(re.search(r"[A-Za-z]", text or "")) and not lang.has_cyrillic(text)


_EN_STORE: Storage | None = None


async def en_store(cfg: Config) -> Storage | None:
    """Хранилище английского завода (схема «en» в общей базе Postgres) — только в русском процессе; без Postgres передать запрос нельзя."""
    global _EN_STORE
    if lang.is_en() or not cfg.database_url:
        return None
    if _EN_STORE is None:
        store = PgStorage(cfg.database_url, schema="en")
        await store.init()
        _EN_STORE = store
    return _EN_STORE


async def en_queue_push(en_db: Storage, key: str, item: dict) -> None:
    items = json.loads(await en_db.kv_get(key) or "[]")
    await en_db.kv_set(key, json.dumps((items + [item])[-30:], ensure_ascii=False))


async def en_queue_pop(db: Storage, key: str) -> list[dict]:
    items = json.loads(await db.kv_get(key) or "[]")
    if items:
        await db.kv_set(key, "[]")
    return items


async def en_owner_tick(bot: Bot, cfg: Config, db: Storage, threads: ThreadsClient | None, generator: Generator) -> None:
    """Английский завод: принимает слово владельца из очереди (owner:inbox), пишет английский пост и присылает с кнопками; исполняет нажатия (owner:actions)."""
    for req in await en_queue_pop(db, "owner:inbox"):
        try:
            text = await generator.write_post(req["topic"])
        except GenerationError as e:
            await bot.send_message(req["chat_id"], f"[EN] ❌ {e}")
            continue
        post = await db.get(await db.add_draft(req["topic"], text))
        await bot.send_message(req["chat_id"], "[EN] " + post_card(post, cfg), reply_markup=post_keyboard(post, EnPostAction))
    for act in await en_queue_pop(db, "owner:actions"):
        post = await db.get(act["post_id"])
        chat, msg = act["chat_id"], act.get("message_id")
        if post is None or post.status == "deleted":
            await bot.send_message(chat, "[EN] Пост не найден или удалён.")
            continue
        action = act["action"]
        try:
            if action == "publish":
                since = datetime.now(timezone.utc)
                post = await publish(post, db, threads, bot, "", cfg.cards)
                if post.status != "failed" and threads is not None:
                    asyncio.create_task(post_receipt(bot, cfg, db, threads, since))  # «вышло» — по квитанции площадки
            elif action in ("in1h", "tomorrow"):
                now = datetime.now(cfg.timezone)
                when = now + timedelta(hours=1) if action == "in1h" else datetime.combine(now.date() + timedelta(days=1), time(10, 0), cfg.timezone)
                await db.schedule(post.id, when)
                post = await db.get(post.id)
            elif action == "redo":
                await db.update_text(post.id, await generator.write_post(post.topic, previous=post.text))
                post = await db.get(post.id)
            elif action == "delete":
                await db.delete(post.id)
                post = await db.get(post.id)
        except (GenerationError, ThreadsError) as e:
            await bot.send_message(chat, f"[EN] ❌ {e}")
            continue
        card = "[EN] " + post_card(post, cfg)
        try:
            if msg:
                await bot.edit_message_text(card, chat_id=chat, message_id=msg, reply_markup=post_keyboard(post, EnPostAction))
            else:
                await bot.send_message(chat, card, reply_markup=post_keyboard(post, EnPostAction))
        except TelegramAPIError:
            await bot.send_message(chat, card, reply_markup=post_keyboard(post, EnPostAction))


MANUAL_TEST_UNTIL = datetime(2026, 11, 10, 23, 59)  # слово владельца 03.11.2026: неделя теста «руками против Zernio» (русский и английский аккаунты), потом сравниваем охват
MANUAL_HOURS = range(18, 23)


async def manual_test(db: Storage, bot: Bot, cfg: Config, post, now: datetime) -> bool:
    """Тест «руками против Zernio»: раз в сутки вечером один готовый текст (не матрица) не публикуется программой, а уходит владельцу на ручную публикацию в Threads.
    Остальные посты идут как обычно. Через сутки владелец присылает скриншот статистики — сравниваем просмотры и комментарии (по первой строке поста)."""
    hours = range(15, 23) if lang.is_en() else MANUAL_HOURS  # английскому — окно пошире: его аудитория в других часовых поясах
    if now.replace(tzinfo=None) > MANUAL_TEST_UNTIL or now.hour not in hours:
        return False
    if not (post.rubric or "").startswith("text_") or not await db.claim_slot(f"manual test {now.date().isoformat()}"):
        return False
    log_ = json.loads(await db.kv_get("manual:log") or "[]")
    first = next((line for line in post.text.splitlines() if line.strip()), "")[:80]
    log_.append({"date": now.date().isoformat(), "id": post.id, "rubric": post.rubric, "first": first})
    await db.kv_set("manual:log", json.dumps(log_[-30:], ensure_ascii=False))
    handle = "numerita.love, английский" if lang.is_en() else "numerita.ai"
    tag = "[EN] " if lang.is_en() else ""
    # Слово владельца 05.11.2026: копировать одним нажатием — отдельное сообщение под пост и отдельное под первый комментарий, ничего не выделять и не вырезать.
    messages = [f"{tag}✋ Ручной пост для теста #{len(log_)} ({handle}). Опубликуйте в Threads в ближайший час; через сутки пришлите скриншот статистики.\n"
                f"{'Ниже два сообщения: нажмите на каждое, оно копируется целиком.' if post.first_comment else 'Ниже сообщение: нажмите на него, оно копируется целиком.'}\n\n1️⃣ ПОСТ:",
                f"<pre>{html.escape(post.text)}</pre>"]
    if post.first_comment:
        messages += ["2️⃣ ПЕРВЫМ КОММЕНТАРИЕМ (после публикации поста):", f"<pre>{html.escape(post.first_comment)}</pre>"]
    for admin_id in cfg.admin_ids:
        try:
            for i, message in enumerate(messages):
                await bot.send_message(admin_id, message, parse_mode="HTML" if "<pre>" in message else None)
        except TelegramAPIError:
            log.exception("Ручной пост не отправлен админу %s", admin_id)
    await db.delete(post.id)  # программа этот пост не публикует
    return True


async def note_post(db: Storage, threads: ThreadsClient, generator: Generator, bot: Bot, cfg: Config,
                    now: datetime) -> None:
    """Рукописная записка от лица числа (zavod/note.py): числа по кругу, один пост в день."""
    from . import note
    from .cards import birth_days
    digit = int(await db.kv_get("note:last_digit") or 0) % 9 + 1
    await db.kv_set("note:last_digit", str(digit))
    raw = await generator.improve("Ты — Нумерита, остроумный нумеролог; пишешь по базе Нумериты.",
                                  await generator._with_knowledge(
                                      note.RULES.format(digit=digit, group=birth_days(digit)), str(digit)),
                                  max_tokens=700, kind="note")
    data = note.parse(raw)
    if not data:
        return
    caption = await antidupe_gate(db, generator, data["post"].strip(), now)
    if not caption:
        return
    style = "notebook" if await db.kv_get("note:style") == "photo" else "photo"  # через раз — тетрадь и фото листа
    await db.kv_set("note:style", style)
    image = await asyncio.to_thread(note.render, data["genre"], data["from"], data["body"], f"{now:%Y%m%d}{digit}",
                                    digit, style)
    url = await threads.upload_image(image, "numerita_note.jpg", "image/jpeg")
    post_id = await db.add_draft(f"Записка от числа {digit}", caption, "text_note")
    remote = await threads.publish_text(caption, topic_tag_for("text_note"), None, [url], media_kind="note_image")
    await db.set_threads_id(post_id, remote or "published")
    await db.mark_published(post_id)


NOTE8_BODY = ("Я не жадная. Я просто записываю, кто сколько должен.\nВ отпуск взяла таблицу расходов и калькулятор, "
              "а купальник забыла.\nКогда мне сказали «расслабься», я составила план расслабления на 12 пунктов.\n"
              "Прошу считать меня надёжной, а не скучной.\nСкучной я бываю только по графику: во вторник с 14:00 до 14:15.")
NOTE8_CAPTION = "Объяснительная от восьмёрки 😅\nРождённые 8, 17, 26 — узнали свой почерк? А у вас кто в семье ведёт таблицу расходов?"


async def note8_now(db: Storage, threads: ThreadsClient, bot: Bot, cfg: Config) -> None:
    """Однократно 29.10 (слово владельца: «очень хорошая объяснительная — прямо сейчас в Threads»): та самая
    записка, одобренная владельцем (seed «d»). Владельцу — квитанция Threads со ссылкой."""
    from . import note
    image = await asyncio.to_thread(note.render, "Объяснительная", "от восьмёрки, 26-го числа", NOTE8_BODY, "d", 8)
    url = await threads.upload_image(image, "numerita_note_8.jpg", "image/jpeg")
    post_id = await db.add_draft("Объяснительная от восьмёрки", NOTE8_CAPTION, "text_note")
    remote = await threads.publish_text(NOTE8_CAPTION, topic_tag_for("text_note"), None, [url], media_kind="note_image")
    await db.set_threads_id(post_id, remote or "published")
    await db.mark_published(post_id)
    status, link, error = ("unknown", None, None)
    for _ in range(10):
        await asyncio.sleep(30)
        status, link, error = await threads.post_status(remote) if remote else ("unknown", None, None)
        if status in ("published", "failed", "partial"):
            break
    await notify_admins(bot, cfg, f"📝 Объяснительная от восьмёрки в Threads: {link}" if status == "published"
                        else f"⚠️ Объяснительная от восьмёрки: Threads ответил «{status}» {error or ''}")


async def en_connect_text(threads: ThreadsClient | None) -> str:
    """Ссылка Zernio для подключения английского Threads в тот же профиль, где русский (слово владельца
    29.10.2026: один сервис — два аккаунта). В профиле Zernio может быть несколько аккаунтов одной площадки."""
    if threads is None:
        return "Zernio не настроен — ссылку получить нельзя."
    try:
        _, data = await threads._request("GET", "/accounts")
        accounts = data.get("accounts", [])
        if any((a.get("username") or "").lower().lstrip("@") == "numerita.love" for a in accounts):
            return "✅ Английский Threads numerita.love уже подключён в Zernio — завод запустит его сам в течение 10 минут."
        profile = next((a.get("profileId") for a in accounts if a.get("_id") == threads.account_id), None)
        if isinstance(profile, dict):  # Zernio отдаёт профиль объектом {_id, name}
            profile = profile.get("_id") or profile.get("id")
        if not isinstance(profile, str) or not profile:
            _, profs = await threads._request("GET", "/profiles")
            items = profs.get("profiles", [])
            profile = (items[0].get("_id") or items[0].get("id")) if items else None
        if not profile:
            return "⚠️ Zernio не показал профиль — подключить можно вручную: Connections → Threads → Connect."
        _, link = await threads._request("GET", "/connect/threads", params={"profileId": profile})
        url = link.get("authUrl") or link.get("url")
    except Exception as e:
        return f"⚠️ Не получилось взять ссылку у Zernio: {e}"
    if not url:
        return "⚠️ Zernio не дал ссылку для подключения."
    return ("Подключение английского Threads — 3 шага:\n"
            "1. Скопируй ссылку ниже и открой её в Safari в ЧАСТНОЙ вкладке (Вкладки → Частный доступ).\n"
            "2. Войди как numerita.love (не личный аккаунт!) и нажми «Разрешить».\n"
            "3. Всё. Завод сам найдёт аккаунт и запустит английские посты в течение 10 минут.\n\n" + url)


EN_HITS_RULES = (
    "Перескажи этот русский пост, который собрал много лайков и комментариев, для англоязычной аудитории Threads. "
    "Сохрани механику, числа, дни рождения, хук и концовку-вопрос; юмор переделай под носителей английского "
    "(узнавание, deadpan, правило трёх), русские реалии замени понятными. Не переводи дословно — сделай так, чтобы "
    "смешно было именно по-английски. Без ссылок, до 450 знаков. Верни только текст поста.\n\nПост:\n{text}"
)


async def seed_en_hits(db: Storage, generator: Generator) -> int:
    """Английский аккаунт (слово владельца 30.10.2026): самые активные русские посты — первыми, на английском.
    Берём их из схемы русского завода (public) в той же базе Postgres, ставим в очередь как приоритетные."""
    if not isinstance(db, PgStorage):
        return 0
    rows = await db.pool.fetch(
        "SELECT p.id, p.text, COALESCE(m.likes, 0) AS likes, "
        "(SELECT COUNT(*) FROM public.comment_replies c WHERE c.post_id = p.id) AS comments "
        "FROM public.posts p LEFT JOIN public.post_metrics m ON m.post_id = p.id "
        "WHERE p.status = 'published' AND COALESCE(p.rubric, '') NOT IN ('grid', 'text_note', 'jackpot', 'video', "
        "'carousel', 'news', 'text_hype', 'text_story') "
        "ORDER BY COALESCE(m.likes, 0) + 3 * (SELECT COUNT(*) FROM public.comment_replies c WHERE c.post_id = p.id) "
        "DESC LIMIT 8")
    added = 0
    for i, row in enumerate(rows):
        if (row["likes"] or 0) + 3 * (row["comments"] or 0) < 5:
            continue
        try:
            text = (await generator.write_post(EN_HITS_RULES.format(text=row["text"]))).strip()
        except GenerationError:
            continue
        text, _ = split_card_hook(text)
        if text and re.search(r"\d", text) and len(text) <= MAX_LENGTH:
            await db.queue_post(await db.add_draft(f"priority:en-hit-{i:02d}-{row['id']}", text, "text_seed"))
            added += 1
    return added


CINEMA_URL = "https://www.numerita.ru/m/cinema_stories_{lang}.mp4"
CINEMA_TEXT = {
    "ru": ("Говорят, ангелы не слушают сплетни. Правильно — мы их считаем 😌\n"
           "Пришлите свою историю из жизни — смешную, нелепую, «ну как так» — с датами рождения участников. "
           "Расскажу её здесь без имён и посчитаю, кто с кем на самом деле спорил.\n"
           "Как: 1) открыть Нумериту в Telegram 2) написать «история» 3) рассказать и указать даты.\n"
           "t.me/Numeritabot?start=ad_th_story"),
    "en": ("They say angels don't listen to gossip. Correct — we count it 😌\n"
           "Send me a real story from your life — funny, absurd, \"how did that even happen\" — with the birthdays "
           "of everyone involved. I'll retell it here, no names, and do the math on who was really arguing with whom.\n"
           "How: 1) open Numerita on Telegram 2) type \"story\" 3) tell it and add the dates.\n"
           "t.me/Numeritabot?start=ad_en_th_story"),
}


async def welcome_publish(db: Storage, threads: ThreadsClient, key: str, url: str) -> str:
    """Приветственный ролик (welcome.py) в Threads своего языка; русская версия — ещё и в Instagram. Квитанция — строкой."""
    from . import welcome
    code = "en" if lang.is_en() else "ru"
    text = welcome.CLIPS[key]["post"][code]
    post_id = await db.add_draft(f"Приветственный ролик {key} ({code})", text, "text_story_call")
    remote = await threads.publish_text(text, topic_tag_for("text_story_call"), None, None, url, media_kind="story_video")
    await db.set_threads_id(post_id, remote or "published")
    await db.mark_published(post_id)
    status, link, error = "unknown", None, None
    for _ in range(12):
        await asyncio.sleep(30)
        status, link, error = await threads.post_status(remote) if remote else ("unknown", None, None)
        if status in ("published", "failed", "partial"):
            break
    lines = [f"🎬 Ролик «{key}» в Threads: {link}" if status == "published"
             else f"⚠️ Ролик «{key}» в Threads: Threads ответил «{status}» {error or ''}"]
    if not lang.is_en():
        try:
            account = await instagram.account_id(db, threads)
            if account:
                _, payload = await threads._request("POST", "/posts", json={
                    "content": re.sub(r"\n*t\.me/\S+", "\n\nСсылка — в шапке профиля ✨", text),
                    "mediaItems": [{"type": "video", "url": url}],
                    "platforms": [{"platform": "instagram", "accountId": account}], "publishNow": True})
                st = (payload.get("post") or {}).get("status")
                lines.append(f"🎬 Instagram принял ролик «{key}» (статус: {st or 'нет'})." if st != "failed"
                             else f"⚠️ Instagram отклонил ролик «{key}».")
        except Exception as e:
            lines.append(f"⚠️ Instagram: {e}")
    return "\n".join(lines)


CITIES = [  # серия «Город силы» (просьба владельца 30.10.2026 через бот Нумериты; расчёт проверен Swiss Ephemeris)
    "Есть город, где в минуту твоего рождения Солнце стояло в самой высокой точке неба.\n\n"
    "И почти наверняка ты живёшь не там.\n\nНайти его можно за 10 секунд — по одному только времени рождения 👇",
    "В минуту твоего рождения где-то на Земле был ровно полдень: Солнце в самой высокой точке неба над одной "
    "линией-меридианом.\n\nПравило простое: каждый час до полудня сдвигает эту линию на 15° к востоку, каждый час "
    "после — на 15° к западу.\n\nРодился в Москве в 9 утра? Твоё Солнце было в высшей точке над Сибирью — где-то "
    "между Новосибирском и Иркутском.",
    "Так устроена астрокартография — метод, который астролог Джим Льюис развил в 1970-х. По традиции:\n\n"
    "☀️ Солнце в зените — город признания и карьеры\n🤍 Венера на закате — город любви и союзов\n"
    "🌙 Луна в надире — место, где ты по-настоящему дома\n— Сатурн на восходе — город испытаний: закаляет, но даётся "
    "тяжело\n\nЭто не приказ переезжать. Но очень интересно сверить с тем, где тебе и правда было хорошо.",
    "Проверь сам: где твоя линия Солнца — в городе, где ты живёшь, или там, куда давно тянет?\n\n"
    "Свою карту мира с линиями планет и лучшие города для карьеры, любви и дома Нумерита рисует в Telegram: "
    "t.me/Numeritabot?start=ad_th_cities → «Путь» → «Города силы».\n\n"
    "А в каком городе тебе было лучше всего? Напиши в комментариях — проверю по твоей дате.",
]


async def cities_series(db: Storage, threads: ThreadsClient) -> str:
    """Однократно: цепочка из 4 постов «Город силы» одним тредом. Возвращает квитанцию для владельца."""
    post_id = await db.add_draft("Город силы — серия 4", CITIES[0], "text_sky")
    remote = await threads.publish_text(CITIES[0], topic_tag_for("text_sky"), thread_items=CITIES)
    await db.set_threads_id(post_id, remote or "published")
    await db.mark_published(post_id)
    status, link, error = "unknown", None, None
    for _ in range(12):
        await asyncio.sleep(30)
        status, link, error = await threads.post_status(remote) if remote else ("unknown", None, None)
        if status in ("published", "failed", "partial"):
            break
    return (f"🏙 Серия «Город силы» (4 поста цепочкой) в Threads: {link}" if status == "published"
            else f"⚠️ Серия «Город силы»: Threads ответил «{status}» {error or ''}")


CINEMA_BAD = {"10206d9515b1794781bb9c544a339d2193bdcc271c9b6ec3cb9498e5e33394fc"}  # EN с русской первой репликой


async def cinema_stories(db: Storage, threads: ThreadsClient, bot: Bot, cfg: Config, now: datetime) -> bool:
    """Однократно 30.10 около 19:19 МСК (слово владельца): кино-ролик «Истории подписчиц» — RU в русский Threads и
    Instagram, EN — в английский Threads. Ролик собирает сервер бота Нумериты; пока файла нет — ждём (False)."""
    import httpx
    code = "en" if lang.is_en() else "ru"
    async with httpx.AsyncClient(timeout=120, follow_redirects=True) as http:
        r = await http.get(CINEMA_URL.format(lang=code))
    if r.status_code != 200 or len(r.content) < 100_000:
        return False
    if lang.is_en():  # 30.10: старая английская озвучка начиналась по-русски — этот файл не публикуем, ждём пересборку
        import hashlib
        if hashlib.sha256(r.content).hexdigest() in CINEMA_BAD:
            return False
    url = await threads.upload_image(r.content, f"numerita_stories_{code}.mp4", "video/mp4")
    text = CINEMA_TEXT[code]
    post_id = await db.add_draft(f"Истории подписчиц — кино ({code})", text, "text_story_call")
    remote = await threads.publish_text(text, topic_tag_for("text_story_call"), None, None, url, media_kind="story_video")
    await db.set_threads_id(post_id, remote or "published")
    await db.mark_published(post_id)
    lines = []
    status, link, error = ("unknown", None, None)
    for _ in range(12):
        await asyncio.sleep(30)
        status, link, error = await threads.post_status(remote) if remote else ("unknown", None, None)
        if status in ("published", "failed", "partial"):
            break
    lines.append(f"🎬 Кино «Истории подписчиц» в Threads: {link}" if status == "published"
                 else f"⚠️ Кино в Threads: Threads ответил «{status}» {error or ''}")
    if not lang.is_en():
        try:
            account = await instagram.account_id(db, threads)
            if account:
                _, payload = await threads._request("POST", "/posts", json={
                    "content": text.replace("t.me/Numeritabot?start=ad_th_story", "Ссылка — в шапке профиля ✨"),
                    "mediaItems": [{"type": "video", "url": url}],
                    "platforms": [{"platform": "instagram", "accountId": account}], "publishNow": True})
                st = (payload.get("post") or {}).get("status")
                lines.append(f"🎬 Instagram принял ролик (статус Zernio: {st or 'нет'}); ссылку дам по квитанции."
                             if st != "failed" else "⚠️ Instagram отклонил ролик.")
            else:
                lines.append("⚠️ Instagram не подключён в Zernio — ролик туда не ушёл.")
        except Exception as e:
            lines.append(f"⚠️ Instagram: {e}")
    await notify_admins(bot, cfg, "\n".join(lines))
    return True


GAS_TEXT = {  # ролик владельца 30.10.2026: «смешно — везде, с шуткой про газ, интрига, хук, ссылка на бота»
    "threads": "Мы попросили нейросеть озвучить ангела-хранителя.\n\nАнгел посмотрел в камеру и сказал: "
               "«Я Нумерита, и я делаю газ».\n\nХотели переозвучить. Потом посчитали — и оставили.\n\n"
               "Рождённым 1, 5, 9, 10, 14, 18, 19, 23 и 27 числа ангел не нужен: у вас педаль газа встроена "
               "с рождения 🔥 Остальным Нумерита покажет, где ваша педаль — и где вы всю жизнь давите на тормоз.\n\n"
               "Твоя дата → твоя педаль: t.me/Numeritabot?start=ad_th_gaz",
    "instagram": "Мы попросили нейросеть озвучить ангела-хранителя.\n\nАнгел посмотрел в камеру и сказал: "
                 "«Я Нумерита, и я делаю газ».\n\nХотели переозвучить. Потом посчитали — и оставили.\n\n"
                 "Рождённым 1, 5, 9, 10, 14, 18, 19, 23 и 27 числа ангел не нужен: педаль газа встроена с рождения 🔥 "
                 "Остальным Нумерита покажет, где ваша педаль — и где вы всю жизнь давите на тормоз.\n\n"
                 "Ссылка — в шапке профиля ✨",
    "channel": "<b>Ангел-хранитель оговорился. Или нет?</b>\n\nМы попросили нейросеть озвучить Нумериту. Она посмотрела "
               "в камеру и честно сказала: «Я Нумерита, и я делаю газ».\n\nХотели переозвучить. Потом посчитали — и "
               "оставили: 1 — Солнце, 5 — Меркурий, 9 — Марс. Рождённым 1, 5, 9, 10, 14, 18, 19, 23 и 27 числа "
               "газ выдают при рождении 🔥 Остальным ангел помогает найти педаль — и снять ногу с тормоза.\n\n"
               "<a href=\"https://t.me/Numeritabot?start=ad_th_tggaz\">Нажать на газ с Нумеритой →</a>",
}


# 30.10.2026, слово владельца: «вечером бомбить чаще, креативнее, разнообразнее — разные стили, хуки, сценарии, интриги,
# ловушки для внимания, факты, “узнал себя”, чтобы хотелось отправить другу». Приёмы идут по кругу (kv prime:angle).
PRIME_ANGLES = [
    "ИНТРИГА: начни с незаконченной истории («Она родилась 15-го — и первое, что сделала на свидании…») и раскрой "
    "развязку только в конце.",
    "ЛОВУШКА ВНИМАНИЯ: первая строка — неожиданное утверждение-противоречие («Самые упрямые люди — не восьмёрки»), "
    "дальше — неожиданный поворот и объяснение через числа.",
    "УДИВИТЕЛЬНЫЙ ФАКТ: один проверенный факт о числах, времени, мозге или космосе с живой цифрой, мостик к числу "
    "дня рождения как символическому образу.",
    "УЗНАЛ СЕБЯ: точный бытовой портрет рождённых в определённые дни — 3 детали, в которых человек узнает себя или "
    "близкого («это же моя сестра»).",
    "МИНИ-СЦЕНАРИЙ: короткая сценка-диалог двух чисел в быту (кухня, такси, свидание, чат с мамой) с панчлайном.",
    "ТЕСТ В ОДНУ СТРОКУ: «Ответь одним словом/буквой — скажу, какое у тебя число» и три варианта, честно по традиции.",
    "ЗАГАДКА: числовая загадка или «найди лишнее» с ответом в комментариях, связь с днями рождения.",
    "ТОП-РЕЙТИНГ: «Кто из чисел первым…» (опоздает, признается в любви, съест последний кусок) — 4–5 пунктов, смешно.",
]
PRIME_SHARE = (" Пиши так, чтобы читатель узнал себя или близкого и сам захотел показать пост другу; прямых призывов "
               "«отметь», «перешли», «отправь другу», «сохрани» не пиши — Threads за них убирает пост из рекомендаций.")


LIST_ROTATION = ["text_wealth", "text_success", "text_eras", "text_gifts", "text_loves", "text_secrets", "text_marriage", "text_battery", "text_roles", "text_outgrow",
                 "text_aroma", "text_marry", "text_avoid", "text_fears", "text_reaction", "text_lessons", "text_flags"]  # форматы-списки по 9 группам дней рождения (референсы 30.10)


DAILY_FORMATS = [  # бытовые форматы (слово владельца 30.10.2026 через сессию основного бота)
    ("Признавайтесь", "Шестёрки, признавайтесь: вы тоже 20 минут выбираете кружку под настроение, потому что «эстетика "
     "важна»? ☕ Напиши своё число души — угадаю твой бытовой пунктик.",
     "Life Path 6s, be honest: you spend 20 minutes picking the right mug because \"the vibe matters\"? ☕ Drop your "
     "number — I'll guess your tiny daily quirk."),
    ("Как разные числа…", "Как разные числа ждут доставку: 1 — уже звонит курьеру. 4 — следит по карте с таблицей. "
     "7 — забыл(а), что что-то заказывал(а). 9 — ждёт у двери и угощает курьера. А ты?",
     "How numbers wait for a delivery: 1 — already calling the courier. 4 — tracking it with a spreadsheet. 7 — forgot "
     "they ordered anything. 9 — waiting at the door with a snack for the courier. Which one are you?"),
    ("Диалог с Нумеритой", "Я: с понедельника начну новую жизнь. Нумерита: у тебя личный год завершений. Я: значит, "
     "завершу… понедельник. 🙂 А какой у тебя личный год? Скажу, с чем ему по пути.",
     "Me: new life starts Monday. Numerita: you're in a Personal Year of endings. Me: so I'll end… Monday. 🙂 What's "
     "your personal year? I'll tell you what it's good for."),
    ("Выбери вариант", "Пятница, вечер. Ты: А) диван и сериал Б) друзья и шум В) план на понедельник. Напиши букву и "
     "дату рождения — проверю, совпало ли с твоим числом.",
     "Friday night. You pick: A) couch + series B) friends + noise C) planning Monday. Reply with a letter and your "
     "birthday — I'll check if it matches your number."),
    ("Бытовая суперсила", "Бытовая суперсила по числу души: 2 — мирит всех в семейном чате. 5 — найдёт парковку где "
     "угодно. 8 — знает, где лежат все документы. Какая у тебя?",
     "Your everyday superpower by soul number: 2 — calms down every family group chat. 5 — finds parking anywhere. "
     "8 — knows where every document is. What's yours?"),
]


async def gas_post(db: Storage, threads: ThreadsClient | None, bot: Bot, cfg: Config) -> str:
    """Однократно (слово владельца 30.10.2026): смешной ролик «я делаю газ» — русский Threads, Instagram, канал."""
    from aiogram.types import FSInputFile
    path = Path(__file__).parent.parent / "assets/numerita_gas.mp4"
    lines = []
    if threads is not None:
        url = await threads.upload_image(path.read_bytes(), "numerita_gas.mp4", "video/mp4")
        text = GAS_TEXT["threads"]
        post_id = await db.add_draft("Ролик «я делаю газ»", text, "text_story_call")
        remote = await threads.publish_text(text, topic_tag_for("text_story_call"), None, None, url,
                                            media_kind="story_video")
        await db.set_threads_id(post_id, remote or "published")
        await db.mark_published(post_id)
        try:
            account = await instagram.account_id(db, threads)
            if account:
                _, payload = await threads._request("POST", "/posts", json={
                    "content": GAS_TEXT["instagram"], "mediaItems": [{"type": "video", "url": url}],
                    "platforms": [{"platform": "instagram", "accountId": account}], "publishNow": True})
                st = (payload.get("post") or {}).get("status")
                lines.append(f"Instagram принял ролик (Zernio: {st or 'нет статуса'})." if st != "failed"
                             else "⚠️ Instagram отклонил ролик.")
            else:
                lines.append("⚠️ Instagram не подключён в Zernio.")
        except Exception as e:
            lines.append(f"⚠️ Instagram: {e}")
        status, link, error = "unknown", None, None
        for _ in range(12):
            await asyncio.sleep(30)
            status, link, error = await threads.post_status(remote) if remote else ("unknown", None, None)
            if status in ("published", "failed", "partial"):
                break
        lines.insert(0, f"⛽ Газ в Threads: {link}" if status == "published"
                     else f"⚠️ Газ в Threads: Threads ответил «{status}» {error or ''}")
    if cfg.telegram_channel:
        try:
            msg = await bot.send_video(cfg.telegram_channel, FSInputFile(path), caption=GAS_TEXT["channel"],
                                       parse_mode="HTML", width=1080, height=1080, supports_streaming=True)
            await tgchannel.react(bot, cfg.telegram_channel, msg.message_id)
            ch = str(cfg.telegram_channel).lstrip("@")
            lines.append(f"Канал: t.me/{ch}/{msg.message_id}" if not ch.startswith("-") else "Канал: пост вышел.")
        except Exception as e:
            lines.append(f"⚠️ Канал: {e}")
    return "\n".join(lines)


async def grid_tonight(db: Storage, threads: ThreadsClient, bot: Bot, cfg: Config) -> None:
    """Однократно: выпуск 1 серии «Угадай число» — живая спираль. Владельцу — только квитанция Threads
    (confirm_grid_videos; не принял видео — спираль перевыходит картинкой)."""
    await db.claim_slot("grid new shapes first 2026-10-28")  # прежний принудительный выпуск спирали больше не нужен
    grid = make_grid(random.Random(28), style="spiral")
    text = ("Угадай число · выпуск 1\n"
            "В этой спирали спрятаны семь сочетаний. Глаз выхватит одно — первым, и это не обязательно самое яркое.\n"
            "Не ищи. Просто смотри три секунды.\n"
            "Какое число вынырнуло у тебя? Напиши в ответах — расскажу, о чём оно ✨")
    card = json.dumps({**json.loads(grid_json(grid, SHAPES["spiral"][0], 1)), "anim": True}, ensure_ascii=False)
    post_id = await db.add_draft("grid-tonight-2026-10-28", text, "grid", None, card)
    await db.kv_set("grid:issue", "1")
    await db.kv_set("grid:last_style", "spiral")
    post = await publish(await db.get(post_id), db, threads, bot, "", True)
    await notify_admins(bot, cfg, "🌀 «Угадай число · выпуск 1» отправлен в Threads. Ссылку пришлю, когда Threads "
                                  "подтвердит публикацию." if post.threads_id else f"⚠️ Спираль не вышла: {post.error}")


async def confirm_grid_videos(db: Storage, threads: ThreadsClient, bot: Bot, cfg: Config) -> None:
    """Живые матрицы за сутки: Threads не принял видео — тот же пост один раз выходит картинкой, владельцу причина.
    Два отказа подряд — видео-матрицы выключаются (gridvideo:broken), дальше только картинки."""
    since = datetime.now(timezone.utc) - timedelta(days=1)
    for post in await db.recent_published(since):
        if post.rubric != "grid" or not post.card or post.topic.startswith("heart-grid"):
            continue
        card = json.loads(post.card)
        key = f"gridcheck:{post.id}"
        image_retry = post.topic.endswith(":image")
        if not (card.get("anim") or image_retry) or await db.kv_get(key) or post.threads_id in (None, "published"):
            continue
        status, url, error = await threads.post_status(post.threads_id)
        if status == "published":
            await db.kv_set(key, "ok")
            await notify_admins(bot, cfg, f"✅ Матрица в Threads: {url or 'вышла, ссылку Zernio не дал'}")
        elif status in ("failed", "partial", "cancelled") and image_retry:
            await db.kv_set(key, "failed")
            await notify_admins(bot, cfg, f"⚠️ Threads не принял и картинку матрицы: {error or status}.")
        elif status in ("failed", "partial", "cancelled"):
            await db.kv_set(key, "failed")
            fails = int(await db.kv_get("gridvideo:fails") or 0) + 1
            await db.kv_set("gridvideo:fails", str(fails))
            if fails >= 2:
                await db.kv_set("gridvideo:broken", error or status)
            await notify_admins(bot, cfg, f"⚠️ Threads не принял живую матрицу ({error or status}). Картинкой не "
                                          "выкладываю (слово владельца 30.10) — разберусь с форматом видео.")


async def ensure_grid_video(post: Post, db: Storage, threads: ThreadsClient) -> str | None:
    """Живая матрица: видео формы с переливами и музыкой, если пост отмечен anim. Сбой — выйдет картинкой."""
    try:
        puzzle = json.loads(post.card) if post.card else {}
    except ValueError:
        return None
    if not puzzle.get("anim") or puzzle.get("grid", {}).get("style") not in SHAPES:
        return None
    if await db.kv_get("gridvideo:broken"):  # Threads не принял живую матрицу — пока выходим картинкой
        return None
    saved = await db.kv_get(f"gridvideo:{post.id}")
    if saved:
        return saved
    try:
        from .gridvideo import render_video
        data = await asyncio.to_thread(render_video, puzzle["grid"], puzzle["title"], puzzle["palette"],
                                       f"{post.id}-grid")
        url = await threads.upload_image(data, f"numerita_{post.id}_grid.mp4", "video/mp4")
    except Exception:
        log.exception("Живая матрица к посту #%s не собралась — выйдет картинкой", post.id)
        return None
    await db.kv_set(f"gridvideo:{post.id}", url)
    return url


LINK_LINE = re.compile(r"\S*t\.me/\S+")


def links_to_comment(text: str, first_comment: str | None) -> tuple[str, str | None]:
    """Ссылок в тексте поста не оставляем (prompts/threads_rules.md): переносим в первый комментарий."""
    links = LINK_LINE.findall(text)
    if not links:
        return text, first_comment
    clean = "\n".join(line.rstrip() for line in LINK_LINE.sub("", text).splitlines() if line.strip()).strip()
    return clean, first_comment or FIRST_COMMENTS[0].format(link=links[0])


NETWORK_ERROR = re.compile(r"Не удалось связаться|вернул ошибку 5\d\d|timed? ?out|502|503|504", re.I)
PUBLISH_RETRIES = 3
PUBLISH_RETRY_AFTER = timedelta(minutes=15)


async def publish(
    post: Post, db: Storage, threads: ThreadsClient | None, bot: Bot, channel: str, cards: bool = True
) -> Post:
    """Публикует в Threads (с картинкой-карточкой) и в Telegram-канал. Куда уже вышло, повторно не отправляет."""
    if threads is None and not channel:
        await db.mark_failed(
            post.id,
            "Некуда публиковать: подключите Zernio (ZERNIO_API_KEY, ZERNIO_ACCOUNT_ID) или канал (TELEGRAM_CHANNEL).",
        )
        return await db.get(post.id)

    errors = []
    if threads is not None and not post.threads_id and await db.kv_get(f"publish_retry:{post.id}"):
        try:  # прошлый раз связь оборвалась — пост мог выйти; дубль недопустим
            found = await threads.find_post(strip_credits(links_to_comment(post.text, None)[0]),
                                            datetime.now(timezone.utc) - timedelta(days=2))
        except ThreadsError:
            found = "unknown"
        if found:
            await db.set_threads_id(post.id, found if found != "unknown" else "published")
            post = await db.get(post.id)
    if threads is not None and not post.threads_id:
        try:
            grid_exception = text_mode.grid_post(post)
            video_url = (json.loads(post.card) or {}).get("video") if post.card and not text_mode.enabled() else None
            grid_video = await ensure_grid_video(post, db, threads) if grid_exception else None
            media_kind = 'number_grid_video' if grid_video else 'number_grid'
            video_url = grid_video or video_url
            image_urls = await ensure_images(post, db, threads) if not video_url and (
                (cards and not text_mode.enabled()) or grid_exception or post.rubric == "text_pdf") else []
            if grid_exception and not grid_video and post.rubric == "grid" and (json.loads(post.card or "{}") or {}).get("anim"):
                raise ThreadsError("Живая матрица не собралась — картинкой не выпускаю (слово владельца 30.10).")
            if grid_exception and not grid_video and len(image_urls)!=1:
                raise ThreadsError('Матрица не загружена; головоломка без изображения не публикуется.')
            text, first_comment = (
                (post.text, post.first_comment) if post.link_mode == "text"  # эксперимент: ссылка в тексте
                else links_to_comment(post.text, post.first_comment)
            )
            text = strip_credits(text)  # без «по мотивам @…» и чужих @упоминаний
            threads_id = await threads.publish_text(
                text, topic_tag_for(post.rubric, text), first_comment, image_urls, video_url,
                **({'media_kind':media_kind} if grid_exception else {'media_kind':'note_image'} if post.rubric == "text_pdf" and image_urls else {})
            )
            await db.set_threads_id(post.id, threads_id or "published")
        except ThreadsError as e:
            errors.append(f"Threads: {e}")
    if channel and threads is None and not post.tg_message_id:  # с Threads канал получает лучшее (tgchannel)
        try:
            sent = await bot.send_message(channel, post.text)
        except TelegramAPIError as e:
            errors.append(f"Telegram-канал {channel}: {e.message}. Бот должен быть админом канала с правом публикации.")
        else:
            await db.set_tg_message_id(post.id, str(sent.message_id))

    if errors and threads is not None and NETWORK_ERROR.search(errors[0]) and not post.threads_id:
        # Сбой связи: сначала проверяем, не вышел ли пост на самом деле, потом сами повторяем — без кнопок владельцу.
        attempts = int(await db.kv_get(f"publish_retry:{post.id}") or 0)
        try:
            found = await threads.find_post(strip_credits(links_to_comment(post.text, None)[0]),
                                            datetime.now(timezone.utc) - timedelta(days=1))
        except ThreadsError:
            found = None
            attempts = PUBLISH_RETRIES  # не можем проверить — повторять вслепую нельзя (дубль поста)
        if found:
            await db.set_threads_id(post.id, found)
            errors = errors[1:]
        elif attempts < PUBLISH_RETRIES:
            await db.kv_set(f"publish_retry:{post.id}", str(attempts + 1))
            await db.schedule(post.id, datetime.now(timezone.utc) + PUBLISH_RETRY_AFTER)
            log.warning("Пост #%s: сбой связи с Zernio, повторю через 15 минут (%s)", post.id, errors[0])
            return await db.get(post.id)
    if errors:
        await db.mark_failed(post.id, " ".join(errors))
    else:
        await db.mark_published(post.id)
    return await db.get(post.id)


async def send_voice(bot: Bot, chat_id: int, post: Post, cfg: Config) -> None:
    try:
        audio = await synthesize(post.text, cfg.tts_voice, cfg.tts_rate)
    except Exception:
        log.exception("TTS failed for post %s", post.id)
        await bot.send_message(chat_id, f"Не удалось озвучить пост #{post.id}.")
        return
    await bot.send_voice(
        chat_id,
        BufferedInputFile(audio, filename=f"post_{post.id}.mp3"),
        caption=f"🔊 Пост #{post.id}",
    )


def create_router(cfg: Config, plan: ContentPlan) -> Router:
    router = Router()

    @router.channel_post()
    async def channel_post_like(message: Message):
        """Слово владельца 31.10.2026: бот-админ канала ставит положительную реакцию и на посты, выложенные другими (админом, основным ботом).
        Свои посты уже с реакцией (tgchannel.react). Только наш канал; одна реакция на пост."""
        if not cfg.telegram_channel or message.message_id in tgchannel.REACTED:
            return
        chat = message.chat
        if str(chat.id) != str(cfg.telegram_channel) and f"@{chat.username}".lower() != str(cfg.telegram_channel).lower():
            return
        await tgchannel.react(message.bot, chat.id, message.message_id)
    router.message.filter(F.from_user.id.in_(cfg.admin_ids))

    @router.message(Command('safety'))
    async def safety_handler(message: Message, db: Storage):
        await message.answer(await api_budget.report(db,datetime.now(timezone.utc)),parse_mode=None)

    @router.message(Command("angel_ok"))
    async def angel_ok_handler(message: Message, db: Storage):
        from . import welcome
        if not await db.kv_get("angel3:ref_url"):
            await message.answer("Картинки новой Нумериты ещё нет.", parse_mode=None)
            return
        await db.kv_set("angel3:approved", "yes")
        await db.kv_set("welcome:build", "")  # пересобрать: «Ангел» с новой Нумеритой, остальное из оплаченного
        await db.kv_set(f"welcome:tries:{welcome.BUILD}", "0")
        await message.answer(f"Принято: снимаю «Ангела» с новой Нумеритой (≈$0,84, потолок ${welcome.CEILING_USD:.2f}). "
                             "Ролики придут, когда пройдут проверку.", parse_mode=None)

    @router.message(Command("angel_no"))
    async def angel_no_handler(message: Message, db: Storage):
        await db.kv_set("angel3:approved", "no")
        await message.answer("Принято: новую картинку не снимаю, денег на видео не трачу.", parse_mode=None)

    @router.message(Command("connect_en"))
    async def connect_en_handler(message: Message, threads: ThreadsClient | None):
        await message.answer(await en_connect_text(threads), parse_mode=None, disable_web_page_preview=True)

    @router.message(Command("cleanup"))
    async def cleanup_handler(message: Message, db: Storage):
        await message.answer(await zero_cleanup.report(db, datetime.now(cfg.timezone)), parse_mode=None)

    @router.message(Command("params"))
    async def params_handler(message: Message, db: Storage):
        code = "en" if lang.is_en() else "ru"
        await message.answer("\n".join(await postmatrix.stats_lines(db, datetime.now(cfg.timezone), code)), parse_mode=None)

    @router.message(Command("rubrics"))
    async def rubrics_handler(message: Message, db: Storage):
        now = datetime.now(cfg.timezone)
        raw = funnel.own_language(await funnel.fetch_raw(7))
        table = await attribution.rubric_table(db, now, 7, raw)
        from .optimizer import RUBRIC_NAMES
        await message.answer("\n".join(attribution.lines(table, await attribution.outcomes(db, raw), RUBRIC_NAMES, top=12)), parse_mode=None)

    @router.message(Command("profit"))
    async def profit_handler(message: Message, db: Storage):
        now = datetime.now(cfg.timezone)
        st = await profit.state(db, now)
        await message.answer("\n".join(profit.lines(st) + chain_lines(st["chain"])), parse_mode=None)

    @router.message(Command("reviews"))
    async def reviews_handler(message: Message, db: Storage):
        await message.answer(await constraint.report(db, datetime.now(cfg.timezone)), parse_mode=None)

    @router.message(Command("performance"))
    async def performance_handler(message: Message, db: Storage):
        await message.answer(await performance.report(db, datetime.now(timezone.utc)), parse_mode=None)

    @router.message(Command("openrouter"))
    async def openrouter_handler(message: Message):
        await message.answer(await costs.openrouter_report(os.getenv("OPENROUTER_MANAGEMENT_KEY", "").strip()), parse_mode=None)

    @router.message(Command("humans"))
    async def humans_handler(message: Message, db: Storage):
        from . import humans
        await message.answer(await humans.report(db, datetime.now(timezone.utc)), parse_mode=None)

    @router.message(Command("costs3"))
    async def costs3_handler(message: Message, db: Storage, generator: Generator):
        await message.answer(await costs.report_days(db, generator, cfg.timezone, 3), parse_mode=None)

    @router.message(Command("daily"))
    async def daily_handler(message: Message, db: Storage, threads: ThreadsClient | None = None):
        if threads is None:
            await message.answer("Threads не подключён.", parse_mode=None)
            return
        await message.answer(await performance.daily_summary(db, threads, datetime.now(timezone.utc)), parse_mode=None)

    @router.message(Command("followers"))
    async def followers_handler(message: Message, db: Storage, threads: ThreadsClient | None = None):
        """/followers 110 — владелец называет настоящее число подписчиков из Threads; сводка показывает его как истину и честно сверяет с Zernio."""
        arg = (message.text or "").split(maxsplit=1)[1:] or [""]
        if not arg[0].strip().isdigit():
            await message.answer("Напишите число из профиля Threads, например: /followers 110", parse_mode=None)
            return
        n, today = int(arg[0].strip()), datetime.now(cfg.timezone).date()
        await db.kv_set(performance.followers_prefix(threads) + "manual", f"{n}|{today.isoformat()}")
        await message.answer(f"Записано: подписчиков {n} на {today:%d.%m}. В сводке это теперь главное число, а Zernio сверяется с ним.", parse_mode=None)

    router.callback_query.filter(F.from_user.id.in_(cfg.admin_ids))

    async def new_post(message: Message, topic: str, db: Storage, generator: Generator) -> None:
        status = await message.answer("✍️ Пишу пост…")
        try:
            text = await generator.write_post(topic)
        except GenerationError as e:
            await status.edit_text(f"❌ {e}")
            return
        post = await db.get(await db.add_draft(topic, text))
        await status.edit_text(post_card(post, cfg), reply_markup=post_keyboard(post))
        if cfg.tts_auto:
            await send_voice(message.bot, message.chat.id, post, cfg)

    @router.message(CommandStart())
    @router.message(Command("help", ignore_case=True))
    async def on_help(message: Message) -> None:
        await message.answer(HELP)

    @router.message(Command("new", ignore_case=True))
    async def on_new(message: Message, command: CommandObject, db: Storage, generator: Generator) -> None:
        if not command.args:
            await message.answer("Напишите тему после команды, например: /new утренние ритуалы")
            return
        await new_post(message, command.args.strip(), db, generator)

    @router.message(Command("status", ignore_case=True))
    async def on_status(message: Message, db: Storage, generator: Generator, threads: ThreadsClient | None) -> None:
        kb = generator.knowledge
        if not kb.url:
            kb_line = "выключена (KB_URL пустой)"
        elif kb.data:
            kb_line = f"загружена, версия {kb.data.get('version', '?')}"
        else:
            kb_line = "ещё не загружалась (загрузится с первым постом)"
        await message.answer(
            "⚙️ Состояние бота\n\n"
            f"Модель: {generator.model}\n"
            f"База знаний Numerita: {kb_line}\n"
            f"Хранилище: {'Postgres' if isinstance(db, PgStorage) else 'временный файл (задайте DATABASE_URL)'}\n"
            f"Публикация в Threads (Zernio): {'подключена' if threads else 'не подключена'}\n"
            f"Telegram-канал: {cfg.telegram_channel or 'не подключён (TELEGRAM_CHANNEL)'}\n"
            f"Автоозвучка: {'включена' if cfg.tts_auto else 'выключена'}\n"
            f"Автоответы на комментарии: {f'включены, до {cfg.autoreply_per_hour} в час' if cfg.autoreply and threads else 'выключены'}\n"
            f"Автопостинг: {'включён, время выбирает бот' if plan.enabled else 'выключен (AUTOPOST=off)'}\n"
            f"Самоулучшение: {'каждый день в 04:10' if plan.enabled else 'выключено'}"
        )

    @router.message(Command("plan", ignore_case=True))
    async def on_plan(message: Message, db: Storage) -> None:
        if not plan.enabled:
            await message.answer("Автопостинг выключен (AUTOPOST=off).")
            return
        now = datetime.now(cfg.timezone)
        stored = await db.kv_get("next_post_at")
        when = datetime.fromisoformat(stored).astimezone(cfg.timezone) if stored else now
        queued = [p for p in await db.queue() if p.status == "queued"]
        day = await db.engagement(now - timedelta(days=1))
        lines = [
            "🗓 Автопостинг: бот сам выбирает время и рубрику.",
            f"Следующий пост: {'сейчас' if when <= now else f'около {when:%H:%M}'}.",
            f"За сутки вышло автопостов: {len(day)}. Готовых текстов в очереди: {len(queued)}.",
            "",
            "Рубрики (вес: больше 1 — чаще, меньше 1 — реже):",
        ]
        label = {"link": "🔗", "reply": "💬", "profile": "👤", "none": "✨"}
        for rubric in plan.all_rubrics():
            mark = " 🧪 новая" if rubric.key.startswith("x") else ""
            mark += " ✍️ переписана" if rubric.key in plan.overrides else ""
            lines.append(f"{label[rubric.cta]} {rubric.key}: {plan.weights.get(rubric.key, 1.0):.1f}{mark}")
        await message.answer("\n".join(lines))

    @router.message(Command("replies", ignore_case=True))
    async def on_replies(message: Message, db: Storage) -> None:
        if not cfg.autoreply:
            await message.answer("Автоответы выключены (AUTOREPLY=0).")
            return
        hour = await db.replies_since(datetime.now(timezone.utc) - timedelta(hours=1))
        day = await db.replies_since(datetime.now(timezone.utc) - timedelta(days=1))
        lines = [f"💬 Автоответы: за час {hour} (лимит {cfg.autoreply_per_hour}), за сутки {day}."]
        error = await db.kv_get("autoreply_error")
        if error:
            lines.append(f"⚠️ Последняя ошибка: {error}")
        lines.append("")
        for row in await db.recent_comments(8):
            mark = "↩️" if row["status"] == "replied" else "⏭"
            lines.append(f"{mark} @{row['author']}: {row['comment'][:80]}")
            if row["reply"]:
                lines.append(f"   → {row['reply'][:160]}")
        if len(lines) == 2:
            lines.append("Комментариев пока не было.")
        await message.answer("\n".join(lines))

    @router.message(Command("queue", ignore_case=True))
    async def on_queue(message: Message, db: Storage) -> None:
        posts = await db.queue()
        if not posts:
            await message.answer("Очередь пуста. Напишите тему, чтобы создать пост.")
            return
        for post in posts:
            await message.answer(post_card(post, cfg), reply_markup=post_keyboard(post))

    @router.message(Command("delete", ignore_case=True))
    async def on_delete(message: Message, command: CommandObject, db: Storage, threads: ThreadsClient | None) -> None:
        """/delete <кусок текста поста> — снять неудачный пост из Threads."""
        fragment = (command.args or "").strip()
        if len(fragment) < 8 or threads is None:
            await message.answer("Напиши: /delete и кусок текста поста (от 8 букв), например /delete Колесо крутится")
            return
        removed = await unpublish_matching(db, threads, [fragment])
        await message.answer(f"🗑 Снято из Threads: {removed}." if removed else "Такой пост за 7 дней не нашла.")

    @router.message(Command("compare", ignore_case=True))
    async def on_compare(message: Message, command: CommandObject, generator: Generator) -> None:
        """/compare <комментарий> — ответы обеих моделей на один комментарий, ровно как их получат люди."""
        comment = (command.args or "").strip()
        if not comment:
            await message.answer("Напиши после команды комментарий, как его написал бы человек в Threads.\n"
                                 "Например: /compare 6 и 17 — что скажешь про нашу пару?")
            return
        post = "Напишите в ответах два числа: день вашего рождения и день рождения партнёра. Скажу, как ладят ваши планеты."
        mode = "profile" if re.search(r"\d", comment) else ("question" if "?" in comment else "plain")
        await message.answer("✍️ Пишу двумя нейросетями, это 10–30 секунд…")
        for model in dict.fromkeys([cfg.reply_model, cfg.reply_ab_model]):
            try:
                text = finish_reply(await generator.write_reply(post, comment, "test", mode, model))
            except GenerationError as e:
                text = f"❌ {e}"
            await message.answer(f"🤖 {model.split('/')[-1]}\n\n{text}")

    @router.message(Command("costs", ignore_case=True))
    async def on_costs(message: Message, db: Storage, generator: Generator) -> None:
        await message.answer(await costs.report(db, generator, cfg.timezone))

    @router.message(Command("stats", ignore_case=True))
    async def on_stats(message: Message, threads: ThreadsClient | None) -> None:
        if threads is None:
            await message.answer("Zernio не подключён: задайте ZERNIO_API_KEY и ZERNIO_ACCOUNT_ID.")
            return
        try:
            payload = await threads.account_stats()
        except ThreadsError as e:
            await message.answer(f"❌ {e}")
            return
        await message.answer(format_account_stats(payload))

    @router.message(F.photo)
    async def on_photo(message: Message, bot: Bot, db: Storage, threads: ThreadsClient | None) -> None:
        """Картинка Нумериты — образец лица для видео."""
        if threads is None:
            await message.answer("Сначала нужен Zernio — туда я сохраняю картинку.")
            return
        buffer = await bot.download(message.photo[-1])
        try:
            url = await threads.upload_image(buffer.read(), f"numerita_reference_{message.message_id}.jpg")
        except ThreadsError as e:
            await message.answer(f"❌ Не удалось сохранить картинку: {e}")
            return
        await db.kv_set("numerita_reference", url)
        await db.kv_set("numerita_portrait", "")  # следующий портрет — по этой картинке
        await message.answer("✨ Запомнила. Следующие видео — с этой Нумеритой.")

    @router.message(F.video)
    async def on_video(message: Message, bot: Bot) -> None:
        """Видео от владельца (своё, из Grok или пересланный ролик бота) — сразу в канал с подписью и ссылкой."""
        if not cfg.telegram_channel:
            await message.answer("Канал не подключён (TELEGRAM_CHANNEL).")
            return
        caption = tgchannel.video_caption(message.caption or "")
        try:
            sent = await bot.send_video(cfg.telegram_channel, message.video.file_id, caption=caption,
                                        supports_streaming=True)
            await tgchannel.react(bot, cfg.telegram_channel, sent.message_id)
        except TelegramAPIError as e:
            await message.answer(f"❌ Канал не принял видео: {e.message}")
            return
        await message.answer("✅ Опубликовала в канале.")

    @router.message(F.text.startswith("/"))
    async def on_unknown_command(message: Message) -> None:
        await message.answer("Не знаю такую команду.\n\n" + HELP)

    @router.message(F.text & ~F.text.startswith("/"))
    async def on_topic(message: Message, db: Storage, generator: Generator) -> None:
        text = message.text.strip()
        forced = POST_PREFIX.match(text)
        if forced:
            await new_post(message, text[forced.end():].strip(), db, generator)
            return
        if is_english_text(text) and not forced:  # английское слово — английский пост в английский Threads (через английский завод)
            en_db = await en_store(cfg)
            if en_db is not None:
                await en_queue_push(en_db, "owner:inbox", {"topic": text, "chat_id": message.chat.id})
                await message.answer("🇬🇧 Принял: английский завод пишет пост в numerita.love, пришлёт с кнопками (≈1 минута).")
                return
        if is_owner_question(text):  # вопрос владельца о заводе — ответ, а не пост (замечание 29.10.2026)
            await message.answer(await answer_owner(text, db, generator))
            return
        await new_post(message, text, db, generator)

    @router.callback_query(EnPostAction.filter())
    async def on_en_action(callback: CallbackQuery, callback_data: EnPostAction) -> None:
        en_db = await en_store(cfg)
        if en_db is None:
            await callback.answer("Английский завод недоступен (нет общей базы).", show_alert=True)
            return
        await en_queue_push(en_db, "owner:actions", {"action": callback_data.action, "post_id": callback_data.post_id,
                                                      "chat_id": callback.message.chat.id, "message_id": callback.message.message_id})
        await callback.answer("🇬🇧 Передал английскому заводу…")

    @router.callback_query(PostAction.filter())
    async def on_action(
        callback: CallbackQuery,
        callback_data: PostAction,
        db: Storage,
        generator: Generator,
        threads: ThreadsClient | None,
    ) -> None:
        post = await db.get(callback_data.post_id)
        if post is None or post.status == "deleted":
            await callback.answer("Пост не найден или удалён.", show_alert=True)
            return

        action = callback_data.action
        if action == "stats":
            if threads is None or not post.threads_id:
                await callback.answer("Статистика недоступна.", show_alert=True)
                return
            try:
                stats = await threads.post_stats(post.threads_id)
            except ThreadsError as e:
                await callback.answer(str(e)[:200], show_alert=True)
                return
            if stats is None:
                await callback.answer("Zernio ещё собирает статистику, загляните позже.", show_alert=True)
                return
            link = stats.get("platformPostUrl")
            text = f"📊 Пост #{post.id}\n{format_metrics(stats.get('analytics'))}"
            await callback.message.answer(text + (f"\n{link}" if link else ""))
            await callback.answer()
            return

        if action == "voice":
            await callback.answer("Озвучиваю…")
            await send_voice(callback.bot, callback.message.chat.id, post, cfg)
            return

        if action == "publish":
            await callback.answer("Публикую…")
            post = await publish(post, db, threads, callback.bot, cfg.telegram_channel, cfg.cards)
        elif action in ("in1h", "tomorrow"):
            now = datetime.now(cfg.timezone)
            if action == "in1h":
                when = now + timedelta(hours=1)
            else:
                when = datetime.combine(now.date() + timedelta(days=1), time(10, 0), cfg.timezone)
            await db.schedule(post.id, when)
            post = await db.get(post.id)
            await callback.answer(f"Запланировано на {when:%d.%m %H:%M}")
        elif action == "redo":
            await callback.answer("Переписываю…")
            try:
                text = await generator.write_post(post.topic, previous=post.text)
            except GenerationError as e:
                await callback.message.answer(f"❌ {e}")
                return
            await db.update_text(post.id, text)
            post = await db.get(post.id)
            if cfg.tts_auto:
                await send_voice(callback.bot, callback.message.chat.id, post, cfg)
        elif action == "delete":
            await db.delete(post.id)
            post = await db.get(post.id)
            await callback.answer("Удалено")

        await callback.message.edit_text(post_card(post, cfg), reply_markup=post_keyboard(post))

    return router


async def send_long(bot: Bot, cfg: Config, text: str, limit: int = 3900) -> None:
    """Длинный текст — несколькими сообщениями, режем по строкам."""
    part = ""
    for line in text.splitlines():
        if len(part) + len(line) + 1 > limit:
            await notify_admins(bot, cfg, part)
            part = ""
        part += line + "\n"
    if part.strip():
        await notify_admins(bot, cfg, part)


async def day_review(db, now: datetime) -> str:
    """Обход дня одним сообщением: цифры Threads, переходы и оплаты в боте, шаблонные ответы и их переответы."""
    rows = await db.replied_since(redo_since := autoreply.REDO_SINCE)
    coded = [r for r in rows if autoreply.is_code_reply(r["reply"])]
    redone = sum([await db.kv_get(f"redo:{r['comment_id']}") == "done" for r in coded])
    parts = ["📊 Обход дня в Threads", await constraint.metrics(db, now, now.tzinfo),
             "Бот за сутки:\n" + ("\n".join(funnel.lines(await funnel.fetch(1))) or "нет данных"),
             f"Шаблонных ответов кодом с {redo_since:%d.%m}: {len(coded)}. Ответы кодом выключены; "
             f"живой ответ с извинением уже получили {redone}, остальные — по 3 за проход в лимитах."]
    return "\n\n".join(parts)[:4000]


def pack_blocks(text: str, limit: int = 3400, sep: str = "━━━━━━━━━━━━━━") -> list[str]:
    """Длинный текст — на сообщения по границам блоков (разделитель sep на отдельной строке), чтобы группа не рвалась."""
    parts, cur = [], ""
    for block in (b.strip() for b in text.split(f"\n{sep}\n")):
        if block and cur and len(cur) + len(block) + len(sep) + 2 > limit:
            parts.append(cur)
            cur = ""
        if block:
            cur = f"{cur}\n{sep}\n{block}" if cur else block
    if cur:
        parts.append(cur)
    return parts


def report_chunks(text: str, limit: int = 3500) -> list[str]:
    """Preserve all text and stay below Telegram's limit, including emoji."""
    chunks = []
    start = 0
    while start < len(text):
        end, units, newline = start, 0, None
        while end < len(text):
            width = 2 if ord(text[end]) > 0xFFFF else 1
            if units + width > limit:
                break
            units += width
            end += 1
            if text[end-1] == '\n':
                newline = end
        if end < len(text) and newline is not None and newline > start+(end-start)//2:
            end = newline
        chunks.append(text[start:end])
        start = end
    return chunks


C2B_AT = time(19, 20)  # метрика считается перед вечерней сводкой (19:30) и попадает в неё первой строкой
_DIGEST_DB: dict = {}  # база для тихого режима; задаётся в run_scheduler


async def _mirror_problem(why: str) -> None:
    """21.11.2026: русский экземпляр двое суток не писал в журнал сессий, и никто этого не видел. Раз в сутки — строка-проблема
    в вечернюю сводку владельцу (напрямую в буфер, не через notify_admins: иначе копия зациклится)."""
    db = _DIGEST_DB.get("db")
    if db is None:
        return
    try:
        if await db.claim_slot(f"mirror problem {datetime.now(timezone.utc).date().isoformat()}"):
            await digest.add(db, f"⚠️ {'[EN] ' if lang.is_en() else ''}Сессии не видят отчёты завода: {why}. Без ключа завод не видит и переходы в бота.")
    except Exception:
        log.debug("Сводка: проблема журнала не записана", exc_info=True)


async def _mirror_log(text: str) -> None:
    """Копия служебного сообщения в закрытую сводку основного бота (/factory.json) — чтобы сессия, ведущая завод, видела,
    что произошло на самом деле (15.11.2026: «пост не вышел» видел только владелец). Сбой копии ничего не ломает."""
    from . import funnel
    if not funnel.KEY:
        await _mirror_problem("ключа NUMERITA_THREADS_KEY нет в настройках этого экземпляра")
        return
    try:
        import httpx
        async with httpx.AsyncClient(timeout=10) as http:
            r = await http.post("https://numerita.up.railway.app/factory.json", params={"k": funnel.KEY},
                                json={"instance": "en" if lang.is_en() else "ru", "text": text[:700]})
            if r.status_code >= 300:  # 404 — ключ не тот (сервер так отвечает нарочно); в журнал сервера, не владельцу
                log.warning("Журнал завода: копия не принята, HTTP %s", r.status_code)
                await _mirror_problem(f"бот Нумериты не принял ключ NUMERITA_THREADS_KEY (код {r.status_code})")
    except Exception:
        log.debug("Журнал завода: копия не отправлена", exc_info=True)


class _ErrorMirror(logging.Handler):
    """Ошибки из журнала сервера — тоже в закрытую сводку (без владельца): один и тот же текст не чаще раза в 10 минут."""
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self._seen: dict[str, float] = {}

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                text += f" | {type(record.exc_info[1]).__name__}: {record.exc_info[1]}"
            import time as _time  # в этом модуле имя time занято datetime.time
            now = _time.monotonic()
            if now - self._seen.get(text[:120], -1e9) < 600:
                return
            self._seen[text[:120]] = now
            if len(self._seen) > 200:
                self._seen.clear()
            asyncio.get_running_loop().create_task(_mirror_log("🐞 " + text))
        except Exception:
            pass  # журнал не должен ничего ломать (нет цикла событий — пропускаем)


if not any(isinstance(h, _ErrorMirror) for h in logging.getLogger().handlers):
    logging.getLogger().addHandler(_ErrorMirror())


async def notify_admins(bot: Bot, cfg: Config, text: str, post: Post | None = None, *, urgent: bool = False) -> None:
    asyncio.create_task(_mirror_log(text))
    db = _DIGEST_DB.get("db")
    if db is not None and not urgent and not digest.is_urgent(text):  # тихий режим (20.11.2026): владельцу — сводка раз в день
        try:
            if not await digest.live(db):
                await digest.add(db, text)
                return
        except Exception:
            log.exception("Сводка: сообщение не отложено, отправляю сразу")
    label = os.getenv("INSTANCE_LABEL", "")
    if label:  # английский экземпляр: отчёт помечен, кнопок нет (их обработал бы русский завод с другой базой)
        text, post = f"[{label}] {text}", None
    chunks = report_chunks(text)
    for admin_id in cfg.admin_ids:
        try:
            for index, chunk in enumerate(chunks):
                await bot.send_message(admin_id, chunk,
                                       reply_markup=post_keyboard(post) if post and index == len(chunks)-1 else None)
        except TelegramAPIError:
            log.exception("Не удалось написать админу %s", admin_id)


# Каждый пост заканчивается крючком к действию в комментариях (слово владельца 24.10.2026): конкретный
# лёгкий ответ за 3 секунды — своё число, «да/нет», одно слово, свой пример. Не «сохрани», а «напиши».
COMMENT_HOOK = (
    "Последняя строка — крючок-обмен, а не просто призыв: «напиши X — и я лично сделаю для тебя Y». "
    "X — лёгкий ответ за 3 секунды (своё число, две даты, одно слово, эмодзи). Y — игривый личный подарок, "
    "которого в посте нет и ради которого хочется написать: твоя суперсила по числу, роль в фильме о твоей жизни, "
    "запрет на ноябрь, фраза, которую тебе нужно услышать сегодня, пароль недели, честный вердикт пары, "
    "какой ты персонаж или блюдо. Каждый раз новый подарок, с юмором и теплом. Ответ на всех чисел в посте "
    "не выдавай — пусть за ним приходят в комментарии. Пример: «Напиши своё число — скажу, какую одну "
    "вещь тебе запрещено делать до конца недели 😏»."
)
BUTTON_RULE = (
    "\nПосле строки КАРТИНКА с новой строки напиши «КНОПКА: » — надпись на золотой кнопке картинки до 32 знаков: "
    "тот же обмен коротко, с обещанием. Примеры: «Напиши число — выдам суперсилу», «Две даты — и вердикт пары»."
)
CTA_RULES = {
    "link": "Перед концом — короткая фраза, что полный разбор — по ссылке в первом комментарии. "
            "Саму ссылку и @Numeritabot не пиши: бот добавит ссылку первым комментарием. " + COMMENT_HOOK,
    "reply": "Без ссылок и без упоминания бота. " + COMMENT_HOOK,
    "profile": "Перед концом — короткая фраза, что полный разбор своей даты — по ссылке в профиле. "
               "Без ссылок и без упоминания бота. " + COMMENT_HOOK,
    "none": "Без ссылок и без упоминания бота. " + COMMENT_HOOK,
}
REPLY_INTERVAL = timedelta(minutes=5)
DAILY_POST_CAP = autopost.DAILY_POSTS_MAX  # 20.11.2026: одна публикация в сутки (19.11 — 2, до этого 4 и 20): глубже, а не массой
FAST_REPLY_INTERVAL = timedelta(minutes=2)
OPTIMIZE_AT = time(4, 10)  # ежедневный разбор рубрик, когда трафик минимальный
RETRY_AFTER_ERROR = timedelta(minutes=15)

# Первый комментарий со ссылкой: ссылка в самом посте снижает его показы в Threads.
FIRST_COMMENTS = [
    "Полный разбор твоей даты — {link}",
    "Посчитать своё число души: {link}",
    "Узнать своё число души и судьбы: {link}",
    "Разбор по имени и дате ✨ {link}",
]


def first_comment_for(slot: Slot, tag: str | None = None) -> str:
    tag = tag or slot.tag
    variants = attribution.FIRST_COMMENTS["en" if lang.is_en() else "ru"]  # язык не смешиваем: английский аккаунт — по-английски
    return variants[sum(map(ord, tag)) % len(variants)].format(link=BOT_LINK + tag)


# Эксперимент «где ставить ссылку» (prompts/threads_rules.md): в тексте поста, первым комментарием
# или только «ссылка в профиле». Буква режима — в метке ссылки (_lt / _lc), чтобы Нумерита видела переходы.
LINK_MODES = ("text", "comment", "profile")
LINK_MODE_MIN_POSTS = 4  # столько постов каждого способа — прежде чем выбирать лучший
LINK_RULES = {
    "text": "Закончи короткой фразой, что полный разбор — по ссылке ниже. Саму ссылку и @Numeritabot не пиши: "
            "бот добавит ссылку последней строкой.",
    "comment": None,  # обычное правило CTA_RULES["link"]
    "profile": "Закончи фразой, что полный разбор своей даты — по ссылке в профиле. Без ссылок и без упоминания бота.",
}
LINK_CARD_TEXT = {"text": "Разбор — по ссылке в посте", "profile": "Разбор — по ссылке в профиле"}


POST_LINKS = False  # 25.10.2026: по ссылкам в постах и первом комментарии за неделю не пришёл никто — ведём в шапку


async def choose_link_mode(db: Storage, now: datetime, rng: random.Random) -> str:
    """Сначала даём каждому способу набрать постов, потом чаще берём лучший (но остальные тоже пробуем).

    Если самоулучшение выяснило, что ссылка в посте убивает ответы, — 9 из 10 постов без ссылки.
    """
    if not POST_LINKS:
        return "profile"
    if await db.kv_get("links_in_posts") == "off" and rng.random() < 0.9:
        return "profile"
    rows = [r for r in await db.engagement(now - timedelta(days=14)) if r.get("link_mode")]
    counts = {m: sum(1 for r in rows if r["link_mode"] == m) for m in LINK_MODES}
    if min(counts.values()) < LINK_MODE_MIN_POSTS:
        return min(LINK_MODES, key=lambda m: (counts[m], rng.random()))
    weights = json.loads(await db.kv_get("link_mode_weights") or "{}")
    # Решают не комментарии, а люди в боте: способ, по которому за неделю не пришёл никто, пока шапка
    # профиля приводит людей, — на минимум (данные бота Нумериты по меткам).
    came = funnel.arrivals_by_link_mode(await funnel.fetch(7))
    if came and came["profile"]:
        weights = {m: (0.15 if came[m] == 0 and counts[m] >= LINK_MODE_MIN_POSTS and m != "profile"
                       else weights.get(m, 1.0)) for m in LINK_MODES}
    return rng.choices(LINK_MODES, [max(0.15, weights.get(m, 1.0)) for m in LINK_MODES])[0]


# Два стиля фразы на картинке — самоулучшение (optimizer.py) смотрит, какой лучше цепляет.
# Фраза на картинке — крючок, понятный БЕЗ текста поста: кому это (число, дни рождения) и какая польза.
# Никаких отвлечённых метафор без контекста вроде «Колесо крутится, пока ты раздумываешь».
CARD_CLEAR = (" Фраза должна быть понятна сама по себе, без текста поста: кому это (число или дни рождения) "
              "и что человек узнает или получит. Без отвлечённых метафор.")
CARD_RULES = {
    "intrigue": (
        "После поста с новой строки напиши «КАРТИНКА: » и фразу для картинки к посту: до 9 слов, без эмодзи, "
        "интрига или узнавание с конкретикой, чтобы захотелось дочитать и ответить. Не повторяй первую строку "
        "поста дословно. Пример: «Родился 1, 10, 19 или 28? Ты сильнее, чем кажешься»." + CARD_CLEAR
    ),
    "question": (
        "После поста с новой строки напиши «КАРТИНКА: » и фразу для картинки к посту: прямой короткий вопрос "
        "к читателю до 9 слов, без эмодзи, на который хочется ответить в комментариях. Не повторяй первую строку "
        "поста. Пример: «Какое «да» ты откладываешь? Ответь числом»." + CARD_CLEAR
    ),
}


def split_card_hook(raw: str) -> tuple[str, str | None]:
    """Отделяет строку «КАРТИНКА: …» от текста поста."""
    lines, hook = [], None
    for line in raw.splitlines():
        stripped = line.strip().strip("*")
        if stripped.upper().startswith("КАРТИНКА:"):
            hook = stripped.split(":", 1)[1].strip().strip("«»\"") or None
        else:
            lines.append(line)
    return "\n".join(lines).replace("{LINK}", "").strip(), hook  # маркер ссылки не к месту — убираем


def split_button(text: str) -> tuple[str, str | None]:
    """Отделяет строку «КНОПКА: …» — надпись с обещанием на кнопке картинки."""
    lines, button = [], None
    for line in text.splitlines():
        stripped = line.strip().strip("*")
        if stripped.upper().startswith("КНОПКА:"):
            button = stripped.split(":", 1)[1].strip().strip("«»\"") or None
        else:
            lines.append(line)
    if button and len(button) > 34:
        button = None
    return "\n".join(lines).strip(), button


async def write_autopost(
    generator: Generator, slot: Slot, style: str = "intrigue", link_mode: str = "comment",
) -> tuple[str, str | None, str]:
    """Текст поста, первый комментарий (для постов со ссылкой) и фраза для картинки."""
    is_link = slot.rubric.cta == "link"
    rule = (LINK_RULES.get(link_mode) if is_link else None) or CTA_RULES[slot.rubric.cta]
    topic = (f"{text_mode.GRID_MARKER}\n{slot.topic}\n\n{rule}\n{text_mode.GRID_STYLE}"
             if slot.rubric.key == 'grid' and text_mode.enabled() and text_mode.grid_enabled() else
             f"{slot.topic}\n\n{rule}\n\n{text_mode.STYLE}" if text_mode.enabled() else
             f"{slot.topic}\n\n{rule}\n\n{CARD_RULES[style]}" + ("" if is_link else BUTTON_RULE))
    limit = MAX_LENGTH - (60 if is_link and link_mode == "text" else 0)  # место под ссылку в тексте
    text, hook = split_card_hook(await generator.write_post(topic))
    if len(text) > limit:
        text, hook = split_card_hook(
            await generator.write_post(f"{topic} Пиши заметно короче: весь пост до 380 символов.")
        )
    text, button = split_button(text)
    hook = hook or card_from_text(text).hook
    if not is_link:
        return text, None, hook, button
    tag = f"{slot.tag}_l{link_mode[0]}"
    if link_mode == "text":
        return f"{text[:limit].rstrip()}\n{BOT_LINK}{tag}", None, hook, None
    if link_mode == "profile":
        return text, None, hook, None
    return text, first_comment_for(slot, tag), hook, None


async def post_from_bank(
    cfg: Config, db: Storage, threads: ThreadsClient | None, bot: Bot, plan: ContentPlan, slot: Slot,
    rng: random.Random, generator: Generator | None = None,
) -> bool:
    """Следующий готовый пост «не подарок — джекпот». False — банк закончился, пишет нейросеть."""
    used = set(json.loads(await db.kv_get("jackpot_used") or "[]"))
    fresh = [i for i, item in enumerate(plan.bank) if i not in used]
    if not fresh:
        return False
    i = fresh[0]
    item = plan.bank[i]
    await db.kv_set("jackpot_used", json.dumps(sorted(used | {i})))
    lines = item.text.splitlines()
    hook = lines[1] if len(lines) > 1 else lines[0]
    digit = int(item.number) if item.number.isdigit() else None
    label = item.label or (PLANETS.get(digit) if digit and digit <= 9 else None)
    palette, style = plan.choose_card(rng)
    card = Card(hook, item.number, label, "reply", None, palette, style,
                birth_days(digit) if digit and digit <= 9 and not item.label else None)
    text = (await hook_gate(generator, item.text) if generator else item.text) or item.text
    post = await db.get(await db.add_draft(f"Банк: {lines[0]}", text, "jackpot", None, card.to_json()))
    post = await publish(post, db, threads, bot, "", cfg.cards)
    if post.status == "failed":
        await notify_admins(bot, cfg, "⚠️ Пост не опубликован\n\n" + post_card(post, cfg), post)
    return True


# «Второй шанс»: пост без реакций не удаляем (удаления и копии вредят аккаунту), а через несколько часов
# выпускаем ту же идею заново — короче, с сильнее первой строкой и в другое время. Не чаще раза в 8 часов.
DEAD_AFTER = timedelta(hours=6)
RETRY_EVERY = timedelta(hours=2)
NO_RETRY = {"script", "video", "grid", "jackpot", "carousel", "one_portrait"}
RETRY_TOPIC = (
    "Этот наш пост не собрал ни одного ответа (его сняли). Напиши на ту же идею НОВЫЙ пост, совсем другими словами и другой подачей: другой жанр, голос и хук (профиль поста ниже), не повторяй форму и ход старого:\n"
    "- первая строка — сильный крючок про конкретных людей («Родился 9, 18 или 27?», «Есть тут…»), до 60 знаков;\n"
    "- всего 2–4 короткие строки, без лекции и длинной истории;\n"
    "- в конце вопрос, на который легко ответить одним словом или числом.\n"
    "Старый пост (не повторяй его фразы):\n{old}"
)


async def find_dead_post(db: Storage, now: datetime, skip: set[str] = frozenset()) -> dict | None:
    """Пост, на который за 6+ часов никто не ответил, — кандидат на «второй шанс». Сначала — снятые чисткой (rework.py: очередь, 2 ч между, до 6 в сутки)."""
    queued = await rework.next_candidate(db, now, skip | NO_RETRY)
    if queued:
        return queued
    last = await db.kv_get("last_retry")
    if last and now - datetime.fromisoformat(last) < RETRY_EVERY:
        return None
    if await db.kv_get("autoreply_error"):  # комментарии не читаются — не знаем, кто живой, кто нет
        return None
    rows = await performance.comparable(db, now - timedelta(hours=48))
    if not any(r["comments"] for r in rows):  # ни одного комментария нигде — данных нет, не трогаем
        return None
    retried = set(json.loads(await db.kv_get("retried_posts") or "[]"))
    dead = [
        r for r in rows
        if r["rubric"] not in NO_RETRY | skip and r["id"] not in retried and not r["comments"] and r["likes"] <= 1
        and not (r.get("topic") or "").startswith(RETRY_TOPIC[:20])  # второй шанс — один
        and now - datetime.fromisoformat(r["published_at"]) >= DEAD_AFTER
    ]
    return min(dead, key=lambda r: r["published_at"]) if dead else None


NEWS = GoodNews()
HYPE = HypeNews()
NEWS_PAUSE = timedelta(hours=3)  # если доброго повода не нашлось — не пробуем новости пару часов
NEWS_RULES = (
    "\n\nДобрые новости последних часов (только заголовки):\n{items}\n\n"
    "Выбери ОДНУ — самую светлую и радостную: доброта, любовь, дети, природа, вера, добрые дела, "
    "научные прорывы и изобретения (удиви и восхитись умом людей, объясни просто). "
    "Перескажи её своими словами одной-двумя фразами, назови источник («пишет РИА Новости»), ничего не добавляй "
    "к фактам из заголовка. Дальше — свой лёгкий, умный и тёплый взгляд: улыбнись, поддержи, свяжи с числом дня "
    "{day} или числом души — как опора для людей. Никакой политики, войны и трагедий. "
    "Последней строкой напиши «ИСТОЧНИК: <номер новости>». Если ни одна новость не радостная — верни только SKIP."
)


HYPE_RULES = (
    "\n\nЧто сейчас обсуждают про медийных людей (только заголовки):\n{items}\n\n"
    "Выбери ОДНУ — самую громкую и хайповую историю про поп-звезду, юмориста, блогера, тиктокера или шоумена, "
    "которую и так все обсуждают. Это НЕ новостная заметка: не пересказывай новость и не ссылайся на издание. "
    "Напиши шутку на злобу дня — острую, остроумную, с перчинкой: читатель узнаёт повод по одному намёку или имени "
    "и смеётся. Можно сценкой, «протоколом», плакатом или репликой. Обязательно нумерология: обыграй, как на месте звезды повели бы "
    "себя Единицы, Пятёрки, Восьмёрки. Не приписывай звезде того, чего нет в заголовке; дату и числа звезды не называй. "
    "Смеёмся над ситуацией и хайпом, не над человеком: без внешности, веса, болезней, детей, развода, судов, денег "
    "в долг; никаких силовиков, военных, войны и политики; без мата и пошлости. 2–5 коротких строк, до 400 знаков, "
    "последняя — вопрос или подначка, на которую хочется ответить. Последней строкой напиши «ИСТОЧНИК: <номер "
    "новости>». Если ни одна история не смешная и не громкая — верни только SKIP."
)


def split_news_source(text: str) -> tuple[str, int | None]:
    match = re.search(r"^\s*ИСТОЧНИК:\s*(\d+)\s*$", text, re.M | re.I)
    if not match:
        return text, None
    return (text[: match.start()] + text[match.end():]).strip(), int(match.group(1))


async def post_next(
    bot: Bot, cfg: Config, db: Storage, threads: ThreadsClient | None, generator: Generator,
    plan: ContentPlan, now: datetime, rng: random.Random,
) -> bool:
    """Выпускает следующий пост: готовый текст из очереди (через пост) или новый по рубрике.

    Возвращает False, только если пост не удалось написать (тогда повторим скоро).
    """
    recent = await db.recent_rubrics(6)
    if text_mode.enabled() and hottopics.turn(recent):  # 20.11.2026: «Три числа» на острые темы — через день с глубокой серией, $0
        text = hottopics.compose(await hottopics.take(db), lang.is_en())
        if not await similar_recent(db, text):
            post = await publish(await db.get(await db.add_draft("hottopics", text, hottopics.RUBRIC)), db, threads, bot, "", cfg.cards)
            if post.status == "failed":
                await notify_admins(bot, cfg, "⚠️ Пост «Три числа» не опубликован\n\n" + post_card(post, cfg), post)
            return True
    queued = await text_mode.next_seed(db) if text_mode.enabled() else await db.next_queued()
    en_grid_first = lang.is_en() and not await db.kv_get("en:first_grid")  # слово владельца: спираль — первой
    # Слово владельца 30.10.2026: «Guess the number · issue 2» (вышел ночью, без реакций) снять и повторить днём —
    # только после подтверждённого снятия и в 16–22 по Москве (утро США, день Британии); номер выпуска — заново 1.
    # 30.10, 18:00: выпуск 1 вышел картинкой — владелец: «только видео». Снимаем его и перевыпускаем живым видео.
    if (lang.is_en() and not en_grid_first and 16 <= now.hour < 23 and not await db.kv_get("en:regrid2")
            and await db.kv_get(f"unpub:{UNPUBLISH_EN[3][:40]}") == "done"):
        en_grid_first = True
        await db.kv_set("en:regrid2", "1")
        await db.kv_set("grid:issue", "0")
        await db.kv_set("grid:last_style", GRID_STYLES[GRID_STYLES.index("spiral") - 1])
    # 30.10 слово владельца: «сегодня бомбанём ещё сердечко объёмное и спираль ДНК» — очередь форм живой матрицы.
    forced = json.loads(await db.kv_get("grid:force") or "[]")
    if forced and not en_grid_first and (not recent or recent[0] != "grid"):
        await db.kv_set("grid:force", json.dumps(forced[1:]))
        await db.kv_set("grid:last_style", GRID_STYLES[GRID_STYLES.index(forced[0]) - 1])
        en_grid_first = True
    if en_grid_first:
        queued = None
    if queued and (not recent or recent[0] not in ('script','text_seed')):
        if queued.rubric != 'text_seed' and (queued.rubric == "script" or text_mode.enabled()):
            queued = await sharpen_script(db, generator, queued)
        post = await publish(queued, db, threads, bot, "", cfg.cards)
    else:
        rubric = plan.choose(recent, rng, None if lang.is_en() else now)  # окна серий — по статистике русского аккаунта; для английского окна ещё не изучены
        if en_grid_first:
            rubric = next((r for r in plan.all_rubrics() if r.key == "grid"), rubric)
            await db.kv_set("en:first_grid", "1")
        news_pause = await db.kv_get("news_pause_until")
        for _ in range(5):  # новости — только когда есть свежий добрый повод
            hype_done = rubric.key == "text_hype" and await db.kv_get(f"hype:{now.date().isoformat()}")
            if not hype_done and (rubric.key not in ("news", "text_hype")
                                  or not (news_pause and now < datetime.fromisoformat(news_pause))):
                break
            rubric = plan.choose(recent, rng)
        grid_rubric = next((r for r in plan.all_rubrics() if r.key == "grid"), None)
        if grid_rubric and (not text_mode.enabled() or text_mode.allowed(grid_rubric)):
            # Слово владельца 28.10.2026: сегодня спираль (grid_tonight), ДНК — «завтра с утра», за ней сердце.
            if now >= datetime(2026, 10, 29, 8, 0, tzinfo=now.tzinfo) \
                    and await db.claim_slot("grid dna first 2026-10-28"):  # ДНК из цифр — живым видео
                await db.kv_set("grid:last_style", GRID_STYLES[GRID_STYLES.index("dna") - 1])
                await db.kv_set("grid:last_anim", "0")
                rubric = plan.effective(grid_rubric)
        # Рубрики со ссылкой не повторяем: у ссылок свои лимиты (prompts/threads_rules.md).
        dead = await find_dead_post(db, now, {r.key for r in plan.all_rubrics() if r.cta == "link"})
        if not dead and text_mode.enabled():  # нет слабого — развиваем удачное (rework.scan_hits): другой угол и формат на ту же идею
            dead = await rework.next_hit(db, now, {r.key for r in plan.all_rubrics() if r.cta == "link"} | NO_RETRY)
        if dead:
            original = {r.key: r for r in plan.all_rubrics()}.get(dead["rubric"])
            if original is None or original.cta == "link" or (text_mode.enabled() and not text_mode.allowed(original)):
                dead = None
            else:
                rubric = plan.effective(original)
        series_row = await series.due(db, now) if text_mode.enabled() and not lang.is_en() else None  # серия окна: чт и вс вечером/утром
        if series_row and not dead and series_row[2] not in series.ARCANA_TAGS and (series_rubric := next((r for r in plan.all_rubrics() if r.key == series_row[2]), None)):
            rubric = plan.effective(series_rubric)
            await series.mark(db, now, series_row[2])
        pair_rubric = next((r for r in plan.all_rubrics() if r.key == "text_pair_week"), None)  # «Пара недели»: раз в неделю в дневное окно, со ссылкой не чаще раза в двое суток
        if pair_rubric and not dead and text_mode.enabled() and await pairweek.due(db, now) and await attribution.link_post_allowed(db, now):
            rubric = plan.effective(pair_rubric)
        gita_rubric = next((r for r in plan.all_rubrics() if r.key == "text_qualities"), None)  # сериал «26 даров светлой природы»: по одному качеству в сутки днём
        if gita_rubric and not dead and rubric.key != "text_pair_week" and text_mode.enabled() and await gitaqualities.due(db, now):
            rubric = plan.effective(gita_rubric)
        comments_rubric = next((r for r in plan.all_rubrics() if r.key == "text_from_comments"), None)  # темы из комментариев читателей, раз в сутки днём
        if comments_rubric and not dead and rubric.key != "text_pair_week" and text_mode.enabled() and await fromcomments.due(db, now):
            rubric = plan.effective(comments_rubric)
        daily = next((r for r in plan.all_rubrics() if r.key == "text_daily"), None)
        if daily and not dead and not en_grid_first and rubric.key != "grid" and "text_daily" not in recent[:2]:
            rubric = daily  # 30.10 слово владельца: каждый третий пост — бытовой и простой
        if rubric.key in LIST_ROTATION:  # 30.10 владелец: форматы-списки по дням рождения — чередовать по кругу
            have = {r.key: r for r in plan.all_rubrics()}
            keys = [k for k in LIST_ROTATION if k in have]
            n = int(await db.kv_get("list:fmt") or 0)
            await db.kv_set("list:fmt", str(n + 1))
            rubric = have[keys[n % len(keys)]]
        pdf_rubric = next((r for r in plan.all_rubrics() if r.key == "text_pdf"), None)  # презентация PDF-разбора: раз в неделю, только RU (17.11)
        if pdf_rubric and not dead and not lang.is_en() and rubric.key != "text_pair_week" and text_mode.enabled() \
                and await pdfpost.due(db, now) and await attribution.link_post_allowed(db, now):
            rubric = plan.effective(pdf_rubric)
            await pdfpost.mark(db, now)
        deep_rubric = next((r for r in plan.all_rubrics() if r.key == deepseries.RUBRIC), None)
        if deepseries.ENABLED and deep_rubric and text_mode.enabled():  # 20.11.2026: каждый пост — эпизод глубокой серии (deepseries.py)
            rubric = deep_rubric  # без правок оптимизатора: бриф серии — точный
        if series_row and series_row[2] in series.ARCANA_TAGS:
            arcana_rubric = next((r for r in plan.all_rubrics() if r.key == series_row[2]), None)
            if arcana_rubric:
                rubric = arcana_rubric
        slot = plan.render(rubric, now, rng)
        if slot.rubric.key == "text_office_arcana":
            tag, brief = series.office_episode(now)
            slot = replace(slot, tag=tag, topic=slot.topic + ("\n" + brief if brief else ""))
        if "[[DEEP]]" in slot.topic:  # эпизод исследования по порядку (knowledge/series/deep_series.json)
            slot = replace(slot, topic=slot.topic.replace("[[DEEP]]", deepseries.block(await deepseries.take(db), lang.is_en())))
        if "[[QUALITY]]" in slot.topic:  # качество из Гиты — по порядку (gitaqualities.py)
            slot = replace(slot, topic=slot.topic.replace("[[QUALITY]]", gitaqualities.block(await gitaqualities.take(db, now), lang.is_en())))
        if "[[COMMENTS]]" in slot.topic:  # настоящие недавние комментарии (без имён и ссылок)
            slot = replace(slot, topic=slot.topic.replace("[[COMMENTS]]", await fromcomments.take(db, now)))
        if "[[PAIR]]" in slot.topic:  # данные пары недели посчитаны кодом (pairweek.py)
            week_pair = await pairweek.take(db, now, lang.is_en())
            slot = replace(slot, topic=slot.topic.replace("[[PAIR]]", pairweek.block(week_pair, lang.is_en())))
        if now.hour in autopost.PRIME_HOURS and slot.rubric.key not in ("grid", deepseries.RUBRIC):  # вечер: каждый пост — новый приём
            n = int(await db.kv_get("prime:angle") or 0)
            await db.kv_set("prime:angle", str(n + 1))
            slot = replace(slot, topic=slot.topic + "\nВечерний приём (не повторяй прошлые посты): "
                           + PRIME_ANGLES[n % len(PRIME_ANGLES)] + PRIME_SHARE)
        if slot.rubric.key == "text_daily":
            n = int(await db.kv_get("daily:fmt") or 0)
            await db.kv_set("daily:fmt", str(n + 1))
            name, ru, en = DAILY_FORMATS[n % len(DAILY_FORMATS)]
            slot = replace(slot, topic=slot.topic + f"\nФормат: «{name}». Образец тона (не копировать): "
                                                   + (en if lang.is_en() else ru))
        profile = None
        if slot.rubric.key.startswith("text_") and text_mode.enabled():  # профиль поста: 146 чередующихся параметров (postmatrix.py)
            code = "en" if lang.is_en() else "ru"
            profile = await postmatrix.pick(db, code, slot.rubric.key, rng, {"avoid": (dead or {}).get("profile") or {}})
            extra = ""
            if profile.get("genre") == "physics" and (slot.card_number or "").isdigit():
                extra = physics.fact_for(int(slot.card_number), rng)  # проверенный факт для жанра «физика и образ»
            slot = replace(slot, topic=slot.topic + "\n\n" + postmatrix.render(profile, code, extra))
        post_focus = await constraint.focus(db, "post_focus")  # обход по Голдратту: фокус на узкое звено
        if post_focus:
            slot = replace(slot, topic=slot.topic + "\n\nФокус на сегодня (узкое звено): " + post_focus)
        if not await db.claim_slot(slot.key):
            return True
        if dead:
            retried = json.loads(await db.kv_get("retried_posts") or "[]")
            await db.kv_set("retried_posts", json.dumps((retried + [dead["id"]])[-200:]))
            await db.kv_set("last_retry", now.isoformat())
            if dead.get("queued"):
                await rework.mark_done(db, dead["id"], now)
            if dead.get("hit"):
                await rework.mark_hit_done(db, dead["id"], now)
            slot = replace(slot, topic=(rework.HIT_TOPIC if dead.get("hit") else RETRY_TOPIC).format(old=dead["text"]) + "\n\nИсходное задание рубрики: " + slot.topic)
            log.info("Второй шанс для поста #%s", dead["id"])
        if slot.rubric.key == "jackpot" and await post_from_bank(cfg, db, threads, bot, plan, slot, rng, generator):
            return True
        news = []
        hype = slot.rubric.key == "text_hype"
        if slot.rubric.key == "news" or hype:
            used = set(json.loads(await db.kv_get("news_used") or "[]"))
            news = await (HYPE if hype else NEWS).candidates(used, rng)
            if not news:
                await db.kv_set("news_pause_until", (now + NEWS_PAUSE).isoformat())
                return False
            items = "\n".join(f"{i}. {h.title} ({h.source})" for i, h in enumerate(news, 1))
            rules = HYPE_RULES if hype else NEWS_RULES
            slot = replace(slot, topic=slot.topic + rules.format(items=items, day=reduce_number(now.day)))
        if slot.rubric.key == "text_sky":  # небесный календарь: настоящие события Swiss Ephemeris
            from . import skyevents
            sky = await asyncio.to_thread(skyevents.topic, now)
            if not sky:
                return False
            slot = replace(slot, topic=slot.topic + sky)
        portrait_deck = None
        if slot.rubric.key == "one_portrait":
            from . import solar_portraits
            portrait_deck = solar_portraits.choose(rng)
            slot = replace(slot, topic=slot.topic + solar_portraits.topic(portrait_deck))
        grid = None
        if slot.rubric.key == "grid":
            # Формы чередуются по кругу, чтобы матрица не приедалась (слово владельца 28.10.2026).
            last = await db.kv_get("grid:last_style") or "classic"
            shape = GRID_STYLES[(GRID_STYLES.index(last) + 1) % len(GRID_STYLES)] if last in GRID_STYLES else "spiral"
            if shape == "classic":  # 30.10 владелец: головоломки — только живым видео; сетка 12×14 не анимируется
                shape = GRID_STYLES[(GRID_STYLES.index("classic") + 1) % len(GRID_STYLES)]
            await db.kv_set("grid:last_style", shape)
            # Пасхалка выпуска по очереди: дата выпуска или 611 (Нумеритм приходит в 6:11) — слово владельца 28.10.2026.
            egg, egg_note = ((f"{now:%d%m}", f"дата этого выпуска, {now:%d.%m}") if rng.random() < 0.5
                             else ("611", "6:11 — время, когда приходит утренний Нумеритм"))
            grid = make_grid(rng, style=shape, egg=egg)
            grid_title = SHAPES[shape][0] if shape in SHAPES else rng.choice(GRID_TITLES)
            if lang.is_en():
                from .cards import SHAPES_EN
                grid_title = SHAPES_EN.get(shape, grid_title)
            issue = int(await db.kv_get("grid:issue") or 1) + 1  # серия «Угадай число»; выпуск 1 — спираль 28.10
            await db.kv_set("grid:issue", str(issue))
            # Модели — какие числа спрятаны, чтобы пост мог намекнуть, но не выдать их все.
            slot = replace(slot, topic=slot.topic + "\nНа картинке спрятаны: " + ", ".join(grid["hidden"])
                           + ". Не перечисляй их в тексте."
                           + (f"\nЭто серия Guess the Number — первая строка поста: «Guess the number · issue {issue}»."
                              if lang.is_en() else
                              f"\nЭто серия «Угадай число» — первая строка поста: «Угадай число · выпуск {issue}».")
                           + (f"\nЕщё в картинке спрятана пасхалка без подсветки: {egg} — {egg_note}. Скажи, что здесь "
                              "спрятана пасхалка, намекни загадкой, но не называй её; нашедшего похвалю в ответах."
                              if grid.get("egg") else "")
                           + (f"\nФорма картинки: {SHAPES[shape][1]}. Вопрос на картинке: «{grid_title}» — "
                              "в тексте задай свой, новый вопрос в духе формы, не повторяя картинку." if shape in SHAPES else ""))
        log.info("Автопост (%s): %s", slot.rubric.key, slot.topic)
        link_mode = await choose_link_mode(db, now, rng) if slot.rubric.cta == "link" else None
        try:
            palette, style = plan.choose_card(rng)
            text, first_comment, hook, button = await write_autopost(generator, slot, style, link_mode or "comment")
            if news:
                text, number = split_news_source(text)
                if text.strip().upper().startswith("SKIP"):
                    await db.kv_set("news_pause_until", (now + NEWS_PAUSE).isoformat())
                    return False
                if hype:  # проба: одна шутка о хайпе в день
                    await db.kv_set(f"hype:{now.date().isoformat()}", "1")
                if number and 1 <= number <= len(news):
                    used = json.loads(await db.kv_get("news_used") or "[]") + [news[number - 1].title]
                    await db.kv_set("news_used", json.dumps(used[-300:], ensure_ascii=False))
        except GenerationError as e:
            await notify_admins(bot, cfg, f"❌ Автопост не написан: {e}\nТема: {slot.topic}")
            return False
        if slot.rubric.key == "text_flags" and first_comment is None and await attribution.link_post_allowed(db, now):  # игра вдвоём из бота (ветка бота, 04.11): ссылка открывает игру, метка game_redflag
            first_comment = ("Play it together — you and your person: " if lang.is_en() else "Сыграть вдвоём, ты и твой человек: ") + BOT_LINK + "game_redflag"
        if slot.rubric.key in series.ARCANA_TAGS:
            first_comment = first_comment_for(slot, slot.tag if slot.rubric.key == "text_office_arcana" else series.ARCANA_TAGS[slot.rubric.key])
        if slot.rubric.key == "text_pdf":  # презентация PDF-разбора: ссылка на пример и условия в боте, метка ad_th_pdf
            first_comment = "Пример страниц и условия — в боте: " + BOT_LINK + "pdf"
        if slot.rubric.key == "text_pair_week" and first_comment is None:  # ссылка «проверь свою пару» — первым комментарием, метка ad_[en_]th_pair
            first_comment = ("Check your own pair in a minute: " if lang.is_en() else "Проверь свою пару за минуту: ") + BOT_LINK + "pair"
        if first_comment is None and slot.rubric.cta != "link" and (slot.rubric.key.startswith("text_") or slot.rubric.key == "grid") \
                and await attribution.needs_tracking(db, slot.rubric.key, now, max_share=float(await db.kv_get("tracking:share") or 0.3)):
            # каркас атрибуции: у рубрики мало меченых постов — ссылка с меткой первым комментарием (измерение; польза поста та же)
            first_comment = first_comment_for(slot, f"{slot.tag}_lc")
            link_mode = link_mode or "comment"
        if has_compat_percent(text):  # 03.11: никаких процентов совместимости — пост не выходит
            log.info("Проценты совместимости в тексте — пост отброшен")
            return False
        if banned_format(text):  # снятый формат (02.11): пост не выходит, слот возьмёт другой
            log.info("Формат «объяснительная» снят по слову владельца — пост отброшен")
            return False
        if not (grid and text_mode.enabled()):
            text = await hook_gate(generator, text, sky_checked=slot.rubric.key == "text_sky")
        text = await antidupe_gate(db, generator, text, now)
        if text is None:
            return False
        if grid:
            card_json = grid_json(grid, grid_title, palette)
            if grid.get("egg"):
                card_json = json.dumps({**json.loads(card_json), "egg_note": egg_note}, ensure_ascii=False)
            if shape in SHAPES:  # 30.10 слово владельца: «только видео, с мерцанием, блесками и звуком»
                card_json = json.dumps({**json.loads(card_json), "anim": True}, ensure_ascii=False)
        elif text_mode.enabled():
            card_json = None
        elif portrait_deck is not None:
            card_json = carousel_json(solar_portraits.cards(portrait_deck, palette))
        elif slot.rubric.key == "eight_growth":
            from .cards import eight_growth_carousel
            card_json = carousel_json(eight_growth_carousel(palette))
        elif slot.rubric.key == "carousel":
            numbers = (generator.knowledge.data or {}).get("numbers", {})
            card_json = carousel_json(soul_carousel(numbers, palette))
        else:
            card_json = Card(
                hook, slot.card_number, slot.card_label, slot.rubric.cta,
                slot.card_cta_text or button or LINK_CARD_TEXT.get(link_mode or ""), palette, style, slot.card_dates,
            ).to_json()
        if slot.rubric.key in ("text_marriage", "text_roles", "text_pair_week") and (slot.rubric.key == "text_pair_week" or series.window_rubric(now)):
            text = series.with_label(text, slot.rubric.key, lang.is_en())  # название серии последней строкой
        if slot.rubric.key == deepseries.RUBRIC:
            text = deepseries.with_label(text, lang.is_en())  # «🔭 Название · N/M» — человек видит, что это серия
        post_id = await db.add_draft(slot.topic, text, slot.rubric.key, first_comment, card_json)
        if slot.rubric.key in series.ARCANA_TAGS:
            await series.mark(db, now, slot.rubric.key)
        if profile:
            await postmatrix.record(db, post_id, profile)  # какие значения профиля дали какие комментарии — видно в /params
        if link_mode:
            await db.set_link_mode(post_id, link_mode)
        post = await db.get(post_id)
        if await manual_test(db, bot, cfg, post, now):
            return True
        post = await publish(post, db, threads, bot, "", cfg.cards)
    if post.status == "failed":  # пишем владельцу только о проблемах
        await notify_admins(bot, cfg, "⚠️ Пост не опубликован\n\n" + post_card(post, cfg), post)
    return True


SCRIPT_LINK_LINE = re.compile(r"^.*t\.me/\S+.*$", re.M)


async def sharpen_script(db: Storage, generator: Generator, post: Post) -> Post:
    """Готовые посты из плана перед выходом проходят огранку: крючок, юмор, повод ответить (слово владельца 24.10.2026).
    Ссылку с меткой сохраняем как была — бот сам решит, где ей стоять."""
    links = SCRIPT_LINK_LINE.findall(post.text)
    try:
        text = (await generator.sharpen(SCRIPT_LINK_LINE.sub("", post.text).strip())).strip()
    except GenerationError as e:
        log.warning("Огранка поста #%s не удалась, выходит как есть: %s", post.id, e)
        return post
    text = "\n".join([strip_credits(SCRIPT_LINK_LINE.sub("", text).strip())] + links)
    if not text.strip() or len(text) > MAX_LENGTH:
        return post
    await db.update_text(post.id, text)
    return await db.get(post.id) or post


HOOK_MIN = 8  # ниже — пост переписывается (слово владельца 24.10.2026: «в каждом посте интрига и хук»)


COHERENCE_SYSTEM = (
    "Ты — литературный редактор Нумериты. Проверь короткий пост на цельность (knowledge/research/coherence.md): "
    "одна главная мысль; каждая фраза вырастает из предыдущей и работает на эту мысль; переход от науки к символу — "
    "через общий образ, а не «кстати»; финальный вопрос продолжает тот же образ и спрашивает о нём в жизни читателя; "
    "нет фактов, которые можно вычеркнуть без потери смысла. Если всё так — верни ровно OK. Если мысль рассыпается — "
    "исправь МИНИМАЛЬНО, только то, что мешает цельности. Не превращай текст в шаблон «завязка → развитие → кульминация → "
    "вопрос»: это подсказка, а не обязательная схема. Сохрани голос автора, яркие образы, острые и необычные слова, юмор, рифму "
    "и интонацию; не сглаживай, не добавляй осторожных оговорок и общих фраз. Сохрани факты, числа, дни рождения и язык автора, "
    "не добавляй новых фактов, длина не больше исходной. Верни только текст.")


async def coherence_gate(generator: Generator, text: str) -> str:
    """Слово владельца 29.10.2026 («нет цельности: облака белые… а кого бы вы хотели забыть?»): перед выходом пост
    проверяет редактор на одну сквозную мысль и финальный вопрос из той же плоскости. Ссылки сохраняем."""
    links = SCRIPT_LINK_LINE.findall(text)
    body = SCRIPT_LINK_LINE.sub("", text).strip()
    try:
        answer = await generator.improve(COHERENCE_SYSTEM, body, max_tokens=700, kind="coherence")
        answer = answer.strip() if isinstance(answer, str) else ""
    except Exception as e:  # редактор — страховка: его сбой не мешает посту выйти
        log.warning("Проверка цельности не удалась, пост выходит как есть: %s", e)
        return text
    if not isinstance(answer, str) or not answer or answer.upper().strip(" .") == "OK" \
            or len(answer) > len(body) * 1.15:
        return text
    result = "\n".join([strip_credits(answer)] + links)
    return result if len(result) <= MAX_LENGTH else text


async def en_editor_gate(generator: Generator, text: str) -> str:
    """Слово владельца 30.10.2026: в английском Threads — только правильный литературный английский, ни одной русской
    буквы. Каждый английский пост вычитывает редактор-носитель: OK или исправленный текст. Ссылки сохраняем."""
    links = SCRIPT_LINK_LINE.findall(text)
    body = SCRIPT_LINK_LINE.sub("", text).strip()
    try:
        answer = await generator.improve(lang.EN_EDITOR, body, max_tokens=700, kind="coherence")
        answer = answer.strip() if isinstance(answer, str) else ""
    except Exception as e:
        log.warning("Английская вычитка не удалась: %s", e)
        return text
    if not answer or answer.upper().strip(" .") == "OK" or len(answer) > len(body) * 1.25 \
            or lang.has_cyrillic(answer):
        return text
    result = "\n".join([strip_credits(answer)] + links)
    return result if len(result) <= MAX_LENGTH else text


def sky_gate(text: str) -> str:
    """Предложения с неподтверждённым новолунием, полнолунием, ретроградом, затмением убираем (расчёт Swiss Ephemeris на момент выхода)."""
    if not skyguard.verify(text):
        return text
    bad = re.compile("|".join(r.pattern for r in (skyguard.NEW, skyguard.FULL, skyguard.RETRO, skyguard.ECLIPSE)), re.I)
    parts = re.split(r"(?<=[.!?…])\s+", text)
    kept = " ".join(p for p in parts if not bad.search(p)).strip()
    return kept or text


async def hook_gate(generator: Generator, text: str, sky_checked: bool = False) -> str | None:
    """Каждый пост перед выходом проходит планку «арт-объект» (art.py; слово владельца 31.10.2026: усреднённого текста быть не
    должно): хук, интрига, юмор, факт или история, живость. Не дотянул — поднимаем по слабому месту; всё равно ниже — None
    (пост не выходит). Ссылки с меткой сохраняем. Перед оценкой — проверки цельности и безопасности."""
    text = await safe_gate(generator, await coherence_gate(generator, text))
    if not sky_checked:  # рубрика text_sky получает факты из skyevents уже посчитанными
        text = sky_gate(text)  # слово владельца 10.11.2026: утверждения о небе только по расчёту
    if lang.is_en():
        text = await en_editor_gate(generator, text)
    links = SCRIPT_LINK_LINE.findall(text)
    body = SCRIPT_LINK_LINE.sub("", text).strip()
    try:
        better = await art.art_gate(generator, body, english=lang.is_en())
    except GenerationError as e:
        log.warning("Планка арт-объекта не проверена, пост выходит как есть: %s", e)
        return text
    if better is None:
        return None
    if better != body:
        better = strip_credits(SCRIPT_LINK_LINE.sub("", better).strip())
        if lang.is_en():
            better = await en_editor_gate(generator, better)  # после подъёма — ещё раз глазами носителя
    result = "\n".join([better] + links)
    return result if better and len(result) <= MAX_LENGTH else text


async def antidupe_gate(db: Storage, generator: Generator, text: str, now: datetime) -> str | None:
    """Контролёр текста (урок Влада 29.10.2026): пост не должен быть похож на прошлые — тройки слов ≥ 35%,
    первая строка или вопрос в конце > 80% общих слов, служебный мусор. Похож — переписываем один раз;
    не вышло — пост не выпускаем (следующий слот выберет другой формат)."""
    from .textguard import post_problem
    if text is None:  # планка арт-объекта не взята — выпускать нечего
        return None
    recent = [p.text for p in sorted(await db.recent_published(now - timedelta(days=30)),
                                     key=lambda p: p.id, reverse=True)][:300]
    problem = post_problem(text, recent)
    if not problem:
        return text
    log.info("Контролёр текста: %s — переписываю", problem)
    links = SCRIPT_LINK_LINE.findall(text)
    body = SCRIPT_LINK_LINE.sub("", text).strip()
    try:
        better = strip_credits(SCRIPT_LINK_LINE.sub("", (await generator.strengthen(
            body, f"{problem}. Перепиши по-новому: другой заход, другая первая строка и другой вопрос в конце, "
                  "смысл и числа сохрани; остроту, юмор, образы и рифму сохрани, не сглаживай")).strip()).strip())
    except GenerationError:
        better = ""
    result = "\n".join([better] + links) if better else ""
    if result and not post_problem(result, recent):
        return result
    log.warning("Контролёр текста не пропустил пост: %s", problem)
    return None


async def safe_gate(generator: Generator, text: str) -> str:
    """Фильтр Threads скрывает и наказывает за отсылки к самоповреждению, РПП, мату (урок 29.10.2026).
    Такой пост переписываем один раз; не помогло — убираем рискованные фразы."""
    from .autoreply import RISKY_REPLY
    if not RISKY_REPLY.search(text):
        return text
    links = SCRIPT_LINK_LINE.findall(text)
    body = SCRIPT_LINK_LINE.sub("", text).strip()
    try:
        body = strip_credits(SCRIPT_LINK_LINE.sub("", (await generator.strengthen(
            body, "убери мат и слова о смерти, вреде себе, еде, весе, похудении и нехватке сил; смысл, остроту, юмор, образы и рифму сохрани"
        )).strip()).strip()) or body
    except GenerationError as e:
        log.warning("Безопасная переписка не удалась: %s", e)
    if RISKY_REPLY.search(body):
        parts = re.split(r"(?<=[.!?…])\s+", body)
        body = " ".join(p for p in parts if not RISKY_REPLY.search(p)).strip() or body
    return "\n".join([body] + links)


# Перерывы в постах по слову владельца: с, по (время Config.timezone).
POST_BREAKS = [("2026-10-25T04:00", "2026-10-25T06:00")]


def post_break_end(now: datetime) -> datetime | None:
    for start, end in POST_BREAKS:
        a, b = (datetime.fromisoformat(x).replace(tzinfo=now.tzinfo) for x in (start, end))
        if a <= now < b:
            return b
    return None


class _PostsPaused(Exception):
    """Посты на паузе (пульт posts_off): пропускаем очередь и автопосты в этом проходе."""


async def autopost_tick(
    bot: Bot, cfg: Config, db: Storage, threads: ThreadsClient | None, generator: Generator,
    plan: ContentPlan, rng: random.Random,
) -> None:
    """Пора ли выпускать пост. Время следующего поста бот выбирает сам и хранит в базе."""
    now = datetime.now(cfg.timezone)
    if getattr(generator, "spend_guard", None) is not None:  # жёсткий дневной потолок расходов: новые посты до завтра не пишем
        if await generator.spend_guard() >= costs.HARD_USD:
            if await db.claim_slot(f"budget stop {now.date().isoformat()}"):
                await notify_admins(bot, cfg, f"{'[EN] ' if lang.is_en() else ''}💸 Дневной потолок расходов завода (${costs.HARD_USD:.2f}) достигнут: новые посты до завтра не пишу.")
            return
    last = await db.last_published_at()
    stored = await db.kv_get("next_post_at")
    gap = max(min_gap(now), autopost.WINDOW_MIN_GAP)
    if stored:
        next_at = datetime.fromisoformat(stored)
        if now.hour in autopost.PRIME_HOURS and last is not None and next_at > last + timedelta(minutes=80):
            next_at = last + gap  # вечерний прайм: дневная пауза, назначенная раньше, сокращается
    else:
        # Первый запуск: если давно ничего не выходило — постим сразу.
        next_at = now if last is None or now - last >= gap else last + gap
    if now < next_at:
        return
    window = autopost.window_start(now)
    if window:  # вне окон выхода (утро 10–13, вечер 18–22) автопосты молчат (слово владельца 11.11.2026)
        await db.kv_set("next_post_at", (window + timedelta(minutes=rng.randint(3, 40))).isoformat())
        return
    quiet = autopost.quiet_end(now)
    if quiet:  # ночная тишина 01:00–10:00 (слово владельца 10.11.2026)
        await db.kv_set("next_post_at", (quiet + timedelta(minutes=rng.randint(3, 25))).isoformat())
        return
    pause_end = post_break_end(now)
    if pause_end:
        await db.kv_set("next_post_at", (pause_end + timedelta(minutes=rng.randint(3, 20))).isoformat())
        return
    if len(await db.recent_published(now - timedelta(days=1))) >= DAILY_POST_CAP:
        await db.kv_set("next_post_at", (now + timedelta(hours=1)).isoformat())
        return
    if last is not None and now - last < gap:  # пост уже вышел другим путём — выдерживаем паузу
        await db.kv_set("next_post_at", (last + gap).isoformat())
        return
    ok = await post_next(bot, cfg, db, threads, generator, plan, now, rng)
    if ok and now.hour in autopost.PRIME_HOURS:  # 30.10 владелец не видел активности — квитанция каждого поста одной строкой
        asyncio.create_task(post_receipt(bot, cfg, db, threads, now))
    delay = plan.next_gap(now, rng) if ok else RETRY_AFTER_ERROR
    await db.kv_set("next_post_at", (now + delay).isoformat())


async def repo_text(path: str) -> str:
    """Текст файла из репозитория (main): только knowledge/… и docs/ideas.md; иначе пусто."""
    if not (path.startswith("knowledge/") or path == "docs/ideas.md") or ".." in path:
        return ""
    import httpx
    from . import ops
    async with httpx.AsyncClient(timeout=30) as http:
        r = await http.get(f"{ops.RAW}/{path}", params={"t": int(datetime.now().timestamp())})
    return r.text.strip() if r.status_code == 200 else ""


CLIP_HOWTO = """🎬 4 ролика для Instagram Reels — что с ними сделать

1) Нажмите на видео в Telegram → «Сохранить» (попадёт в «Фото»).
2) Instagram → «+» → «Reel» → выберите видео → «Далее» → вставьте подпись (она написана под каждым видео) → «Поделиться».
3) Русские — в аккаунт numerita.ai, английские — в numerita.love. Языки не мешать.
4) Порядок: сначала «Ангел», через 3 часа «Твой код». Лучше по одному ролику в день на аккаунт, чем все сразу.
5) В подписи нет ссылки: ссылка на бота — в шапке профиля Instagram (RU: t.me/Numeritabot?start=ad_ig_bio).
6) Через сутки пришлите скриншот статистики ролика (просмотры, лайки, ответы) — сравню с Threads.
Автоматически они не выйдут, пока вы не скажете «выкладывай»."""
CLIP_NAMES = {"angel": "Ангел чисел и звёзд", "code": "Твой код"}


async def resend_clips(bot: Bot, cfg: Config, db: Storage, tag: str) -> None:
    """Прислать владельцу 4 приветственных ролика заново: подпись под каждым и что делать (в Instagram руками)."""
    import httpx
    from . import welcome
    urls = json.loads(await db.kv_get("welcome:urls") or "{}")
    if not urls:
        await notify_admins(bot, cfg, f"{tag}⚠️ Приветственных роликов в базе нет (сборка не завершена). Повторная съёмка платная — "
                                      f"нужна смета и ваше «да».")
        return
    await notify_admins(bot, cfg, CLIP_HOWTO)
    async with httpx.AsyncClient(timeout=180, follow_redirects=True) as http:
        for key in welcome.ORDER:
            for code in ("ru", "en"):
                url = urls.get(f"{key}_{code}")
                if not url:
                    continue
                caption = instagram.reel_caption(welcome.CLIPS[key]["post"][code], code)
                account = "numerita.ai" if code == "ru" else "numerita.love"
                order = "1-й" if key == "angel" else "2-й, через 3 часа"
                head = f"{'🇷🇺' if code == 'ru' else '🇬🇧'} Для {account}: «{CLIP_NAMES[key]}» ({order}). Подпись с хэштегами — под видео и ещё раз отдельным сообщением ниже: нажмите на неё, она скопируется целиком."
                for admin_id in cfg.admin_ids:
                    try:
                        await bot.send_message(admin_id, head)
                        r = await http.get(url)
                        if r.status_code != 200 or len(r.content) < 50_000:
                            await bot.send_message(admin_id, f"⚠️ Файл недоступен ({r.status_code}). Ссылка: {url}")
                            continue
                        await bot.send_video(admin_id, BufferedInputFile(r.content, f"numerita_{key}_{code}.mp4"),
                                             caption=caption[:1000], width=welcome.W, height=welcome.H, supports_streaming=True)
                        await bot.send_message(admin_id, f"<pre>{html.escape(caption)}</pre>", parse_mode="HTML")
                    except Exception as e:
                        log.exception("Ролик %s_%s не отправлен владельцу", key, code)
                        await bot.send_message(admin_id, f"⚠️ Ролик {key}_{code} не отправился: {type(e).__name__}")


async def send_assets(bot: Bot, cfg: Config, files: list[str], text: str, tag: str) -> None:
    """Прислать владельцу файлы из репозитория (только assets/cover/…) документами, без пережатия: обложки, баннеры."""
    import httpx
    from . import ops
    if text:
        await notify_admins(bot, cfg, tag + text)
    async with httpx.AsyncClient(timeout=180, follow_redirects=True) as http:
        for path in files:
            if not path.startswith("assets/cover/") or ".." in path:
                await notify_admins(bot, cfg, f"{tag}⚠️ Файл не из assets/cover/: {path}")
                continue
            r = await http.get(f"{ops.RAW}/{path}", params={"t": int(datetime.now().timestamp())})
            if r.status_code != 200 or not r.content:
                await notify_admins(bot, cfg, f"{tag}⚠️ Файл {path} не найден в репозитории ({r.status_code}).")
                continue
            for admin_id in cfg.admin_ids:
                try:
                    await bot.send_document(admin_id, BufferedInputFile(r.content, Path(path).name))
                except Exception as e:
                    log.exception("Файл %s не отправлен владельцу", path)
                    await bot.send_message(admin_id, f"⚠️ {Path(path).name} не отправился: {type(e).__name__}")


async def ig_carousel(bot: Bot, cfg: Config, db: Storage, threads: ThreadsClient | None, key: str, publish: bool, tag: str) -> None:
    """Карусель Instagram (igcarousel.py): превью только владельцу или публикация на аккаунт своего языка; «вышло» — по квитанции площадки."""
    from . import igcarousel
    code = "en" if lang.is_en() else "ru"
    if key not in igcarousel.SETS:
        await notify_admins(bot, cfg, f"{tag}⚠️ Нет такой карусели: {key}. Есть: {', '.join(igcarousel.SETS)}.")
        return
    slides = await asyncio.to_thread(igcarousel.render_set, key, code)
    text = igcarousel.caption(key, code)
    if not publish:
        media = [InputMediaPhoto(media=BufferedInputFile(b, f"slide{i + 1}.jpg"),
                                 caption=(f"{tag}📸 Превью карусели «{key}», нигде не выложено.\n\n{text}")[:1000] if i == 0 else None)
                 for i, b in enumerate(slides)]
        for admin_id in cfg.admin_ids:
            await bot.send_media_group(admin_id, media)
            await bot.send_message(admin_id, f"<pre>{html.escape(text)}</pre>", parse_mode="HTML")
        return
    if not await db.claim_slot(f"ig carousel {key} {code}"):
        await notify_admins(bot, cfg, f"{tag}📸 Карусель «{key}» уже публиковалась — второй раз не выкладываю.")
        return
    account = await instagram.account_id(db, threads) if threads is not None else None
    if not account:
        await notify_admins(bot, cfg, f"{tag}⚠️ Instagram-аккаунт в Zernio не найден: карусель «{key}» не выложена.")
        return
    urls = [await threads.upload_image(b, f"ig_{key}_{code}_{i + 1}.jpg") for i, b in enumerate(slides)]
    status, link = await instagram.post_images(threads, account, urls, text)
    await notify_admins(bot, cfg, f"{tag}📸 Instagram: карусель «{key}» — {link}" if status == "published"
                        else f"{tag}⚠️ Instagram ответил «{status}» по карусели «{key}»: не считаю её вышедшей.")


async def ig_reel(bot: Bot, cfg: Config, db: Storage, threads: ThreadsClient | None, key: str, tag: str) -> None:
    """Ролик Instagram без участия владельца: приветственный клип (welcome:urls) → Reel на аккаунт своего языка, подпись с хэштегами
    (instagram.reel_caption); один раз на ролик и язык; «вышло» — по квитанции площадки."""
    from . import welcome
    code = "en" if lang.is_en() else "ru"
    if key not in welcome.CLIPS:
        await notify_admins(bot, cfg, f"{tag}⚠️ Нет такого ролика: {key}. Есть: {', '.join(welcome.CLIPS)}.")
        return
    urls = json.loads(await db.kv_get("welcome:urls") or "{}")
    url = urls.get(f"{key}_{code}")
    if not url or threads is None:
        await notify_admins(bot, cfg, f"{tag}⚠️ Ролик {key}_{code} не найден в базе: не выложен.")
        return
    if not await db.claim_slot(f"ig reel {key} {code}"):
        await notify_admins(bot, cfg, f"{tag}🎬 Ролик «{key}» уже публиковался — второй раз не выкладываю.")
        return
    account = await instagram.account_id(db, threads)
    if not account:
        await notify_admins(bot, cfg, f"{tag}⚠️ Instagram-аккаунт в Zernio не найден: ролик «{key}» не выложен.")
        return
    status, link = await instagram.post_video(threads, account, url, instagram.reel_caption(welcome.CLIPS[key]["post"][code], code))
    await notify_admins(bot, cfg, f"{tag}🎬 Instagram: ролик «{key}» — {link}" if status == "published"
                        else f"{tag}⚠️ Instagram ответил «{status}» по ролику «{key}»: не считаю его вышедшим.")


async def accounts_check(bot: Bot, cfg: Config, threads: ThreadsClient, tag: str) -> None:
    """Какие площадки подключены в Zernio (только названия и количество, без номеров и ключей)."""
    _, payload = await threads._request("GET", "/accounts")
    accounts = payload.get("accounts") or payload.get("data") or (payload if isinstance(payload, list) else [])
    counts: dict[str, int] = {}
    for acc in accounts:
        name = (acc.get("platform") or "?").lower()
        counts[name] = counts.get(name, 0) + 1
    line = ", ".join(f"{k} — {v}" for k, v in sorted(counts.items())) or "ничего не подключено"
    fb = "Facebook подключён." if counts.get("facebook") else "Facebook в Zernio НЕ подключён: страницу пока вести нечем."
    await notify_admins(bot, cfg, f"{tag}🔌 Подключено в Zernio: {line}.\n{fb}")


def chain_lines(c: dict) -> list[str]:
    from . import chain
    return ["", *chain.lines(c)]


async def channel_day(db: Storage, local: datetime) -> bool:
    """Слот канала на сутки: от завода один пост в день (20.11.2026); воскресенье — день «Новостей Нумериты» из бота (19:47),
    завод в канал не пишет (пульт с force — исключение)."""
    if local.weekday() == 6:
        return False
    return await db.claim_slot(f"tgch zavod day {local.date().isoformat()}")


async def op_ready(cmd: dict, db: Storage, cfg: Config) -> bool:
    """Пост/цепочка из пульта выходит не раньше обычной паузы после последнего поста (слово владельца: регулярность, не пачка):
    команда ждёт в очереди и уходит на следующем проходе (раз в 5 минут), остальные действия — сразу."""
    if cmd.get("after"):  # отложенная команда (слово владельца 12.11.2026: «не проси напоминать — просто выпусти вечером»): ждёт своего времени
        try:
            if datetime.now(timezone.utc) < datetime.fromisoformat(str(cmd["after"])):
                return False
        except (TypeError, ValueError):
            return False  # время не разобрать — не выпускаем наугад
    if cmd.get("action") in ("post", "thread", "video_post") and cmd.get("account") != "tg" and await db.kv_get("posts:paused") == "1":
        return False  # посты на паузе (posts_off): команда ждёт в очереди и выйдет после posts_on
    if cmd.get("action") in ("post", "thread", "video_post") and cmd.get("account") != "tg" and not cmd.get("over_cap") \
            and len(await db.recent_published(datetime.now(cfg.timezone) - timedelta(days=1))) >= DAILY_POST_CAP:
        return False  # 20.11.2026: одна публикация в сутки и для пульта — команда ждёт следующих суток
    if cmd.get("action") not in ("post", "thread") or cmd.get("account") == "tg" or cmd.get("asap"):
        return True  # asap: флагманский пост владельца выходит сразу, не дожидаясь паузы
    last = await db.last_published_at()
    now = datetime.now(cfg.timezone)
    return last is None or now - last >= min_gap(now)


async def reply_to_comment(db: Storage, threads: ThreadsClient, bot: Bot, cfg: Config, author: str, fragment: str, text: str, tag: str = "") -> None:
    """Ответ владельца на конкретный комментарий (пульт reply_to). Ищем так же, как автоответы: по тем же постам (свои из базы и все с комментариями из Zernio) и по вложенным ответам
    (walk_comments). Автор и кусок текста; если Zernio не отдал имя автора — по уникальному куску. Отвечаем через Zernio, «ответил» — только по успешной отправке; один ответ на комментарий.
    Не нашли — говорим, что видели."""
    author, fragment = author.lower().lstrip("@"), fragment.lower()
    if lang.is_en() and lang.has_cyrillic(text):
        await notify_admins(bot, cfg, f"{tag}⚠️ Ответ не отправлен: русские буквы в английском аккаунте.")
        return
    now = datetime.now(timezone.utc)
    seen_posts, seen_comments, authors, found = 0, 0, [], []
    try:
        targets = await autoreply.reply_targets(db, threads, now)
        for target_id, post_id_local, _ in targets[:40]:
            comments = await threads.comments(target_id, max_pages=3)
            seen_posts += 1
            for comment, _parent, _root in walk_comments(comments):  # родитель и корень нужны для запасного ответа
                seen_comments += 1
                frm = comment.get("from") or {}
                who = (frm.get("username") or frm.get("name") or "").lower().lstrip("@")
                if len(authors) < 6 and who and who not in authors:
                    authors.append(who)
                if frm.get("isOwner") or fragment not in (comment.get("message") or "").lower() or (who and who != author):
                    continue
                found.append((target_id, post_id_local, comment, who, _parent, _root))
        exact = [f for f in found if f[3] == author]
        pick_ = exact[0] if exact else (found[0] if len(found) == 1 else None)
        if pick_:
            target_id, post_id_local, comment, who, parent_id, root_id = pick_
            comment_id = comment.get("id")
            prior = await db._rows("SELECT status FROM comment_replies WHERE comment_id = ?", (comment_id,))
            if any(r["status"] == "replied" for r in prior):
                await notify_admins(bot, cfg, f"{tag}ℹ️ На этот комментарий уже отвечали, второй раз не отвечаю.")
                return
            if prior:  # бот ранее пропустил этот комментарий (skipped): прямой приказ владельца сильнее — убираем пометку и отвечаем
                await db._execute("DELETE FROM comment_replies WHERE comment_id = ?", (comment_id,))
            try:
                await threads.reply(target_id, comment_id, text)
            except ThreadsError as e:
                # Threads не даёт ответить на вложенный комментарий (удалён или нет прав): отвечаем на родителя/корень ветки (07.11.2026, Jessie)
                fallback = next((c for c in (parent_id, root_id) if c and c != comment_id), None)
                if fallback and ("does not exist" in str(e) or "missing permissions" in str(e)):
                    await threads.reply(target_id, fallback, text)
                    comment_id = fallback
                else:
                    raise
            await db.record_comment(comment_id, post_id_local or 0, who or author, comment.get("message") or "", text, "replied")
            await notify_admins(bot, cfg, f"{tag}✅ Ответил на комментарий @{who or author}: «{(comment.get('message') or '')[:60]}».")
            return
    except ThreadsError as e:
        await notify_admins(bot, cfg, f"{tag}⚠️ Ответ не отправлен: {e}")
        return
    why = ("нашлось несколько комментариев с таким текстом, не рискую ответить не тому" if len(found) > 1
           else f"Zernio отдал постов: {seen_posts}, комментариев (с вложенными ответами): {seen_comments}; авторов, например: {', '.join(authors) or 'нет'}")
    await notify_admins(bot, cfg, f"{tag}⚠️ Комментарий @{author} («{fragment}») не найден. {why}. Zernio иногда подтягивает свежий комментарий с задержкой: скажите, и я повторю команду.")


async def run_op(cmd: dict, db: Storage, threads: ThreadsClient | None, bot: Bot, cfg: Config,
                 generator: Generator | None = None) -> None:
    """Одна команда пульта владельца (zavod/ops.py) — и одна строка-квитанция."""
    tag = "[EN] " if lang.is_en() and not os.getenv("INSTANCE_LABEL") else ""  # метку уже ставит notify_admins
    action, text = cmd.get("action"), (cmd.get("text") or "").strip()
    if action == "_error":
        await notify_admins(bot, cfg, f"{tag}⚠️ Команда {cmd['id']} не выполнена: {cmd.get('error')}")
    elif action == "post" and cmd.get("account") == "tg":
        if not cfg.telegram_channel or not text:
            return
        if (sky_bad := skyguard.verify(re.sub(r"<[^>]+>", "", text))) and not cmd.get("skip_sky_check"):
            await notify_admins(bot, cfg, f"⚠️ Пост в канал не вышел: утверждение о небе не подтверждено расчётом: {'; '.join(sky_bad)}.")
            return
        # слово создателя 09.11.2026: от завода в канал не больше одного поста в сутки (вечерние «Новости» идут из бота); исключение — force
        if not await channel_day(db, datetime.now(cfg.timezone)) and not cmd.get("force"):  # force тоже занимает слот дня (20.11: 1 пост в сутки)
            await notify_admins(bot, cfg, "ℹ️ В канал сегодня уже вышел пост от завода (лимит 1 в сутки), этот перенесите на завтра или добавьте \"force\": true.")
            return
        if cmd.get("media_url"):  # ролик с нашего сайта в канал (19.11.2026: ролик обновлённой игры) — только наш домен, подпись до 1024
            murl = str(cmd["media_url"])
            if not re.fullmatch(r"https://www\.numerita\.ru/m/[\w.-]+\.mp4", murl) or len(text) > 1024:
                await notify_admins(bot, cfg, "⚠️ Ролик в канал не вышел: адрес не с нашего сайта или подпись длиннее 1024 знаков.")
                return
            from aiogram.types import URLInputFile
            msg = await bot.send_video(cfg.telegram_channel, URLInputFile(murl, filename="numerita.mp4"), caption=text,
                                       parse_mode="HTML", supports_streaming=True)
        else:
            msg = await bot.send_message(cfg.telegram_channel, text, parse_mode="HTML")
        await tgchannel.react(bot, cfg.telegram_channel, msg.message_id)
        ch = str(cfg.telegram_channel).lstrip("@")
        await notify_admins(bot, cfg, f"✅ Канал: t.me/{ch}/{msg.message_id}" if not ch.startswith("-") else "✅ Канал: вышло")
    elif action == "post" and threads is not None and text and cmd.get("rubric") != "text_sky" and not cmd.get("skip_sky_check") \
            and (sky_bad := skyguard.verify(text)):
        await notify_admins(bot, cfg, f"{tag}⚠️ Пост не вышел: утверждение о небе не подтверждено расчётом: {'; '.join(sky_bad)}.")
    elif action == "post" and threads is not None and text and not cmd.get("allow_similar") and (dup := await similar_recent(db, text)):
        await notify_admins(bot, cfg, f"{tag}⚠️ Пост не вышел: почти такой же уже опубликован за последние 3 дня («{dup[:50]}…»). Чтобы заменить пост, сначала снимите старый и добавьте \"allow_similar\": true.")
    elif action == "post" and threads is not None and text:
        post_id = await db.add_draft(f"ops:{cmd['id']}", text, cmd.get("rubric") or "text_seed")
        post = await publish(await db.get(post_id), db, threads, bot, "", False)
        if post.status == "failed":
            await notify_admins(bot, cfg, f"{tag}⚠️ Пост не вышел: {post.error}")
        else:
            asyncio.create_task(post_receipt(bot, cfg, db, threads, datetime.now(cfg.timezone)))
    elif action == "thread" and threads is not None and cmd.get("items"):  # цепочка постов одним тредом
        items = [str(t).strip() for t in cmd["items"] if str(t).strip()]
        post_id = await db.add_draft(f"ops:{cmd['id']}", items[0], cmd.get("rubric") or "text_seed")
        remote = await threads.publish_text(items[0], topic_tag_for(cmd.get("rubric"), "\n".join(items)), thread_items=items)
        await db.set_threads_id(post_id, remote or "published")
        await db.mark_published(post_id)
        asyncio.create_task(post_receipt(bot, cfg, db, threads, datetime.now(cfg.timezone)))
    elif action == "video_post" and threads is not None and text and (cmd.get("media") or cmd.get("media_url")):
        # готовый ролик из assets/ в Threads своего языка (слово владельца 11.11.2026: «Сердце зодиака» — выложить сразу); items — продолжение ветки
        video_bytes = None
        if cmd.get("media_url"):  # ролик с нашего сайта (13.11.2026: ролики игры лежат на www.numerita.ru/m/) — только наш домен
            murl = str(cmd["media_url"])
            if not re.fullmatch(r"https://www\.numerita\.ru/m/[\w.-]+\.mp4", murl):
                await notify_admins(bot, cfg, f"{tag}⚠️ Ролик не вышел: адрес ролика не с нашего сайта.")
                return
            try:
                import httpx
                async with httpx.AsyncClient(timeout=120, follow_redirects=True) as http:
                    r = await http.get(murl)
                    r.raise_for_status()
                    video_bytes = r.content
            except Exception as e:
                await notify_admins(bot, cfg, f"{tag}⚠️ Ролик не вышел: файл с сайта не скачался ({type(e).__name__}).")
                return
        else:
            path = (Path(__file__).parent.parent / "assets" / str(cmd["media"])).resolve()
            if (Path(__file__).parent.parent / "assets").resolve() not in path.parents or not path.is_file():
                await notify_admins(bot, cfg, f"{tag}⚠️ Ролик не вышел: файла assets/{cmd['media']} нет.")
                return
            video_bytes = path.read_bytes()
        items = [text] + [str(t).strip() for t in cmd.get("items") or [] if str(t).strip()]
        if text_mode.needs_visual("\n".join(items)) or (sky_bad := skyguard.verify("\n".join(items))):
            await notify_admins(bot, cfg, f"{tag}⚠️ Ролик не вышел: текст не прошёл проверку (отсылка к кнопкам/картинке или неподтверждённое небо).")
            return
        rubric = cmd.get("rubric") or "text_seed"
        url = await threads.upload_image(video_bytes, f"video_{cmd['id']}.mp4", "video/mp4")
        post_id = await db.add_draft(f"ops:{cmd['id']}", text, rubric)
        try:
            remote = await threads.publish_text(text, topic_tag_for(rubric, "\n".join(items)), (cmd.get("first_comment") or "").strip() or None,
                                                None, url, media_kind="story_video", thread_items=items if len(items) > 1 else None)
        except ThreadsError as e:
            await notify_admins(bot, cfg, f"{tag}⚠️ Ролик не вышел: {e}")
            return
        await db.set_threads_id(post_id, remote or "published")
        await db.mark_published(post_id)
        asyncio.create_task(post_receipt(bot, cfg, db, threads, datetime.now(cfg.timezone)))
    elif action == "link_under" and threads is not None and text and cmd.get("fragment"):
        # ссылка-комментарий под уже вышедшим постом (слово владельца 11.11.2026: «под сердце поставь ссылку»): сначала ответом на наше же
        # продолжение ветки (проверенный путь ответа на комментарий), иначе — комментарием прямо под постом
        frag = str(cmd["fragment"])
        mine = next((p for p in await db.recent_published(datetime.now(cfg.timezone) - timedelta(days=3)) if frag in p.text), None)
        target = mine.threads_id if mine else next((p.get("_id") for p in await threads.find_posts(frag, datetime.now(timezone.utc) - timedelta(days=3))
                                                    if p.get("status") != "failed"), None)
        if not target or target == "published":
            await notify_admins(bot, cfg, f"{tag}⚠️ Ссылка не поставлена: пост с «{frag[:40]}» не найден среди вышедших.")
            return
        try:
            own = [c for c, _p, _r in walk_comments(await threads.comments(target, max_pages=2)) if (c.get("from") or {}).get("isOwner") and c.get("id")]
            if own:
                await threads.reply(target, own[-1]["id"], text)
            else:
                await threads.comment_on_post(target, text)
        except ThreadsError as e:
            await notify_admins(bot, cfg, f"{tag}⚠️ Ссылка под постом не поставлена: {e}")
            return
        await notify_admins(bot, cfg, f"{tag}✅ Ссылка под постом «{frag[:40]}» поставлена.")
    elif action == "grid" and cmd.get("shape") in GRID_STYLES:
        forced = json.loads(await db.kv_get("grid:force") or "[]")
        await db.kv_set("grid:force", json.dumps([cmd["shape"]] + forced))
        await db.kv_set("next_post_at", datetime.now(cfg.timezone).isoformat())
        await notify_admins(bot, cfg, f"{tag}🌀 Матрица «{cmd['shape']}» — следующим постом, ссылку пришлю.")
    elif action == "ig" and threads is not None:  # Instagram своего языка: живая матрица или готовый ролик
        account = await instagram.account_id(db, threads, cmd.get("handle"))
        if not account:
            await notify_admins(bot, cfg, f"{tag}⚠️ Instagram @{cmd.get('handle') or ''} не найден в Zernio — подключи его там.")
            return
        media = cmd.get("media", "")
        if media.startswith("grid:"):
            from .gridvideo import render_video
            shape = media[5:]
            grid = make_grid(random.Random(cmd["id"]), style=shape, egg=f"{datetime.now(cfg.timezone):%d%m}")
            title = SHAPES[shape][0]
            if lang.is_en():
                from .cards import SHAPES_EN
                title = SHAPES_EN.get(shape, title)
            data = await asyncio.to_thread(render_video, grid, title, random.Random(cmd["id"]).randrange(4), cmd["id"])
        else:
            data = (Path(__file__).parent.parent / "assets" / media).read_bytes()
        url = await threads.upload_image(data, f"ig_{cmd['id']}.mp4", "video/mp4")
        status, link = await instagram.post_video(threads, account, url, cmd.get("caption", ""))
        await notify_admins(bot, cfg, f"{tag}📸 Instagram: {link}" if status == "published"
                            else f"{tag}⚠️ Instagram ответил «{status}»")
    elif action == "reply_to" and threads is not None and text and cmd.get("author") and cmd.get("fragment"):
        await reply_to_comment(db, threads, bot, cfg, str(cmd["author"]), str(cmd["fragment"]), text, tag)
    elif action == "recover_sagittarius_replies" and threads is not None and generator is not None:
        # Узкая однократная проверка по поручению владельца: только новый пост своего аккаунта.
        ident = 'astro-sagittarius-hit-20261125-' + ('en' if lang.is_en() else 'ru')
        rows = await db._rows('SELECT id FROM posts WHERE topic=? ORDER BY id DESC LIMIT 1', ('ops:' + ident,))
        if rows:
            post = await db.get(rows[0]['id'])
            sent = await autoreply.answer_comments(db, threads, generator, cfg.autoreply_per_hour, per_run=1,
                daily_usd=cfg.reply_budget_usd, ab_model=cfg.reply_ab_model, ab_share=cfg.reply_ab_share,
                tz=cfg.timezone, recovery_target=(post.threads_id, post.id, post.text))
            await _mirror_log('Проверочная отправка ответа ' + ('en' if lang.is_en() else 'ru') + ': ' + str(sent)
                              + '; последнее подтверждение=' + str(await db.kv_get('autoreply:last_success') or 'нет')
                              + '; состояние=' + str(await db.kv_get('autoreply_error') or 'ошибок нет'))
    elif action == "publication_receipts":  # только чтение; никаких повторных POST в Threads
        from . import ops
        for line in await ops.publication_receipts(db, threads, [str(i) for i in cmd.get("ids", [])]):
            await _mirror_log(line)
    elif action == "perf_report":  # что сработало за N дней: топ постов, рубрики, приход в бота, расход (17.11.2026)
        from . import perfreport
        body = await perfreport.report(db, datetime.now(cfg.timezone), int(cmd.get("days") or 7),
                                       funnel.own_language(await funnel.fetch_raw(int(cmd.get("days") or 7))))
        await notify_admins(bot, cfg, tag + body, urgent=True)  # отчёт владелец просит сам — не в сводку
        for i in range(0, len(body), 650):  # целиком — и в закрытую сводку, чтобы сессия, ведущая завод, видела цифры
            await _mirror_log(f"perf_report {i // 650 + 1}: " + body[i:i + 650])
    elif action == "humans_report":  # живые ли комментаторы: признаки ботов по базе ответов
        from . import humans
        await notify_admins(bot, cfg, tag + await humans.report(db, datetime.now(timezone.utc)))
    elif action == "openrouter_report":  # аналитика OpenRouter по ключам и моделям (нужен OPENROUTER_MANAGEMENT_KEY)
        await notify_admins(bot, cfg, tag + await costs.openrouter_report(os.getenv("OPENROUTER_MANAGEMENT_KEY", "").strip(), int(cmd.get("days") or 3)))
    elif action == "costs_days" and generator is not None:  # раскладка расходов завода по статьям и дням (по умолчанию 3 дня)
        await notify_admins(bot, cfg, tag + await costs.report_days(db, generator, cfg.timezone, int(cmd.get("days") or 3)))
    elif action == "tell":  # длинный текст только владельцу: из команды или из файла knowledge/ (Threads не трогаем, $0)
        body = text or await repo_text(str(cmd.get("file") or ""))
        if not body:
            await notify_admins(bot, cfg, f"{tag}⚠️ Команда {cmd['id']}: нечего отправить")
        for part in pack_blocks(body):
            await notify_admins(bot, cfg, tag + part, urgent=True)  # tell — нарочно владельцу, не в сводку
    elif action == "stories_preview":  # истории подписчиц и черновики постов — только владельцу, без публикации и отметок
        from . import stories
        batch = await stories.fetch() or []
        if not batch:
            await notify_admins(bot, cfg, f"{tag}📖 Новых историй нет (или /stories.json не ответил).")
        for i, story in enumerate(batch[:5], 1):
            ok = sum(1 for p in story.get("people", []) if p.get("soul") or p.get("destiny")) >= 2
            draft = "—"
            if ok and generator is not None:
                draft, _ = split_card_hook(await generator.write_post(
                    stories.STORY_RULES.format(text=story.get("text", "")[:2500], numbers=stories.numbers_line(story))
                    + "\n\n" + text_mode.STYLE))
                draft = await coherence_gate(generator, draft)
            note = "" if ok else "\n⚠️ Чисел меньше чем у двух участников — в Threads не пойдёт."
            body = (f"📖 История {i}/{len(batch)}\n{story.get('text', '')[:3000]}\n\nЧисла: {stories.numbers_line(story)}"
                    f"{note}\n\n✍️ Черновик поста (не опубликован):\n{draft}")
            for part in pack_blocks(body):
                await notify_admins(bot, cfg, tag + part)
    elif action == "idea":  # записать идею владельца: база (напоминания раз в 7 дней) + Telegram со всем текстом
        title = str(cmd.get("title") or "").strip()
        body = text or await repo_text(str(cmd.get("file") or ""))
        if not title:
            await notify_admins(bot, cfg, f"{tag}⚠️ Идея без названия: команда {cmd['id']} не выполнена.")
            return
        fresh = await reminders.add_idea(db, str(cmd.get("idea_id") or cmd["id"]), title, datetime.now(cfg.timezone))
        await notify_admins(bot, cfg, f"{tag}💡 Идея {'записана' if fresh else 'уже была записана'}: {title}\n\n{body}".strip())
    elif action == "idea_done":
        done = await reminders.close_idea(db, str(cmd.get("idea_id") or ""))
        await notify_admins(bot, cfg, f"{tag}💡 Идея {'снята с учёта' if done else 'не найдена'}.")
    elif action == "resend_clips" and threads is not None:  # 4 приветственных ролика заново владельцу + что с ними делать ($0)
        asyncio.create_task(resend_clips(bot, cfg, db, tag))
    elif action == "ig_carousel":  # {"set": "quarrel|ok|love", "publish": false} — превью владельцу или публикация в Instagram своего языка
        asyncio.create_task(ig_carousel(bot, cfg, db, threads, str(cmd.get("set") or ""), bool(cmd.get("publish")), tag))
    elif action == "ig_reel":  # {"clip": "angel|code"} — ролик в Instagram своего языка, подпись с хэштегами, по квитанции
        asyncio.create_task(ig_reel(bot, cfg, db, threads, str(cmd.get("clip") or ""), tag))
    elif action == "send_assets":  # файлы из assets/cover/ владельцу документами (обложки, баннеры), $0
        asyncio.create_task(send_assets(bot, cfg, [str(f) for f in cmd.get("files") or []], text, tag))
    elif action == "accounts_check" and threads is not None:
        await accounts_check(bot, cfg, threads, tag)
    elif action == "approve_spend":  # «да» владельца: {"label": "...", "usd": 1.5} и/или {"loss_budget": 5} — для контролёра прибыли
        if cmd.get("label") and float(cmd.get("usd") or 0) > 0:
            await profit.authorize(db, str(cmd["label"]), float(cmd["usd"]))
        if cmd.get("loss_budget") is not None:
            await db.kv_set("profit:loss_budget", f"{float(cmd['loss_budget']):.2f}")
        await notify_admins(bot, cfg, f"{tag}💰 Принято: " + ", ".join(
            [f"на «{cmd['label']}» разрешено ${float(cmd['usd']):.2f}"] * bool(cmd.get("label") and cmd.get("usd"))
            + [f"потолок убытка за неделю ${float(cmd['loss_budget']):.2f}"] * (cmd.get("loss_budget") is not None)))
    elif action == "reel" and threads is not None and generator is not None and cmd.get("prompt"):
        from . import reel
        async def _send(data, caption):
            from aiogram.types import BufferedInputFile
            for admin_id in cfg.admin_ids:
                await bot.send_video(admin_id, BufferedInputFile(data, "numerita_reel.mp4"), caption=caption[:1024], supports_streaming=True)
        async def _note(t):
            await notify_admins(bot, cfg, t)
        asyncio.create_task(reel.make(db, generator.api_key, threads, cmd, _send, _note))
    elif action == "reel_voice" and generator is not None and cmd.get("from") and cmd.get("text"):
        from . import reel
        async def _send2(data, caption):
            from aiogram.types import BufferedInputFile
            for admin_id in cfg.admin_ids:
                await bot.send_video(admin_id, BufferedInputFile(data, "numerita_reel_voice.mp4"), caption=caption[:1024], supports_streaming=True)
        async def _note2(t):
            await notify_admins(bot, cfg, t)
        asyncio.create_task(reel.revoice(db, generator.api_key, cmd, _send2, _note2))
    elif action == "reel_channel" and generator is not None and cmd.get("from") and cmd.get("text") and cfg.telegram_channel:
        from . import reel
        if not await channel_day(db, datetime.now(cfg.timezone)) and not cmd.get("force"):  # force тоже занимает слот дня (20.11: 1 пост в сутки)
            await notify_admins(bot, cfg, "ℹ️ В канал сегодня уже вышел пост от завода (лимит 1 в сутки), ролик перенесите на завтра или добавьте \"force\": true.")
            return
        data = await reel.fetch_video(db, generator.api_key, cmd["from"])
        if not data:
            await notify_admins(bot, cfg, f"⚠️ Ролик не опубликован в канал: нет готового видео {cmd['from']}.")
            return
        from aiogram.types import BufferedInputFile
        data = await asyncio.to_thread(reel.add_digits, data) if cmd.get("digits", True) else data
        msg = await bot.send_video(cfg.telegram_channel, BufferedInputFile(data, "numerita.mp4"), caption=cmd["text"][:1024], parse_mode="HTML", supports_streaming=True)
        await tgchannel.react(bot, cfg.telegram_channel, msg.message_id)
        ch = str(cfg.telegram_channel).lstrip("@")
        await notify_admins(bot, cfg, f"✅ Ролик в канале: t.me/{ch}/{msg.message_id}" if not ch.startswith("-") else "✅ Ролик в канале: вышел")
    elif action == "followers" and str(cmd.get("n", "")).isdigit():  # число подписчиков со скриншота владельца записываю сама (10.11.2026)
        await db.kv_set(performance.followers_prefix(threads) + "manual",
                        f"{int(cmd['n'])}|{datetime.now(cfg.timezone).date().isoformat()}")
        await notify_admins(bot, cfg, f"{tag}✅ Записано: подписчиков {int(cmd['n'])} (по вашему скриншоту).")
    elif action == "circle_preview":  # ролик «Найди числа от 1 до 31» — только владельцу на проверку, нигде не выкладываем ($0)
        async def _circle_job():
            from . import circle31
            try:
                data = await asyncio.to_thread(circle31.render_video, str(cmd.get("seed") or cmd["id"]))
                for admin_id in cfg.admin_ids:
                    await bot.send_video(admin_id, BufferedInputFile(data, "circle31.mp4"), width=circle31.W,
                                         height=circle31.H, supports_streaming=True,
                                         caption="🔢 Круг «Найди числа от 1 до 31» — превью, нигде не выложено")
            except Exception as e:
                log.exception("Круг 1–31 не собрался")
                await notify_admins(bot, cfg, f"{tag}⚠️ Круг 1–31 не собрался: {type(e).__name__}: {e}")
        asyncio.create_task(_circle_job())  # сборка минуты три — цикл бота не держим
    elif action == "raw_clips" and threads is not None:  # оплаченные исходники Kling/Grok без надписей — $0
        import httpx
        from . import welcome
        lines = []
        rows = await db._rows("SELECT key, value FROM kv WHERE key LIKE 'welcome:job:%'")
        async with httpx.AsyncClient(timeout=180) as http:
            for row in rows:
                jid = row["value"]
                if not jid or jid == "failed":
                    continue
                r = await http.get(f"{welcome.API}/videos/{jid}/content", follow_redirects=True,
                                   headers={"Authorization": f"Bearer {cfg.openrouter_api_key}"})
                if r.status_code != 200 or len(r.content) < 50_000:
                    lines.append(f"{row['key'][12:]}: недоступен ({r.status_code})")
                    continue
                url = await threads.upload_image(r.content, f"raw_{row['key'][12:]}.mp4", "video/mp4")
                lines.append(f"{row['key'][12:]}: {url}")
        await db.kv_set("welcome:raw_urls", json.dumps(lines, ensure_ascii=False))
        await notify_admins(bot, cfg, "🎞 Исходники роликов без надписей (уже оплачены, $0):\n" + "\n".join(lines or ["нет"]))
    elif action in ("notify_live", "notify_digest"):  # тихий режим владельца (20.11.2026): сводка раз в день или всё сразу
        await db.kv_set(digest.KV_MODE, "live" if action == "notify_live" else "digest")
    elif action in ("posts_on", "posts_off"):  # пауза всех постов в Threads своего языка (18.11.2026: упал бот — посты тормозим); ответы идут
        await db.kv_set("posts:paused", "1" if action == "posts_off" else "0")
        if threads is not None:
            threads.paused = action == "posts_off"
        await notify_admins(bot, cfg, f"{tag}{'▶️ Посты в Threads снова выходят.' if action == 'posts_on' else '⏸ Посты в Threads на паузе. Включить: posts_on.'}")
    elif action in ("replies_on", "replies_off"):  # пауза автоответов на комментарии (18.11.2026: бот лежит — ответы тормозим); reply_to владельца идёт
        await db.kv_set("replies:paused", "1" if action == "replies_off" else "0")
        await notify_admins(bot, cfg, f"{tag}{'▶️ Ответы на комментарии снова идут.' if action == 'replies_on' else '⏸ Ответы на комментарии на паузе. Включить: replies_on.'}")
    elif action in ("reels_on", "reels_off"):
        await db.kv_set("reels:on", "1" if action == "reels_on" else "0")
        await notify_admins(bot, cfg, f"{tag}🎬 Публикация рилсов {'включена' if action == 'reels_on' else 'выключена'}.")
    elif action == "unpublish" and threads is not None and cmd.get("fragment"):
        for line in await unpublish_matching(db, threads, [cmd["fragment"]]) or ["⚠️ Пост не найден"]:
            await notify_admins(bot, cfg, tag + line)


async def similar_recent(db: Storage, text: str, days: int = 3, threshold: float = 0.8) -> str | None:
    """Команда пульта не должна выпускать почти копию недавнего поста (10.11.2026: две «вечеринки» подряд, почти спам). Возвращает текст похожего поста."""
    import difflib
    norm = lambda t: re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", t.lower())).strip()
    mine = norm(text)
    for post in await db.recent_published(datetime.now(timezone.utc) - timedelta(days=days)):
        if difflib.SequenceMatcher(None, mine, norm(post.text or "")).ratio() >= threshold:
            return post.text
    return None


async def post_receipt(bot: Bot, cfg: Config, db: Storage, threads: ThreadsClient, since: datetime) -> None:
    """Одна строка владельцу: пост вышел (ссылка Threads) или что ответил Threads."""
    try:
        posts = await db.recent_published(since - timedelta(minutes=2))
        if not posts:
            return
        post = posts[0]
        status, link, error = "unknown", None, None
        for _ in range(10):
            await asyncio.sleep(30)
            status, link, error = await threads.post_status(post.threads_id)
            if status in ("published", "failed", "partial"):
                break
        tag = "[EN] " if lang.is_en() else ""
        await notify_admins(bot, cfg, f"{tag}✅ {datetime.now(cfg.timezone):%H:%M} пост: {link}" if status == "published"
                            else f"{tag}⚠️ Пост #{post.id}: Threads ответил «{status}» {error or ''}")
    except Exception:
        log.exception("Квитанция поста не получена")


async def import_script(db: Storage, script: list[ScriptedPost]) -> int:
    """Ставит готовые тексты в очередь (каждый — один раз). Когда их выпускать, бот решает сам."""
    await db.requeue_scheduled_scripts()
    await db.drop_credited_posts()
    added = 0
    for item in script:
        if len(item.text) > MAX_LENGTH:
            log.warning("Готовый пост %s длиннее %s символов, пропущен", item.key, MAX_LENGTH)
            continue
        if await db.claim_slot(item.key):
            post_id = await db.add_draft("Готовый пост из плана", item.text, "script")
            await db.queue_post(post_id)
            added += 1
    return added


VIDEO_RETRY = timedelta(hours=1)
_video_busy = False


async def numerita_references(db: Storage, threads: ThreadsClient) -> list[str]:
    """Картинки Нумериты для образца: присланная владельцем или из assets/numerita (загружаем в Zernio один раз)."""
    sent = await db.kv_get("numerita_reference")
    if sent:
        return [sent]
    stored = json.loads(await db.kv_get("numerita_assets") or "[]")
    if not stored:
        for path in sorted(vid.REFERENCES.glob("*.jpg")):
            stored.append(await threads.upload_image(path.read_bytes(), f"numerita_ref_{path.name}"))
        await db.kv_set("numerita_assets", json.dumps(stored))
    return stored


async def video_tick(
    bot: Bot, cfg: Config, db: Storage, threads: ThreadsClient, generator: Generator, rng: random.Random,
) -> None:
    """Видео с Нумеритой: сначала три главных ролика, потом новые — не больше VIDEO_PER_DAY в сутки."""
    global _video_busy
    now = datetime.now(cfg.timezone)
    if post_break_end(now):
        return
    retry = await db.kv_get("video_retry_at")
    if _video_busy or (retry and now < datetime.fromisoformat(retry)):
        return
    done = json.loads(await db.kv_get("video_done") or "[]")
    count_key = f"videos {now.date().isoformat()}"
    made_today = int(await db.kv_get(count_key) or 0)
    # Два ролика — сразу, главный (hero) — к утру.
    pending = sorted((s for s in vid.SCENES if s.key not in done), key=lambda s: s.key == "hero")
    if not pending and made_today >= cfg.video_per_day:
        return
    _video_busy = True
    asyncio.create_task(_make_video(bot, cfg, db, threads, generator, rng, pending, done, count_key, made_today))


async def _make_video(
    bot: Bot, cfg: Config, db: Storage, threads: ThreadsClient, generator: Generator, rng: random.Random,
    pending: list, done: list, count_key: str, made_today: int,
) -> None:
    global _video_busy
    fal = vid.FalClient(cfg.fal_key)
    try:
        if pending:
            scene, resolution = pending[0], "1080p"  # первые ролики — в лучшем качестве
        else:
            previous = json.loads(await db.kv_get("video_speeches") or "[]")
            scene, resolution = await vid.invent_scene(generator, previous, rng), cfg.video_resolution
        image_url = await db.kv_get("numerita_portrait")
        if not image_url:
            raw = await vid.download(await vid.portrait(fal, await numerita_references(db, threads)))
            jpeg = vid.to_jpeg(raw)
            image_url = await threads.upload_image(jpeg, "numerita_portrait.jpg")
            await db.kv_set("numerita_portrait", image_url)
            for admin_id in cfg.admin_ids:  # портрет пригодится и для аватарок, и для сторис
                try:
                    await bot.send_document(admin_id, BufferedInputFile(jpeg, "numerita_portrait.jpg"),
                                            caption="✨ Новый портрет Нумериты — с него сниму видео.")
                except TelegramAPIError:
                    log.exception("Не удалось отправить портрет админу %s", admin_id)
        data = await vid.download(await vid.shoot(fal, image_url, scene, resolution))
        video_url = await threads.upload_image(data, f"numerita_{scene.key}.mp4", "video/mp4")

        now = datetime.now(cfg.timezone)
        when = vid.morning_after(now) if scene.key == "hero" else now
        tag = f"v{scene.key}_{now:%d%m}"
        first_comment = FIRST_COMMENTS[0].format(link=BOT_LINK + tag)
        card = json.dumps({"video": video_url, "scene": scene.key, "speech": scene.speech}, ensure_ascii=False)
        # Meta требует помечать реалистичное видео и голос, сделанные ИИ; через API метку не поставить — пишем в тексте.
        caption = scene.caption + "\n\n🤖 Видео создано с помощью ИИ"
        post_id = await db.add_draft(f"Видео: {scene.key}", caption, "video", first_comment, card)
        await db.schedule(post_id, when)

        done.append(scene.key)
        await db.kv_set("video_done", json.dumps(done))
        await db.kv_set(count_key, str(made_today + 1))
        speeches = json.loads(await db.kv_get("video_speeches") or "[]") + [scene.speech]
        await db.kv_set("video_speeches", json.dumps(speeches[-10:], ensure_ascii=False))
        caption = (
            f"🎬 Новое видео с Нумеритой. В Threads выйдет {when:%d.%m в %H:%M}.\n"
            f"Для сторис, канала и Инстаграма — сохраняй отсюда.\n\nОна говорит: «{scene.speech}»\n\n"
            f"Стоило ≈ ${vid.cost(resolution):.1f} ({resolution}, 15 сек)."
        )
        for admin_id in cfg.admin_ids:
            try:
                await bot.send_video(admin_id, BufferedInputFile(data, f"numerita_{scene.key}.mp4"),
                                     caption=caption[:1024], supports_streaming=True)
            except TelegramAPIError:
                log.exception("Не удалось отправить видео админу %s", admin_id)
    except (vid.VideoError, ThreadsError, GenerationError) as e:
        log.warning("Видео не сделано: %s", e)
        await db.kv_set("video_retry_at", (datetime.now(cfg.timezone) + VIDEO_RETRY).isoformat())
        if await db.kv_get("video_last_error") != str(e)[:300]:  # об одной и той же ошибке пишем один раз
            await db.kv_set("video_last_error", str(e)[:300])
            await notify_admins(bot, cfg, f"⚠️ Видео не получилось, попробую через час.\n{e}")
    except Exception:
        log.exception("Видео: непредвиденная ошибка")
        await db.kv_set("video_retry_at", (datetime.now(cfg.timezone) + VIDEO_RETRY).isoformat())
    finally:
        _video_busy = False


ADDON_HELP = (
    "\n\nКак починить (2 минуты):\n1. Зайди на zernio.com → Billing (Оплата).\n"
    "2. Включи дополнение Inbox.\n3. Всё — бот сам ответит всем, кто уже написал."
)


# Неудачные посты, которые владелец попросил снять (24.10.2026: «позорит красоту системы выкладки»).
UNPUBLISH = ["Колесо крутится, пока ты раздумываешь",
             "Признаюсь: последние дни я отвечала вам как автоответчик ЖЭКа",  # 28.10: извинение не нужно
             "Протокол проверки бизнес-идеи",  # 28.10: «тематика мимо» — без нумерологии
             "Две окружности встречаются — и в пересечении рождается третья энергия",  # 29.10: «дешёвое видео»
             "Тогда зачем протокол на 14 страниц",
             # 30.10: приветственные ролики вышли приплюснутыми — снять, пока не исправлены («никуда не выкладывай»)
             "Кто охраняет твою судьбу?\n\nЯ — Нумерита", "Твой день рождения — не случайность. Это код."]  # 29.10: «Нумерологическая сценка» — 0 реакций за 7 ч
UNPUBLISH_EN = ["number · issue 2", "Who guards your fate?\n\nI'm Numerita", "Your birthday isn't random. It's a code.",
                "This matrix is a spiral: start at the centre"]  # 30.10 18:00: вышел картинкой — «только видео»  # 30.10: Zernio ответил «снят» в 12:23, а пост висел в 12:53 — снимаем снова  # 30.10: первый «Guess the number» вышел ночью — снять и повторить днём (см. post_next)


async def unpublish_matching(db: Storage, threads: ThreadsClient, fragments: list[str]) -> list[str]:
    """Снимает из Threads посты недели с этими кусками текста. Номер поста ищет и в базе, и в самом Zernio
    (в базе бывает заглушка «published»); после снятия сверяет статус. Возвращает строки для владельца."""
    report = []
    since = datetime.now(timezone.utc) - timedelta(days=7)
    for fragment in fragments:
        if await db.kv_get(f"unpub:{fragment[:40]}") == "done":
            continue
        local = await db.find_published(fragment, since)
        remote_ids = {p.threads_id for p in local if p.threads_id and p.threads_id != "published"}
        try:
            remote_ids |= {p.get("_id") for p in await threads.find_posts(fragment, since) if p.get("_id")}
        except ThreadsError as e:
            log.warning("Поиск поста «%s» в Zernio не удался: %s", fragment, e)
        left = set(remote_ids)  # снят — только когда сняты ВСЕ копии (30.10: «снят», а пост висел)
        for remote in remote_ids:
            try:
                status, _, _ = await threads.post_status(remote)
                if status in ("published", "publishing", "partial") or fragment in UNPUBLISH_EN:
                    try:
                        await threads.unpublish(remote)
                    except ThreadsError as e:  # уже снятый Zernio может отказать — смотрим итоговый статус
                        log.info("Повторное снятие %s: %s", remote, e)
                    status, _, _ = await threads.post_status(remote)
                if status not in ("published", "publishing", "partial"):
                    left.discard(remote)
            except ThreadsError as e:
                log.warning("Не удалось снять пост %s: %s", remote, e)
        removed = bool(remote_ids) and not left
        if removed or (remote_ids and not local):
            for post in local:
                await db.delete(post.id)
        if removed:
            await db.kv_set(f"unpub:{fragment[:40]}", "done")
            report.append(f"🗑 Снят из Threads: «{fragment}»")
        elif local or remote_ids:
            report.append(f"⚠️ Не получилось снять «{fragment}» — попробую снова через 10 минут.")
        elif fragment == UNPUBLISH_EN[0]:
            report.append(f"⚠️ Не нашла пост «{fragment}» ни в базе, ни в Zernio — ищу снова через 10 минут.")
    return report


async def report_autoreply_error(bot: Bot, cfg: Config, db: Storage) -> None:
    """Если автоответы сломались — сообщаем владельцу один раз на каждую новую причину."""
    paused = await db.kv_get("reply_links_paused_until") or ""
    if paused and paused != (await db.kv_get("reply_links_pause_sent") or ""):
        await db.kv_set("reply_links_pause_sent", paused)
        await notify_admins(bot, cfg, "⛔ Сервис публикации не принял ответ со ссылкой. На всякий случай выключил ссылки "
                                      f"в ответах до {datetime.fromisoformat(paused):%d.%m}. Ответы без ссылок идут как обычно.")
    error = await db.kv_get("autoreply_error") or ""
    stage, _, reason = error.partition(": ")
    stage = stage.split(" ")[-1] if reason else ""
    fingerprint = 'zernio-http-429' if 'Zernio HTTP 429' in reason else reason
    previous = await db.kv_get("autoreply_error_sent") or ""
    if fingerprint == previous:
        return
    # 16.11.2026 (покой владельца): короткая заминка нейросети или сети — не повод писать ему каждые полчаса (за ночь 16.11
    # пришло 12 таких сообщений). Пишем, только если та же причина держится 30 минут; лимиты и отказы площадки — сразу.
    low = reason.lower()
    if reason and not any(x in low for x in ("zernio http 429", "zernio http 403", "80016")):
        mark = await db.kv_get("autoreply_error_first") or ""
        fp0, _, since = mark.partition("|")
        now_ = datetime.now(timezone.utc)
        if fp0 != fingerprint or not since:
            await db.kv_set("autoreply_error_first", f"{fingerprint}|{now_.isoformat()}")
            asyncio.create_task(_mirror_log("(тихо) автоответы, заминка: " + reason[:200]))
            return
        if now_ - datetime.fromisoformat(since) < timedelta(minutes=30):
            return
    elif not reason and await db.kv_get("autoreply_error_first"):
        await db.kv_set("autoreply_error_first", "")
    success = await db.kv_get('autoreply:last_success') or ''
    if not reason:
        if not success or success == (await db.kv_get('autoreply:success_at_warning') or ''):
            return
    else:
        await db.kv_set('autoreply:success_at_warning', success)
    await db.kv_set("autoreply_error_sent", fingerprint)
    if reason:
        await notify_admins(bot, cfg, explain_autoreply_error(stage, reason))
    else:
        await notify_admins(bot, cfg, "✅ Подтверждена успешная отправка нового ответа в Threads.")


def explain_autoreply_error(stage: str, reason: str) -> str:
    """Ошибка автоответов — простыми словами: что случилось, что бот делает сам, нужно ли что-то от владельца."""
    low = reason.lower()
    if stage == "бюджет":
        return (f"💰 Автоответы: {reason}.\nТак работает закон «всегда в плюсе»: дневной потолок расходов на ответы — "
                "переменная REPLY_BUDGET_USD. Посты выходят как обычно.")
    if "inbox add-on" in low:
        what, todo = "в тарифе Zernio нет доступа к комментариям.", ADDON_HELP.strip()
    elif "401" in low or "unauthorized" in low or "api key" in low or "ключ" in low and stage != "нейросеть":
        what, todo = "Zernio не принимает ключ доступа.", "Нужно от тебя: проверь ZERNIO_API_KEY в Railway (Variables)."
    elif stage == "нейросеть":
        what = "нейросеть, которая пишет ответы (OpenRouter), не ответила."
        todo = ("Если повторится — проверь баланс OpenRouter. Бот сам попробует снова через 5 минут."
                if "402" in low or "баланс" in low or "credit" in low else "Бот сам попробует снова через 5 минут.")
    elif 'zernio http 403' in low and '80016' in low:
        what = 'Zernio вернул HTTP 403 с кодом платформы 80016. Точная причина отказа не установлена; это не подтверждение бана.'
        todo = 'Автоответы приостановлены минимум на 30 минут; при повторах пауза растёт до 6 часов. Повторные попытки не идут каждые 5 минут.'
    elif 'zernio http 429' in low:
        what = 'API Zernio вернул HTTP 429 — ограничение запросов. Источник внутри цепочки Zernio/Threads не установлен.'
        todo = 'Пауза автоответов сохранена; бот учтёт Retry-After и повторит позже.'
    else:
        part = {"комментарии": "получить комментарии", "ответ": "отправить ответ",
                "комментариями": "получить список постов"}.get(stage, "ответить")
        what = f"не получилось {part}. Техническая причина: {reason[:200]}"
        todo = "Бот сам повторит через 5 минут. Если сообщение будет повторяться — перешли его мне."
    return ("⚠️ Автоответы в Threads: заминка.\n\n"
            f"Что случилось: {what}\n{todo}\n\nСтатус публикации постов проверяется отдельно.")


async def run_scheduler(
    bot: Bot,
    cfg: Config,
    db: Storage,
    threads: ThreadsClient | None,
    generator: Generator,
    plan: ContentPlan,
) -> None:
    """Раз в 30 секунд: посты по кнопкам «через час», автопостинг; раз в 5 минут — ответы на комментарии."""
    try:
        if not lang.is_en():  # разовый русский отчёт — только русскому заводу
            await zero_research.send_admin_report(bot, cfg, db)
    except Exception:
        log.exception("Owner zero research report was not confirmed; no blind resend")
    rng = random.Random()
    next_replies = datetime.now()
    EN = lang.is_en()
    if EN:  # английский экземпляр: разовые русские задания помечаем выполненными заранее
        for slot in EN_PRECLAIM:
            await db.claim_slot(slot)
        if await db.claim_slot("en hits v1"):  # лучшие русские посты — первыми, на английском
            try:
                added = await seed_en_hits(db, generator)
                await notify_admins(bot, cfg, f"🔥 Лучшие посты русского аккаунта переписаны на английский: {added} "
                                              "встали в очередь первыми, следом — серия Guess the Number.")
            except Exception:
                log.exception("Перенос лучших постов на английский не удался")
    if await db.claim_slot("owner note margarita"):  # владелец попросил прислать в Telegram (25.10.2026)
        await notify_admins(bot, cfg, "👤 Маргарита — @Ruma7775\n\nТвоя личная клиентка продюсера (стримерша, мама двоих "
                                      "детей). В боте Нумериты за 7 дней на неё ушло $2,3 нейросети, оплат 0 ⭐ — "
                                      "40% всех расходов бота. Реши: ведём без ограничений или ставим потолок.")
    async def send_brand_video(path, caption):  # ролик «Нумерита шутит» фирменным голосом — владельцу (28.10.2026)
        from aiogram.types import FSInputFile
        for admin_id in cfg.admin_ids:
            sent = await bot.send_video(admin_id, FSInputFile(path), caption=caption, width=1080, height=1080,
                                        supports_streaming=True, request_timeout=180)
            await db.kv_set("brandvideo:file_id", sent.video.file_id)  # чтобы потом выложить без пересылки
    brand_task = None if EN else asyncio.create_task(brandvideo.run_once(db, generator.api_key, send_brand_video))
    async def send_sketch(data, caption):  # проба рисованных картинок — владельцу (28.10.2026)
        for admin_id in cfg.admin_ids:
            await bot.send_photo(admin_id, BufferedInputFile(data, "numerita_sketch.jpg"), caption=caption[:1024])
    sketch_task = None if EN else asyncio.create_task(sketch.run_trial(db, generator, send_sketch))
    async def send_pairstar(data, caption):  # «Звезда пары» с кадром нейросети — владельцу на одобрение (29.10.2026)
        for admin_id in cfg.admin_ids:
            await bot.send_video(admin_id, BufferedInputFile(data, "numerita_pair_star.mp4"), caption=caption[:1024],
                                 supports_streaming=True)
    from . import pairstar_ai
    pairstar_task = None if EN else asyncio.create_task(pairstar_ai.run_once(db, generator.api_key, send_pairstar))
    react_task = asyncio.create_task(tgchannel.run_backfill(db, bot, cfg.telegram_channel))  # реакции на все посты канала
    if await db.claim_slot("owner names kindness 2026-10-28"):  # владелец попросил 1000 названий в Telegram
        await send_long(bot, cfg, (Path(__file__).parent.parent / "docs/drafts/kindness-names-2026-10-28.md").read_text())
    if await db.claim_slot("toc summary"):  # владелец попросил выжимку теории ограничений
        await notify_admins(bot, cfg, constraint.SUMMARY)
    if await db.claim_slot("cost report 2026-10-24"):  # владелец спросил, куда ушли деньги, — отчёт сразу
        try:
            await notify_admins(bot, cfg, await costs.report(db, generator, cfg.timezone))
        except Exception:
            log.exception("Отчёт о расходах не собран")
    if threads is not None:
        try:
            for line in await unpublish_matching(db, threads, UNPUBLISH + (UNPUBLISH_EN if lang.is_en() else [])):
                await notify_admins(bot, cfg, line)
        except Exception:
            log.exception("Снятие неудачных постов не удалось")
    _DIGEST_DB["db"] = db
    first_pass = True
    while True:
        try:  # метрика «из комментариев в бота» раз в день перед сводкой (слово владельца 20.11.2026: растим её)
            local_now = datetime.now(cfg.timezone)
            if local_now.time() >= C2B_AT and await db.claim_slot(f"c2b {local_now.date().isoformat()}"):
                m = await c2b.measure(db, local_now, await funnel.fetch(c2b.DAYS))
                await c2b.record(db, local_now, m)
                await notify_admins(bot, cfg, c2b.line(m, await c2b.past(db, local_now)))
        except Exception:
            log.exception("Метрика «из комментариев в бота» не посчитана")
        try:  # недельный отчёт владельцу по воскресеньям (20.11.2026: «мониторить, не вчитываться») — цифры, топ, выводы
            local_now = datetime.now(cfg.timezone)
            if local_now.weekday() == digest.WEEKLY_DAY and local_now.time() >= digest.DIGEST_AT \
                    and await db.claim_slot(f"weekly report {local_now.date().isoformat()}"):
                from . import perfreport
                body = await perfreport.report(db, local_now, 7, funnel.own_language(await funnel.fetch_raw(7)))
                m = await c2b.measure(db, local_now, await funnel.fetch(c2b.DAYS))
                await notify_admins(bot, cfg, c2b.line(m, await c2b.past(db, local_now)) + "\n\n" + body, urgent=True)
        except Exception:
            log.exception("Недельный отчёт не собран")
        try:  # сводка владельцу раз в день вместо потока сообщений (слово владельца 20.11.2026)
            if (summary := await digest.due(db, datetime.now(cfg.timezone))):
                await notify_admins(bot, cfg, summary, urgent=True)
        except Exception:
            log.exception("Сводка владельцу не отправлена")
        if threads is not None:
            try:  # пауза постов (posts_off) переживает перезапуск: флаг в базе
                threads.paused = await db.kv_get("posts:paused") == "1"
            except Exception:
                log.exception("Флаг паузы постов не прочитан")
        try:
            if threads is not None and threads.paused:
                raise _PostsPaused
            priority_pending = False if text_mode.enabled() else await approved_post.tick(
                db, threads, datetime.now(timezone.utc), lambda text: notify_admins(bot, cfg, text))
            if not priority_pending:
                for post in await db.due():
                    if text_mode.enabled():
                        post = await sharpen_script(db,generator,post)
                    post = await publish(post, db, threads, bot, cfg.telegram_channel, cfg.cards)
                    if post.status == "failed":
                        await notify_admins(bot, cfg, "⚠️ Пост не опубликован\n\n" + post_card(post, cfg), post)
            if plan.enabled and threads is not None and not priority_pending:
                await autopost_tick(bot, cfg, db, threads, generator, plan, rng)
            if cfg.video and not text_mode.enabled() and cfg.fal_key and threads is not None and not priority_pending:
                await video_tick(bot, cfg, db, threads, generator, rng)
        except _PostsPaused:
            pass  # посты на паузе: очередь и автопосты ждут, остальное (ответы, пульт) идёт ниже
        except Exception:
            log.exception("Scheduler iteration failed")
        now = datetime.now(cfg.timezone)
        if lang.is_en():
            try:  # слова владельца с английского: пост, кнопки (передаёт русский процесс)
                await en_owner_tick(bot, cfg, db, threads, generator)
            except Exception:
                log.exception("Очередь владельца в английском заводе не сработала")
        if threads is not None:
            try:
                await performance.collect(db, threads, now)
                await zero_cleanup.tick(db, threads, now)
                await retire_banned(db, threads, bot, cfg, now)
                await rework.scan_hits(db, now)
            except Exception:
                log.exception("Post performance collection failed")
            try:
                await tgchannel.announce_once(db, bot, cfg.telegram_channel)
                await tgchannel.remove_posts(db, bot, cfg.telegram_channel, [68])  # подпись без картинки, 28.10
                await tgchannel.publish_sent_jokes(db, bot, cfg.telegram_channel, cfg.admin_ids)
                await tgchannel.fix_grid_post(db, bot, cfg.telegram_channel, 64)  # матрица без картинки, 28.10
                await tgchannel.restyle(db, bot, cfg.telegram_channel, 92)  # «убого выглядит», 29.10 — в новом виде
                await tgchannel.drop(db, bot, cfg.telegram_channel, 92)  # «скучный, не цепляет — удали», 29.10
                await tgchannel.drop_matching(db, bot, cfg.telegram_channel, "Суд идёт")  # «отталкивает каждого», 29.10
                problem = await tgchannel.tick(db, bot, cfg.telegram_channel, cfg.timezone)
                if problem and await db.claim_slot(f"tgch error {now.date().isoformat()}"):
                    await notify_admins(bot, cfg, "⚠️ " + problem)
            except Exception:
                log.exception("Telegram channel tick failed")
            if now.minute % 10 == 0 and await db.claim_slot(f"unpub retry {now:%Y-%m-%d %H:%M}"):
                try:
                    for line in await unpublish_matching(db, threads, UNPUBLISH + (UNPUBLISH_EN if lang.is_en() else [])):
                        if "Снят" in line or await db.claim_slot(f"unpub warn {line[:60]} {now:%Y-%m-%d %H}"):
                            await notify_admins(bot, cfg, line)  # неудачу — раз в час, чтобы не молчать
                except Exception:
                    log.exception("Повторное снятие постов не удалось")
            try:  # квитанции Threads — раз в 5 минут, чтобы не тратить запросы API
                if await db.claim_slot(f"grid receipts {now:%Y-%m-%d %H}:{now.minute // 5}"):
                    await confirm_grid_videos(db, threads, bot, cfg)
                    await confirm_heart(db, threads, bot, cfg)
            except Exception:
                log.exception("Проверка поста с сердцем не удалась")
            if now >= datetime(2026, 10, 29, 14, 0, tzinfo=now.tzinfo) and await db.claim_slot("venus rose 2026-10-29"):
                try:
                    await venus_post(db, threads, bot, cfg)
                except Exception:
                    log.exception("Роза Венеры не вышла")
            try:  # сюрприз-подарок раз в 2 дня (только русский аккаунт) (без объявленного розыгрыша — его Threads не рекомендует)
                from . import giveaway
                if await db.claim_slot(f"gift surprise {now:%Y-%m-%d %H}"):
                    report = await giveaway.surprise(db, threads, now)
                    if report:
                        await notify_admins(bot, cfg, report)
            except Exception:
                log.exception("Сюрприз-подарок не сработал")
            try:  # истории подписчиц: включаются, когда бот Нумериты принимает их (/stories.json отвечает 200)
                from . import stories
                if not EN and 12 <= now.hour < 21 and await db.claim_slot(f"stories {now:%Y-%m-%d %H}"):
                    batch = await stories.fetch()
                    if batch is not None:
                        await run_stories(db, threads, generator, bot, cfg, now, batch)
            except Exception:
                log.exception("Истории подписчиц не сработали")
            if await db.claim_slot("note8 2026-10-29"):  # слово владельца: «прямо сейчас в Threads»
                await db.claim_slot(f"note {now:%Y-%m-%d}")  # сегодняшняя записка — эта
                try:
                    await note8_now(db, threads, bot, cfg)
                except Exception:
                    log.exception("Объяснительная от восьмёрки не вышла")
            note_hour = 13 + int(hashlib.md5(f"{now:%Y-%m-%d}".encode()).hexdigest(), 16) % 7
            if NOTES_ENABLED and not EN and now.hour == note_hour and await db.claim_slot(f"note {now:%Y-%m-%d}"):
                try:  # рукописная записка от лица числа — раз в день (формат «Жалоба от отца ученика»)
                    await note_post(db, threads, generator, bot, cfg, now)
                except Exception:
                    log.exception("Записка от числа не вышла")
            if not EN and threads is not None and await db.claim_slot("en connect link 2026-10-30"):
                try:  # ссылка для подключения английского Threads — владельцу сразу, чтобы не искать в меню Zernio
                    await notify_admins(bot, cfg, await en_connect_text(threads))
                except Exception:
                    log.exception("Ссылка подключения английского Threads не отправлена")
            if threads is not None:
                try:  # говорящие рилсы из ленты основного бота (включаются командой пульта reels_on)
                    from . import reels
                    await reels.tick(db, threads, lambda t: notify_admins(bot, cfg, t))
                except Exception:
                    log.exception("Рилсы")
            try:  # пульт владельца: команды из ops/commands.json (без перезапуска)
                from . import ops
                await ops.tick(db, "en" if EN else "ru", lambda c: run_op(c, db, threads, bot, cfg, generator),
                               lambda c: op_ready(c, db, cfg))
            except Exception:
                log.exception("Пульт")
            if (not EN and threads is not None and now >= datetime(2026, 10, 30, 20, 0, tzinfo=now.tzinfo)
                    and await db.claim_slot("friday five 2026-10-30")):  # слово владельца: пятничная раздача пятерым
                async def _friday():
                    try:
                        from . import giveaway
                        await notify_admins(bot, cfg, await giveaway.friday_five(db, threads, datetime.now(cfg.timezone),
                                                                                 asyncio.sleep))
                    except Exception as e:
                        log.exception("Пятничные подарки")
                        await notify_admins(bot, cfg, f"⚠️ Пятничные подарки: {e}")
                asyncio.create_task(_friday())
            if await db.claim_slot("post now 2026-10-30 19:30"):  # владелец: «19:25, а постов не вижу» — пост сразу
                await db.kv_set("next_post_at", datetime.now(cfg.timezone).isoformat())
            if now.hour in autopost.PRIME_HOURS and threads is not None:  # самопроверка: посты не стоят
                last = await db.last_published_at()
                capped = await generator.spend_guard() >= costs.HARD_USD if getattr(generator, "spend_guard", None) else False
                if not capped and (last is None or now - last > timedelta(minutes=100)) and await db.claim_slot(f"stall {now:%Y-%m-%d %H}"):
                    nxt = await db.kv_get("next_post_at") or "?"
                    await notify_admins(bot, cfg, f"{'[EN] ' if EN else ''}⚠️ Посты стоят: последний "
                                                  f"{last.astimezone(cfg.timezone):%H:%M}, следующий по плану {nxt[11:16]}"
                                        if last else "⚠️ Посты стоят: опубликованных нет")
            if funnel.KEY and await db.claim_slot("funnel fixed report 2026-10-30"):  # счёт меток починен — настоящие цифры
                with contextlib.suppress(Exception):
                    await notify_admins(bot, cfg, "🔧 Нашла, почему обход видел «0 переходов»: метки считались не в том виде. "
                                                  "Починила. Настоящие цифры за 7 дней:\n"
                                                  + "\n".join(funnel.lines(await funnel.fetch(7))))
            if await db.claim_slot("grid force heart dna 2026-10-30"):
                await db.kv_set("grid:force", json.dumps(["heart", "dna"]))
            if await db.claim_slot("gridvideo unbroken 2026-10-30"):  # «только видео»: прежний запрет видео снят
                await db.kv_set("gridvideo:broken", "")
                await db.kv_set("gridvideo:fails", "0")
            if not EN and await db.claim_slot("angel3 owner ok 2026-10-30"):  # «да, Angel OK» — владелец в чате с Claude
                from . import welcome
                await db.kv_set("angel3:approved", "yes")
                await db.kv_set("welcome:build", "")
                await db.kv_set(f"welcome:tries:{welcome.BUILD}", "0")
            if threads is not None and now.minute % 10 == 0 and await db.claim_slot(f"welcome tick {now:%Y-%m-%d %H:%M}"):
                try:  # приветственные ролики (слово владельца 30.10.2026, потолок $1,50)
                    from . import welcome
                    tries = int(await db.kv_get(f"welcome:tries:{welcome.BUILD}") or 0)  # 3: пересборка — голос не налезает
                    if (not EN and generator.api_key and not welcome.BUSY and tries < 3
                            and await db.kv_get("welcome:build") != welcome.BUILD):
                        await db.kv_set(f"welcome:tries:{welcome.BUILD}", str(tries + 1))  # оплаченное берётся по номерам заданий
                        async def _send(data, name):
                            for admin_id in cfg.admin_ids:
                                # размеры кадра явно — иначе Telegram показывает вертикальный ролик приплюснутым (30.10)
                                await bot.send_video(admin_id, BufferedInputFile(data, f"numerita_{name}.mp4"),
                                                     caption=f"🎬 {name}", width=welcome.W, height=welcome.H,
                                                     supports_streaming=True)
                        welcome.TASK = asyncio.create_task(welcome.run_build(db, generator.api_key, threads, _send,
                                                              lambda t: notify_admins(bot, cfg, t)))
                    if not EN and not welcome.BUSY:  # новая Нумерита — картинка владельцу на «да» (однократно)
                        async def _photo(data, caption):
                            for admin_id in cfg.admin_ids:
                                await bot.send_photo(admin_id, BufferedInputFile(data, "numerita_angel3.jpg"),
                                                     caption=caption[:1024])
                        try:
                            await welcome.angel_portrait(db, generator.api_key, threads, _photo)
                        except Exception as e:
                            await notify_admins(bot, cfg, f"⚠️ Новая Нумерита: {e}")
                    if not EN or 16 <= now.hour < 23:  # английский — когда в США и Британии день
                        await welcome.publish_due(db, threads, now, "en" if EN else "ru",
                                                  lambda k, u: welcome_publish(db, threads, k, u),
                                                  lambda t: notify_admins(bot, cfg, t))
                except Exception:
                    log.exception("Приветственные ролики")
            if (threads is not None and not EN and datetime(2026, 10, 30, 20, 30, tzinfo=now.tzinfo) <= now
                    < datetime(2026, 10, 31, 12, 0, tzinfo=now.tzinfo) and await db.claim_slot("cities series 2026-10-30")):
                try:  # однократно, без повторов вслепую: сбой — сообщение владельцу
                    await notify_admins(bot, cfg, await cities_series(db, threads))
                except Exception as e:
                    log.exception("Серия «Город силы» не вышла")
                    await notify_admins(bot, cfg, f"⚠️ Серия «Город силы» не вышла: {e}")
            # 30.10, слово владельца: новую английскую версию — сразу, не ждать 19:19 (русская — по плану в 19:19).
            if (threads is not None and now >= datetime(2026, 10, 30, *((12, 40) if EN else (19, 19)), tzinfo=now.tzinfo)
                    and now < datetime(2026, 10, 31, 12, 0, tzinfo=now.tzinfo) and not await db.kv_get("cinema:done")
                    and await db.claim_slot(f"cinema try {now:%Y-%m-%d %H:%M}"[:-1])):  # раз в 10 мин, пока файла нет
                try:
                    if await cinema_stories(db, threads, bot, cfg, now):
                        await db.kv_set("cinema:done", "1")
                except Exception:
                    await db.kv_set("cinema:done", "error")  # публикация могла пройти — вслепую не повторяем
                    log.exception("Кино «Истории подписчиц» не вышло")
                    await notify_admins(bot, cfg, "⚠️ Кино «Истории подписчиц» не вышло — проверю вручную.")
            if not EN and await db.claim_slot("gas video 2026-10-30"):  # слово владельца: «добавь везде»
                try:
                    await notify_admins(bot, cfg, await gas_post(db, threads, bot, cfg))
                except Exception as e:
                    log.exception("Ролик «газ» не вышел")
                    await notify_admins(bot, cfg, f"⚠️ Ролик «газ» не вышел: {e}")
            if (not EN and now >= datetime(2026, 10, 30, 8, 30, tzinfo=now.tzinfo)
                    and await db.claim_slot("principles digest 2026-10-30")):  # владелец просил утром выжимку принципов
                try:
                    await send_long(bot, cfg, (Path(__file__).parent.parent / "docs/principles-2026-10-30.md").read_text())
                except Exception:
                    log.exception("Выжимка принципов не отправлена")
            if await db.claim_slot("baza6 2026-10-29"):  # слово владельца: «подтверждаю, делай огонь»
                try:
                    await baza6_post(db, threads, generator, bot, cfg)
                except Exception:
                    log.exception("Золотые правила 6, 15, 24 не вышли")
            await db.claim_slot("pair star 2026-10-29")  # 29.10: владелец отклонил видео — не публиковать (новое — по одобрению)
            if await db.claim_slot("grid tonight 2026-10-28"):  # слово владельца: «сегодня перед сном — один пост»
                try:
                    await grid_tonight(db, threads, bot, cfg)
                except Exception:
                    log.exception("Ночная матрица не вышла")
            if await db.claim_slot("heart grid now 2026-10-28"):  # слово владельца: «сердечко — прямо сейчас постом»
                try:
                    await heart_now(db, threads, bot, cfg)
                except Exception:
                    log.exception("Пост с живым сердцем не вышел")
            if funnel.KEY and await db.claim_slot("funnel key check 2026-10-29"):  # владелец вставил ключ — квитанция
                try:
                    data = await funnel.fetch(1)
                    await notify_admins(bot, cfg, ("🔑 Ключ статистики работает. Из Threads за сутки:\n"
                                                   + "\n".join(funnel.lines(data))) if data
                                        else f"⚠️ Ключ статистики не сработал: {funnel.STATUS or 'нет ответа'}")
                except Exception:
                    log.exception("Проверка ключа статистики не удалась")
            if await db.claim_slot("day review 2026-10-28"):  # разовый обход дня по просьбе владельца
                try:
                    await notify_admins(bot, cfg, await day_review(db, now))
                except Exception:
                    log.exception("Day review failed")
            try:
                if not EN:
                    await instagram.tick(db, threads, cfg.timezone, lambda text: notify_admins(bot, cfg, text))
            except Exception:
                log.exception("Instagram tick failed")
        if plan.enabled and ((now.time() >= OPTIMIZE_AT and await db.claim_slot(f"optimize {now.date().isoformat()}"))
                             or await db.claim_slot("optimize now 2026-10-30")):  # внеочередной обход по слову владельца
            try:
                report = await optimize(db, threads, generator, plan, now)
                await notify_admins(bot, cfg, "🧠 Отчёт за сутки: что я узнал и что поменял\n\n" + "\n".join(report))
                await notify_admins(bot, cfg, await performance.report(db, now))
                if threads is not None:
                    await notify_admins(bot, cfg, await performance.daily_summary(db, threads, now))
                await notify_admins(bot, cfg, await costs.report(db, generator, cfg.timezone))
                tuned = await costs.tune_code_share(db, now)
                if tuned:
                    await notify_admins(bot, cfg, tuned)
            except Exception:
                log.exception("Optimizer failed")
        try:
            for notice in await constraint.run_due(db, generator, now, cfg.timezone):
                await notify_admins(bot, cfg, notice)
        except Exception:
            log.exception("Review scheduler failed")
        try:  # напоминания владельцу: идеи и масштаб цивилизации (только днём)
            for notice in await reminders.run_due(db, now, cfg.timezone):
                await notify_admins(bot, cfg, notice)
        except Exception:
            log.exception("Reminders failed")
        try:  # «Школа астрологии» в канале: один урок раз в 3 дня, только русский экземпляр (слово владельца 09.11.2026)
            if not EN and cfg.telegram_channel:
                from . import astroschool
                local = now.astimezone(cfg.timezone)
                lesson = await astroschool.due(db, local)
                if lesson and await channel_day(db, local):  # общий лимит: 1 пост в сутки от завода
                    from aiogram.types import LinkPreviewOptions
                    msg = await bot.send_message(cfg.telegram_channel, lesson, parse_mode="HTML",
                                                 link_preview_options=LinkPreviewOptions(is_disabled=True))
                    await tgchannel.react(bot, cfg.telegram_channel, msg.message_id)
                    await astroschool.mark_sent(db, local)
        except Exception:
            log.exception("Astro school failed")
        try:  # контролёр прибыли: отдельный проход без нейросети, три раза в день, свои квитанции
            for notice in await profit.run_due(db, now, cfg.timezone):
                await notify_admins(bot, cfg, notice)
        except Exception:
            log.exception("Profit controller failed")
        try:
            from . import reply_closure
            await reply_closure.tick(db, threads, bot, cfg, _mirror_log)
        except Exception:
            log.exception("Порученный обход комментариев отложен")
        if threads is not None and cfg.autoreply and datetime.now() >= next_replies \
                and await db.kv_get("replies:paused") != "1":  # пауза автоответов (пульт replies_off, 18.11.2026: бот лежит)
            # Первые 15–30 минут решают, покажет ли Threads пост шире: в первый час после поста отвечаем быстрее.
            last = await db.last_published_at()
            fresh = last is not None and datetime.now(cfg.timezone) - last < timedelta(hours=1)
            next_replies = datetime.now() + (FAST_REPLY_INTERVAL if fresh else REPLY_INTERVAL)
            try:
                await answer_comments(db, threads, generator, cfg.autoreply_per_hour, per_run=10,
                                      daily_usd=cfg.reply_budget_usd, ab_model=cfg.reply_ab_model,
                                      ab_share=cfg.reply_ab_share, tz=cfg.timezone)
                await report_autoreply_error(bot, cfg, db)
            except Exception:
                log.exception("Autoreply iteration failed")
            # Переответы с одинаковым началом «Прости, мой прошлый ответ…» похожи на рассылку — после повторных
            # 403/80016 владелец решил «красиво ехать»: выключены 28.10.2026 (redo_code_replies оставлен в коде).
        if first_pass:
            log.info("Первый проход расписания завершён (%s)", "EN" if EN else "RU")
            first_pass = False
        await asyncio.sleep(30)


