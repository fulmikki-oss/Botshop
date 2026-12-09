import asyncio
import html
import os
import sqlite3
import time
from pathlib import Path
from typing import Optional

import aiosqlite
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
    TelegramObject,
)

# ================= НАСТРОЙКИ =================
DEFAULT_TOKEN = ""
BOT_TOKEN = os.getenv("BOT_TOKEN", DEFAULT_TOKEN)

ADMIN_IDS: set[int] = set()
ADMIN_USERNAMES: set[str] = {"onmikki", "milanka0411"}
SUPPORT_CONTACT = "@onmikki"

SCREENSHOT_COOLDOWN_SEC = 20
MAX_SCREENSHOTS_PER_ORDER = 3

DEFAULT_REQUISITES = (
    "💳 Перевод по СБП / карте:\n"
    "Номер / реквизиты: 0000 0000 0000 0000\n"
    "Получатель: Имя О. Фамилия\n\n"
    "После оплаты отправь сюда скриншот перевода."
)

DATA_DIR = Path("/data") if Path("/data").exists() else Path(".")
DB_PATH = str(DATA_DIR / "shop.db")
# =============================================

last_screenshot_ts: dict[int, float] = {}
order_screenshot_counts: dict[int, int] = {}


class AdminStates(StatesGroup):
    add_category = State()
    add_subcategory_name = State()
    add_product_name = State()
    add_product_desc = State()
    add_product_stars = State()
    add_product_rub = State()
    load_keys_text = State()
    set_requisites = State()
    edit_price_stars = State()
    edit_price_rub = State()


class BuyerStates(StatesGroup):
    waiting_screenshot = State()


def is_admin(user_id: int, username: Optional[str] = None) -> bool:
    if user_id in ADMIN_IDS:
        return True
    if username and username.lstrip("@").lower() in ADMIN_USERNAMES:
        ADMIN_IDS.add(user_id)
        return True
    return False


def _parse_non_negative_int(raw: Optional[str]) -> Optional[int]:
    if not raw:
        return None
    cleaned = (
        raw.lower()
        .replace("₽", "")
        .replace("руб.", "")
        .replace("руб", "")
        .replace(" ", "")
        .strip()
    )
    if cleaned.isdigit():
        return int(cleaned)
    return None


async def safe_send_html(
    message: Message,
    html_text: str,
    plain_text: Optional[str] = None,
    reply_markup=None,
) -> None:
    try:
        await message.answer(html_text, parse_mode="HTML", reply_markup=reply_markup)
    except TelegramBadRequest:
        await message.answer(plain_text or html_text, reply_markup=reply_markup)


async def is_user_blocked(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        cur = await db.execute("SELECT 1 FROM blocked_users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        return row is not None


async def set_user_blocked(user_id: int, blocked: bool) -> None:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        if blocked:
            await db.execute(
                "INSERT OR IGNORE INTO blocked_users (user_id) VALUES (?)",
                (user_id,),
            )
        else:
            await db.execute(
                "DELETE FROM blocked_users WHERE user_id = ?",
                (user_id,),
            )
        await db.commit()


class GuardMiddleware(BaseMiddleware):
    async def __call__(self, handler, event: TelegramObject, data: dict):
        user = getattr(event, "from_user", None)
        if user:
            is_admin(user.id, user.username)
            if not is_admin(user.id, user.username) and await is_user_blocked(user.id):
                if isinstance(event, CallbackQuery):
                    await event.answer("Доступ ограничен.", show_alert=True)
                return None
        return await handler(event, data)


async def get_admin_recipients(bot: Bot) -> set[int]:
    recipients = set(ADMIN_IDS)
    for uname in ADMIN_USERNAMES:
        try:
            chat = await bot.get_chat(f"@{uname}")
            if chat and chat.id:
                recipients.add(chat.id)
                ADMIN_IDS.add(chat.id)
        except Exception:
            pass
    return recipients


def main_menu_kb(user_id: int, username: Optional[str] = None) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text="🛍 Каталог"), KeyboardButton(text="📦 Мои покупки")],
        [KeyboardButton(text="ℹ️ Как купить"), KeyboardButton(text="🆘 Поддержка")],
    ]
    if is_admin(user_id, username):
        rows.append([KeyboardButton(text="⚙️ Админ-панель")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def admin_panel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📁 + Категория", callback_data="adm_add_cat"),
                InlineKeyboardButton(text="📂 + Подкатегория", callback_data="adm_add_subcat"),
            ],
            [
                InlineKeyboardButton(text="➕ + Товар", callback_data="adm_add_prod"),
                InlineKeyboardButton(text="🔑 Загрузить ключи", callback_data="adm_load_keys"),
            ],
            [
                InlineKeyboardButton(text="📊 Товары и остатки", callback_data="adm_stock"),
                InlineKeyboardButton(text="💰 Изменить цену", callback_data="adm_edit_price"),
            ],
            [
                InlineKeyboardButton(text="👁 Скрыть / открыть", callback_data="adm_toggle_prod"),
                InlineKeyboardButton(text="📜 Заказы", callback_data="adm_orders"),
            ],
            [
                InlineKeyboardButton(text="💳 Реквизиты", callback_data="adm_req"),
                InlineKeyboardButton(text="🗑 Удалить", callback_data="adm_delete_menu"),
            ],
        ]
    )


def delete_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Удалить категорию", callback_data="del_pick_cat")],
            [InlineKeyboardButton(text="🗑 Удалить подкатегорию", callback_data="del_pick_subcat")],
            [InlineKeyboardButton(text="🗑 Удалить товар", callback_data="del_pick_prod")],
            [InlineKeyboardButton(text="🗑 Удалить ключи", callback_data="del_pick_keys")],
            [InlineKeyboardButton(text="⬅️ Назад в админ-панель", callback_data="adm_back")],
        ]
    )


async def _ensure_products_schema(db: aiosqlite.Connection) -> None:
    cur = await db.execute("PRAGMA table_info(products)")
    cols = {r[1] for r in await cur.fetchall()}
    if not cols:
        return

    required = {"id", "subcategory_id", "name", "description", "price_stars", "price_rub", "is_active"}
    if required.issubset(cols):
        return

    await db.execute("PRAGMA foreign_keys = OFF;")
    await db.execute("DROP TABLE IF EXISTS products_legacy_backup;")
    await db.execute("ALTER TABLE products RENAME TO products_legacy_backup;")
    await db.execute(
        """
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subcategory_id INTEGER NOT NULL DEFAULT 1,
            name TEXT NOT NULL DEFAULT 'Товар',
            description TEXT NOT NULL DEFAULT '',
            price_stars INTEGER NOT NULL DEFAULT 0,
            price_rub INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1
        );
        """
    )

    old_cur = await db.execute("PRAGMA table_info(products_legacy_backup)")
    old_cols = {r[1] for r in await old_cur.fetchall()}
    if {"id", "name"}.issubset(old_cols):
        sub_expr = "subcategory_id" if "subcategory_id" in old_cols else "1"
        desc_expr = "description" if "description" in old_cols else "''"
        stars_expr = "price_stars" if "price_stars" in old_cols else "0"
        rub_expr = "price_rub" if "price_rub" in old_cols else "0"
        act_expr = "is_active" if "is_active" in old_cols else "1"
        await db.execute(
            f"""
            INSERT INTO products (id, subcategory_id, name, description, price_stars, price_rub, is_active)
            SELECT id, COALESCE({sub_expr}, 1), COALESCE(name, 'Товар'), COALESCE({desc_expr}, ''),
                   COALESCE({stars_expr}, 0), COALESCE({rub_expr}, 0), COALESCE({act_expr}, 1)
            FROM products_legacy_backup
            """
        )
    await db.execute("DROP TABLE IF EXISTS products_legacy_backup;")


