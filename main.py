import asyncio
import logging
import os
import sys
from pathlib import Path

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("files_bot")

DEFAULT_ADMINS = {"onmikki", "milanka0411"}

BTN_LIST = "📂 Список записей"
BTN_ADMIN = "⚙️ Админ-панель"
BTN_ADD = "➕ Добавить запись"
BTN_BACK = "◀️ В меню"
BTN_CANCEL = "❌ Отмена"


def get_bot_token() -> str:
    raw = os.getenv("BOT_TOKEN", "").strip()
    if not raw or ":" not in raw:
        logger.error(
            "Переменная BOT_TOKEN не задана или имеет неверный формат. "
            "Укажи свежий токен из @BotFather в настройках Amvera на этапе «Запуск»."
        )
        sys.exit(1)
    return raw


def get_db_path() -> Path:
    raw_path = os.getenv("DB_PATH", "/data/files_bot.db").strip()
    path = Path(raw_path or "/data/files_bot.db")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("Не удалось создать директорию %s (%s), использую ./files_bot.db", path.parent, exc)
        path = Path("files_bot.db")
    return path


def get_admin_usernames() -> set[str]:
    admins = set(DEFAULT_ADMINS)
    extra = os.getenv("ADMIN_USERNAMES", "")
    for item in extra.split(","):
        cleaned = item.strip().lstrip("@").lower()
        if cleaned:
            admins.add(cleaned)
    return admins


def get_admin_ids() -> set[int]:
    ids: set[int] = set()
    raw_ids = os.getenv("ADMIN_IDS", "")
    for item in raw_ids.split(","):
        cleaned = item.strip()
        if cleaned.isdigit():
            ids.add(int(cleaned))
    return ids


def is_admin(message: Message) -> bool:
    user = message.from_user
    if not user:
        return False
    if user.id in get_admin_ids():
        return True
    if user.username and user.username.lower() in get_admin_usernames():
        return True
    return False


def main_menu_kb(admin: bool) -> ReplyKeyboardMarkup:
    rows = [[KeyboardButton(text=BTN_LIST)]]
    if admin:
        rows.append([KeyboardButton(text=BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def admin_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_ADD), KeyboardButton(text=BTN_LIST)],
            [KeyboardButton(text=BTN_BACK)],
        ],
        resize_keyboard=True,
    )


def cancel_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_CANCEL)]],
        resize_keyboard=True,
    )


def items_inline_kb(rows: list[tuple[int, str]]) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(text=f"#{item_id} — {title[:40]}", callback_data=f"get:{item_id}")]
        for item_id, title in rows
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


class AddItemState(StatesGroup):
    waiting_title = State()
    waiting_content = State()


async def init_db(db_path: Path) -> None:
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                created_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await db.commit()
    logger.info("База данных инициализирована: %s", db_path)


async def register_user(db_path: Path, message: Message) -> None:
    user = message.from_user
    if not user:
        return
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """
            INSERT INTO users (user_id, username, first_name)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name
            """,
            (user.id, user.username, user.first_name),
        )
        await db.commit()


async def send_items_list(target: Message, db_path: Path) -> None:
    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute("SELECT id, title FROM items ORDER BY id DESC LIMIT 20")
        rows = await cursor.fetchall()

    if not rows:
        await target.answer("Список пока пуст.")
        return

    await target.answer(
        "Последние записи (нажми на кнопку, чтобы открыть):",
        reply_markup=items_inline_kb(rows),
    )


async def send_item_by_id(target: Message, db_path: Path, item_id: int) -> None:
    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute(
            "SELECT id, title, content FROM items WHERE id = ?",
            (item_id,),
        )
        row = await cursor.fetchone()

    if not row:
        await target.answer(f"Запись #{item_id} не найдена.")
        return

    _, title, content = row
    await target.answer(f"<b>#{item_id} — {title}</b>\n\n{content}", parse_mode="HTML")


async def send_admin_panel(message: Message, db_path: Path) -> None:
    async with aiosqlite.connect(db_path) as db:
        u_cur = await db.execute("SELECT COUNT(*) FROM users")
        users_count = (await u_cur.fetchone())[0]
        i_cur = await db.execute("SELECT COUNT(*) FROM items")
        items_count = (await i_cur.fetchone())[0]

    await message.answer(
        "⚙️ <b>Админ-панель</b>\n\n"
        f"Пользователей в базе: <b>{users_count}</b>\n"
        f"Записей в базе: <b>{items_count}</b>\n\n"
        "Выбери действие на клавиатуре ниже:",
        parse_mode="HTML",
        reply_markup=admin_menu_kb(),
    )


