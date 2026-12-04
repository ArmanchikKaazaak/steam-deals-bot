import asyncio
import logging
import os
import sqlite3

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import aiohttp
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton
)
from aiogram.exceptions import TelegramForbiddenError

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger


load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

if not BOT_TOKEN:
    raise RuntimeError(
        "Не найден BOT_TOKEN. Создай .env на основе .env.example "
        "и добавь токен Telegram-бота."
    )

COUNTRY = "kz"
LANGUAGE = "russian"

TIMEZONE_NAME = "Asia/Almaty"
TIMEZONE = ZoneInfo(TIMEZONE_NAME)

DATABASE = "steam_database.db"

MIN_DISCOUNT = 50
MAX_DEALS = 10

FAVORITE_CHECK_MINUTES = 10

STEAM_FEATURED_API = (
    "https://store.steampowered.com/api/featuredcategories/"
)

STEAM_SEARCH_API = (
    "https://store.steampowered.com/api/storesearch/"
)

STEAM_DETAILS_API = (
    "https://store.steampowered.com/api/appdetails"
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

logger = logging.getLogger(__name__)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [
            KeyboardButton(text="🔥 Скидки сегодня")
        ],
        [
            KeyboardButton(text="📅 Скидки в прошлом году")
        ],
        [
            KeyboardButton(text="➕ Добавить игру"),
            KeyboardButton(text="⭐ Мои игры")
        ],
        [
            KeyboardButton(text="🔔 Включить рассылку")
        ],
        [
            KeyboardButton(text="🔕 Выключить рассылку")
        ]
    ],
    resize_keyboard=True
)




def bot_info_footer():

    checked = datetime.now(TIMEZONE).strftime(
        "%d.%m.%Y %H:%M"
    )

    return (
        "\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "ℹ️ ИНФОРМАЦИЯ О БОТЕ\n"
        "Источник: Steam Store API\n"
        "Регион: Казахстан (KZ)\n"
        f"Обычные скидки: от {MIN_DISCOUNT}%\n"
        "Любимые игры: любая скидка\n"
        f"Проверка любимых игр: каждые "
        f"{FAVORITE_CHECK_MINUTES} минут\n"
        "Ежедневная рассылка: 10:00\n"
        f"Время проверки: {checked} (Алматы)"
    )



def init_db():

    with sqlite3.connect(DATABASE) as conn:

        # Подписчики

        conn.execute("""
            CREATE TABLE IF NOT EXISTS subscribers (
                chat_id INTEGER PRIMARY KEY
            )
        """)

        # Любимые игры

        conn.execute("""
            CREATE TABLE IF NOT EXISTS favorites (

                chat_id INTEGER,
                app_id INTEGER,
                name TEXT,

                last_discount INTEGER DEFAULT 0,
                last_initial INTEGER DEFAULT 0,
                last_final INTEGER DEFAULT 0,

                PRIMARY KEY (chat_id, app_id)

            )
        """)

        # Архив скидок

        conn.execute("""
            CREATE TABLE IF NOT EXISTS deal_history (

                snapshot_date TEXT,
                app_id INTEGER,
                name TEXT,

                discount INTEGER,
                original_price INTEGER,
                final_price INTEGER,

                currency TEXT,

                PRIMARY KEY (snapshot_date, app_id)

            )
        """)

    logger.info("База данных готова!")



def add_subscriber(chat_id):

    with sqlite3.connect(DATABASE) as conn:

        conn.execute(
            "INSERT OR IGNORE INTO subscribers VALUES (?)",
            (chat_id,)
        )


def remove_subscriber(chat_id):

    with sqlite3.connect(DATABASE) as conn:

        conn.execute(
            "DELETE FROM subscribers WHERE chat_id = ?",
            (chat_id,)
        )


def get_subscribers():

    with sqlite3.connect(DATABASE) as conn:

        rows = conn.execute(
            "SELECT chat_id FROM subscribers"
        ).fetchall()

    return [row[0] for row in rows]



def format_price(value, currency="KZT"):

    if value is None:
        return "Цена не указана"

    amount = int(value) / 100

    if currency == "KZT":
        return f"{amount:,.0f} ₸".replace(",", " ")

    return f"{amount:,.2f} {currency}"


def get_game_price(info, field):

    formatted = info.get(field + "_formatted")

    if formatted:
        return formatted

    key = "initial" if field == "initial" else "final"

    return format_price(
        info.get(key),
        info.get("currency", "KZT")
    )