async def _ensure_orders_schema(db: aiosqlite.Connection) -> None:
    cur = await db.execute("PRAGMA table_info(orders)")
    cols = {r[1] for r in await cur.fetchall()}
    if not cols:
        return

    if "username" not in cols:
        await db.execute("ALTER TABLE orders ADD COLUMN username TEXT")
    if "method" not in cols:
        await db.execute("ALTER TABLE orders ADD COLUMN method TEXT NOT NULL DEFAULT 'requisites'")
    if "pay_method" not in cols:
        await db.execute("ALTER TABLE orders ADD COLUMN pay_method TEXT NOT NULL DEFAULT 'requisites'")
    if "amount_label" not in cols:
        await db.execute("ALTER TABLE orders ADD COLUMN amount_label TEXT NOT NULL DEFAULT ''")
    if "status" not in cols:
        await db.execute("ALTER TABLE orders ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'")
    if "issued_key" not in cols:
        await db.execute("ALTER TABLE orders ADD COLUMN issued_key TEXT")
    if "created_at" not in cols:
        await db.execute("ALTER TABLE orders ADD COLUMN created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")


async def _ensure_users_schema(db: aiosqlite.Connection) -> None:
    cur = await db.execute("PRAGMA table_info(users)")
    cols = {r[1] for r in await cur.fetchall()}
    if not cols:
        return

    if "username" not in cols:
        await db.execute("ALTER TABLE users ADD COLUMN username TEXT")
    if "first_name" not in cols:
        await db.execute("ALTER TABLE users ADD COLUMN first_name TEXT")
    if "created_at" not in cols:
        await db.execute("ALTER TABLE users ADD COLUMN created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")


async def register_user_if_new(user_id: int, username: Optional[str], first_name: Optional[str]) -> bool:
    clean_uname = (username or "").lstrip("@")
    clean_name = first_name or ""
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_users_schema(db)
        cur = await db.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,))
        exists = await cur.fetchone()
        if exists:
            await db.execute(
                "UPDATE users SET username = ?, first_name = ? WHERE user_id = ?",
                (clean_uname, clean_name, user_id),
            )
            await db.commit()
            return False

        await db.execute(
            "INSERT INTO users (user_id, username, first_name) VALUES (?, ?, ?)",
            (user_id, clean_uname, clean_name),
        )
        await db.commit()
        return True


async def _get_product_ids_for_subcategory(db: aiosqlite.Connection, sid: int) -> list[int]:
    await _ensure_products_schema(db)
    rows = await (
        await db.execute("SELECT id FROM products WHERE subcategory_id = ?", (sid,))
    ).fetchall()
    return [r[0] for r in rows]


async def _get_product_ids_for_category(db: aiosqlite.Connection, cid: int) -> list[int]:
    await _ensure_products_schema(db)
    rows = await (
        await db.execute(
            """
            SELECT p.id FROM products p
            JOIN subcategories s ON s.id = p.subcategory_id
            WHERE s.category_id = ?
            """,
            (cid,),
        )
    ).fetchall()
    return [r[0] for r in rows]


async def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.execute("PRAGMA foreign_keys = ON;")
        await db.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS blocked_users (
                user_id INTEGER PRIMARY KEY,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE
            );

            CREATE TABLE IF NOT EXISTS subcategories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subcategory_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                price_stars INTEGER NOT NULL DEFAULT 0,
                price_rub INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (subcategory_id) REFERENCES subcategories(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS product_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL,
                key_value TEXT NOT NULL,
                is_sold INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                product_id INTEGER NOT NULL,
                method TEXT NOT NULL DEFAULT 'requisites',
                pay_method TEXT NOT NULL DEFAULT 'requisites',
                amount_label TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                issued_key TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        await _ensure_users_schema(db)
        await _ensure_products_schema(db)
        await _ensure_orders_schema(db)

        await db.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('requisites', ?)",
            (DEFAULT_REQUISITES,),
        )
        await db.commit()


async def get_requisites() -> str:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        cur = await db.execute("SELECT value FROM settings WHERE key = 'requisites'")
        row = await cur.fetchone()
        return row[0] if row and row[0].strip() else DEFAULT_REQUISITES


async def set_requisites(text: str) -> None:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('requisites', ?)",
            (text,),
        )
        await db.commit()


async def get_available_key_count(product_id: int) -> int:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM product_keys WHERE product_id = ? AND is_sold = 0",
            (product_id,),
        )
        row = await cur.fetchone()
        return int(row[0]) if row else 0


async def pop_product_key(product_id: int) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            "SELECT id, key_value FROM product_keys WHERE product_id = ? AND is_sold = 0 ORDER BY id ASC LIMIT 1",
            (product_id,),
        )
        row = await cur.fetchone()
        if not row:
            await db.rollback()
            return None
        key_id, key_value = row[0], row[1]
        await db.execute("UPDATE product_keys SET is_sold = 1 WHERE id = ?", (key_id,))
        await db.commit()
        return key_value


async def delete_category_tree(cid: int) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.execute("PRAGMA foreign_keys = OFF;")
        await _ensure_products_schema(db)
        cat_row = await (
            await db.execute("SELECT name FROM categories WHERE id = ?", (cid,))
        ).fetchone()
        if not cat_row:
            return None
        pids = await _get_product_ids_for_category(db, cid)
        for pid in pids:
            await db.execute("DELETE FROM product_keys WHERE product_id = ?", (pid,))
            await db.execute("DELETE FROM products WHERE id = ?", (pid,))
        await db.execute("DELETE FROM subcategories WHERE category_id = ?", (cid,))
        await db.execute("DELETE FROM categories WHERE id = ?", (cid,))
        await db.commit()
        return cat_row[0]


async def delete_subcategory_tree(sid: int) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.execute("PRAGMA foreign_keys = OFF;")
        await _ensure_products_schema(db)
        sub_row = await (
            await db.execute("SELECT name FROM subcategories WHERE id = ?", (sid,))
        ).fetchone()
        if not sub_row:
            return None
        pids = await _get_product_ids_for_subcategory(db, sid)
        for pid in pids:
            await db.execute("DELETE FROM product_keys WHERE product_id = ?", (pid,))
            await db.execute("DELETE FROM products WHERE id = ?", (pid,))
        await db.execute("DELETE FROM subcategories WHERE id = ?", (sid,))
        await db.commit()
        return sub_row[0]


async def delete_product_tree(pid: int) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.execute("PRAGMA foreign_keys = OFF;")
        await _ensure_products_schema(db)
        prod_row = await (
            await db.execute("SELECT name FROM products WHERE id = ?", (pid,))
        ).fetchone()
        if not prod_row:
            return None
        await db.execute("DELETE FROM product_keys WHERE product_id = ?", (pid,))
        await db.execute("DELETE FROM products WHERE id = ?", (pid,))
        await db.commit()
        return prod_row[0]


