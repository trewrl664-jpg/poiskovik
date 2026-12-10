"""
Каталог мастеров — Telegram-бот.
Мастера размещают объявления об услугах (карточка + ссылки на контакты),
клиенты ищут по категории, городу и словам.

Запуск (Windows):
    set BOT_TOKEN=токен
    set ADMIN_ID=ваш_telegram_id      (необязательно: без него модерации нет, объявления сразу публикуются)
    python bot.py
"""
import html
import logging
import os
import re
import time
from urllib.parse import urlparse

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions,
    ReplyKeyboardMarkup, Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
    ConversationHandler, MessageHandler, filters,
)

import store

TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
MAX_LISTINGS = 5   # объявлений на одного мастера
PAGE = 5           # карточек за один показ в поиске

CATEGORIES = [
    ("nails", "💅 Маникюр и педикюр"),
    ("brows", "👁 Брови и ресницы"),
    ("hair", "💇 Парикмахер"),
    ("makeup", "💄 Визаж"),
    ("cosmo", "🧖 Косметолог"),
    ("massage", "💆 Массаж"),
    ("tutor", "📚 Репетитор"),
    ("repair", "🔧 Ремонт и мастер на час"),
    ("photo", "📷 Фото и видео"),
    ("other", "✨ Другое"),
]
CAT_LABEL = dict(CATEGORIES)

BTN_FIND = "🔎 Найти мастера"
BTN_ADD = "➕ Разместить объявление"
BTN_MY = "📋 Мои объявления"
BTN_HELP = "ℹ️ Помощь"
MENU_TEXTS = filters.Text([BTN_FIND, BTN_ADD, BTN_MY, BTN_HELP])
text_answer = filters.TEXT & ~filters.COMMAND & ~MENU_TEXTS & filters.ChatType.PRIVATE

STATUS_LABEL = {
    "pending": "⏳ На модерации",
    "active": "✅ Опубликовано",
    "hidden": "⏸ Скрыто вами",
    "rejected": "❌ Отклонено модератором",
    "blocked": "🚫 Скрыто модератором",
}

(A_CAT, A_CITY, A_TITLE, A_DESC, A_PRICE, A_TG, A_PHONE, A_LINK, A_PHOTO, A_CONFIRM,
 S_CAT, S_CITY) = range(12)

esc = html.escape


# ---------- чистые функции (проверяются без Telegram) ----------
def parse_tg(s: str) -> str | None:
    s = re.sub(r"^(https?://)?(t\.me/|telegram\.me/)", "", s.strip(), flags=re.I).lstrip("@")
    return s if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", s) else None


def parse_phone(s: str) -> str | None:
    p = re.sub(r"[\s\-()]", "", s)
    return p if re.fullmatch(r"\+?\d{7,15}", p) else None


def parse_link(s: str) -> str | None:
    s = s.strip()
    if len(s) > 200 or re.search(r"\s", s):
        return None
    u = urlparse(s)
    return s if u.scheme in ("http", "https") and "." in u.netloc else None


def card_text(r: dict, top: str = "") -> str:
    parts = [top] if top else []
    parts.append(f"<b>{esc(r['title'])}</b>")
    parts.append(f"{CAT_LABEL.get(r['category'], r['category'])} · 📍 {esc(r['city'])}")
    if r.get("price"):
        parts.append(f"💰 {esc(r['price'])}")
    parts.append("")
    parts.append(esc(r["description"]))
    contacts = []
    if r.get("tg_username"):
        contacts.append(f"✈️ @{esc(r['tg_username'])}")
    if r.get("phone"):
        contacts.append(f"📞 {esc(r['phone'])}")
    if contacts:
        parts.append("")
        parts.extend(contacts)
    return "\n".join(parts)


def contact_rows(r: dict) -> list[list[InlineKeyboardButton]]:
    rows = []
    if r.get("tg_username"):
        rows.append([InlineKeyboardButton("✈️ Написать в Telegram", url=f"https://t.me/{r['tg_username']}")])
    if r.get("link"):
        rows.append([InlineKeyboardButton("🔗 Сайт / портфолио", url=r["link"])])
    return rows