async def get_steam_deals():

    params = {
        "cc": COUNTRY,
        "l": LANGUAGE
    }

    timeout = aiohttp.ClientTimeout(total=25)

    async with aiohttp.ClientSession(
        timeout=timeout
    ) as session:

        async with session.get(
            STEAM_FEATURED_API,
            params=params
        ) as response:

            response.raise_for_status()

            data = await response.json(content_type=None)

    items = (
        data.get("specials") or {}
    ).get("items", [])

    deals = []

    for item in items:

        discount = int(
            item.get("discount_percent") or 0
        )

        if discount < MIN_DISCOUNT:
            continue

        app_id = item.get("id") or item.get("appid")

        if not app_id:
            continue

        deals.append({

            "app_id": int(app_id),

            "name": item.get(
                "name",
                "Неизвестная игра"
            ),

            "discount": discount,

            "original_price": item.get(
                "original_price"
            ),

            "final_price": item.get(
                "final_price"
            ),

            "currency": item.get(
                "currency",
                "KZT"
            )

        })

    deals.sort(
        key=lambda game: game["discount"],
        reverse=True
    )

    return deals[:MAX_DEALS]



def save_history(deals):

    today = datetime.now(TIMEZONE).date().isoformat()

    with sqlite3.connect(DATABASE) as conn:

        for game in deals:

            conn.execute("""

                INSERT OR REPLACE INTO deal_history (

                    snapshot_date,
                    app_id,
                    name,
                    discount,
                    original_price,
                    final_price,
                    currency

                )

                VALUES (?, ?, ?, ?, ?, ?, ?)

            """, (

                today,
                game["app_id"],
                game["name"],
                game["discount"],
                game["original_price"],
                game["final_price"],
                game["currency"]

            ))



def format_deals(deals):

    text = (
        "🔥 КРУПНЫЕ СКИДКИ STEAM\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
    )

    if not deals:

        text += (
            f"😔 Сегодня не найдено предложений "
            f"со скидкой от {MIN_DISCOUNT}% "
            "в разделе специальных предложений Steam.\n"
        )

        return text + bot_info_footer()

    for index, game in enumerate(deals, start=1):

        app_id = game["app_id"]

        name = game["name"]

        discount = game["discount"]

        currency = game["currency"]

        old_price = format_price(
            game["original_price"],
            currency
        )

        new_price = format_price(
            game["final_price"],
            currency
        )

        text += (

            f"🎮 {index}. {name}\n"

            f"🔥 Скидка: -{discount}%\n"

            f"💰 Было: {old_price}\n"

            f"💸 Сейчас: {new_price}\n\n"

            f"🛒 https://store.steampowered.com/app/{app_id}/\n"

            f"📊 https://steamdb.info/app/{app_id}/\n\n"

            "━━━━━━━━━━━━━━━━━━━━\n\n"

        )

    text += bot_info_footer()

    return text



def get_last_year_week():

    today = datetime.now(TIMEZONE).date()

    iso = today.isocalendar()

    target_year = iso.year - 1
    target_week = iso.week

    try:

        start = date.fromisocalendar(
            target_year,
            target_week,
            1
        )

    except ValueError:

        start = date.fromisocalendar(
            target_year,
            52,
            1
        )

    end = start + timedelta(days=6)

    return start, end


def get_historical_deals():

    start, end = get_last_year_week()

    with sqlite3.connect(DATABASE) as conn:

        rows = conn.execute("""

            SELECT
                snapshot_date,
                app_id,
                name,
                discount,
                original_price,
                final_price,
                currency

            FROM deal_history

            WHERE snapshot_date BETWEEN ? AND ?

            ORDER BY discount DESC

        """, (

            start.isoformat(),
            end.isoformat()

        )).fetchall()

    unique_games = {}

    for row in rows:

        app_id = row[1]

        if app_id not in unique_games:

            unique_games[app_id] = row

    result = list(unique_games.values())

    result.sort(
        key=lambda game: game[3],
        reverse=True
    )

    return start, end, result