async def build_cats_delete_markup() -> Optional[InlineKeyboardMarkup]:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        cats = await (await db.execute("SELECT id, name FROM categories ORDER BY id ASC")).fetchall()
    if not cats:
        return None
    rows = [[InlineKeyboardButton(text=f"🗑 {name}", callback_data=f"del_cat:{cid}")] for cid, name in cats]
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_delete_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def build_subcats_delete_markup() -> Optional[InlineKeyboardMarkup]:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        subs = await (
            await db.execute(
                """
                SELECT s.id, c.name, s.name
                FROM subcategories s
                JOIN categories c ON c.id = s.category_id
                ORDER BY c.id ASC, s.id ASC
                """
            )
        ).fetchall()
    if not subs:
        return None
    rows = [
        [InlineKeyboardButton(text=f"🗑 {cname} → {sname}", callback_data=f"del_subcat:{sid}")]
        for sid, cname, sname in subs
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_delete_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def build_prods_delete_markup() -> Optional[InlineKeyboardMarkup]:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        prods = await (await db.execute("SELECT id, name FROM products ORDER BY id ASC")).fetchall()
    if not prods:
        return None
    rows = [[InlineKeyboardButton(text=f"🗑 {name}", callback_data=f"del_prod:{pid}")] for pid, name in prods]
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_delete_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


router = Router()

# ================= КОМАНДЫ И ГЛАВНОЕ МЕНЮ =================
@router.message(CommandStart())
@router.message(Command("cancel"))
async def cmd_start(message: Message, state: FSMContext, bot: Bot) -> None:
    await state.clear()
    user = message.from_user
    name = html.escape(user.first_name) if user and user.first_name else "друг"

    if user and message.text and message.text.startswith("/start"):
        is_new = await register_user_if_new(user.id, user.username, user.first_name)
        if is_new:
            uname_str = f"@{user.username}" if user.username else "без username"
            safe_uname = html.escape(uname_str)
            safe_fname = html.escape(user.first_name or "—")
            notify_text = (
                "👤 <b>Зарегистрирован новый пользователь!</b>\n"
                f"Имя: <b>{safe_fname}</b>\n"
                f"Username: {safe_uname}\n"
                f"ID: <code>{user.id}</code>"
            )
            recipients = await get_admin_recipients(bot)
            for admin_id in recipients:
                try:
                    await bot.send_message(chat_id=admin_id, text=notify_text, parse_mode="HTML")
                except Exception:
                    pass

    text = (
        f"👋 Привет, <b>{name}</b>!\n\n"
        "Добро пожаловать в цифровой магазин.\n"
        "• Оплата через <b>Telegram Stars</b>\n"
        "• Оплата по реквизитам с проверкой скриншота\n"
        "• Моментальная выдача ключа после подтверждения"
    )
    await message.answer(
        text,
        reply_markup=main_menu_kb(user.id, user.username if user else None),
        parse_mode="HTML",
    )


@router.message(Command("ban"))
async def cmd_ban_user(message: Message) -> None:
    user = message.from_user
    if not user or not is_admin(user.id, user.username):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.answer("Использование: <code>/ban 123456789</code>", parse_mode="HTML")
        return
    target_id = int(parts[1].strip())
    await set_user_blocked(target_id, True)
    await message.answer(f"🚫 Пользователь <code>{target_id}</code> заблокирован.", parse_mode="HTML")


@router.message(Command("unban"))
async def cmd_unban_user(message: Message) -> None:
    user = message.from_user
    if not user or not is_admin(user.id, user.username):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.answer("Использование: <code>/unban 123456789</code>", parse_mode="HTML")
        return
    target_id = int(parts[1].strip())
    await set_user_blocked(target_id, False)
    await message.answer(f"✅ Пользователь <code>{target_id}</code> разблокирован.", parse_mode="HTML")


@router.message(Command("admin"))
@router.message(F.text == "⚙️ Админ-панель")
async def open_admin_panel(message: Message, state: FSMContext) -> None:
    await state.clear()
    user = message.from_user
    if not user or not is_admin(user.id, user.username):
        await message.answer("⛔ Эта команда доступна только администратору.")
        return
    await message.answer(
        "<b>⚙️ Админ-панель магазина</b>\nВыбери действие:",
        reply_markup=admin_panel_kb(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "adm_back")
async def adm_back_to_panel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    await callback.message.edit_text(
        "<b>⚙️ Админ-панель магазина</b>\nВыбери действие:",
        reply_markup=admin_panel_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(F.text == "ℹ️ Как купить")
async def how_to_buy(message: Message, state: FSMContext) -> None:
    await state.clear()
    text = (
        "<b>Как оформить заказ:</b>\n"
        "1. Открой <b>Каталог</b>, выбери категорию, подкатегорию и товар.\n"
        "2. Выбери способ оплаты:\n"
        "   • <b>Telegram Stars</b> — оплата в один клик внутри Telegram, ключ выдаётся сразу.\n"
        "   • <b>По реквизитам</b> — переведи сумму, отправь скриншот оплаты боту и дождись подтверждения админа.\n"
        "3. Полученный ключ также можно посмотреть в разделе <b>Мои покупки</b>."
    )
    await message.answer(text, parse_mode="HTML")


@router.message(F.text == "🆘 Поддержка")
async def support(message: Message, state: FSMContext) -> None:
    await state.clear()
    support_label = html.escape(SUPPORT_CONTACT) if SUPPORT_CONTACT else "не задан"
    await message.answer(
        f"Если возник вопрос по заказу — напиши по поводу покупки, указав номер заказа.\nПоддержка: {support_label}",
        parse_mode="HTML",
    )


@router.message(F.text == "📦 Мои покупки")
async def my_purchases(message: Message, state: FSMContext) -> None:
    await state.clear()
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        await _ensure_orders_schema(db)
        cur = await db.execute(
            """
            SELECT o.id, p.name, o.status, o.issued_key, o.amount_label
            FROM orders o
            JOIN products p ON p.id = o.product_id
            WHERE o.user_id = ?
            ORDER BY o.id DESC
            LIMIT 15
            """,
            (message.from_user.id,),
        )
        rows = await cur.fetchall()

    if not rows:
        await message.answer("У тебя пока нет заказов.")
        return

    lines = ["<b>Твои последние заказы:</b>\n"]
    for order_id, prod_name, status, issued_key, amount_label in rows:
        if status == "paid" and issued_key:
            lines.append(f"#{order_id} — <b>{prod_name}</b> ({amount_label})\nКлюч: <code>{issued_key}</code>")
        elif status == "pending":
            lines.append(f"#{order_id} — <b>{prod_name}</b> ({amount_label}) — ⏳ на проверке")
        else:
            lines.append(f"#{order_id} — <b>{prod_name}</b> ({amount_label}) — ❌ отклонён")

    await safe_send_html(message, "\n\n".join(lines), "\n\n".join(lines))


# ================= КАТАЛОГ ДЛЯ ПОКУПАТЕЛЯ =================
@router.message(F.text == "🛍 Каталог")
async def show_categories(message: Message, state: FSMContext) -> None:
    await state.clear()
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        cur = await db.execute("SELECT id, name FROM categories ORDER BY id ASC")
        cats = await cur.fetchall()

    if not cats:
        await message.answer("Каталог пока пуст. Загляни позже.")
        return

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"📁 {name}", callback_data=f"cat:{cid}")]
            for cid, name in cats
        ]
    )
    await message.answer("<b>Выбери категорию:</b>", reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("cat:"))