# ---------- отправка ----------
def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[BTN_FIND, BTN_ADD], [BTN_MY, BTN_HELP]], resize_keyboard=True
    )


async def send_card(bot, chat_id: int, r: dict, *, top: str = "", kb=None):
    text = card_text(r, top)
    markup = InlineKeyboardMarkup(kb) if kb else None
    if r.get("photo_id"):
        if len(text) <= 1024:
            await bot.send_photo(chat_id, r["photo_id"], caption=text,
                                 parse_mode=ParseMode.HTML, reply_markup=markup)
            return
        await bot.send_photo(chat_id, r["photo_id"])
    await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=markup,
                           link_preview_options=LinkPreviewOptions(is_disabled=True))


def cat_kb(prefix: str, with_all: bool) -> InlineKeyboardMarkup:
    btns = [InlineKeyboardButton(label, callback_data=f"{prefix}:{key}") for key, label in CATEGORIES]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    if with_all:
        rows.append([InlineKeyboardButton("📂 Все категории", callback_data=f"{prefix}:all")])
    return InlineKeyboardMarkup(rows)


def skip_kb(*extra: InlineKeyboardButton) -> InlineKeyboardMarkup:
    row = list(extra) + [InlineKeyboardButton("⏭ Пропустить", callback_data="skip")]
    return InlineKeyboardMarkup([row])


# ---------- общие команды ----------
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Это каталог мастеров.\n\n"
        "🔎 Клиентам: найдите мастера по категории и городу и сразу напишите ему.\n"
        "➕ Мастерам: разместите объявление с карточкой и контактами.",
        reply_markup=main_menu(),
    )


async def help_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Как пользоваться:\n"
        "• «Найти мастера» — выбор категории и города.\n"
        "• Можно просто написать слово, например «маникюр гель», — бот поищет по всем объявлениям.\n"
        f"• «Разместить объявление» — до {MAX_LISTINGS} объявлений на человека"
        + (", перед публикацией их проверяет модератор." if ADMIN_ID else ".")
        + "\n• «Мои объявления» — скрыть, показать или удалить.\n"
        "• /cancel — отменить текущее действие.",
        reply_markup=main_menu(),
    )


async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data.pop("draft", None)
    msg = update.effective_message
    await msg.reply_text("Отменено.", reply_markup=main_menu())
    return ConversationHandler.END


# ---------- добавление объявления ----------
async def add_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if store.count_by_owner(uid) >= MAX_LISTINGS:
        await update.message.reply_text(
            f"У вас уже {MAX_LISTINGS} объявлений — это максимум. Удалите ненужное в «Мои объявления»."
        )
        return ConversationHandler.END
    ctx.user_data["draft"] = {"price": None, "tg_username": None, "phone": None,
                              "link": None, "photo_id": None}
    await update.message.reply_text("Выберите категорию услуги (отмена — /cancel):",
                                    reply_markup=cat_kb("c", with_all=False))
    return A_CAT