def format_historical_deals():

    start, end, deals = get_historical_deals()

    text = (

        "📅 АРХИВ STEAM ПРОШЛОГО ГОДА\n\n"

        f"Период: {start:%d.%m.%Y} — "
        f"{end:%d.%m.%Y}\n\n"

    )

    if not deals:

        text += (

            "📂 Пока нет сохранённых данных за этот период.\n\n"

            "Бот собирает собственный архив с момента запуска.\n"

            "Он не может автоматически восстановить "
            "старые данные из своей базы.\n\n"

            "Для исторических цен отдельных игр:\n"

            "https://steamdb.info/pricechanges/\n"

        )

        return text + bot_info_footer()

    for index, game in enumerate(deals[:10], start=1):

        snapshot_date = game[0]
        app_id = game[1]
        name = game[2]
        discount = game[3]
        old_price = game[4]
        new_price = game[5]
        currency = game[6]

        text += (

            f"🎮 {index}. {name}\n"

            f"🔥 Скидка: -{discount}%\n"

            f"💰 Было: {format_price(old_price, currency)}\n"

            f"💸 Стало: {format_price(new_price, currency)}\n"

            f"📅 Зафиксировано: {snapshot_date}\n"

            f"📊 https://steamdb.info/app/{app_id}/\n\n"

        )

    return text + bot_info_footer()




async def search_steam_games(query):

    params = {
        "term": query,
        "cc": COUNTRY,
        "l": LANGUAGE
    }

    timeout = aiohttp.ClientTimeout(total=20)

    async with aiohttp.ClientSession(
        timeout=timeout
    ) as session:

        async with session.get(
            STEAM_SEARCH_API,
            params=params
        ) as response:

            response.raise_for_status()

            data = await response.json(content_type=None)

    games = []

    for item in data.get("items", []):

        if item.get("type") not in (None, "app"):
            continue

        if not item.get("id"):
            continue

        games.append({

            "id": int(item["id"]),
            "name": item["name"]

        })

    return games[:5]




async def fetch_app_info(session, app_id):

    params = {

        "appids": str(app_id),

        "cc": COUNTRY,

        "l": LANGUAGE,

        "filters": "basic,price_overview"

    }

    async with session.get(
        STEAM_DETAILS_API,
        params=params
    ) as response:

        response.raise_for_status()

        data = await response.json(content_type=None)

    result = data.get(str(app_id), {})

    if not result.get("success"):
        return None

    game = result.get("data", {})

    price = game.get("price_overview")

    if not price:

        return {

            "app_id": app_id,

            "name": game.get("name", "Неизвестная игра"),

            "has_price": False,

            "discount": 0,

            "initial": 0,

            "final": 0,

            "currency": "KZT",

            "initial_formatted": None,

            "final_formatted": None

        }

    return {

        "app_id": app_id,

        "name": game.get("name", "Неизвестная игра"),

        "has_price": True,

        "discount": int(
            price.get("discount_percent", 0)
        ),

        "initial": int(
            price.get("initial", 0)
        ),

        "final": int(
            price.get("final", 0)
        ),

        "currency": price.get(
            "currency",
            "KZT"
        ),

        "initial_formatted": price.get(
            "initial_formatted"
        ),

        "final_formatted": price.get(
            "final_formatted"
        )

    }




def save_favorite(chat_id, info):

    with sqlite3.connect(DATABASE) as conn:

        cursor = conn.execute("""

            INSERT OR IGNORE INTO favorites (

                chat_id,
                app_id,
                name,
                last_discount,
                last_initial,
                last_final

            )

            VALUES (?, ?, ?, ?, ?, ?)

        """, (

            chat_id,
            info["app_id"],
            info["name"],
            info["discount"],
            info["initial"],
            info["final"]

        ))

        return cursor.rowcount > 0


def get_user_favorites(chat_id):

    with sqlite3.connect(DATABASE) as conn:

        return conn.execute("""

            SELECT
                app_id,
                name,
                last_discount,
                last_final

            FROM favorites

            WHERE chat_id = ?

            ORDER BY name

        """, (chat_id,)).fetchall()


def get_all_favorites():

    with sqlite3.connect(DATABASE) as conn:

        return conn.execute("""

            SELECT

                chat_id,
                app_id,
                name,
                last_discount,
                last_initial,
                last_final

            FROM favorites

        """).fetchall()


def remove_favorite(chat_id, app_id):

    with sqlite3.connect(DATABASE) as conn:

        conn.execute("""

            DELETE FROM favorites

            WHERE chat_id = ? AND app_id = ?

        """, (chat_id, app_id))