async def show_subcategories(callback: CallbackQuery) -> None:
    cat_id = int(callback.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        cur_cat = await db.execute("SELECT name FROM categories WHERE id = ?", (cat_id,))
        cat_row = await cur_cat.fetchone()
        cur_sub = await db.execute(
            "SELECT id, name FROM subcategories WHERE category_id = ? ORDER BY id ASC",
            (cat_id,),
        )
        subs = await cur_sub.fetchall()

    if not cat_row:
        await callback.answer("Категория не найдена", show_alert=True)
        return

    if not subs:
        await callback.answer("В этой категории пока нет подкатегорий", show_alert=True)
        return

    buttons = [
        [InlineKeyboardButton(text=f"📂 {name}", callback_data=f"subcat:{sid}")]
        for sid, name in subs
    ]
    buttons.append([InlineKeyboardButton(text="⬅️ Назад к категориям", callback_data="back_cats")])

    await callback.message.edit_text(
        f"Категория: <b>{cat_row[0]}</b>\nВыбери подкатегорию:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "back_cats")
async def back_to_cats(callback: CallbackQuery) -> None:
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        cur = await db.execute("SELECT id, name FROM categories ORDER BY id ASC")
        cats = await cur.fetchall()

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"📁 {name}", callback_data=f"cat:{cid}")]
            for cid, name in cats
        ]
    )
    await callback.message.edit_text("<b>Выбери категорию:</b>", reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("subcat:"))
async def show_products(callback: CallbackQuery) -> None:
    sub_id = int(callback.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        cur_sub = await db.execute(
            "SELECT category_id, name FROM subcategories WHERE id = ?", (sub_id,)
        )
        sub_row = await cur_sub.fetchone()
        cur_prod = await db.execute(
            "SELECT id, name, price_stars, price_rub FROM products WHERE subcategory_id = ? AND is_active = 1 ORDER BY id ASC",
            (sub_id,),
        )
        prods = await cur_prod.fetchall()

    if not sub_row:
        await callback.answer("Подкатегория не найдена", show_alert=True)
        return

    cat_id, sub_name = sub_row[0], sub_row[1]
    if not prods:
        await callback.answer("В этой подкатегории пока нет активных товаров", show_alert=True)
        return

    buttons = []
    for pid, pname, p_stars, p_rub in prods:
        stock = await get_available_key_count(pid)
        price_parts = []
        if p_stars > 0:
            price_parts.append(f"{p_stars} ⭐")
        if p_rub > 0:
            price_parts.append(f"{p_rub} ₽")
        price_str = " / ".join(price_parts) if price_parts else "по запросу"
        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"{pname} — {price_str} (ост: {stock})",
                    callback_data=f"prod:{pid}",
                )
            ]
        )

    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"cat:{cat_id}")])
    await callback.message.edit_text(
        f"Подкатегория: <b>{sub_name}</b>\nВыбери товар:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("prod:"))
async def product_card(callback: CallbackQuery) -> None:
    prod_id = int(callback.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        cur = await db.execute(
            "SELECT id, subcategory_id, name, description, price_stars, price_rub, is_active FROM products WHERE id = ?",
            (prod_id,),
        )
        prod = await cur.fetchone()

    if not prod or prod[6] != 1:
        await callback.answer("Товар недоступен", show_alert=True)
        return

    _, sub_id, name, desc, p_stars, p_rub, _ = prod
    stock = await get_available_key_count(prod_id)

    buttons = []
    if stock <= 0:
        buttons.append([InlineKeyboardButton(text="❌ Нет в наличии", callback_data="noop")])
    else:
        if p_stars > 0:
            buttons.append(
                [
                    InlineKeyboardButton(
                        text=f"⭐️ Оплатить {p_stars} Stars",
                        callback_data=f"pay_stars:{prod_id}",
                    )
                ]
            )
        if p_rub > 0:
            buttons.append(
                [
                    InlineKeyboardButton(
                        text=f"💳 Оплатить {p_rub} ₽ (по реквизитам)",
                        callback_data=f"pay_req:{prod_id}",
                    )
                ]
            )

    buttons.append([InlineKeyboardButton(text="⬅️ Назад к товарам", callback_data=f"subcat:{sub_id}")])

    text = (
        f"<b>{name}</b>\n\n"
        f"{desc or 'Цифровой товар / ключ доступа.'}\n\n"
        f"В наличии: <b>{stock} шт.</b>\n"
        f"Цена в Stars: <b>{p_stars if p_stars > 0 else '—'}</b>\n"
        f"Цена по реквизитам: <b>{f'{p_rub} ₽' if p_rub > 0 else '—'}</b>"
    )
    await callback.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "noop")
async def noop_cb(callback: CallbackQuery) -> None:
    await callback.answer("Товара сейчас нет в наличии", show_alert=True)


# ================= ОПЛАТА TELEGRAM STARS =================
@router.callback_query(F.data.startswith("pay_stars:"))
async def send_stars_invoice(callback: CallbackQuery, bot: Bot) -> None:
    prod_id = int(callback.data.split(":")[1])
    if await get_available_key_count(prod_id) <= 0:
        await callback.answer("Ключи закончились!", show_alert=True)
        return

    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        cur = await db.execute(
            "SELECT name, description, price_stars FROM products WHERE id = ? AND is_active = 1",
            (prod_id,),
        )
        row = await cur.fetchone()

    if not row or row[2] <= 0:
        await callback.answer("Оплата Stars недоступна для этого товара", show_alert=True)
        return

    name, desc, stars_amount = row
    await callback.answer()
    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title=name[:32],
        description=(desc or name)[:255],
        payload=f"stars_prod:{prod_id}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=name[:32], amount=stars_amount)],
    )


@router.pre_checkout_query()
async def on_pre_checkout(pre_checkout_query: PreCheckoutQuery) -> None:
    payload = pre_checkout_query.invoice_payload
    if payload.startswith("stars_prod:"):
        prod_id = int(payload.split(":")[1])
        if await get_available_key_count(prod_id) <= 0:
            await pre_checkout_query.answer(
                ok=False, error_message="К сожалению, ключи только что закончились."
            )
            return
    await pre_checkout_query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_stars_payment(message: Message) -> None:
    sp = message.successful_payment
    if not sp or not sp.invoice_payload.startswith("stars_prod:"):
        return

    prod_id = int(sp.invoice_payload.split(":")[1])
    key_val = await pop_product_key(prod_id)

    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        await _ensure_orders_schema(db)
        cur = await db.execute("SELECT name FROM products WHERE id = ?", (prod_id,))
        prod_row = await cur.fetchone()
        prod_name = prod_row[0] if prod_row else f"Товар #{prod_id}"

        status = "paid" if key_val else "out_of_stock"
        c_ord = await db.execute(
            """
            INSERT INTO orders (user_id, username, product_id, method, pay_method, amount_label, status, issued_key)
            VALUES (?, ?, ?, 'stars', 'stars', ?, ?, ?)
            """,
            (
                message.from_user.id,
                message.from_user.username or "",
                prod_id,
                f"{sp.total_amount} ⭐",
                status,
                key_val,
            ),
        )
        order_id = c_ord.lastrowid
        await db.commit()

    if key_val:
        await message.answer(
            f"✅ Оплата Stars прошла успешно! Заказ <b>#{order_id}</b>\n"
            f"Товар: <b>{prod_name}</b>\n"
            f"Ваш ключ:\n<code>{key_val}</code>",
            parse_mode="HTML",
        )
    else:
        await message.answer(
            f"⚠️ Оплата получена (заказ <b>#{order_id}</b>), но ключи временно закончились. "
            "Напиши в поддержку — выдадим вручную.",
            parse_mode="HTML",
        )


