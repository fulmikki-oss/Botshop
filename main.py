import asyncio
import logging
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
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
)

BOT_TOKEN = "9129924565:AAEe4ay3NGhsCdijauzzFIBdF49KdqKiwHk"
ADMIN_USERNAME = "gg24mk"
SUPPORT_CONTACT = "@gg24mk"

DATA_DIR = Path("/data") if Path("/data").exists() else Path(".")
DB_PATH = str(DATA_DIR / "shop.db")

BTN_CATALOG = "🛍 Каталог"
BTN_ORDERS = "📦 Мои покупки"
BTN_HOW_TO_BUY = "ℹ️ Как купить"
BTN_SUPPORT = "🆘 Поддержка"
BTN_ADMIN = "⚙️ Админ-панель"

logging.basicConfig(level=logging.INFO)
router = Router()


class AdminStates(StatesGroup):
    add_category = State()
    add_subcat_pick_cat = State()
    add_subcat_name = State()
    add_prod_pick_cat = State()
    add_prod_pick_subcat = State()
    add_prod_details = State()
    add_keys_pick_prod = State()
    add_keys_values = State()
    edit_price_pick_prod = State()
    edit_price_values = State()
    set_requisites = State()


class ManualPayStates(StatesGroup):
    wait_receipt = State()


def is_admin(user) -> bool:
    if not user:
        return False
    return (user.username or "").lower() == ADMIN_USERNAME.lower()


def main_reply_kb(admin: bool) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=BTN_CATALOG), KeyboardButton(text=BTN_ORDERS)],
        [KeyboardButton(text=BTN_HOW_TO_BUY), KeyboardButton(text=BTN_SUPPORT)],
    ]
    if admin:
        rows.append([KeyboardButton(text=BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def admin_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📁 + Категория", callback_data="adm:add_cat"),
                InlineKeyboardButton(text="📂 + Подкатегория", callback_data="adm:add_subcat"),
            ],
            [
                InlineKeyboardButton(text="➕ + Товар", callback_data="adm:add_prod"),
                InlineKeyboardButton(text="🔑 Загрузить ключи", callback_data="adm:add_keys"),
            ],
            [
                InlineKeyboardButton(text="📊 Товары и остатки", callback_data="adm:stock"),
                InlineKeyboardButton(text="💰 Изменить цену", callback_data="adm:edit_price"),
            ],
            [
                InlineKeyboardButton(text="👁 Скрыть / открыть", callback_data="adm:toggle_prod"),
                InlineKeyboardButton(text="📦 Заказы", callback_data="adm:orders"),
            ],
            [
                InlineKeyboardButton(text="💳 Реквизиты", callback_data="adm:requisites"),
                InlineKeyboardButton(text="🗑 Удалить", callback_data="adm:delete_menu"),
            ],
        ]
    )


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
            CREATE TABLE IF NOT EXISTS subcategories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                FOREIGN KEY (category_id) REFERENCES categories(id)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category_id INTEGER NOT NULL,
                subcategory_id INTEGER,
                title TEXT NOT NULL,
                price_stars INTEGER NOT NULL,
                price_rub INTEGER NOT NULL,
                is_hidden INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (category_id) REFERENCES categories(id),
                FOREIGN KEY (subcategory_id) REFERENCES subcategories(id)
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
                username TEXT,
                product_id INTEGER NOT NULL,
                method TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                delivered_key TEXT
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        await db.execute(
            """
            INSERT OR IGNORE INTO settings (key, value)
            VALUES ('requisites', 'Реквизиты не заданы. Укажите их в Админ-панели -> Реквизиты.')
            """
        )
        await db.commit()


async def get_requisites(db: aiosqlite.Connection) -> str:
    async with db.execute("SELECT value FROM settings WHERE key = 'requisites'") as cur:
        row = await cur.fetchone()
    return row[0] if row else "Реквизиты не заданы."


async def send_catalog(target: Message | CallbackQuery) -> None:
    msg = target.message if isinstance(target, CallbackQuery) else target
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id, name FROM categories ORDER BY id") as cur:
            cats = await cur.fetchall()
    if not cats:
        await msg.answer("Категорий пока нет.")
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"📁 {name}", callback_data=f"cat:{cid}")]
            for cid, name in cats
        ]
    )
    await msg.answer("Выберите категорию:", reply_markup=kb)