def update_favorite_state(
    chat_id,
    app_id,
    discount,
    initial,
    final
):

    with sqlite3.connect(DATABASE) as conn:

        conn.execute("""

            UPDATE favorites

            SET

                last_discount = ?,
                last_initial = ?,
                last_final = ?

            WHERE chat_id = ? AND app_id = ?

        """, (

            discount,
            initial,
            final,
            chat_id,
            app_id

        ))


@dp.message(Command("start"))
async def start(message: Message):

    await message.answer(

        "🎮 Привет! Добро пожаловать в Steam Deals!\n\n"

        "🔥 Ищу крупные скидки Steam.\n"

        "⭐ Отслеживаю твои любимые игры.\n"

        "🔔 Отправляю уведомления о снижении цен.\n\n"

        "Выбирай действие в меню!",

        reply_markup=main_keyboard

    )


@dp.message(Command("help"))
async def help_command(message: Message):

    text = (

        "📚 КОМАНДЫ STEAM DEALS\n\n"

        "/start — главное меню\n"

        "/deals — крупные скидки\n"

        "/history — архив прошлого года\n"

        "/addgame название — добавить игру\n"

        "/mygames — мои любимые игры\n"

        "/removegame APP_ID — удалить игру\n"

        "/subscribe — включить рассылку\n"

        "/unsubscribe — отключить рассылку\n"

        "/help — помощь\n"

    )

    await message.answer(
        text + bot_info_footer()
    )




@dp.message(Command("deals"))
@dp.message(F.text == "🔥 Скидки сегодня")
async def deals_command(message: Message):

    loading = await message.answer(
        "🔎 Проверяю специальные предложения Steam..."
    )

    try:

        deals = await get_steam_deals()

        save_history(deals)

        text = format_deals(deals)

        await loading.delete()

        await message.answer(
            text,
            disable_web_page_preview=True
        )

    except Exception:

        logger.exception("Ошибка получения скидок")

        await message.answer(
            "❌ Не удалось получить скидки Steam."
            + bot_info_footer()
        )



@dp.message(Command("history"))
@dp.message(F.text == "📅 Скидки в прошлом году")
async def history_command(message: Message):

    text = format_historical_deals()

    await message.answer(
        text,
        disable_web_page_preview=True
    )




@dp.message(F.text == "➕ Добавить игру")
async def ask_game(message: Message):

    await message.answer(

        "🎮 Напиши название игры:\n\n"

        "/addgame Cyberpunk 2077\n\n"

        "Я найду её в Steam."

    )


@dp.message(Command("addgame"))
async def add_game_command(message: Message):

    query = (
        message.text or ""
    ).partition(" ")[2].strip()

    if not query:

        await message.answer(
            "❗ Напиши название игры.\n"
            "Пример: /addgame Elden Ring"
        )

        return

    await message.answer(
        "🔎 Ищу игру в Steam..."
    )

    try:

        games = await search_steam_games(query)

        if not games:

            await message.answer(
                "❌ Игры не найдены."
            )

            return

        buttons = []

        for game in games:

            buttons.append([

                InlineKeyboardButton(

                    text=game["name"][:55],

                    callback_data=(
                        f"steamfav:{game['id']}"
                    )

                )

            ])

        keyboard_games = InlineKeyboardMarkup(
            inline_keyboard=buttons
        )

        await message.answer(

            "Выбери нужную игру:",

            reply_markup=keyboard_games

        )

    except Exception:

        logger.exception("Ошибка поиска игры")

        await message.answer(
            "❌ Не удалось найти игру."
        )