router = Router()


@router.message(CommandStart())
async def cmd_start(message: Message, db_path: Path, state: FSMContext) -> None:
    await state.clear()
    await register_user(db_path, message)
    admin = is_admin(message)
    await message.answer(
        "Привет! Выбирай нужный раздел кнопками ниже:",
        reply_markup=main_menu_kb(admin),
    )


@router.message(F.text == BTN_BACK)
async def btn_back(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "Главное меню:",
        reply_markup=main_menu_kb(is_admin(message)),
    )


@router.message(Command("list"))
@router.message(F.text == BTN_LIST)
async def cmd_list(message: Message, db_path: Path) -> None:
    await register_user(db_path, message)
    await send_items_list(message, db_path)


@router.callback_query(F.data.startswith("get:"))
async def cb_get_item(callback: CallbackQuery, db_path: Path) -> None:
    raw_id = (callback.data or "").split(":", maxsplit=1)[-1]
    if not raw_id.isdigit() or not callback.message:
        await callback.answer("Некорректный ID", show_alert=True)
        return
    await send_item_by_id(callback.message, db_path, int(raw_id))
    await callback.answer()


@router.message(Command("get"))
async def cmd_get(message: Message, db_path: Path) -> None:
    await register_user(db_path, message)
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.answer("Укажи номер записи: /get 1 или открой список кнопкой «📂 Список записей».")
        return
    await send_item_by_id(message, db_path, int(parts[1].strip()))


@router.message(Command("admin"))
@router.message(F.text == BTN_ADMIN)
async def cmd_admin(message: Message, db_path: Path) -> None:
    await register_user(db_path, message)
    if not is_admin(message):
        await message.answer("Доступ запрещён.")
        return
    await send_admin_panel(message, db_path)


@router.message(Command("cancel"))
@router.message(F.text == BTN_CANCEL)
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    current_state = await state.get_state()
    await state.clear()
    kb = admin_menu_kb() if is_admin(message) else main_menu_kb(False)
    text = "Действие отменено." if current_state else "Нет активного действия."
    await message.answer(text, reply_markup=kb)


@router.message(Command("add"))
@router.message(F.text == BTN_ADD)
async def cmd_add(message: Message, state: FSMContext) -> None:
    if not is_admin(message):
        await message.answer("Доступ запрещён.")
        return
    await state.set_state(AddItemState.waiting_title)
    await message.answer("Введи название записи:", reply_markup=cancel_kb())


@router.message(AddItemState.waiting_title, F.text)
async def process_title(message: Message, state: FSMContext) -> None:
    if message.text == BTN_CANCEL:
        await cmd_cancel(message, state)
        return
    title = message.text.strip()
    if not title:
        await message.answer("Название не может быть пустым. Введи название:", reply_markup=cancel_kb())
        return
    await state.update_data(title=title)
    await state.set_state(AddItemState.waiting_content)
    await message.answer("Теперь отправь текст или содержимое записи:", reply_markup=cancel_kb())


@router.message(AddItemState.waiting_content, F.text)
async def process_content(message: Message, state: FSMContext, db_path: Path) -> None:
    if message.text == BTN_CANCEL:
        await cmd_cancel(message, state)
        return
    data = await state.get_data()
    title = data["title"]
    content = message.text.strip()
    user_id = message.from_user.id if message.from_user else None

    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute(
            "INSERT INTO items (title, content, created_by) VALUES (?, ?, ?)",
            (title, content, user_id),
        )
        await db.commit()
        new_id = cursor.lastrowid

    await state.clear()
    await message.answer(
        f"✅ Запись #{new_id} («{title}») сохранена.",
        reply_markup=admin_menu_kb(),
    )


async def main() -> None:
    token = get_bot_token()
    db_path = get_db_path()
    await init_db(db_path)

    bot = Bot(token=token)
    dp = Dispatcher()
    dp.include_router(router)

    await bot.delete_webhook(drop_pending_updates=False)
    logger.info("Запуск polling...")
    await dp.start_polling(bot, db_path=db_path)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен.")
