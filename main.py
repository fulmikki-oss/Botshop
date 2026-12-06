import asyncio
import logging
import os
from pathlib import Path

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    PreCheckoutQuery,
)

BOT_TOKEN = "9129924565:AAEe4ay3NGhsCdijauzzFIBdF49KdqKiwHk"
ADMIN_USERNAME = "gg24mk"

DATA_DIR = Path("/data") if Path("/data").exists() else Path(".")
DB_PATH = str(DATA_DIR / "shop.db")

logging.basicConfig(level=logging.INFO)
router = Router()


class AdminStates(StatesGroup):
    add_category = State()
    add_product_title = State()
    add_product_prices = State()
    add_keys = State()


def is_admin(message_or_cb: Message | CallbackQuery) -> bool:
    user = message_or_cb.from_user
    if not user:
        return False
    return (user.username or "").lower() == ADMIN_USERNAME.lower()


async def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                price_stars INTEGER NOT NULL,
                price_rub INTEGER NOT NULL,
                FOREIGN KEY (category_id) REFERENCES categories(id)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS keys_stock (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL,
                key_value TEXT NOT NULL,
                is_sold INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (product_id) REFERENCES products(id)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                method TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                delivered_key TEXT
            )
            """
        )
        await db.commit()


def main_menu_kb(admin: bool) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Каталог", callback_data="catalog")],
    ]
    if admin:
        rows.append([InlineKeyboardButton(text="Админ-панель", callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    admin = is_admin(message)
    await message.answer(
        f"Магазин цифровых ключей запущен.\nБаза: <code>{DB_PATH}</code>",
        parse_mode="HTML",
        reply_markup=main_menu_kb(admin),
    )


@router.callback_data_filter if False else router.callback_query(F.data == "catalog")
async def show_catalog(callback: CallbackQuery) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id, name FROM categories ORDER BY id") as cur:
            cats = await cur.fetchall()
    if not cats:
        await callback.message.answer("Категорий пока нет.")
        await callback.answer()
        return
    buttons = [
        [InlineKeyboardButton(text=name, callback_data=f"cat:{cid}")]
        for cid, name in cats
    ]
    await callback.message.answer(
        "Выберите категорию:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("cat:"))
async def show_products(callback: CallbackQuery) -> None:
    cid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, title, price_stars, price_rub FROM products WHERE category_id = ?",
            (cid,),
        ) as cur:
            prods = await cur.fetchall()
        counts = {}
        for pid, _, _, _ in prods:
            async with db.execute(
                "SELECT COUNT(*) FROM keys_stock WHERE product_id = ? AND is_sold = 0",
                (pid,),
            ) as kcur:
                row = await kcur.fetchone()
                counts[pid] = row[0] if row else 0

    if not prods:
        await callback.message.answer("В этой категории пока нет товаров.")
        await callback.answer()
        return

    buttons = [
        [
            InlineKeyboardButton(
                text=f"{title} — {stars} ⭐ / {rub} ₽ (в наличии: {counts[pid]})",
                callback_data=f"prod:{pid}",
            )
        ]
        for pid, title, stars, rub in prods
    ]
    await callback.message.answer(
        "Товары:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@router.callback_query(F.data == "admin")
async def admin_panel(callback: CallbackQuery) -> None:
    if not is_admin(callback):
        await callback.answer("Нет доступа", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="+ Категория", callback_data="adm:add_cat")],
            [InlineKeyboardButton(text="+ Товар", callback_data="adm:add_prod")],
            [InlineKeyboardButton(text="+ Ключи", callback_data="adm:add_keys")],
        ]
    )
    await callback.message.answer("Админ-панель:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "adm:add_cat")
async def adm_add_cat(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback):
        return
    await state.set_state(AdminStates.add_category)
    await callback.message.answer("Введите название новой категории:")
    await callback.answer()


@router.message(AdminStates.add_category)
async def save_cat(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if name:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("INSERT OR IGNORE INTO categories(name) VALUES (?)", (name,))
            await db.commit()
        await message.answer(f"Категория «{name}» сохранена.")
    await state.clear()


@router.callback_query(F.data == "adm:add_prod")
async def adm_add_prod(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id, name FROM categories ORDER BY id") as cur:
            cats = await cur.fetchall()
    if not cats:
        await callback.message.answer("Сначала создайте категорию.")
        await callback.answer()
        return
    text = "Введите данные товара одной строкой:\n`ID_категории | Название | Цена_в_Stars | Цена_в_рублях`\n\nКатегории:\n" + "\n".join(
        f"{cid}: {name}" for cid, name in cats
    )
    await state.set_state(AdminStates.add_product_prices)
    await callback.message.answer(text, parse_mode="Markdown")
    await callback.answer()


@router.message(AdminStates.add_product_prices)
async def save_prod(message: Message, state: FSMContext) -> None:
    parts = [p.strip() for p in (message.text or "").split("|")]
    if len(parts) != 4:
        await message.answer("Формат: ID_категории | Название | Stars | Рубли")
        return
    try:
        cid = int(parts[0])
        title = parts[1]
        stars = int(parts[2])
        rub = int(parts[3])
    except ValueError:
        await message.answer("ID и цены должны быть целыми числами.")
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO products(category_id, title, price_stars, price_rub) VALUES (?, ?, ?, ?)",
            (cid, title, stars, rub),
        )
        await db.commit()
    await message.answer(f"Товар «{title}» добавлен ({stars} ⭐ / {rub} ₽).")
    await state.clear()


@router.callback_query(F.data == "adm:add_keys")
async def adm_add_keys(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id, title FROM products ORDER BY id") as cur:
            prods = await cur.fetchall()
    if not prods:
        await callback.message.answer("Сначала добавьте товар.")
        await callback.answer()
        return
    text = "Отправьте ключи (каждый ключ с новой строки) в формате:\n`ID_товара`\n`КЛЮЧ_1`\n`КЛЮЧ_2`\n\nТовары:\n" + "\n".join(
        f"{pid}: {title}" for pid, title in prods
    )
    await state.set_state(AdminStates.add_keys)
    await callback.message.answer(text, parse_mode="Markdown")
    await callback.answer()


@router.message(AdminStates.add_keys)
async def save_keys(message: Message, state: FSMContext) -> None:
    lines = [line.strip() for line in (message.text or "").splitlines() if line.strip()]
    if len(lines) < 2:
        await message.answer("Нужен ID товара в первой строке и хотя бы один ключ ниже.")
        return
    try:
        pid = int(lines[0])
    except ValueError:
        await message.answer("Первая строка должна быть целым числом — ID товара.")
        return

    keys = lines[1:]
    async with aiosqlite.connect(DB_PATH) as db:
        for k in keys:
            await db.execute(
                "INSERT INTO keys_stock(product_id, key_value, is_sold) VALUES (?, ?, 0)",
                (pid, k),
            )
        await db.commit()
    await message.answer(f"Добавлено ключей: {len(keys)} (товар ID {pid}).")
    await state.clear()


@router.pre_checkout_query()
async def on_pre_checkout(pre_checkout_query: PreCheckoutQuery) -> None:
    await pre_checkout_query.answer(ok=True)


async def main() -> None:
    await init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