# ================= ПОЛУАВТОМАТ ПО РЕКВИЗИТАМ =================
@router.callback_query(F.data.startswith("pay_req:"))
async def start_requisites_payment(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        prod_id = int(callback.data.split(":", 1)[1])
        if await get_available_key_count(prod_id) <= 0:
            await callback.answer("Товара нет в наличии", show_alert=True)
            return

        async with aiosqlite.connect(DB_PATH, timeout=15) as db:
            await _ensure_products_schema(db)
            await _ensure_orders_schema(db)
            cur = await db.execute(
                "SELECT name, price_rub FROM products WHERE id = ? AND is_active = 1", (prod_id,)
            )
            row = await cur.fetchone()

        if not row or row[1] <= 0:
            await callback.answer("Оплата по реквизитам недоступна", show_alert=True)
            return

        prod_name, price_rub = row
        req_text = await get_requisites()

        async with aiosqlite.connect(DB_PATH, timeout=15) as db:
            await _ensure_orders_schema(db)
            c_ord = await db.execute(
                """
                INSERT INTO orders (user_id, username, product_id, method, pay_method, amount_label, status)
                VALUES (?, ?, ?, 'requisites', 'requisites', ?, 'pending')
                """,
                (
                    callback.from_user.id,
                    callback.from_user.username or "",
                    prod_id,
                    f"{price_rub} ₽",
                ),
            )
            order_id = c_ord.lastrowid
            await db.commit()

        order_screenshot_counts[order_id] = 0
        await state.set_state(BuyerStates.waiting_screenshot)
        await state.update_data(order_id=order_id, prod_id=prod_id, prod_name=prod_name, price_rub=price_rub)

        await callback.answer()
        html_msg = (
            f"🧾 Заказ <b>#{order_id}</b> — <b>{prod_name}</b>\n"
            f"Сумма к оплате: <b>{price_rub} ₽</b>\n\n"
            f"{req_text}\n\n"
            f"📸 Пришли сюда <b>скриншот оплаты</b> (до {MAX_SCREENSHOTS_PER_ORDER} фото на заказ).\n"
            "Для отмены отправь /cancel."
        )
        plain_msg = (
            f"Заказ #{order_id} — {prod_name}\n"
            f"Сумма к оплате: {price_rub} ₽\n\n"
            f"{req_text}\n\n"
            f"Пришли сюда скриншот оплаты (до {MAX_SCREENSHOTS_PER_ORDER} фото на заказ).\n"
            "Для отмены отправь /cancel."
        )
        await safe_send_html(callback.message, html_msg, plain_msg)
    except Exception as exc:
        await callback.answer(f"Ошибка реквизитов: {exc}", show_alert=True)


@router.message(BuyerStates.waiting_screenshot, F.photo)
async def receive_payment_screenshot(message: Message, state: FSMContext, bot: Bot) -> None:
    user_id = message.from_user.id
    now = time.monotonic()
    last_ts = last_screenshot_ts.get(user_id, 0.0)
    if now - last_ts < SCREENSHOT_COOLDOWN_SEC:
        left = int(SCREENSHOT_COOLDOWN_SEC - (now - last_ts)) + 1
        await message.answer(f"⏳ Подожди {left} сек. перед следующей отправкой скриншота.")
        return

    data = await state.get_data()
    order_id = data["order_id"]
    sent_count = order_screenshot_counts.get(order_id, 0)
    if sent_count >= MAX_SCREENSHOTS_PER_ORDER:
        await message.answer(
            f"⚠️ По заказу <b>#{order_id}</b> уже отправлено максимум скриншотов ({MAX_SCREENSHOTS_PER_ORDER}). "
            "Дождись проверки администратором.",
            parse_mode="HTML",
        )
        return

    last_screenshot_ts[user_id] = now
    order_screenshot_counts[order_id] = sent_count + 1

    prod_name = data["prod_name"]
    price_rub = data["price_rub"]
    await state.clear()

    photo = message.photo[-1]
    uname = f"@{message.from_user.username}" if message.from_user.username else "без username"

    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Подтвердить и выдать ключ",
                    callback_data=f"ord_ok:{order_id}",
                ),
                InlineKeyboardButton(
                    text="❌ Отменить заказ",
                    callback_data=f"ord_no:{order_id}",
                ),
            ]
        ]
    )

    caption = (
        f"🔔 <b>Новая оплата по реквизитам!</b>\n"
        f"Заказ: <b>#{order_id}</b>\n"
        f"Покупатель: {uname} (ID: <code>{message.from_user.id}</code>)\n"
        f"Товар: <b>{prod_name}</b>\n"
        f"Сумма: <b>{price_rub} ₽</b>"
    )

    recipients = await get_admin_recipients(bot)
    sent_any = False
    for admin_id in recipients:
        try:
            await bot.send_photo(
                chat_id=admin_id,
                photo=photo.file_id,
                caption=caption,
                reply_markup=admin_kb,
                parse_mode="HTML",
            )
            sent_any = True
        except Exception:
            pass

    if sent_any:
        await message.answer(
            f"⏳ Скриншот по заказу <b>#{order_id}</b> отправлен на проверку. Ожидай подтверждения.",
            parse_mode="HTML",
        )
    else:
        await message.answer(
            "⚠️ Не удалось отправить заявку администратору (убедись, что администраторы хотя бы раз запускали бота)."
        )