@dp.callback_query(F.data.startswith("steamfav:"))
async def favorite_callback(callback: CallbackQuery):

    try:

        if callback.message is None:

            await callback.answer(
                "Сообщение недоступно."
            )

            return

        app_id = int(
            callback.data.split(":")[1]
        )

        timeout = aiohttp.ClientTimeout(total=20)

        async with aiohttp.ClientSession(
            timeout=timeout
        ) as session:

            info = await fetch_app_info(
                session,
                app_id
            )

        if not info:

            await callback.answer(
                "Игра не найдена.",
                show_alert=True
            )

            return

        chat_id = callback.message.chat.id

        added = save_favorite(
            chat_id,
            info
        )

        await callback.answer(
            "Игра добавлена!" if added
            else "Игра уже есть в избранном."
        )

        if not added:

            await callback.message.answer(
                "⭐ Эта игра уже отслеживается."
            )

            return

        text = (

            "⭐ ИГРА ДОБАВЛЕНА!\n\n"

            f"🎮 {info['name']}\n"

            f"🆔 App ID: {app_id}\n\n"

            f"🔔 Проверка цены каждые "
            f"{FAVORITE_CHECK_MINUTES} минут.\n"

        )

        if info["has_price"] and info["discount"] > 0:

            text += (

                f"\n🔥 На игру уже действует скидка "
                f"-{info['discount']}%!\n"

                f"💸 Сейчас: {get_game_price(info, 'final')}\n"

                "ℹ️ Эта скидка уже была активна "
                "в момент добавления игры."

            )

        elif not info["has_price"]:

            text += (

                "\n⚠️ Сейчас Steam не вернул цену "
                "для этого региона. "
                "Проверка будет продолжаться."

            )

        await callback.message.answer(
            text + bot_info_footer()
        )

    except Exception:

        logger.exception("Ошибка сохранения любимой игры")

        await callback.answer(
            "Ошибка сохранения игры.",
            show_alert=True
        )




@dp.message(Command("mygames"))
@dp.message(F.text == "⭐ Мои игры")
async def my_games(message: Message):

    games = get_user_favorites(
        message.chat.id
    )

    if not games:

        await message.answer(
            "⭐ У тебя пока нет любимых игр.\n\n"
            "Добавь игру:\n"
            "/addgame Elden Ring"
        )

        return

    text = "⭐ ТВОИ ЛЮБИМЫЕ ИГРЫ\n\n"

    for app_id, name, discount, final in games:

        text += (

            f"🎮 {name}\n"

            f"🆔 App ID: {app_id}\n"

            f"🔥 Последняя скидка: {discount}%\n"

            f"Удалить: /removegame {app_id}\n\n"

        )

    await message.answer(
        text + bot_info_footer()
    )




@dp.message(Command("removegame"))
async def remove_game_command(message: Message):

    parts = (
        message.text or ""
    ).split()

    if (
        len(parts) != 2
        or not parts[1].isdigit()
    ):

        await message.answer(
            "Используй:\n"
            "/removegame APP_ID\n\n"
            "Пример: /removegame 730"
        )

        return

    app_id = int(parts[1])

    games = get_user_favorites(
        message.chat.id
    )

    exists = any(
        game[0] == app_id
        for game in games
    )

    if not exists:

        await message.answer(
            "Такой игры нет в избранном."
        )

        return

    remove_favorite(
        message.chat.id,
        app_id
    )

    await message.answer(
        "✅ Игра удалена из избранного."
        + bot_info_footer()
    )




async def check_favorite_discounts():

    favorites = get_all_favorites()

    if not favorites:

        logger.info("Любимых игр пока нет.")

        return

    unique_ids = list(
        dict.fromkeys(
            row[1] for row in favorites
        )
    )

    logger.info(
        "Проверяю %s любимых игр.",
        len(unique_ids)
    )

    cache = {}

    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(
        timeout=timeout
    ) as session:

        for app_id in unique_ids:

            try:

                info = await fetch_app_info(
                    session,
                    app_id
                )

                if info and info["has_price"]:

                    cache[app_id] = info

            except Exception:

                logger.exception(
                    "Ошибка проверки App ID %s",
                    app_id
                )

            # Небольшая пауза между запросами

            await asyncio.sleep(1.5)

    # Обрабатываем всех подписчиков игр

    for row in favorites:

        chat_id = row[0]
        app_id = row[1]
        name = row[2]

        old_discount = row[3] or 0
        old_initial = row[4] or 0
        old_final = row[5] or 0

        info = cache.get(app_id)

        if not info:

            continue

        discount = info["discount"]
        initial = info["initial"]
        final = info["final"]

        # Новая скидка или улучшение старой

        discount_started = (
            discount > 0 and old_discount == 0
        )

        discount_improved = (
            discount > old_discount
        )

        price_became_lower = (
            old_final > 0 and final < old_final
        )

        should_notify = (
            discount > 0
            and (
                discount_started
                or discount_improved
                or price_became_lower
            )
        )

        # Уведомление не требуется:
        # просто сохраняем новые показатели

        if not should_notify:

            update_favorite_state(
                chat_id,
                app_id,
                discount,
                initial,
                final
            )

            continue

        checked = datetime.now(
            TIMEZONE
        ).strftime("%d.%m.%Y %H:%M")

        text = (

            "🔥 СКИДКА НА ТВОЮ ЛЮБИМУЮ ИГРУ!\n\n"

            f"🎮 {info['name']}\n\n"

            f"🔥 Скидка: -{discount}%\n"

            f"💰 Было: {get_game_price(info, 'initial')}\n"

            f"💸 Сейчас: {get_game_price(info, 'final')}\n\n"

            f"🛒 https://store.steampowered.com/app/{app_id}/\n\n"

            f"🕒 Обнаружено: {checked} (Алматы)\n"

            "ℹ️ Уведомление сформировано после "
            "обнаружения изменения цены."

        )

        try:

            await bot.send_message(

                chat_id=chat_id,

                text=text + bot_info_footer(),

                disable_web_page_preview=True

            )

            logger.info(
                "Уведомление отправлено: %s",
                name
            )

            # Сохраняем новую цену после успешной отправки

            update_favorite_state(
                chat_id,
                app_id,
                discount,
                initial,
                final
            )

        except TelegramForbiddenError:

            logger.warning(
                "Бот не может написать пользователю %s",
                chat_id
            )

            update_favorite_state(
                chat_id,
                app_id,
                discount,
                initial,
                final
            )

        except Exception:

            logger.exception(
                "Ошибка уведомления по игре %s",
                name
            )

    logger.info("Проверка любимых игр завершена.")