async def add_cat(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    key = q.data.split(":")[1]
    if key not in CAT_LABEL or "draft" not in ctx.user_data:
        return A_CAT
    ctx.user_data["draft"]["category"] = key
    await q.edit_message_text(f"Категория: {CAT_LABEL[key]}")
    await q.message.reply_text("В каком городе вы принимаете клиентов? (например: Казань)")
    return A_CITY


async def add_city(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    t = update.message.text.strip()
    if not 2 <= len(t) <= 60:
        await update.message.reply_text("Название города — от 2 до 60 символов.")
        return A_CITY
    ctx.user_data["draft"]["city"] = t
    await update.message.reply_text("Заголовок объявления (3–80 символов), например: «Маникюр + покрытие гель-лак».")
    return A_TITLE


async def add_title(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    t = update.message.text.strip()
    if not 3 <= len(t) <= 80:
        await update.message.reply_text("Заголовок — от 3 до 80 символов.")
        return A_TITLE
    ctx.user_data["draft"]["title"] = t
    await update.message.reply_text("Опишите услуги, опыт и условия (10–500 символов).")
    return A_DESC


async def add_desc(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    t = update.message.text.strip()
    if not 10 <= len(t) <= 500:
        await update.message.reply_text(f"Описание — от 10 до 500 символов (сейчас {len(t)}).")
        return A_DESC
    ctx.user_data["draft"]["description"] = t
    await update.message.reply_text("Цены, например «от 1500 ₽»:", reply_markup=skip_kb())
    return A_PRICE


async def add_price(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    t = update.message.text.strip()
    if len(t) > 60:
        await update.message.reply_text("Цена — до 60 символов.")
        return A_PRICE
    ctx.user_data["draft"]["price"] = t
    return await ask_tg(update.message, ctx)


async def skip_price(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    return await ask_tg(q.message, ctx)


async def ask_tg(msg, ctx):
    user = ctx.user_data.get("_user")
    extra = []
    if user and user.get("username"):
        extra.append(InlineKeyboardButton(f"Использовать @{user['username']}", callback_data="tg:me"))
    await msg.reply_text(
        "Контакт в Telegram: пришлите @username или ссылку t.me/… "
        "(нужен хотя бы один контакт — Telegram, телефон или сайт).",
        reply_markup=skip_kb(*extra),
    )
    return A_TG


async def add_tg(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = parse_tg(update.message.text)
    if not u:
        await update.message.reply_text("Не похоже на username (латиница, цифры, _, 5–32 символа). Попробуйте ещё раз.")
        return A_TG
    ctx.user_data["draft"]["tg_username"] = u
    return await ask_phone(update.message)


async def tg_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "tg:me":
        uname = q.from_user.username
        if not uname:
            await q.message.reply_text("У вас не задан username в Telegram. Пришлите его вручную или пропустите.")
            return A_TG
        ctx.user_data["draft"]["tg_username"] = uname
    return await ask_phone(q.message)


async def ask_phone(msg):
    await msg.reply_text("Телефон (например +79991234567):", reply_markup=skip_kb())
    return A_PHONE


async def add_phone(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    p = parse_phone(update.message.text)
    if not p:
        await update.message.reply_text("Телефон — от 7 до 15 цифр, можно с «+». Попробуйте ещё раз.")
        return A_PHONE
    ctx.user_data["draft"]["phone"] = p
    return await ask_link(update.message)


async def skip_phone(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    return await ask_link(q.message)


async def ask_link(msg):
    await msg.reply_text("Ссылка на сайт, портфолио или соцсеть (https://…):", reply_markup=skip_kb())
    return A_LINK


def _has_contact(d: dict) -> bool:
    return bool(d.get("tg_username") or d.get("phone") or d.get("link"))


async def _after_link(msg, ctx):
    if not _has_contact(ctx.user_data["draft"]):
        await msg.reply_text("Нужен хотя бы один контакт. Начнём с Telegram — пришлите @username.")
        return A_TG
    await msg.reply_text("Фото для карточки (по желанию):", reply_markup=skip_kb())
    return A_PHOTO


async def add_link(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    s = parse_link(update.message.text)
    if not s:
        await update.message.reply_text("Нужна ссылка вида https://example.com. Попробуйте ещё раз.")
        return A_LINK
    ctx.user_data["draft"]["link"] = s
    return await _after_link(update.message, ctx)


async def skip_link(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    return await _after_link(q.message, ctx)


async def add_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["draft"]["photo_id"] = update.message.photo[-1].file_id
    return await show_preview(update.message, ctx)


async def skip_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    return await show_preview(q.message, ctx)


async def photo_not_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Пришлите именно фото (не файлом) или нажмите «Пропустить».")
    return A_PHOTO


async def show_preview(msg, ctx):
    d = ctx.user_data["draft"]
    await send_card(msg.get_bot(), msg.chat_id, d, top="👀 Так будет выглядеть карточка:\n")
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Отправить", callback_data="ok"),
        InlineKeyboardButton("✖️ Отмена", callback_data="no"),
    ]])
    await msg.reply_text("Всё верно?", reply_markup=kb)
    return A_CONFIRM


async def add_confirm(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    d = ctx.user_data.pop("draft", None)
    if q.data == "no" or not d:
        await q.message.reply_text("Отменено.", reply_markup=main_menu())
        return ConversationHandler.END
    uid = q.from_user.id
    if store.count_by_owner(uid) >= MAX_LISTINGS:
        await q.message.reply_text("Лимит объявлений исчерпан.", reply_markup=main_menu())
        return ConversationHandler.END
    d["owner_id"] = uid
    d["status"] = "pending" if ADMIN_ID else "active"
    d["created"] = int(time.time())
    d["search_text"] = store.norm(f"{d['title']} {d['description']} {CAT_LABEL[d['category']]} {d['city']}")
    d["id"] = store.add_listing(d)
    await q.edit_message_reply_markup(None)
    if ADMIN_ID:
        kb = [[InlineKeyboardButton("✅ Одобрить", callback_data=f"adm:ok:{d['id']}"),
               InlineKeyboardButton("❌ Отклонить", callback_data=f"adm:no:{d['id']}")]]
        try:
            await send_card(ctx.bot, ADMIN_ID, d, top=f"🆕 На модерации #{d['id']} (от {uid})\n", kb=kb)
        except Exception as e:
            logging.warning("Не удалось отправить на модерацию: %s", e)
        text = "Готово! Объявление отправлено на модерацию — после проверки оно появится в поиске."
    else:
        text = "Готово! Объявление опубликовано."
    await q.message.reply_text(text, reply_markup=main_menu())
    return ConversationHandler.END


# ---------- поиск ----------
async def find_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["search"] = {"cat": None, "city": "", "text": ""}
    await update.message.reply_text("Какая категория нужна?", reply_markup=cat_kb("sc", with_all=True))
    return S_CAT


async def find_cat(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    key = q.data.split(":")[1]
    if key != "all" and key not in CAT_LABEL:
        return S_CAT
    ctx.user_data["search"]["cat"] = None if key == "all" else key
    await q.edit_message_text("Категория: " + ("все" if key == "all" else CAT_LABEL[key]))
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🌍 Любой город", callback_data="scity:any")]])
    await q.message.reply_text("Напишите город или нажмите кнопку:", reply_markup=kb)
    return S_CITY


async def find_city_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["search"]["city"] = update.message.text.strip()[:60]
    await do_search(ctx, update.effective_chat.id, 0)
    return ConversationHandler.END


async def find_city_any(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ctx.user_data["search"]["city"] = ""
    await do_search(ctx, q.message.chat_id, 0)
    return ConversationHandler.END


async def on_free_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    t = update.message.text.strip()
    if len(t) < 2:
        await update.message.reply_text("Напишите хотя бы 2 символа или используйте меню.", reply_markup=main_menu())
        return
    ctx.user_data["search"] = {"cat": None, "city": "", "text": t[:100]}
    await do_search(ctx, update.effective_chat.id, 0)


async def do_search(ctx: ContextTypes.DEFAULT_TYPE, chat_id: int, offset: int):
    s = ctx.user_data.get("search")
    if not s:
        await ctx.bot.send_message(chat_id, "Поиск устарел, начните заново.", reply_markup=main_menu())
        return
    rows, total = store.search(s["cat"], s["city"], s["text"], PAGE, offset)
    if total == 0:
        await ctx.bot.send_message(
            chat_id, "Ничего не нашлось. Попробуйте другой город или категорию.", reply_markup=main_menu())
        return
    if offset == 0:
        await ctx.bot.send_message(chat_id, f"Найдено объявлений: {total}", reply_markup=main_menu())
    for r in rows:
        kb = contact_rows(r) + [[InlineKeyboardButton("🚩 Пожаловаться", callback_data=f"rep:{r['id']}")]]
        await send_card(ctx.bot, chat_id, r, kb=kb)
    shown = offset + len(rows)
    if shown < total:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("Показать ещё", callback_data=f"more:{shown}")]])
        await ctx.bot.send_message(chat_id, f"Показано {shown} из {total}", reply_markup=kb)


async def on_more(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    try:
        await q.message.delete()
    except Exception:
        pass
    await do_search(ctx, q.message.chat_id, int(q.data.split(":")[1]))


async def on_report(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    lid = int(q.data.split(":")[1])
    r = store.get(lid)
    if not r:
        await q.answer("Объявление уже удалено.")
        return
    is_new = store.add_report(lid, q.from_user.id)
    await q.answer("Спасибо, жалоба отправлена." if is_new else "Вы уже жаловались на это объявление.")
    if is_new and ADMIN_ID:
        kb = [[InlineKeyboardButton("🚫 Скрыть объявление", callback_data=f"adm:block:{lid}")]]
        try:
            await send_card(ctx.bot, ADMIN_ID, r, top=f"🚩 Жалоба на #{lid} от {q.from_user.id}\n", kb=kb)
        except Exception as e:
            logging.warning("Не удалось отправить жалобу: %s", e)


# ---------- модерация ----------
async def on_admin(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not ADMIN_ID or q.from_user.id != ADMIN_ID:
        await q.answer("Нет доступа.", show_alert=True)
        return
    _, act, sid = q.data.split(":")
    r = store.get(int(sid))
    if not r:
        await q.answer("Объявления уже нет.")
        await q.edit_message_reply_markup(None)
        return
    new = {"ok": "active", "no": "rejected", "block": "blocked"}[act]
    store.set_status(r["id"], new)
    await q.answer("Готово.")
    await q.edit_message_reply_markup(None)
    msgs = {
        "active": f"✅ Ваше объявление «{r['title']}» опубликовано.",
        "rejected": f"❌ Объявление «{r['title']}» отклонено модератором.",
        "blocked": f"🚫 Объявление «{r['title']}» скрыто модератором.",
    }
    try:
        await ctx.bot.send_message(r["owner_id"], msgs[new])
    except Exception as e:
        logging.info("Не удалось уведомить владельца: %s", e)


# ---------- мои объявления ----------
def my_kb(r: dict) -> list[list[InlineKeyboardButton]]:
    row = []
    if r["status"] == "active":
        row.append(InlineKeyboardButton("⏸ Скрыть", callback_data=f"my:hide:{r['id']}"))
    elif r["status"] == "hidden":
        row.append(InlineKeyboardButton("▶️ Показать", callback_data=f"my:show:{r['id']}"))
    row.append(InlineKeyboardButton("🗑 Удалить", callback_data=f"my:del:{r['id']}"))
    return [row]


async def my_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    rows = store.by_owner(update.effective_user.id)
    if not rows:
        await update.message.reply_text("У вас пока нет объявлений. Нажмите «➕ Разместить объявление».")
        return
    for r in rows:
        await send_card(ctx.bot, update.effective_chat.id, r, top=STATUS_LABEL[r["status"]] + "\n", kb=my_kb(r))


async def on_my(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    _, act, sid = q.data.split(":")
    r = store.get(int(sid))
    if not r or r["owner_id"] != q.from_user.id:
        await q.answer("Объявление не найдено.")
        return
    await q.answer()
    chat_id = q.message.chat_id
    if act in ("hide", "show"):
        want_from, to = ("active", "hidden") if act == "hide" else ("hidden", "active")
        if r["status"] != want_from:
            return
        store.set_status(r["id"], to)
        r["status"] = to
        await q.message.delete()
        await send_card(ctx.bot, chat_id, r, top=STATUS_LABEL[to] + "\n", kb=my_kb(r))
    elif act == "del":
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("Да, удалить", callback_data=f"my:delyes:{r['id']}"),
            InlineKeyboardButton("Нет", callback_data=f"my:delno:{r['id']}"),
        ]])
        await q.edit_message_reply_markup(kb)
    elif act == "delyes":
        store.delete(r["id"])
        await q.message.delete()
        await ctx.bot.send_message(chat_id, "Объявление удалено.")
    elif act == "delno":
        await q.edit_message_reply_markup(InlineKeyboardMarkup(my_kb(r)))


# ---------- сборка ----------
async def remember_user(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Запоминаем username, чтобы предложить кнопку «Использовать @…» при создании объявления."""
    u = update.effective_user
    if u:
        ctx.user_data["_user"] = {"username": u.username}


def build_app() -> Application:
    app = Application.builder().token(TOKEN).build()

    # Всё в group=0: в одной группе срабатывает только первый подходящий обработчик,
    # поэтому свободный текст (в конце) не перехватывает ответы внутри диалогов.
    from telegram.ext import TypeHandler
    app.add_handler(TypeHandler(Update, remember_user), group=-1)

    conv_fallbacks = [
        CommandHandler(["cancel", "start"], cancel),
        MessageHandler(MENU_TEXTS, cancel),
    ]
    add_conv = ConversationHandler(
        entry_points=[CommandHandler("add", add_start),
                      MessageHandler(filters.Text([BTN_ADD]), add_start)],
        states={
            A_CAT: [CallbackQueryHandler(add_cat, pattern=r"^c:")],
            A_CITY: [MessageHandler(text_answer, add_city)],
            A_TITLE: [MessageHandler(text_answer, add_title)],
            A_DESC: [MessageHandler(text_answer, add_desc)],
            A_PRICE: [CallbackQueryHandler(skip_price, pattern=r"^skip$"),
                      MessageHandler(text_answer, add_price)],
            A_TG: [CallbackQueryHandler(tg_button, pattern=r"^(tg:me|skip)$"),
                   MessageHandler(text_answer, add_tg)],
            A_PHONE: [CallbackQueryHandler(skip_phone, pattern=r"^skip$"),
                      MessageHandler(text_answer, add_phone)],
            A_LINK: [CallbackQueryHandler(skip_link, pattern=r"^skip$"),
                     MessageHandler(text_answer, add_link)],
            A_PHOTO: [CallbackQueryHandler(skip_photo, pattern=r"^skip$"),
                      MessageHandler(filters.PHOTO, add_photo),
                      MessageHandler(filters.ALL & ~filters.COMMAND & ~MENU_TEXTS, photo_not_photo)],
            A_CONFIRM: [CallbackQueryHandler(add_confirm, pattern=r"^(ok|no)$")],
        },
        fallbacks=conv_fallbacks,
    )
    find_conv = ConversationHandler(
        entry_points=[CommandHandler("find", find_start),
                      MessageHandler(filters.Text([BTN_FIND]), find_start)],
        states={
            S_CAT: [CallbackQueryHandler(find_cat, pattern=r"^sc:")],
            S_CITY: [CallbackQueryHandler(find_city_any, pattern=r"^scity:any$"),
                     MessageHandler(text_answer, find_city_text)],
        },
        fallbacks=conv_fallbacks,
    )
    app.add_handler(add_conv)
    app.add_handler(find_conv)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler(["help", "menu"], help_cmd))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(MessageHandler(filters.Text([BTN_HELP]), help_cmd))
    app.add_handler(MessageHandler(filters.Text([BTN_MY]), my_list))
    app.add_handler(CommandHandler("my", my_list))

    app.add_handler(CallbackQueryHandler(on_more, pattern=r"^more:\d+$"))
    app.add_handler(CallbackQueryHandler(on_report, pattern=r"^rep:\d+$"))
    app.add_handler(CallbackQueryHandler(on_admin, pattern=r"^adm:(ok|no|block):\d+$"))
    app.add_handler(CallbackQueryHandler(on_my, pattern=r"^my:(hide|show|del|delyes|delno):\d+$"))

    app.add_handler(MessageHandler(text_answer, on_free_text))  # последним
    return app


def main():
    if not TOKEN:
        raise SystemExit("Задайте переменную окружения BOT_TOKEN.")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if not ADMIN_ID:
        logging.warning("ADMIN_ID не задан: модерации нет, объявления публикуются сразу.")
    store.init_db()
    build_app().run_polling()


if __name__ == "__main__":
    main()
