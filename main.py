import asyncio
import logging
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
    KeyboardButton,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
)

BOT_TOKEN = "9129924565:AAEe4ay3NGhsCdijauzzFIBdF49KdqKiwHk"
ADMIN_USERNAME = "gg24mk"
SUPPORT_CONTACT = "@gg24mk"
REQUISITES_TEXT = (
    "Перевод по реквизитам / СБП:\n"
    "Уточните актуальные реквизиты у администратора @gg24mk или в поддержке."
)

DATA_DIR = Path("/data") if Path("/data").exists() else Path(".")
DB_PATH = str(DATA_DIR / "shop.db")

BTN_CATALOG = "🛍 Каталог"
BTN_ADMIN = "⚙️ Админ-панель"
BTN_ORDERS = "📦 Мои покупки"
BTN_HOW_TO_BUY = "ℹ️ Как купить"
BTN_SUPPORT = "🆘 Поддержка"

logging.basicConfig(level=logging.INFO)
router = Router()


class AdminStates(StatesGroup):
    add_category = State()
    add_product = State()
    add_keys = State()


class ManualPayStates(StatesGroup):
    wait_receipt = State()


def is_admin_user(user) -> bool:
    if not user:
        return False
    return (user.username or "").lower() == ADMIN_USERNAME.lower()