@dp.message(Command("subscribe"))
@dp.message(F.text == "🔔 Включить рассылку")
async def subscribe(message: Message):

    add_subscriber(message.chat.id)

    await message.answer(

        "✅ Подписка оформлена!\n\n"

        "Каждый день в 10:00 по Алматы "
        "буду присылать подборку крупных скидок Steam.",

        reply_markup=main_keyboard

    )



@dp.message(Command("unsubscribe"))
@dp.message(F.text == "🔕 Выключить рассылку")
async def unsubscribe(message: Message):

    remove_subscriber(message.chat.id)

    await message.answer(

        "🔕 Ежедневная рассылка отключена.\n\n"

        "Отслеживание любимых игр продолжится. "
        "Чтобы остановить его, удали игры из избранного.",

        reply_markup=main_keyboard

    )



async def daily_deals():

    subscribers = get_subscribers()

    if not subscribers:

        logger.info(
            "Нет подписчиков ежедневной рассылки."
        )

        return

    try:

        deals = await get_steam_deals()

        save_history(deals)

        text = format_deals(deals)

    except Exception:

        logger.exception(
            "Ошибка ежедневной подборки."
        )

        return

    for chat_id in subscribers:

        try:

            await bot.send_message(

                chat_id=chat_id,

                text=text,

                disable_web_page_preview=True

            )

        except TelegramForbiddenError:

            remove_subscriber(chat_id)

        except Exception:

            logger.exception(
                "Ошибка рассылки пользователю %s",
                chat_id
            )



async def main():

    init_db()

    scheduler = AsyncIOScheduler(
        timezone=TIMEZONE
    )

    # Ежедневная подборка в 10:00

    scheduler.add_job(

        daily_deals,

        trigger=CronTrigger(

            hour=10,
            minute=0,
            timezone=TIMEZONE

        ),

        id="daily_deals",

        replace_existing=True,

        coalesce=True,

        max_instances=1

    )

    # Проверка любимых игр каждые 10 минут

    scheduler.add_job(

        check_favorite_discounts,

        trigger="interval",

        minutes=FAVORITE_CHECK_MINUTES,

        id="favorite_discount_checker",

        replace_existing=True,

        coalesce=True,

        max_instances=1

    )

    scheduler.start()

    logger.info("================================")
    logger.info("STEAM DEALS ЗАПУЩЕН")
    logger.info("Регион: Kazakhstan")
    logger.info("Крупные скидки: от %s%%", MIN_DISCOUNT)
    logger.info(
        "Проверка избранного: каждые %s минут",
        FAVORITE_CHECK_MINUTES
    )
    logger.info("Ежедневная рассылка: 10:00")
    logger.info("================================")

    try:

        await dp.start_polling(bot)

    finally:

        scheduler.shutdown(wait=False)

        await bot.session.close()




if __name__ == "__main__":

    asyncio.run(main())