async def send_orders(message: Message) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT o.id, p.title, o.method, o.status, o.delivered_key
            FROM orders o
            LEFT JOIN products p ON p.id = o.product_id
            WHERE o.user_id = ?
            ORDER BY o.id DESC
            LIMIT 15
            """,
            (message.from_user.id,),
        ) as cur:
            rows = await cur.fetchall()
    if not rows:
        await message.answer("У вас пока нет покупок.")
        return
    blocks = []
    for oid, title, method, status, key_val in rows:
        key_line = f"\nКлюч: <code>{key_val}</code>" if key_val else ""
        blocks.append(f"#{oid} — {title or 'Товар'} [{method} / {status}]{key_line}")
    await message.answer("\n\n".join(blocks), parse_mode="HTML")


async def send_admin_panel(target: Message | CallbackQuery) -> None:
    user = target.from_user
    msg = target.message if isinstance(target, CallbackQuery) else target
    if not is_admin(user):
        await msg.answer("Нет доступа.")
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cats_cnt = (await (await db.execute("SELECT COUNT(*) FROM categories")).fetchone())[0]
        prods_cnt = (await (await db.execute("SELECT COUNT(*) FROM products")).fetchone())[0]
        keys_cnt = (
            await (await db.execute("SELECT COUNT(*) FROM keys_stock WHERE is_sold = 0")).fetchone()
        )[0]
    await msg.answer(
        f"<b>Админ-панель</b>\n"
        f"Категорий: <b>{cats_cnt}</b> | Товаров: <b>{prods_cnt}</b> | Ключей: <b>{keys_cnt}</b>",
        parse_mode="HTML",
        reply_markup=admin_menu_kb(),
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=main_reply_kb(is_admin(message.from_user)))


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(
        f"Добро пожаловать!\nБаза: <code>{DB_PATH}</code>",
        parse_mode="HTML",
        reply_markup=main_reply_kb(is_admin(message.from_user)),
    )


@router.message(F.text == BTN_CATALOG)
async def btn_catalog(message: Message) -> None:
    await send_catalog(message)


@router.message(F.text == BTN_ORDERS)
async def btn_orders(message: Message) -> None:
    await send_orders(message)


@router.message(F.text == BTN_HOW_TO_BUY)
async def btn_how_to_buy(message: Message) -> None:
    await message.answer(
        "<b>Как купить:</b>\n"
        "1. Откройте <b>«🛍 Каталог»</b>, выберите категорию, подкатегорию и товар.\n"
        "2. Оплатите через Stars или по реквизитам.\n"
        "3. Получите ключ и смотрите историю в <b>«📦 Мои покупки»</b>.",
        parse_mode="HTML",
    )


@router.message(F.text == BTN_SUPPORT)
async def btn_support(message: Message) -> None:
    await message.answer(f"Поддержка: {SUPPORT_CONTACT}")


@router.message(F.text == BTN_ADMIN)
async def btn_admin(message: Message) -> None:
    await send_admin_panel(message)


@router.callback_query(F.data.startswith("cat:"))
async def cb_category(callback: CallbackQuery) -> None:
    cid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, name FROM subcategories WHERE category_id = ? ORDER BY id",
            (cid,),
        ) as cur:
            subcats = await cur.fetchall()
        async with db.execute(
            "SELECT id, title, price_stars, price_rub FROM products WHERE category_id = ? AND subcategory_id IS NULL AND is_hidden = 0 ORDER BY id",
            (cid,),
        ) as pcur:
            direct_prods = await pcur.fetchall()

    rows = []
    for sid, sname in subcats:
        rows.append([InlineKeyboardButton(text=f"📂 {sname}", callback_data=f"subcat:{sid}")])
    for pid, title, stars, rub in direct_prods:
        rows.append(
            [InlineKeyboardButton(text=f"{title} — {stars} ⭐ / {rub} ₽", callback_data=f"prod:{pid}")]
        )

    if not rows:
        await callback.message.answer("В этой категории пока пусто.")
        await callback.answer()
        return

    await callback.message.answer("Выберите раздел или товар:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@router.callback_query(F.data.startswith("subcat:"))
async def cb_subcategory(callback: CallbackQuery) -> None:
    sid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, title, price_stars, price_rub FROM products WHERE subcategory_id = ? AND is_hidden = 0 ORDER BY id",
            (sid,),
        ) as cur:
            prods = await cur.fetchall()
        counts = {}
        for pid, _, _, _ in prods:
            row = await (
                await db.execute("SELECT COUNT(*) FROM keys_stock WHERE product_id = ? AND is_sold = 0", (pid,))
            ).fetchone()
            counts[pid] = row[0] if row else 0

    if not prods:
        await callback.message.answer("В этой подкатегории пока нет товаров.")
        await callback.answer()
        return

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"{title} — {stars} ⭐ / {rub} ₽ (ост: {counts[pid]})",
                    callback_data=f"prod:{pid}",
                )
            ]
            for pid, title, stars, rub in prods
        ]
    )
    await callback.message.answer("Выберите товар:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("prod:"))
async def cb_product(callback: CallbackQuery) -> None:
    pid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        row = await (
            await db.execute(
                "SELECT id, title, price_stars, price_rub FROM products WHERE id = ? AND is_hidden = 0",
                (pid,),
            )
        ).fetchone()
        stock = (
            await (
                await db.execute("SELECT COUNT(*) FROM keys_stock WHERE product_id = ? AND is_sold = 0", (pid,))
            ).fetchone()
        )[0]

    if not row:
        await callback.message.answer("Товар не найден.")
        await callback.answer()
        return

    _, title, stars, rub = row
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"⭐ Оплатить {stars} Stars", callback_data=f"pay_stars:{pid}")],
            [InlineKeyboardButton(text=f"💳 Оплатить {rub} ₽ (реквизиты)", callback_data=f"pay_rub:{pid}")],
        ]
    )
    await callback.message.answer(
        f"<b>{title}</b>\nЦена: <b>{stars} ⭐</b> / <b>{rub} ₽</b>\nВ наличии: <b>{stock}</b>",
        parse_mode="HTML",
        reply_markup=kb,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("pay_stars:"))
async def cb_pay_stars(callback: CallbackQuery) -> None:
    pid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        row = await (await db.execute("SELECT title, price_stars FROM products WHERE id = ?", (pid,))).fetchone()
        stock = (
            await (
                await db.execute("SELECT COUNT(*) FROM keys_stock WHERE product_id = ? AND is_sold = 0", (pid,))
            ).fetchone()
        )[0]
    if not row:
        await callback.answer("Товар не найден", show_alert=True)
        return
    if stock <= 0:
        await callback.answer("Ключи закончились", show_alert=True)
        return
    title, stars = row
    await callback.message.answer_invoice(
        title=title[:32],
        description=f"Покупка ключа: {title}"[:255],
        payload=f"stars:{pid}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=title[:32], amount=max(1, int(stars)))],
    )
    await callback.answer()


@router.pre_checkout_query()
async def on_pre_checkout(pre_checkout_query: PreCheckoutQuery) -> None:
    await pre_checkout_query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(message: Message) -> None:
    payload = message.successful_payment.invoice_payload or ""
    if not payload.startswith("stars:"):
        return
    pid = int(payload.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        key_row = await (
            await db.execute(
                "SELECT id, key_value FROM keys_stock WHERE product_id = ? AND is_sold = 0 ORDER BY id LIMIT 1",
                (pid,),
            )
        ).fetchone()
        if not key_row:
            await db.execute(
                "INSERT INTO orders(user_id, username, product_id, method, status, delivered_key) VALUES (?, ?, ?, 'stars', 'no_stock', NULL)",
                (message.from_user.id, message.from_user.username, pid),
            )
            await db.commit()
            await message.answer("Оплата прошла, но ключи закончились. Напишите в поддержку.")
            return
        kid, key_val = key_row
        await db.execute("UPDATE keys_stock SET is_sold = 1 WHERE id = ?", (kid,))
        await db.execute(
            "INSERT INTO orders(user_id, username, product_id, method, status, delivered_key) VALUES (?, ?, ?, 'stars', 'paid', ?)",
            (message.from_user.id, message.from_user.username, pid, key_val),
        )
        await db.commit()
    await message.answer(f"Оплата прошла! Ваш ключ:\n<code>{key_val}</code>", parse_mode="HTML")


@router.callback_query(F.data.startswith("pay_rub:"))
async def cb_pay_rub(callback: CallbackQuery, state: FSMContext) -> None:
    pid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        row = await (await db.execute("SELECT title, price_rub FROM products WHERE id = ?", (pid,))).fetchone()
        reqs = await get_requisites(db)
    if not row:
        await callback.answer("Товар не найден", show_alert=True)
        return
    title, rub = row
    await state.set_state(ManualPayStates.wait_receipt)
    await state.update_data(product_id=pid, title=title, price_rub=rub)
    await callback.message.answer(
        f"<b>{title} — {rub} ₽</b>\n\n{reqs}\n\nОтправьте скриншот чека или текст оплаты (или /cancel):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(ManualPayStates.wait_receipt)
async def on_wait_receipt(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    pid = data.get("product_id")
    title = data.get("title", "Товар")
    rub = data.get("price_rub", 0)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO orders(user_id, username, product_id, method, status, delivered_key) VALUES (?, ?, ?, 'rub', 'pending_check', NULL)",
            (message.from_user.id, message.from_user.username, pid),
        )
        await db.commit()
        order_id = cur.lastrowid
    await state.clear()
    await message.answer(f"Заявка №{order_id} отправлена на проверку.")

    tag = f"@{message.from_user.username}" if message.from_user.username else f"ID {message.from_user.id}"
    text = (
        f"<b>Заявка №{order_id}</b>\n"
        f"Покупатель: {tag}\n"
        f"Товар: {title} ({rub} ₽)\n"
        f"Комментарий: {message.text or '[фото]'}"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Выдать ключ", callback_data=f"ord_ok:{order_id}"),
                InlineKeyboardButton(text="❌ Отклонить", callback_data=f"ord_no:{order_id}"),
            ]
        ]
    )
    if message.photo:
        await message.bot.send_photo(message.chat.id, message.photo[-1].file_id, caption=text, parse_mode="HTML", reply_markup=kb)
    else:
        await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.startswith("ord_ok:"))
async def cb_ord_ok(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    oid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        ord_row = await (await db.execute("SELECT user_id, product_id, status FROM orders WHERE id = ?", (oid,))).fetchone()
        if not ord_row:
            await callback.answer("Заявка не найдена", show_alert=True)
            return
        buyer_id, pid, status = ord_row
        if status == "paid":
            await callback.answer("Уже оплачено", show_alert=True)
            return
        key_row = await (
            await db.execute(
                "SELECT id, key_value FROM keys_stock WHERE product_id = ? AND is_sold = 0 ORDER BY id LIMIT 1",
                (pid,),
            )
        ).fetchone()
        if not key_row:
            await callback.answer("Нет свободных ключей", show_alert=True)
            return
        kid, key_val = key_row
        await db.execute("UPDATE keys_stock SET is_sold = 1 WHERE id = ?", (kid,))
        await db.execute("UPDATE orders SET status = 'paid', delivered_key = ? WHERE id = ?", (key_val, oid))
        await db.commit()
    await callback.bot.send_message(buyer_id, f"Заявка №{oid} подтверждена! Ваш ключ:\n<code>{key_val}</code>", parse_mode="HTML")
    await callback.message.answer(f"Ключ по заявке №{oid} выдан.")
    await callback.answer()


@router.callback_query(F.data.startswith("ord_no:"))
async def cb_ord_no(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    oid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        row = await (await db.execute("SELECT user_id FROM orders WHERE id = ?", (oid,))).fetchone()
        await db.execute("UPDATE orders SET status = 'rejected' WHERE id = ?", (oid,))
        await db.commit()
    if row:
        await callback.bot.send_message(row[0], f"Заявка №{oid} отклонена.")
    await callback.message.answer(f"Заявка №{oid} отклонена.")
    await callback.answer()


# --- Админка: категория, подкатегория, товар, ключи, цены, скрытие, заказы, реквизиты ---

@router.callback_query(F.data == "adm:add_cat")
async def adm_add_cat(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user):
        return
    await state.set_state(AdminStates.add_category)
    await callback.message.answer("Введи название категории (или /cancel):")
    await callback.answer()


@router.message(AdminStates.add_category)
async def adm_save_cat(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if name:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("INSERT OR IGNORE INTO categories(name) VALUES (?)", (name,))
            await db.commit()
        await message.answer(f"✅ Категория <b>{name}</b> добавлена!", parse_mode="HTML", reply_markup=admin_menu_kb())
    await state.clear()


@router.callback_query(F.data == "adm:add_subcat")
async def adm_add_subcat(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cats = await (await db.execute("SELECT id, name FROM categories ORDER BY id")).fetchall()
    if not cats:
        await callback.message.answer("Сначала создай категорию.")
        await callback.answer()
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=name, callback_data=f"subcat_cat:{cid}")] for cid, name in cats]
    )
    await state.set_state(AdminStates.add_subcat_pick_cat)
    await callback.message.answer("Выбери категорию для подкатегории:", reply_markup=kb)
    await callback.answer()


@router.callback_query(AdminStates.add_subcat_pick_cat, F.data.startswith("subcat_cat:"))
async def adm_subcat_picked(callback: CallbackQuery, state: FSMContext) -> None:
    cid = int(callback.data.split(":", 1)[1])
    await state.update_data(category_id=cid)
    await state.set_state(AdminStates.add_subcat_name)
    await callback.message.answer("Введи название подкатегории (или /cancel):")
    await callback.answer()


@router.message(AdminStates.add_subcat_name)
async def adm_save_subcat(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    data = await state.get_data()
    cid = data.get("category_id")
    if name and cid:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("INSERT INTO subcategories(category_id, name) VALUES (?, ?)", (cid, name))
            await db.commit()
        await message.answer(f"✅ Подкатегория <b>{name}</b> добавлена!", parse_mode="HTML", reply_markup=admin_menu_kb())
    await state.clear()


@router.callback_query(F.data == "adm:add_prod")
async def adm_add_prod(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cats = await (await db.execute("SELECT id, name FROM categories ORDER BY id")).fetchall()
    if not cats:
        await callback.message.answer("Сначала создай категорию.")
        await callback.answer()
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=name, callback_data=f"pcat:{cid}")] for cid, name in cats]
    )
    await state.set_state(AdminStates.add_prod_pick_cat)
    await callback.message.answer("Выбери категорию товара:", reply_markup=kb)
    await callback.answer()


@router.callback_query(AdminStates.add_prod_pick_cat, F.data.startswith("pcat:"))
async def adm_prod_cat_picked(callback: CallbackQuery, state: FSMContext) -> None:
    cid = int(callback.data.split(":", 1)[1])
    await state.update_data(category_id=cid)
    async with aiosqlite.connect(DB_PATH) as db:
        subcats = await (
            await db.execute("SELECT id, name FROM subcategories WHERE category_id = ? ORDER BY id", (cid,))
        ).fetchall()
    if subcats:
        rows = [[InlineKeyboardButton(text=sname, callback_data=f"psub:{sid}")] for sid, sname in subcats]
        rows.append([InlineKeyboardButton(text="Без подкатегории", callback_data="psub:0")])
        await state.set_state(AdminStates.add_prod_pick_subcat)
        await callback.message.answer("Выбери подкатегорию:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    else:
        await state.update_data(subcategory_id=None)
        await state.set_state(AdminStates.add_prod_details)
        await callback.message.answer("Введи товар в формате:\n<code>Название | Stars | Рубли</code>", parse_mode="HTML")
    await callback.answer()


@router.callback_query(AdminStates.add_prod_pick_subcat, F.data.startswith("psub:"))
async def adm_prod_subcat_picked(callback: CallbackQuery, state: FSMContext) -> None:
    sid = int(callback.data.split(":", 1)[1])
    await state.update_data(subcategory_id=sid if sid > 0 else None)
    await state.set_state(AdminStates.add_prod_details)
    await callback.message.answer("Введи товар в формате:\n<code>Название | Stars | Рубли</code>", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.add_prod_details)
async def adm_save_prod(message: Message, state: FSMContext) -> None:
    parts = [p.strip() for p in (message.text or "").split("|")]
    if len(parts) != 3:
        await message.answer("Формат: Название | Stars | Рубли")
        return
    try:
        title = parts[0]
        stars = int(parts[1])
        rub = int(parts[2])
    except ValueError:
        await message.answer("Цены должны быть целыми числами.")
        return
    data = await state.get_data()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO products(category_id, subcategory_id, title, price_stars, price_rub, is_hidden) VALUES (?, ?, ?, ?, ?, 0)",
            (data["category_id"], data.get("subcategory_id"), title, stars, rub),
        )
        await db.commit()
    await state.clear()
    await message.answer(f"✅ Товар <b>{title}</b> добавлен!", parse_mode="HTML", reply_markup=admin_menu_kb())


@router.callback_query(F.data == "adm:add_keys")
async def adm_add_keys(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        prods = await (await db.execute("SELECT id, title FROM products ORDER BY id")).fetchall()
    if not prods:
        await callback.message.answer("Товаров пока нет.")
        await callback.answer()
        return
    rows = []
    async with aiosqlite.connect(DB_PATH) as db:
        for pid, title in prods:
            cnt = (
                await (await db.execute("SELECT COUNT(*) FROM keys_stock WHERE product_id = ? AND is_sold = 0", (pid,))).fetchone()
            )[0]
            rows.append([InlineKeyboardButton(text=f"{title} (ост: {cnt})", callback_data=f"kprod:{pid}")])
    await state.set_state(AdminStates.add_keys_pick_prod)
    await callback.message.answer("Выбери товар, для которого загружаешь ключи:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@router.callback_query(AdminStates.add_keys_pick_prod, F.data.startswith("kprod:"))
async def adm_keys_prod_picked(callback: CallbackQuery, state: FSMContext) -> None:
    pid = int(callback.data.split(":", 1)[1])
    await state.update_data(product_id=pid)
    await state.set_state(AdminStates.add_keys_values)
    await callback.message.answer("Отправь ключи, каждый с новой строки (или /cancel):")
    await callback.answer()


@router.message(AdminStates.add_keys_values)
async def adm_save_keys(message: Message, state: FSMContext) -> None:
    keys = [line.strip() for line in (message.text or "").splitlines() if line.strip()]
    if not keys:
        await message.answer("Отправь хотя бы один ключ.")
        return
    pid = (await state.get_data())["product_id"]
    async with aiosqlite.connect(DB_PATH) as db:
        for k in keys:
            await db.execute("INSERT INTO keys_stock(product_id, key_value, is_sold) VALUES (?, ?, 0)", (pid, k))
        await db.commit()
    await state.clear()
    await message.answer(f"✅ Загружено ключей: <b>{len(keys)}</b>", parse_mode="HTML", reply_markup=admin_menu_kb())


@router.callback_query(F.data == "adm:stock")
async def adm_stock(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        rows = await (
            await db.execute(
                """
                SELECT p.id, p.title, p.price_stars, p.price_rub, p.is_hidden,
                       (SELECT COUNT(*) FROM keys_stock k WHERE k.product_id = p.id AND k.is_sold = 0)
                FROM products p ORDER BY p.id
                """
            )
        ).fetchall()
    if not rows:
        await callback.message.answer("Товаров нет.")
        await callback.answer()
        return
    lines = [
        f"#{pid} {title} — {stars} ⭐ / {rub} ₽ | ост: <b>{cnt}</b> | {'скрыт' if hid else 'активен'}"
        for pid, title, stars, rub, hid, cnt in rows
    ]
    await callback.message.answer("\n".join(lines), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "adm:edit_price")
async def adm_edit_price(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        prods = await (await db.execute("SELECT id, title, price_stars, price_rub FROM products ORDER BY id")).fetchall()
    if not prods:
        await callback.message.answer("Товаров нет.")
        await callback.answer()
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"{title} ({stars}⭐ / {rub}₽)", callback_data=f"eprice:{pid}")]
            for pid, title, stars, rub in prods
        ]
    )
    await state.set_state(AdminStates.edit_price_pick_prod)
    await callback.message.answer("Выбери товар для смены цены:", reply_markup=kb)
    await callback.answer()


@router.callback_query(AdminStates.edit_price_pick_prod, F.data.startswith("eprice:"))
async def adm_eprice_picked(callback: CallbackQuery, state: FSMContext) -> None:
    pid = int(callback.data.split(":", 1)[1])
    await state.update_data(product_id=pid)
    await state.set_state(AdminStates.edit_price_values)
    await callback.message.answer("Введи новые цены в формате:\n<code>Stars | Рубли</code>", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.edit_price_values)
async def adm_save_price(message: Message, state: FSMContext) -> None:
    parts = [p.strip() for p in (message.text or "").split("|")]
    if len(parts) != 2:
        await message.answer("Формат: Stars | Рубли")
        return
    try:
        stars = int(parts[0])
        rub = int(parts[1])
    except ValueError:
        await message.answer("Нужны целые числа.")
        return
    pid = (await state.get_data())["product_id"]
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE products SET price_stars = ?, price_rub = ? WHERE id = ?", (stars, rub, pid))
        await db.commit()
    await state.clear()
    await message.answer(f"✅ Цена обновлена: {stars} ⭐ / {rub} ₽", reply_markup=admin_menu_kb())


@router.callback_query(F.data == "adm:toggle_prod")
async def adm_toggle_prod(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        prods = await (await db.execute("SELECT id, title, is_hidden FROM products ORDER BY id")).fetchall()
    if not prods:
        await callback.message.answer("Товаров нет.")
        await callback.answer()
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"{'👁 Открыть' if hid else '🙈 Скрыть'}: {title}",
                    callback_data=f"tprod:{pid}",
                )
            ]
            for pid, title, hid in prods
        ]
    )
    await callback.message.answer("Выбери товар:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("tprod:"))
async def adm_tprod_apply(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    pid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        row = await (await db.execute("SELECT is_hidden FROM products WHERE id = ?", (pid,))).fetchone()
        if row:
            new_val = 0 if row[0] else 1
            await db.execute("UPDATE products SET is_hidden = ? WHERE id = ?", (new_val, pid))
            await db.commit()
    await callback.message.answer("✅ Статус товара изменён.", reply_markup=admin_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "adm:orders")
async def adm_orders(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        rows = await (
            await db.execute(
                """
                SELECT o.id, o.user_id, o.username, p.title, o.method, o.status
                FROM orders o LEFT JOIN products p ON p.id = o.product_id
                ORDER BY o.id DESC LIMIT 15
                """
            )
        ).fetchall()
    if not rows:
        await callback.message.answer("Заказов пока нет.")
        await callback.answer()
        return
    lines = [
        f"#{oid} | @{uname or uid} | {title or 'Товар'} | {method} | {status}"
        for oid, uid, uname, title, method, status in rows
    ]
    await callback.message.answer("\n".join(lines))
    await callback.answer()


@router.callback_query(F.data == "adm:requisites")
async def adm_requisites(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        current = await get_requisites(db)
    await state.set_state(AdminStates.set_requisites)
    await callback.message.answer(
        f"Текущие реквизиты:\n<code>{current}</code>\n\nОтправь новый текст реквизитов (или /cancel):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminStates.set_requisites)
async def adm_save_requisites(message: Message, state: FSMContext) -> None:
    val = (message.text or "").strip()
    if val:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT INTO settings(key, value) VALUES ('requisites', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (val,),
            )
            await db.commit()
        await message.answer("✅ Реквизиты сохранены.", reply_markup=admin_menu_kb())
    await state.clear()


# --- Кнопка Удалить ---

@router.callback_query(F.data == "adm:delete_menu")
async def adm_delete_menu(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Удалить категорию", callback_data="del:cats")],
            [InlineKeyboardButton(text="🗑 Удалить подкатегорию", callback_data="del:subcats")],
            [InlineKeyboardButton(text="🗑 Удалить товар", callback_data="del:prods")],
            [InlineKeyboardButton(text="🗑 Удалить свободные ключи", callback_data="del:keys")],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="del:back")],
        ]
    )
    await callback.message.answer("Что удалить?", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "del:back")
async def adm_del_back(callback: CallbackQuery) -> None:
    await send_admin_panel(callback)
    await callback.answer()


@router.callback_query(F.data == "del:cats")
async def adm_del_cats_list(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cats = await (await db.execute("SELECT id, name FROM categories ORDER BY id")).fetchall()
    if not cats:
        await callback.message.answer("Категорий нет.")
        await callback.answer()
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=f"🗑 {name}", callback_data=f"del_cat:{cid}")] for cid, name in cats]
    )
    await callback.message.answer("Выбери категорию для удаления:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("del_cat:"))
async def adm_del_cat_do(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    cid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        pids = [r[0] for r in await (await db.execute("SELECT id FROM products WHERE category_id = ?", (cid,))).fetchall()]
        for pid in pids:
            await db.execute("DELETE FROM keys_stock WHERE product_id = ?", (pid,))
        await db.execute("DELETE FROM products WHERE category_id = ?", (cid,))
        await db.execute("DELETE FROM subcategories WHERE category_id = ?", (cid,))
        await db.execute("DELETE FROM categories WHERE id = ?", (cid,))
        await db.commit()
    await callback.message.answer("✅ Категория удалена.", reply_markup=admin_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "del:subcats")
async def adm_del_subcats_list(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        subcats = await (await db.execute("SELECT id, name FROM subcategories ORDER BY id")).fetchall()
    if not subcats:
        await callback.message.answer("Подкатегорий нет.")
        await callback.answer()
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=f"🗑 {name}", callback_data=f"del_subcat:{sid}")] for sid, name in subcats]
    )
    await callback.message.answer("Выбери подкатегорию для удаления:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("del_subcat:"))
async def adm_del_subcat_do(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    sid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        pids = [r[0] for r in await (await db.execute("SELECT id FROM products WHERE subcategory_id = ?", (sid,))).fetchall()]
        for pid in pids:
            await db.execute("DELETE FROM keys_stock WHERE product_id = ?", (pid,))
        await db.execute("DELETE FROM products WHERE subcategory_id = ?", (sid,))
        await db.execute("DELETE FROM subcategories WHERE id = ?", (sid,))
        await db.commit()
    await callback.message.answer("✅ Подкатегория удалена.", reply_markup=admin_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "del:prods")
async def adm_del_prods_list(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        prods = await (await db.execute("SELECT id, title FROM products ORDER BY id")).fetchall()
    if not prods:
        await callback.message.answer("Товаров нет.")
        await callback.answer()
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=f"🗑 {title}", callback_data=f"del_prod:{pid}")] for pid, title in prods]
    )
    await callback.message.answer("Выбери товар для удаления:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("del_prod:"))
async def adm_del_prod_do(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    pid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM keys_stock WHERE product_id = ?", (pid,))
        await db.execute("DELETE FROM products WHERE id = ?", (pid,))
        await db.commit()
    await callback.message.answer("✅ Товар удалён.", reply_markup=admin_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "del:keys")
async def adm_del_keys_list(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        prods = await (await db.execute("SELECT id, title FROM products ORDER BY id")).fetchall()
        rows = []
        for pid, title in prods:
            cnt = (
                await (await db.execute("SELECT COUNT(*) FROM keys_stock WHERE product_id = ? AND is_sold = 0", (pid,))).fetchone()
            )[0]
            rows.append([InlineKeyboardButton(text=f"🗑 {title} (свободно: {cnt})", callback_data=f"del_keys:{pid}")])
    if not rows:
        await callback.message.answer("Товаров нет.")
        await callback.answer()
        return
    await callback.message.answer("Выбери товар, у которого удалить свободные ключи:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@router.callback_query(F.data.startswith("del_keys:"))
async def adm_del_keys_do(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user):
        return
    pid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("DELETE FROM keys_stock WHERE product_id = ? AND is_sold = 0", (pid,))
        await db.commit()
    await callback.message.answer(f"✅ Удалено свободных ключей: {cur.rowcount}", reply_markup=admin_menu_kb())
    await callback.answer()


async def main() -> None:
    await init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