def main_reply_kb(is_admin: bool) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=BTN_CATALOG), KeyboardButton(text=BTN_ORDERS)],
        [KeyboardButton(text=BTN_HOW_TO_BUY), KeyboardButton(text=BTN_SUPPORT)],
    ]
    if is_admin:
        rows.append([KeyboardButton(text=BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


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
                username TEXT,
                product_id INTEGER NOT NULL,
                method TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                delivered_key TEXT
            )
            """
        )
        await db.commit()


async def send_catalog(target: Message | CallbackQuery) -> None:
    msg = target.message if isinstance(target, CallbackQuery) else target
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id, name FROM categories ORDER BY id") as cur:
            cats = await cur.fetchall()

    if not cats:
        await msg.answer("Категорий пока нет. Загляните в «⚙️ Админ-панель», чтобы добавить.")
        return

    buttons = [
        [InlineKeyboardButton(text=f"📁 {name}", callback_data=f"cat:{cid}")]
        for cid, name in cats
    ]
    await msg.answer(
        "Выберите категорию:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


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

    lines = ["<b>Ваши последние покупки:</b>\n"]
    for oid, title, method, status, key_val in rows:
        prod_name = title or "Товар"
        key_part = f"\nКлюч: <code>{key_val}</code>" if key_val else ""
        lines.append(f"#{oid} — {prod_name} [{method} / {status}]{key_part}")
    await message.answer("\n\n".join(lines), parse_mode="HTML")


async def send_admin_panel(target: Message | CallbackQuery) -> None:
    user = target.from_user
    msg = target.message if isinstance(target, CallbackQuery) else target
    if not is_admin_user(user):
        await msg.answer("Доступ к админ-панели разрешён только администратору.")
        return

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM categories") as c1:
            cats_cnt = (await c1.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM products") as c2:
            prods_cnt = (await c2.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM keys_stock WHERE is_sold = 0") as c3:
            keys_cnt = (await c3.fetchone())[0]

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Добавить категорию", callback_data="adm:add_cat")],
            [InlineKeyboardButton(text="➕ Добавить товар", callback_data="adm:add_prod")],
            [InlineKeyboardButton(text="🔑 Загрузить ключи", callback_data="adm:add_keys")],
            [InlineKeyboardButton(text="🗑 Удалить", callback_data="adm:delete_menu")],
            [InlineKeyboardButton(text="📋 Остатки и каталог", callback_data="adm:stock")],
        ]
    )
    await msg.answer(
        f"<b>Админ-панель</b>\n"
        f"Категорий: <b>{cats_cnt}</b> | Товаров: <b>{prods_cnt}</b> | Свободных ключей: <b>{keys_cnt}</b>",
        parse_mode="HTML",
        reply_markup=kb,
    )


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    admin = is_admin_user(message.from_user)
    await message.answer(
        f"Добро пожаловать в магазин цифровых ключей!\nБаза данных: <code>{DB_PATH}</code>",
        parse_mode="HTML",
        reply_markup=main_reply_kb(admin),
    )


@router.message(F.text == BTN_CATALOG)
async def on_btn_catalog(message: Message) -> None:
    await send_catalog(message)


@router.message(F.text == BTN_ORDERS)
async def on_btn_orders(message: Message) -> None:
    await send_orders(message)


@router.message(F.text == BTN_HOW_TO_BUY)
async def on_btn_how_to_buy(message: Message) -> None:
    await message.answer(
        "<b>Как купить ключ:</b>\n"
        "1. Нажмите <b>«🛍 Каталог»</b> и выберите категорию и товар.\n"
        "2. Выберите способ оплаты (Telegram Stars или перевод по реквизитам).\n"
        "3. Получите ключ сразу в чат или после подтверждения платежа администратором.\n"
        "4. Все покупки сохраняются в разделе <b>«📦 Мои покупки»</b>.",
        parse_mode="HTML",
    )


@router.message(F.text == BTN_SUPPORT)
async def on_btn_support(message: Message) -> None:
    await message.answer(
        f"По вопросам заказов, оплат и ключей пишите в поддержку: {SUPPORT_CONTACT}",
    )


@router.message(F.text == BTN_ADMIN)
async def on_btn_admin(message: Message) -> None:
    await send_admin_panel(message)


@router.callback_query(F.data == "catalog")
async def on_cb_catalog(callback: CallbackQuery) -> None:
    await send_catalog(callback)
    await callback.answer()


@router.callback_query(F.data == "admin")
async def on_cb_admin(callback: CallbackQuery) -> None:
    await send_admin_panel(callback)
    await callback.answer()


@router.callback_query(F.data.startswith("cat:"))
async def on_cb_category(callback: CallbackQuery) -> None:
    cid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, title, price_stars, price_rub FROM products WHERE category_id = ? ORDER BY id",
            (cid,),
        ) as cur:
            prods = await cur.fetchall()

        counts = {}
        for pid, _, _, _ in prods:
            async with db.execute(
                "SELECT COUNT(*) FROM keys_stock WHERE product_id = ? AND is_sold = 0",
                (pid,),
            ) as kcur:
                counts[pid] = (await kcur.fetchone())[0]

    if not prods:
        await callback.message.answer("В этой категории пока нет товаров.")
        await callback.answer()
        return

    buttons = [
        [
            InlineKeyboardButton(
                text=f"{title} — {stars} ⭐ / {rub} ₽ (шт: {counts[pid]})",
                callback_data=f"prod:{pid}",
            )
        ]
        for pid, title, stars, rub in prods
    ]
    await callback.message.answer(
        "Выберите товар:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("prod:"))
async def on_cb_product(callback: CallbackQuery) -> None:
    pid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, title, price_stars, price_rub FROM products WHERE id = ?",
            (pid,),
        ) as cur:
            row = await cur.fetchone()
        async with db.execute(
            "SELECT COUNT(*) FROM keys_stock WHERE product_id = ? AND is_sold = 0",
            (pid,),
        ) as kcur:
            stock = (await kcur.fetchone())[0]

    if not row:
        await callback.message.answer("Товар не найден.")
        await callback.answer()
        return

    _, title, stars, rub = row
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"⭐ Оплатить {stars} Stars",
                    callback_data=f"pay_stars:{pid}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"💳 Оплатить {rub} ₽ (реквизиты)",
                    callback_data=f"pay_rub:{pid}",
                )
            ],
        ]
    )
    await callback.message.answer(
        f"<b>{title}</b>\n"
        f"Цена: <b>{stars} ⭐</b> или <b>{rub} ₽</b>\n"
        f"В наличии ключей: <b>{stock}</b>",
        parse_mode="HTML",
        reply_markup=kb,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("pay_stars:"))
async def on_pay_stars(callback: CallbackQuery) -> None:
    pid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT title, price_stars FROM products WHERE id = ?",
            (pid,),
        ) as cur:
            row = await cur.fetchone()
        async with db.execute(
            "SELECT COUNT(*) FROM keys_stock WHERE product_id = ? AND is_sold = 0",
            (pid,),
        ) as kcur:
            stock = (await kcur.fetchone())[0]

    if not row:
        await callback.answer("Товар не найден", show_alert=True)
        return
    if stock <= 0:
        await callback.answer("Ключи закончились", show_alert=True)
        return

    title, stars = row
    await callback.message.answer_invoice(
        title=title[:32],
        description=f"Покупка цифрового ключа: {title}"[:255],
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
        async with db.execute(
            "SELECT id, key_value FROM keys_stock WHERE product_id = ? AND is_sold = 0 ORDER BY id LIMIT 1",
            (pid,),
        ) as cur:
            key_row = await cur.fetchone()

        if not key_row:
            await db.execute(
                "INSERT INTO orders(user_id, username, product_id, method, status, delivered_key) VALUES (?, ?, ?, 'stars', 'no_stock', NULL)",
                (message.from_user.id, message.from_user.username, pid),
            )
            await db.commit()
            await message.answer(
                "Оплата прошла, но свободные ключи временно закончились. Напишите в поддержку — выдадим вручную."
            )
            return

        kid, key_val = key_row
        await db.execute("UPDATE keys_stock SET is_sold = 1 WHERE id = ?", (kid,))
        await db.execute(
            "INSERT INTO orders(user_id, username, product_id, method, status, delivered_key) VALUES (?, ?, ?, 'stars', 'paid', ?)",
            (message.from_user.id, message.from_user.username, pid, key_val),
        )
        await db.commit()

    await message.answer(
        f"Оплата прошла! Ваш ключ:\n<code>{key_val}</code>",
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("pay_rub:"))
async def on_pay_rub(callback: CallbackQuery, state: FSMContext) -> None:
    pid = int(callback.data.split(":", 1)[1])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT title, price_rub FROM products WHERE id = ?",
            (pid,),
        ) as cur:
            row = await cur.fetchone()

    if not row:
        await callback.answer("Товар не найден", show_alert=True)
        return

    title, rub = row
    await state.set_state(ManualPayStates.wait_receipt)
    await state.update_data(product_id=pid, title=title, price_rub=rub)
    await callback.message.answer(
        f"<b>Оплата по реквизитам: {title} ({rub} ₽)</b>\n\n"
        f"{REQUISITES_TEXT}\n\n"
        "После перевода отправьте сюда скриншот чека или текст с деталями оплаты.",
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
    await message.answer(
        f"Заявка №{order_id} отправлена на проверку администратору. После проверки ключ появится в «📦 Мои покупки»."
    )

    user_tag = f"@{message.from_user.username}" if message.from_user.username else f"ID {message.from_user.id}"
    admin_text = (
        f"<b>Новая заявка на оплату по реквизитам №{order_id}</b>\n"
        f"Покупатель: {user_tag}\n"
        f"Товар: {title} ({rub} ₽)\n"
        f"Текст: {message.text or '[фото/вложение]'}"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Выдать ключ",
                    callback_data=f"approve_ord:{order_id}",
                ),
                InlineKeyboardButton(
                    text="❌ Отклонить",
                    callback_data=f"reject_ord:{order_id}",
                ),
            ]
        ]
    )
    if message.photo:
        await message.bot.send_photo(
            chat_id=message.chat.id,
            photo=message.photo[-1].file_id,
            caption=admin_text,
            parse_mode="HTML",
            reply_markup=kb,
        )
    else:
        await message.answer(admin_text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.startswith("approve_ord:"))
async def on_approve_ord(callback: CallbackQuery) -> None:
    if not is_admin_user(callback.from_user):
        await callback.answer("Нет прав", show_alert=True)
        return
    order_id = int(callback.data.split(":", 1)[1])

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT user_id, product_id, status FROM orders WHERE id = ?",
            (order_id,),
        ) as cur:
            ord_row = await cur.fetchone()

        if not ord_row:
            await callback.answer("Заявка не найдена", show_alert=True)
            return

        buyer_id, pid, status = ord_row
        if status == "paid":
            await callback.answer("Уже выдано", show_alert=True)
            return

        async with db.execute(
            "SELECT id, key_value FROM keys_stock WHERE product_id = ? AND is_sold = 0 ORDER BY id LIMIT 1",
            (pid,),
        ) as kcur:
            key_row = await kcur.fetchone()

        if not key_row:
            await callback.answer("Нет свободных ключей по товару", show_alert=True)
            return

        kid, key_val = key_row
        await db.execute("UPDATE keys_stock SET is_sold = 1 WHERE id = ?", (kid,))
        await db.execute(
            "UPDATE orders SET status = 'paid', delivered_key = ? WHERE id = ?",
            (key_val, order_id),
        )
        await db.commit()

    await callback.bot.send_message(
        chat_id=buyer_id,
        text=f"Оплата по заявке №{order_id} подтверждена! Ваш ключ:\n<code>{key_val}</code>",
        parse_mode="HTML",
    )
    await callback.message.answer(f"Ключ по заявке №{order_id} выдан.")
    await callback.answer()


@router.callback_query(F.data.startswith("reject_ord:"))
async def on_reject_ord(callback: CallbackQuery) -> None:
    if not is_admin_user(callback.from_user):
        await callback.answer("Нет прав", show_alert=True)
        return
    order_id = int(callback.data.split(":", 1)[1])

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id FROM orders WHERE id = ?", (order_id,)) as cur:
            row = await cur.fetchone()
        await db.execute("UPDATE orders SET status = 'rejected' WHERE id = ?", (order_id,))
        await db.commit()

    if row:
        await callback.bot.send_message(
            chat_id=row[0],
            text=f"Заявка №{order_id} отклонена. Если оплата была, напишите в поддержку.",
        )
    await callback.message.answer(f"Заявка №{order_id} отклонена.")
    await callback.answer()


@router.callback_query(F.data == "adm:add_cat")
async def on_adm_add_cat(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user):
        return
    await state.set_state(AdminStates.add_category)
    await callback.message.answer("Введите название категории:")
    await callback.answer()


@router.message(AdminStates.add_category)
async def on_save_cat(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if name:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("INSERT OR IGNORE INTO categories(name) VALUES (?)", (name,))
            await db.commit()
        await message.answer(f"Категория «{name}» добавлена.")
    await state.clear()


@router.callback_query(F.data == "adm:add_prod")
async def on_adm_add_prod(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id, name FROM categories ORDER BY id") as cur:
            cats = await cur.fetchall()
    if not cats:
        await callback.message.answer("Сначала добавьте категорию.")
        await callback.answer()
        return

    cats_list = "\n".join(f"{cid}: {name}" for cid, name in cats)
    await state.set_state(AdminStates.add_product)
    await callback.message.answer(
        "Введите товар в формате:\n"
        "<code>ID_категории | Название | Цена_в_Stars | Цена_в_рублях</code>\n\n"
        f"Категории:\n{cats_list}",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminStates.add_product)
async def on_save_prod(message: Message, state: FSMContext) -> None:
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
async def on_adm_add_keys(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id, title FROM products ORDER BY id") as cur:
            prods = await cur.fetchall()
    if not prods:
        await callback.message.answer("Сначала добавьте товар.")
        await callback.answer()
        return

    prods_list = "\n".join(f"{pid}: {title}" for pid, title in prods)
    await state.set_state(AdminStates.add_keys)
    await callback.message.answer(
        "Отправьте ключи (каждый ключ с новой строки):\n"
        "<code>ID_товара</code>\n"
        "<code>КЛЮЧ_1</code>\n"
        "<code>КЛЮЧ_2</code>\n\n"
        f"Товары:\n{prods_list}",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminStates.add_keys)
async def on_save_keys(message: Message, state: FSMContext) -> None:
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


@router.callback_query(F.data == "adm:delete_menu")
async def on_adm_delete_menu(callback: CallbackQuery) -> None:
    if not is_admin_user(callback.from_user):
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Удалить категорию", callback_data="adm:del_cat_list")],
            [InlineKeyboardButton(text="🗑 Удалить товар", callback_data="adm:del_prod_list")],
            [InlineKeyboardButton(text="🗑 Удалить свободные ключи товара", callback_data="adm:del_keys_list")],
        ]
    )
    await callback.message.answer("Что нужно удалить?", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "adm:del_cat_list")
async def on_adm_del_cat_list(callback: CallbackQuery) -> None:
    if not is_admin_user(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id, name FROM categories ORDER BY id") as cur:
            cats = await cur.fetchall()
    if not cats:
        await callback.message.answer("Категорий нет.")
        await callback.answer()
        return
    buttons = [
        [InlineKeyboardButton(text=f"🗑 {name}", callback_data=f"adm:del_cat:{cid}")]
        for cid, name in cats
    ]
    await callback.message.answer(
        "Выберите категорию для удаления (удалятся и товары этой категории):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:del_cat:"))
async def on_adm_del_cat(callback: CallbackQuery) -> None:
    if not is_admin_user(callback.from_user):
        return
    cid = int(callback.data.split(":")[2])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id FROM products WHERE category_id = ?", (cid,)) as cur:
            prod_ids = [r[0] for r in await cur.fetchall()]
        for pid in prod_ids:
            await db.execute("DELETE FROM keys_stock WHERE product_id = ?", (pid,))
        await db.execute("DELETE FROM products WHERE category_id = ?", (cid,))
        await db.execute("DELETE FROM categories WHERE id = ?", (cid,))
        await db.commit()
    await callback.message.answer("Категория удалена.")
    await callback.answer()


@router.callback_query(F.data == "adm:del_prod_list")
async def on_adm_del_prod_list(callback: CallbackQuery) -> None:
    if not is_admin_user(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id, title FROM products ORDER BY id") as cur:
            prods = await cur.fetchall()
    if not prods:
        await callback.message.answer("Товаров нет.")
        await callback.answer()
        return
    buttons = [
        [InlineKeyboardButton(text=f"🗑 {title}", callback_data=f"adm:del_prod:{pid}")]
        for pid, title in prods
    ]
    await callback.message.answer(
        "Выберите товар для удаления (удалятся и его ключи):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:del_prod:"))
async def on_adm_del_prod(callback: CallbackQuery) -> None:
    if not is_admin_user(callback.from_user):
        return
    pid = int(callback.data.split(":")[2])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM keys_stock WHERE product_id = ?", (pid,))
        await db.execute("DELETE FROM products WHERE id = ?", (pid,))
        await db.commit()
    await callback.message.answer("Товар удалён.")
    await callback.answer()


@router.callback_query(F.data == "adm:del_keys_list")
async def on_adm_del_keys_list(callback: CallbackQuery) -> None:
    if not is_admin_user(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT p.id, p.title, COUNT(k.id)
            FROM products p
            LEFT JOIN keys_stock k ON k.product_id = p.id AND k.is_sold = 0
            GROUP BY p.id, p.title
            ORDER BY p.id
            """
        ) as cur:
            prods = await cur.fetchall()
    if not prods:
        await callback.message.answer("Товаров нет.")
        await callback.answer()
        return
    buttons = [
        [InlineKeyboardButton(text=f"🗑 {title} (свободно: {cnt})", callback_data=f"adm:del_keys:{pid}")]
        for pid, title, cnt in prods
    ]
    await callback.message.answer(
        "Выберите товар, у которого нужно удалить все свободные ключи:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adm:del_keys:"))
async def on_adm_del_keys(callback: CallbackQuery) -> None:
    if not is_admin_user(callback.from_user):
        return
    pid = int(callback.data.split(":")[2])
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "DELETE FROM keys_stock WHERE product_id = ? AND is_sold = 0",
            (pid,),
        )
        await db.commit()
        deleted = cur.rowcount
    await callback.message.answer(f"Удалено свободных ключей: {deleted}.")
    await callback.answer()


@router.callback_query(F.data == "adm:stock")
async def on_adm_stock(callback: CallbackQuery) -> None:
    if not is_admin_user(callback.from_user):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT p.id, p.title, p.price_stars, p.price_rub,
                   (SELECT COUNT(*) FROM keys_stock k WHERE k.product_id = p.id AND k.is_sold = 0)
            FROM products p
            ORDER BY p.id
            """
        ) as cur:
            rows = await cur.fetchall()

    if not rows:
        await callback.message.answer("Товаров пока нет.")
        await callback.answer()
        return

    text = "\n".join(
        f"ID {pid}: {title} — {stars} ⭐ / {rub} ₽ (остаток: {cnt})"
        for pid, title, stars, rub, cnt in rows
    )
    await callback.message.answer(text)
    await callback.answer()


async def main() -> None:
    await init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