@router.message(BuyerStates.waiting_screenshot)
async def screenshot_wrong_type(message: Message) -> None:
    await message.answer(
        "Пожалуйста, отправь именно <b>скриншот (фото)</b> оплаты или нажми /cancel.",
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("ord_ok:"))
async def admin_confirm_order(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id, user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return

    order_id = int(callback.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        await _ensure_orders_schema(db)
        cur = await db.execute(
            """
            SELECT o.user_id, o.product_id, o.status, p.name
            FROM orders o
            JOIN products p ON p.id = o.product_id
            WHERE o.id = ?
            """,
            (order_id,),
        )
        row = await cur.fetchone()

    if not row:
        await callback.answer("Заказ не найден", show_alert=True)
        return

    buyer_id, prod_id, status, prod_name = row
    if status != "pending":
        await callback.answer(f"Заказ уже обработан ({status})", show_alert=True)
        return

    key_val = await pop_product_key(prod_id)
    if not key_val:
        await callback.answer("В базе нет свободных ключей для этого товара! Сначала загрузи ключи.", show_alert=True)
        return

    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.execute(
            "UPDATE orders SET status = 'paid', issued_key = ? WHERE id = ?",
            (key_val, order_id),
        )
        await db.commit()

    try:
        await bot.send_message(
            chat_id=buyer_id,
            text=(
                f"✅ Оплата по заказу <b>#{order_id}</b> подтверждена!\n"
                f"Товар: <b>{prod_name}</b>\n"
                f"Ваш ключ:\n<code>{key_val}</code>"
            ),
            parse_mode="HTML",
        )
    except Exception:
        pass

    new_caption = (callback.message.caption or "") + "\n\n✅ <b>ПОДТВЕРЖДЁН</b> (ключ выдан)"
    await callback.message.edit_caption(caption=new_caption, parse_mode="HTML")
    await callback.answer("Ключ выдан покупателю!")


@router.callback_query(F.data.startswith("ord_no:"))
async def admin_reject_order(callback: CallbackQuery, bot: Bot) -> None:
    user = callback.from_user
    if not user or not is_admin(user.id, user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return

    order_id = int(callback.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_orders_schema(db)
        cur = await db.execute(
            "SELECT user_id, status FROM orders WHERE id = ?", (order_id,)
        )
        row = await cur.fetchone()

    if not row:
        await callback.answer("Заказ не найден", show_alert=True)
        return

    buyer_id, status = row
    if status != "pending":
        await callback.answer(f"Заказ уже обработан ({status})", show_alert=True)
        return

    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.execute("UPDATE orders SET status = 'rejected' WHERE id = ?", (order_id,))
        await db.commit()

    try:
        await bot.send_message(
            chat_id=buyer_id,
            text=(
                f"❌ Оплата по заказу <b>#{order_id}</b> не подтверждена.\n"
                "Товар не выдан. Если считаешь, что произошла ошибка — обратись в поддержку."
            ),
            parse_mode="HTML",
        )
    except Exception:
        pass

    new_caption = (callback.message.caption or "") + "\n\n❌ <b>ОТКЛОНЁН</b> (товар не выдан)"
    await callback.message.edit_caption(caption=new_caption, parse_mode="HTML")
    await callback.answer("Заказ отклонён")


# ================= АДМИН-ПАНЕЛЬ: ДОБАВЛЕНИЕ И НАСТРОЙКИ =================
@router.callback_query(F.data == "adm_req")
async def adm_set_req_start(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    current = await get_requisites()
    await state.set_state(AdminStates.set_requisites)
    await safe_send_html(
        callback.message,
        f"Текущие реквизиты:\n{current}\n\nОтправь новый текст реквизитов (или /cancel):",
        f"Текущие реквизиты:\n{current}\n\nОтправь новый текст реквизитов (или /cancel):",
    )
    await callback.answer()


@router.message(AdminStates.set_requisites)
async def adm_set_req_save(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if not text:
        await message.answer("Текст реквизитов не может быть пустым. Отправь текст или /cancel:")
        return
    await set_requisites(text)
    await state.clear()
    await message.answer("✅ Реквизиты обновлены!", reply_markup=admin_panel_kb())


@router.callback_query(F.data == "adm_add_cat")
async def adm_add_cat_start(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    await state.set_state(AdminStates.add_category)
    await callback.message.answer("Введи название новой категории (или /cancel):")
    await callback.answer()


@router.message(AdminStates.add_category)
async def adm_add_cat_save(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if not name:
        await message.answer("Название не может быть пустым. Введи название категории:")
        return
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15) as db:
            await db.execute("INSERT INTO categories (name) VALUES (?)", (name,))
            await db.commit()
        await state.clear()
        await message.answer(f"✅ Категория <b>{name}</b> добавлена!", reply_markup=admin_panel_kb(), parse_mode="HTML")
    except sqlite3.IntegrityError:
        await message.answer("Такая категория уже существует. Введи другое название:")


@router.callback_query(F.data == "adm_add_subcat")
async def adm_add_subcat_pick_cat(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        cur = await db.execute("SELECT id, name FROM categories ORDER BY id ASC")
        cats = await cur.fetchall()
    if not cats:
        await callback.answer("Сначала создай хотя бы одну категорию!", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=name, callback_data=f"addsub_cat:{cid}")]
            for cid, name in cats
        ]
    )
    await callback.message.answer("Выбери категорию для подкатегории:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("addsub_cat:"))
async def adm_add_subcat_name_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    cat_id = int(callback.data.split(":")[1])
    await state.update_data(cat_id=cat_id)
    await state.set_state(AdminStates.add_subcategory_name)
    await callback.message.answer("Введи название подкатегории (или /cancel):")
    await callback.answer()


@router.message(AdminStates.add_subcategory_name)
async def adm_add_subcat_save(message: Message, state: FSMContext) -> None:
    sub_name = (message.text or "").strip()
    if not sub_name:
        await message.answer("Название не может быть пустым. Введи название подкатегории:")
        return
    data = await state.get_data()
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.execute(
            "INSERT INTO subcategories (category_id, name) VALUES (?, ?)",
            (data["cat_id"], sub_name),
        )
        await db.commit()
    await state.clear()
    await message.answer(f"✅ Подкатегория <b>{sub_name}</b> добавлена!", reply_markup=admin_panel_kb(), parse_mode="HTML")


@router.callback_query(F.data == "adm_add_prod")
async def adm_add_prod_pick_subcat(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        cur = await db.execute(
            """
            SELECT s.id, c.name, s.name
            FROM subcategories s
            JOIN categories c ON c.id = s.category_id
            ORDER BY c.id ASC, s.id ASC
            """
        )
        subs = await cur.fetchall()
    if not subs:
        await callback.answer("Сначала создай категорию и подкатегорию!", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"{cname} → {sname}", callback_data=f"addprod_sub:{sid}")]
            for sid, cname, sname in subs
        ]
    )
    await callback.message.answer("Выбери подкатегорию для нового товара:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("addprod_sub:"))
async def adm_add_prod_name(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    sub_id = int(callback.data.split(":")[1])
    await state.update_data(sub_id=sub_id)
    await state.set_state(AdminStates.add_product_name)
    await callback.message.answer("Введи название товара (или /cancel):")
    await callback.answer()


@router.message(AdminStates.add_product_name)
async def adm_add_prod_desc(message: Message, state: FSMContext) -> None:
    prod_name = (message.text or "").strip()
    if not prod_name:
        await message.answer("Название не может быть пустым. Введи название товара:")
        return
    await state.update_data(prod_name=prod_name)
    await state.set_state(AdminStates.add_product_desc)
    await message.answer("Введи описание товара (или отправь <code>-</code> чтобы оставить пустым):", parse_mode="HTML")


@router.message(AdminStates.add_product_desc)
async def adm_add_prod_stars(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    desc = "" if raw == "-" else raw
    await state.update_data(prod_desc=desc)
    await state.set_state(AdminStates.add_product_stars)
    await message.answer("Введи цену в <b>Telegram Stars</b> (целое число, <code>0</code> если оплата Stars не нужна):", parse_mode="HTML")


@router.message(AdminStates.add_product_stars)
async def adm_add_prod_rub(message: Message, state: FSMContext) -> None:
    parsed_stars = _parse_non_negative_int(message.text)
    if parsed_stars is None:
        await message.answer("Введи целое число (например: <code>50</code> или <code>0</code>).", parse_mode="HTML")
        return
    await state.update_data(price_stars=parsed_stars)
    await state.set_state(AdminStates.add_product_rub)
    await message.answer("Введи цену в <b>рублях</b> для оплаты по реквизитам (целое число, <code>0</code> если не нужно):", parse_mode="HTML")


@router.message(AdminStates.add_product_rub)
async def adm_add_prod_save(message: Message, state: FSMContext) -> None:
    price_rub = _parse_non_negative_int(message.text)
    if price_rub is None:
        await message.answer(
            "Введи цену в рублях целым числом — например: <code>199</code> или <code>0</code>.",
            parse_mode="HTML",
        )
        return

    data = await state.get_data()
    if "sub_id" not in data or "prod_name" not in data or "price_stars" not in data:
        await state.clear()
        await message.answer(
            "⚠️ Шаг создания товара сбился. Нажми <b>➕ + Товар</b> ещё раз.",
            reply_markup=admin_panel_kb(),
            parse_mode="HTML",
        )
        return

    price_stars = data["price_stars"]
    if price_stars <= 0 and price_rub <= 0:
        await message.answer(
            "Укажи хотя бы одну цену больше 0 (в Stars или в рублях) — например: <code>199</code>.",
            parse_mode="HTML",
        )
        return

    try:
        async with aiosqlite.connect(DB_PATH, timeout=15) as db:
            await _ensure_products_schema(db)
            await db.execute(
                """
                INSERT INTO products (subcategory_id, name, description, price_stars, price_rub, is_active)
                VALUES (?, ?, ?, ?, ?, 1)
                """,
                (data["sub_id"], data["prod_name"], data.get("prod_desc", ""), price_stars, price_rub),
            )
            await db.commit()
    except Exception as exc:
        await message.answer(f"❌ Ошибка при сохранении товара в базу: <code>{exc}</code>", parse_mode="HTML")
        return

    await state.clear()
    await message.answer(
        f"✅ Товар <b>{data['prod_name']}</b> создан (⭐ {price_stars} / ₽ {price_rub})!\n"
        "Теперь можешь загрузить ключи через кнопку <b>🔑 Загрузить ключи</b>.",
        reply_markup=admin_panel_kb(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "adm_load_keys")
async def adm_load_keys_pick_prod(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        cur = await db.execute("SELECT id, name FROM products ORDER BY id ASC")
        prods = await cur.fetchall()
    if not prods:
        await callback.answer("Сначала добавь товар!", show_alert=True)
        return

    buttons = []
    for pid, pname in prods:
        cnt = await get_available_key_count(pid)
        buttons.append([InlineKeyboardButton(text=f"{pname} (ост: {cnt})", callback_data=f"loadkeys_prod:{pid}")])

    await callback.message.answer(
        "Выбери товар, для которого загружаешь ключи:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("loadkeys_prod:"))
async def adm_load_keys_text_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    prod_id = int(callback.data.split(":")[1])
    await state.update_data(key_prod_id=prod_id)
    await state.set_state(AdminStates.load_keys_text)
    await callback.message.answer(
        "Отправь ключи — <b>каждый новый ключ с новой строки</b>.\n"
        "Пустые строки будут проигнорированы.\nДля отмены: /cancel",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminStates.load_keys_text)
async def adm_load_keys_save(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    prod_id = data["key_prod_id"]

    lines = [line.strip() for line in (message.text or "").splitlines() if line.strip()]
    if not lines:
        await message.answer("Не найдено ни одной непустой строки. Введи ключи (каждый с новой строки):")
        return

    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await db.executemany(
            "INSERT INTO product_keys (product_id, key_value, is_sold) VALUES (?, ?, 0)",
            [(prod_id, k) for k in lines],
        )
        await db.commit()

    total_now = await get_available_key_count(prod_id)
    await state.clear()
    await message.answer(
        f"✅ Загружено ключей: <b>{len(lines)} шт.</b>\n"
        f"Всего доступно по товару: <b>{total_now} шт.</b>",
        reply_markup=admin_panel_kb(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "adm_edit_price")
async def adm_edit_price_pick(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        cur = await db.execute("SELECT id, name, price_stars, price_rub FROM products ORDER BY id ASC")
        prods = await cur.fetchall()
    if not prods:
        await callback.answer("Товаров пока нет", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"{name} (⭐{st} / ₽{rb})", callback_data=f"editprice_prod:{pid}")]
            for pid, name, st, rb in prods
        ]
    )
    await callback.message.answer("Выбери товар для изменения цены:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("editprice_prod:"))
async def adm_edit_price_stars(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    prod_id = int(callback.data.split(":")[1])
    await state.update_data(edit_prod_id=prod_id)
    await state.set_state(AdminStates.edit_price_stars)
    await callback.message.answer("Введи новую цену в <b>Telegram Stars</b> (целое число, <code>0</code> — отключить):", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.edit_price_stars)
async def adm_edit_price_rub(message: Message, state: FSMContext) -> None:
    parsed_stars = _parse_non_negative_int(message.text)
    if parsed_stars is None:
        await message.answer("Введи целое число:")
        return
    await state.update_data(new_stars=parsed_stars)
    await state.set_state(AdminStates.edit_price_rub)
    await message.answer("Введи новую цену в <b>рублях</b> (целое число, <code>0</code> — отключить):", parse_mode="HTML")


@router.message(AdminStates.edit_price_rub)
async def adm_edit_price_save(message: Message, state: FSMContext) -> None:
    new_rub = _parse_non_negative_int(message.text)
    if new_rub is None:
        await message.answer(
            "Введи цену в рублях целым числом — например: <code>199</code> или <code>0</code>.",
            parse_mode="HTML",
        )
        return

    data = await state.get_data()
    if "edit_prod_id" not in data or "new_stars" not in data:
        await state.clear()
        await message.answer(
            "⚠️ Шаг изменения цены сбился. Нажми <b>💰 Изменить цену</b> ещё раз.",
            reply_markup=admin_panel_kb(),
            parse_mode="HTML",
        )
        return

    new_stars = data["new_stars"]
    if new_stars <= 0 and new_rub <= 0:
        await message.answer(
            "Хотя бы одна цена должна быть больше 0 — например: <code>199</code>.",
            parse_mode="HTML",
        )
        return

    try:
        async with aiosqlite.connect(DB_PATH, timeout=15) as db:
            await _ensure_products_schema(db)
            await db.execute(
                "UPDATE products SET price_stars = ?, price_rub = ? WHERE id = ?",
                (new_stars, new_rub, data["edit_prod_id"]),
            )
            await db.commit()
    except Exception as exc:
        await message.answer(f"❌ Ошибка при обновлении цены: <code>{exc}</code>", parse_mode="HTML")
        return

    await state.clear()
    await message.answer("✅ Цены обновлены!", reply_markup=admin_panel_kb())


@router.callback_query(F.data == "adm_toggle_prod")
async def adm_toggle_prod_list(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        cur = await db.execute("SELECT id, name, is_active FROM products ORDER BY id ASC")
        prods = await cur.fetchall()
    if not prods:
        await callback.answer("Товаров пока нет", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"{'🟢' if act else '🔴'} {name}",
                    callback_data=f"tprod:{pid}",
                )
            ]
            for pid, name, act in prods
        ]
    )
    await callback.message.answer("Нажми на товар, чтобы скрыть или открыть в каталоге:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("tprod:"))
async def adm_toggle_prod_do(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    prod_id = int(callback.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        cur = await db.execute("SELECT name, is_active FROM products WHERE id = ?", (prod_id,))
        row = await cur.fetchone()
        if not row:
            await callback.answer("Товар не найден", show_alert=True)
            return
        new_act = 0 if row[1] == 1 else 1
        await db.execute("UPDATE products SET is_active = ? WHERE id = ?", (new_act, prod_id))
        await db.commit()
    status_txt = "открыт в каталоге" if new_act else "скрыт из каталога"
    await callback.answer(f"Товар «{row[0]}» {status_txt}", show_alert=True)


@router.callback_query(F.data == "adm_orders")
async def adm_orders_list(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        await _ensure_orders_schema(db)
        cur = await db.execute(
            """
            SELECT o.id, o.user_id, o.username, p.name, o.amount_label, o.status, o.issued_key
            FROM orders o
            LEFT JOIN products p ON p.id = o.product_id
            ORDER BY o.id DESC
            LIMIT 10
            """
        )
        rows = await cur.fetchall()
    if not rows:
        await callback.message.answer("Заказов пока нет.", reply_markup=admin_panel_kb())
        await callback.answer()
        return
    lines = ["<b>📜 Последние 10 заказов:</b>\n"]
    for oid, uid, uname, pname, amt, st, key_v in rows:
        u_str = f"@{uname}" if uname else f"ID {uid}"
        lines.append(
            f"#{oid} | {u_str} | <b>{pname or '—'}</b> | {amt} | <code>{st}</code>"
            + (f"\nКлюч: <code>{key_v}</code>" if key_v else "")
        )
    await safe_send_html(callback.message, "\n\n".join(lines), "\n\n".join(lines), reply_markup=admin_panel_kb())
    await callback.answer()


@router.callback_query(F.data == "adm_stock")
async def adm_show_stock(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        cur = await db.execute(
            """
            SELECT p.id, c.name, s.name, p.name, p.price_stars, p.price_rub, p.is_active
            FROM products p
            JOIN subcategories s ON s.id = p.subcategory_id
            JOIN categories c ON c.id = s.category_id
            ORDER BY p.id ASC
            """
        )
        rows = await cur.fetchall()

    if not rows:
        await callback.message.answer("Товаров пока нет.", reply_markup=admin_panel_kb())
        await callback.answer()
        return

    lines = ["<b>📊 Товары и остатки:</b>\n"]
    for pid, cname, sname, pname, p_stars, p_rub, act in rows:
        cnt = await get_available_key_count(pid)
        mark = "🟢" if act else "🔴"
        lines.append(f"{mark} <b>{pname}</b> ({cname} / {sname}) — <b>{cnt} шт.</b> | ⭐ {p_stars} | ₽ {p_rub}")

    await callback.message.answer("\n".join(lines), reply_markup=admin_panel_kb(), parse_mode="HTML")
    await callback.answer()


# ================= АДМИН-ПАНЕЛЬ: УДАЛЕНИЕ =================
@router.callback_query(F.data == "adm_delete_menu")
async def adm_delete_menu(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    await callback.message.edit_text(
        "<b>🗑 Меню удаления</b>\nВыбери, что нужно удалить:",
        reply_markup=delete_menu_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "del_pick_cat")
async def del_pick_cat(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    kb = await build_cats_delete_markup()
    if not kb:
        await callback.answer("Категорий нет", show_alert=True)
        return
    await callback.message.edit_text(
        "Выбери категорию для удаления (удалятся подкатегории, товары и ключи внутри):",
        reply_markup=kb,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("del_cat:"))
async def del_cat_do(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    try:
        cid = int(callback.data.split(":", 1)[1])
        cat_name = await delete_category_tree(cid)
        if cat_name is None:
            await callback.answer("Категория уже удалена или не найдена", show_alert=True)
        else:
            await callback.answer(f"Категория «{cat_name}» удалена", show_alert=True)
        updated_kb = await build_cats_delete_markup()
        if updated_kb:
            await callback.message.edit_text(
                "Выбери категорию для удаления (удалятся подкатегории, товары и ключи внутри):",
                reply_markup=updated_kb,
            )
        else:
            await callback.message.edit_text(
                "<b>🗑 Меню удаления</b>\nКатегорий больше нет. Выбери, что нужно удалить:",
                reply_markup=delete_menu_kb(),
                parse_mode="HTML",
            )
    except Exception as exc:
        await callback.answer(f"Ошибка удаления: {exc}", show_alert=True)


@router.callback_query(F.data == "del_pick_subcat")
async def del_pick_subcat(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    kb = await build_subcats_delete_markup()
    if not kb:
        await callback.answer("Подкатегорий нет", show_alert=True)
        return
    await callback.message.edit_text(
        "Выбери подкатегорию для удаления (удалятся её товары и ключи):",
        reply_markup=kb,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("del_subcat:"))
async def del_subcat_do(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    try:
        sid = int(callback.data.split(":", 1)[1])
        sub_name = await delete_subcategory_tree(sid)
        if sub_name is None:
            await callback.answer("Подкатегория уже удалена или не найдена", show_alert=True)
        else:
            await callback.answer(f"Подкатегория «{sub_name}» удалена", show_alert=True)
        updated_kb = await build_subcats_delete_markup()
        if updated_kb:
            await callback.message.edit_text(
                "Выбери подкатегорию для удаления (удалятся её товары и ключи):",
                reply_markup=updated_kb,
            )
        else:
            await callback.message.edit_text(
                "<b>🗑 Меню удаления</b>\nПодкатегорий больше нет. Выбери, что нужно удалить:",
                reply_markup=delete_menu_kb(),
                parse_mode="HTML",
            )
    except Exception as exc:
        await callback.answer(f"Ошибка удаления: {exc}", show_alert=True)


@router.callback_query(F.data == "del_pick_prod")
async def del_pick_prod(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    kb = await build_prods_delete_markup()
    if not kb:
        await callback.answer("Товаров нет", show_alert=True)
        return
    await callback.message.edit_text(
        "Выбери товар для удаления (удалятся и его ключи):",
        reply_markup=kb,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("del_prod:"))
async def del_prod_do(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    try:
        pid = int(callback.data.split(":", 1)[1])
        prod_name = await delete_product_tree(pid)
        if prod_name is None:
            await callback.answer("Товар уже удалён или не найден", show_alert=True)
        else:
            await callback.answer(f"Товар «{prod_name}» удалён", show_alert=True)
        updated_kb = await build_prods_delete_markup()
        if updated_kb:
            await callback.message.edit_text(
                "Выбери товар для удаления (удалятся и его ключи):",
                reply_markup=updated_kb,
            )
        else:
            await callback.message.edit_text(
                "<b>🗑 Меню удаления</b>\nТоваров больше нет. Выбери, что нужно удалить:",
                reply_markup=delete_menu_kb(),
                parse_mode="HTML",
            )
    except Exception as exc:
        await callback.answer(f"Ошибка удаления: {exc}", show_alert=True)


@router.callback_query(F.data == "del_pick_keys")
async def del_pick_keys(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH, timeout=15) as db:
        await _ensure_products_schema(db)
        prods = await (await db.execute("SELECT id, name FROM products ORDER BY id ASC")).fetchall()
    if not prods:
        await callback.answer("Товаров нет", show_alert=True)
        return
    rows = []
    for pid, name in prods:
        cnt = await get_available_key_count(pid)
        rows.append([InlineKeyboardButton(text=f"🗑 {name} (свободно: {cnt})", callback_data=f"del_keys:{pid}")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="adm_delete_menu")])
    await callback.message.edit_text(
        "Выбери товар, у которого нужно удалить все свободные ключи:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("del_keys:"))
async def del_keys_do(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    try:
        pid = int(callback.data.split(":", 1)[1])
        async with aiosqlite.connect(DB_PATH, timeout=15) as db:
            cur = await db.execute("DELETE FROM product_keys WHERE product_id = ? AND is_sold = 0", (pid,))
            await db.commit()
        await callback.answer(f"Удалено ключей: {cur.rowcount}", show_alert=True)
        await callback.message.answer(f"✅ Удалено свободных ключей: <b>{cur.rowcount}</b>", reply_markup=admin_panel_kb(), parse_mode="HTML")
    except Exception as exc:
        await callback.answer(f"Ошибка удаления: {exc}", show_alert=True)


async def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("Не задан токен бота")

    await init_db()
    bot = Bot(token=BOT_TOKEN)
    await bot.delete_webhook(drop_pending_updates=False)
    dp = Dispatcher()
    dp.update.middleware(GuardMiddleware())
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
