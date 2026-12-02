import asyncio
import logging
import os
import re
import sqlite3
import time

from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import (
    Message, CallbackQuery, ChatMemberUpdated,
    InlineKeyboardMarkup, InlineKeyboardButton
)
from aiogram.enums import ChatType

load_dotenv()

TOKEN = os.getenv("BOT_TOKEN")

OWNER_ID = 6522216599
OWNER_SENDER_CHAT_ID = -1002979939566
ANONYMOUS_BOT_ID = 1087968824

DB = "smyslovsky.db"

logging.basicConfig(level=logging.INFO)

bot = Bot(TOKEN)
dp = Dispatcher()

# =========================
# DATABASE
# =========================

def connect():
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    return db


def init_db():
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS chats (
            chat_id INTEGER PRIMARY KEY,
            title TEXT,
            approved INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS replies (
            phrase TEXT PRIMARY KEY,
            answer TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS filters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            user_id INTEGER DEFAULT 0,
            phrase TEXT NOT NULL,
            action TEXT NOT NULL,
            duration INTEGER DEFAULT 0,
            reason TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS warnings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            user_id INTEGER,
            reason TEXT,
            created INTEGER
        );

        CREATE TABLE IF NOT EXISTS awards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            user_id INTEGER,
            name TEXT,
            created INTEGER
        );

        CREATE TABLE IF NOT EXISTS admins (
            chat_id INTEGER,
            user_id INTEGER,
            PRIMARY KEY(chat_id,user_id)
        );

        CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            user_id INTEGER,
            action TEXT,
            reason TEXT,
            created INTEGER
        );
        """)


def norm(s):
    return re.sub(r"\s+", " ", s.strip()).casefold()


# =========================
# IDENTITY HELPERS
# =========================

def actor_id(m: Message) -> int:
    if m.sender_chat:
        return m.sender_chat.id
    if m.from_user and m.from_user.id != ANONYMOUS_BOT_ID:
        return m.from_user.id
    return 0


def is_owner(m: Message) -> bool:
    if m.from_user and m.from_user.id == OWNER_ID:
        return True
    if m.sender_chat and m.sender_chat.id == OWNER_SENDER_CHAT_ID:
        return True
    return False


async def is_admin(m: Message) -> bool:
    if is_owner(m):
        return True

    uid = actor_id(m)
    if not uid:
        return False

    try:
        member = await bot.get_chat_member(m.chat.id, uid)
        return member.status in ("creator", "administrator")
    except Exception:
        return False


async def allowed_chat(chat_id):
    with connect() as db:
        row = db.execute(
            "SELECT approved FROM chats WHERE chat_id=?",
            (chat_id,)
        ).fetchone()
    return bool(row and row["approved"])


def log_action(chat_id, user_id, action, reason):
    with connect() as db:
        db.execute(
            """INSERT INTO logs
            (chat_id,user_id,action,reason,created)
            VALUES(?,?,?,?,?)""",
            (chat_id, user_id, action, reason, int(time.time()))
        )


async def display_name_by_id(chat_id: int, user_id: int) -> str:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        u = member.user
        if u.username:
            return f"@{u.username}"
        return u.full_name
    except Exception:
        return f"id {user_id}"


# =========================
# DURATION
# =========================

UNITS = {
    "с": 1, "сек": 1, "секунд": 1, "секунды": 1,
    "м": 60, "мин": 60, "минут": 60, "минуты": 60,
    "ч": 3600, "час": 3600, "часа": 3600, "часов": 3600,
    "д": 86400, "день": 86400, "дня": 86400, "дней": 86400,
    "неделя": 604800, "недели": 604800, "недель": 604800,
    "месяц": 2592000, "месяца": 2592000, "месяцев": 2592000,
    "год": 31536000, "года": 31536000, "лет": 31536000,
}


def parse_duration(text):
    if not text:
        return 0

    total = 0
    matches = re.findall(r"(\d+)\s*([а-яА-Я]+)", text.lower())

    for number, unit in matches:
        if unit not in UNITS:
            continue
        total += int(number) * UNITS[unit]

    return total


def format_duration(seconds: int) -> str:
    if seconds <= 0:
        return "0 сек"
    parts = []
    for name, size in (
        ("год", 31536000), ("мес", 2592000),
        ("нед", 604800), ("д", 86400),
        ("ч", 3600), ("мин", 60), ("сек", 1),
    ):
        if seconds >= size:
            n = seconds // size
            seconds %= size
            parts.append(f"{n}{name}")
    return " ".join(parts) if parts else "0 сек"


# =========================
# APPROVAL SYSTEM
# =========================

@dp.my_chat_member()
async def bot_added(event: ChatMemberUpdated):
    if event.chat.type == ChatType.PRIVATE:
        return

    status = event.new_chat_member.status

    if status not in ("member", "administrator"):
        return

    with connect() as db:
        # если чат уже одобрен — не сбрасываем approved
        existing = db.execute(
            "SELECT approved FROM chats WHERE chat_id=?",
            (event.chat.id,)
        ).fetchone()

        approved = existing["approved"] if existing else 0

        db.execute(
            """INSERT OR REPLACE INTO chats
            (chat_id,title,approved)
            VALUES(?,?,?)""",
            (event.chat.id, event.chat.title or "Без названия", approved)
        )

    # если уже одобрен — не шлём заявку
    if existing and existing["approved"]:
        return

    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="Разрешить",
            callback_data=f"approve:{event.chat.id}"
        ),
        InlineKeyboardButton(
            text="Отклонить",
            callback_data=f"reject:{event.chat.id}"
        )
    ]])

    await bot.send_message(
        OWNER_ID,
        f"Новый запрос на подключение Смысловского!\n\n"
        f"Группа: {event.chat.title}\n"
        f"ID: {event.chat.id}\n\n"
        f"Разрешить работу бота?",
        reply_markup=keyboard
    )


@dp.callback_query(F.data.startswith(("approve:", "reject:")))
async def approval_callback(call: CallbackQuery):
    if not call.from_user or call.from_user.id != OWNER_ID:
        await call.answer("Нет доступа.", show_alert=True)
        return

    action, chat_id = call.data.split(":")
    chat_id = int(chat_id)

    if action == "approve":
        with connect() as db:
            db.execute(
                "UPDATE chats SET approved=1 WHERE chat_id=?",
                (chat_id,)
            )
        await call.message.edit_text(
            f"Группа {chat_id} одобрена. Смысловский активирован."
        )
    else:
        with connect() as db:
            db.execute("DELETE FROM chats WHERE chat_id=?", (chat_id,))
        try:
            await bot.send_message(
                chat_id,
                "Подключение Смысловского отклонено владельцем."
            )
            await bot.leave_chat(chat_id)
        except Exception:
            pass
        await call.message.edit_text(
            f"Подключение группы {chat_id} отклонено."
        )

    await call.answer()


# =========================
# TARGET
# =========================

def get_target(m: Message):
    if not m.reply_to_message:
        return None
    r = m.reply_to_message
    if r.sender_chat:
        return r.sender_chat.id
    if r.from_user and r.from_user.id != ANONYMOUS_BOT_ID:
        return r.from_user.id
    return None


# =========================
# MODERATION
# =========================

async def moderation(m: Message) -> bool:
    if m.chat.type == ChatType.PRIVATE or not m.text:
        return False

    if not await allowed_chat(m.chat.id):
        return False

    lines = m.text.splitlines()
    first = lines[0].strip()
    parts = first.split()

    if not parts:
        return False

    command = parts[0].lower()
    target = get_target(m)

    commands = {
        "мут", "размут", "бан", "разбан",
        "варн", "варны", "снять", "кик",
        "удалить", "тишина", "снятьтишину",
        "повысить", "разжаловать", "награда",
        "награды", "наградить", "лог", "статистика"
    }

    if command not in commands:
        return False

    if not await is_admin(m):
        await m.reply("Недостаточно прав.")
        return True

    # ---- ТИШИНА ----
    if command in ("тишина", "снятьтишину"):
        duration = parse_duration(" ".join(parts[1:]))
        if command == "тишина" and duration <= 0:
            await m.reply("Укажи длительность. Например: Тишина 2 часа")
            return True

        if command == "тишина":
            permissions = {
                "can_send_messages": False,
                "can_send_audios": False,
                "can_send_documents": False,
                "can_send_photos": False,
                "can_send_videos": False,
                "can_send_video_notes": False,
                "can_send_voice_notes": False,
                "can_send_polls": False,
                "can_send_other_messages": False,
                "can_add_web_page_previews": False,
            }
        else:
            permissions = {
                "can_send_messages": True,
                "can_send_audios": True,
                "can_send_documents": True,
                "can_send_photos": True,
                "can_send_videos": True,
                "can_send_video_notes": True,
                "can_send_voice_notes": True,
                "can_send_polls": True,
                "can_send_other_messages": True,
                "can_add_web_page_previews": True,
            }

        try:
            await bot.set_chat_permissions(
                m.chat.id,
                permissions=permissions,
                use_independent_chat_permissions=True
            )
            await m.reply(
                "🔇 Режим тишины включён."
                if command == "тишина"
                else "🔊 Режим тишины отключён."
            )
        except Exception as e:
            await m.reply(f"Не удалось изменить права чата: {e}")
        return True

    # ---- УДАЛИТЬ ----
    if command == "удалить":
        if m.reply_to_message:
            try:
                await m.reply_to_message.delete()
                await m.reply("🗑 Сообщение удалено.")
            except Exception:
                await m.reply("Не удалось удалить сообщение.")
        else:
            await m.reply("Ответь на сообщение командой «Удалить».")
        return True

    # ---- НАГРАДЫ ----
    if command in ("награда", "награды", "наградить"):
        if command == "награды":
            if not target:
                await m.reply("Ответь на сообщение пользователя.")
                return True

            with connect() as db:
                rows = db.execute(
                    "SELECT name FROM awards WHERE chat_id=? AND user_id=?",
                    (m.chat.id, target)
                ).fetchall()

            await m.reply(
                "Награды:\n" + (
                    "\n".join("🏅 " + r["name"] for r in rows)
                    if rows else "Пока нет наград."
                )
            )
            return True

        if not target:
            await m.reply("Ответь на сообщение пользователя.")
            return True

        award_name = "\n".join(lines[1:]).strip()

        if not award_name:
            await m.reply("Формат:\nНаградить\nНазвание награды")
            return True

        with connect() as db:
            db.execute(
                "INSERT INTO awards(chat_id,user_id,name,created) VALUES(?,?,?,?)",
                (m.chat.id, target, award_name, int(time.time()))
            )

        who = await display_name_by_id(m.chat.id, target)
        await m.reply(f"🏅 {who} получает награду: {award_name}")
        return True

    # ---- СТАТИСТИКА ----
    if command == "статистика":
        with connect() as db:
            warnings = db.execute(
                "SELECT COUNT(*) AS n FROM warnings WHERE chat_id=?",
                (m.chat.id,)
            ).fetchone()["n"]
            awards = db.execute(
                "SELECT COUNT(*) AS n FROM awards WHERE chat_id=?",
                (m.chat.id,)
            ).fetchone()["n"]
        await m.reply(
            f"📊 Статистика чата:\n"
            f"Предупреждения: {warnings}\n"
            f"Награды: {awards}"
        )
        return True

    # ---- ЛОГ ----
    if command == "лог":
        with connect() as db:
            rows = db.execute(
                "SELECT action,reason FROM logs WHERE chat_id=? ORDER BY id DESC LIMIT 10",
                (m.chat.id,)
            ).fetchall()

        await m.reply(
            "📜 Последние действия:\n" + (
                "\n".join(f"{r['action']}: {r['reason']}" for r in rows)
                if rows else "История пуста."
            )
        )
        return True

    # ---- ПОВЫСИТЬ ----
    if command == "повысить":
        if not is_owner(m):
            await m.reply("Назначать администраторов может только владелец бота.")
            return True
        if not target:
            await m.reply("Ответь на сообщение пользователя.")
            return True
        try:
            await bot.promote_chat_member(
                m.chat.id, target,
                can_manage_chat=True,
                can_delete_messages=True,
                can_restrict_members=True,
                can_invite_users=True,
                can_pin_messages=True,
                can_manage_video_chats=True
            )
            with connect() as db:
                db.execute(
                    "INSERT OR IGNORE INTO admins VALUES(?,?)",
                    (m.chat.id, target)
                )
            who = await display_name_by_id(m.chat.id, target)
            await m.reply(f"⬆️ {who} назначен администратором.")
        except Exception:
            await m.reply("Не удалось повысить. Проверь права бота.")
        return True

    # ---- РАЗЖАЛОВАТЬ ----
    if command == "разжаловать":
        if not is_owner(m):
            await m.reply("Только владелец бота может разжаловать.")
            return True
        if not target:
            await m.reply("Ответь на сообщение пользователя.")
            return True
        try:
            await bot.promote_chat_member(
                m.chat.id, target,
                can_manage_chat=False,
                can_delete_messages=False,
                can_restrict_members=False,
                can_invite_users=False,
                can_pin_messages=False,
                can_manage_video_chats=False
            )
            with connect() as db:
                db.execute(
                    "DELETE FROM admins WHERE chat_id=? AND user_id=?",
                    (m.chat.id, target)
                )
            who = await display_name_by_id(m.chat.id, target)
            await m.reply(f"⬇️ {who} больше не администратор.")
        except Exception:
            await m.reply("Не удалось снять права.")
        return True

    # ---- ВАРНЫ ----
    if command == "варны":
        if not target:
            await m.reply("Ответь на сообщение пользователя.")
            return True
        with connect() as db:
            rows = db.execute(
                "SELECT reason FROM warnings WHERE chat_id=? AND user_id=?",
                (m.chat.id, target)
            ).fetchall()
        await m.reply(
            "Предупреждения:\n" + (
                "\n".join(f"• {r['reason']}" for r in rows)
                if rows else "Предупреждений нет."
            )
        )
        return True

    # ---- СНЯТЬ ----
    if command == "снять":
        if not target:
            await m.reply("Ответь на сообщение пользователя.")
            return True
        with connect() as db:
            db.execute(
                "DELETE FROM warnings WHERE chat_id=? AND user_id=?",
                (m.chat.id, target)
            )
        who = await display_name_by_id(m.chat.id, target)
        await m.reply(f"✅ С {who} сняты все предупреждения.")
        return True

    # ---- МУТ/БАН/ВАРН/КИК/РАЗМУТ/РАЗБАН ----
    if command in ("мут", "бан", "варн", "кик", "размут", "разбан"):
        if not target:
            await m.reply("Ответь на сообщение пользователя.")
            return True

        duration = parse_duration(" ".join(parts[1:]))
        reason = "\n".join(lines[1:]).strip() or "Причина не указана"

        if target == OWNER_ID or target == OWNER_SENDER_CHAT_ID:
            await m.reply("Владельца наказывать нельзя.")
            return True

        who = await display_name_by_id(m.chat.id, target)

        try:
            if command == "мут":
                if duration <= 0:
                    await m.reply("Укажи срок мута. Например: Мут 5 часов")
                    return True
                await bot.restrict_chat_member(
                    m.chat.id,
                    target,
                    permissions={"can_send_messages": False},
                    until_date=int(time.time()) + duration
                )
                await m.reply(
                    f"🔇 {who} замьючен на {format_duration(duration)}.\n"
                    f"Причина: {reason}"
                )

            elif command == "размут":
                await bot.restrict_chat_member(
                    m.chat.id,
                    target,
                    permissions={
                        "can_send_messages": True,
                        "can_send_audios": True,
                        "can_send_documents": True,
                        "can_send_photos": True,
                        "can_send_videos": True,
                        "can_send_video_notes": True,
                        "can_send_voice_notes": True,
                        "can_send_polls": True,
                        "can_send_other_messages": True,
                        "can_add_web_page_previews": True,
                    }
                )
                await m.reply(f"🔊 {who} размьючен.")

            elif command == "бан":
                await bot.ban_chat_member(m.chat.id, target)
                await m.reply(f"⛔ {who} забанен.\nПричина: {reason}")

            elif command == "разбан":
                await bot.unban_chat_member(m.chat.id, target)
                await m.reply(f"✅ {who} разбанен.")

            elif command == "кик":
                await bot.ban_chat_member(m.chat.id, target)
                await bot.unban_chat_member(m.chat.id, target)
                await m.reply(f"👢 {who} выкинут из чата.\nПричина: {reason}")

            elif command == "варн":
                with connect() as db:
                    db.execute(
                        "INSERT INTO warnings(chat_id,user_id,reason,created) VALUES(?,?,?,?)",
                        (m.chat.id, target, reason, int(time.time()))
                    )
                    count = db.execute(
                        "SELECT COUNT(*) AS n FROM warnings WHERE chat_id=? AND user_id=?",
                        (m.chat.id, target)
                    ).fetchone()["n"]
                await m.reply(
                    f"⚠️ {who} получил предупреждение ({count}).\n"
                    f"Причина: {reason}"
                )

            log_action(m.chat.id, target, command, reason)

        except Exception as e:
            await m.reply(f"Ошибка выполнения. Проверь права бота.\n{e}")

        return True

    return True


# =========================
# FILTERS
# =========================

async def check_filters(m: Message):
    if not m.text or m.chat.type == ChatType.PRIVATE:
        return

    if not await allowed_chat(m.chat.id):
        return

    uid = actor_id(m)

    with connect() as db:
        rows = db.execute(
            """SELECT * FROM filters
            WHERE chat_id=? AND (user_id=0 OR user_id=?)""",
            (m.chat.id, uid)
        ).fetchall()

    text = norm(m.text)

    for row in rows:
        if norm(row["phrase"]) not in text:
            continue

        action = row["action"]
        reason = row["reason"] or "Запрещённое слово"

        try:
            if action == "удаление":
                await m.delete()

            elif action == "мут":
                duration = row["duration"] or 3600
                await bot.restrict_chat_member(
                    m.chat.id,
                    uid,
                    permissions={"can_send_messages": False},
                    until_date=int(time.time()) + duration
                )
                await m.delete()

            elif action == "бан":
                await bot.ban_chat_member(m.chat.id, uid)

            log_action(m.chat.id, uid, "банворд: " + action, reason)

        except Exception:
            logging.exception("Ошибка фильтра")

        return


# =========================
# OWNER PRIVATE COMMANDS
# =========================

async def owner_private(m: Message) -> bool:
    if m.chat.type != ChatType.PRIVATE or not is_owner(m):
        return False

    lines = m.text.splitlines()
    first = lines[0].strip().lower()

    if first == "добавить банворд":
        if len(lines) < 6:
            await m.answer(
                "Формат:\nДобавить банворд\n"
                "ID чата\nID пользователя (0 = все)\n"
                "Слово\nудаление / мут / бан\n"
                "Срок (например 5 минут)\nПричина"
            )
            return True

        try:
            chat_id = int(lines[1])
            user_id = int(lines[2])
            phrase = lines[3].strip()
            action = lines[4].strip().lower()
            duration = parse_duration(lines[5])
            reason = "\n".join(lines[6:]).strip()

            if action not in ("удаление", "мут", "бан"):
                await m.answer("Действие должно быть: удаление, мут или бан.")
                return True

            if action == "мут" and duration <= 0:
                await m.answer("Для мута нужен положительный срок.")
                return True

            with connect() as db:
                db.execute(
                    """INSERT INTO filters
                    (chat_id,user_id,phrase,action,duration,reason)
                    VALUES(?,?,?,?,?,?)""",
                    (chat_id, user_id, phrase, action, duration, reason)
                )

            await m.answer("Банворд добавлен.")
        except ValueError:
            await m.answer("ID чата и пользователя должны быть числами.")
        return True

    if first == "банворды":
        with connect() as db:
            rows = db.execute(
                "SELECT * FROM filters ORDER BY id DESC LIMIT 50"
            ).fetchall()

        if not rows:
            await m.answer("Банвордов пока нет.")
            return True

        result = "Банворды:\n\n"
        for r in rows:
            result += (
                f"ID: {r['id']}\nЧат: {r['chat_id']}\n"
                f"Пользователь: {r['user_id']}\n"
                f"Слово: {r['phrase']}\n"
                f"Действие: {r['action']}\n\n"
            )
        await m.answer(result[:4000])
        return True

    if first == "удалить банворд":
        if len(lines) < 2:
            await m.answer("Формат:\nУдалить банворд\nID правила")
            return True
        try:
            with connect() as db:
                db.execute("DELETE FROM filters WHERE id=?", (int(lines[1]),))
            await m.answer("Правило удалено.")
        except ValueError:
            await m.answer("ID должен быть числом.")
        return True

    # НОВОЕ: одобрить чат вручную по ID
    if first == "одобрить чат":
        if len(lines) < 2:
            await m.answer("Формат:\nОдобрить чат\n<ID чата>")
            return True
        try:
            chat_id = int(lines[1])
        except ValueError:
            await m.answer("ID должен быть числом.")
            return True

        try:
            chat = await bot.get_chat(chat_id)
            title = chat.title or chat.username or str(chat_id)
        except Exception:
            title = str(chat_id)

        with connect() as db:
            db.execute(
                """INSERT OR REPLACE INTO chats
                (chat_id,title,approved) VALUES(?,?,1)""",
                (chat_id, title)
            )

        await m.answer(f"✅ Чат {title} ({chat_id}) одобрен вручную.")
        return True

    return False


# =========================
# AUTOMATIC REPLIES
# =========================

async def auto_reply(m: Message) -> bool:
    if not m.text:
        return False

    text = norm(m.text)

    with connect() as db:
        rows = db.execute(
            "SELECT phrase, answer FROM replies"
        ).fetchall()

    if not rows:
        return False

    # 1. точное совпадение
    for r in rows:
        if norm(r["phrase"]) == text:
            await m.reply(r["answer"])  # реплай на сообщение
            return True

    # 2. вхождение (самая длинная фраза первой)
    matched = None
    matched_len = 0
    for r in rows:
        p = norm(r["phrase"])
        if p and p in text and len(p) > matched_len:
            matched = r
            matched_len = len(p)

    if matched:
        await m.reply(matched["answer"])  # реплай на сообщение
        return True

    return False


# =========================
# MAIN HANDLER
# =========================

@dp.message(CommandStart())
async def start(m: Message):
    await m.answer(
        "Привет! Я Смысловский.\n"
        "Модерация, банворды, награды и автоматические ответы.\n\n"
        "Владелец: управление через личку."
    )


@dp.message()
async def all_messages(m: Message):
    if not m.text:
        return

    if m.text.startswith("/id"):
        sender = m.sender_chat.id if m.sender_chat else "нет"
        user = m.from_user.id if m.from_user else "нет"
        await m.answer(
            f"Chat ID: {m.chat.id}\n"
            f"User ID: {user}\n"
            f"Sender chat ID: {sender}"
        )
        return

    if m.chat.type == ChatType.PRIVATE and is_owner(m):
        if await owner_private(m):
            return

        lines = m.text.splitlines()

        if lines[0].strip().lower() == "добавить ответ":
            if len(lines) < 3:
                await m.answer("Формат:\nДобавить ответ\nФраза\nОтвет")
                return

            phrase = norm(lines[1])
            answer = "\n".join(lines[2:]).strip()

            if not phrase or not answer:
                await m.answer("Фраза и ответ не могут быть пустыми.")
                return

            with connect() as db:
                db.execute(
                    "INSERT OR REPLACE INTO replies VALUES(?,?)",
                    (phrase, answer)
                )
            await m.answer("Автоматический ответ сохранён.")
            return

        if lines[0].strip().lower() == "ответы":
            with connect() as db:
                rows = db.execute(
                    "SELECT phrase,answer FROM replies ORDER BY phrase"
                ).fetchall()

            await m.answer(
                "\n\n".join(
                    f"Фраза: {r['phrase']}\nОтвет: {r['answer']}"
                    for r in rows
                )[:4000] or "Ответов пока нет."
            )
            return

        if lines[0].strip().lower() == "удалить ответ":
            if len(lines) < 2:
                await m.answer("Формат:\nУдалить ответ\nФраза")
                return

            with connect() as db:
                db.execute(
                    "DELETE FROM replies WHERE phrase=?",
                    (norm(lines[1]),)
                )
            await m.answer("Правило удалено.")
            return

        if lines[0].strip().lower() == "чаты":
            with connect() as db:
                rows = db.execute(
                    "SELECT * FROM chats ORDER BY title"
                ).fetchall()

            await m.answer(
                "\n".join(
                    f"{r['title']} | {r['chat_id']} | "
                    f"{'Одобрен' if r['approved'] else 'Ожидает'}"
                    for r in rows
                )[:4000] or "Чатов пока нет."
            )
            return

        if lines[0].strip().lower() == "отключить чат":
            if len(lines) < 2:
                await m.answer("Формат:\nОтключить чат\nID чата")
                return
            try:
                chat_id = int(lines[1])
                with connect() as db:
                    db.execute(
                        "UPDATE chats SET approved=0 WHERE chat_id=?",
                        (chat_id,)
                    )
                await m.answer("Чат отключён.")
            except ValueError:
                await m.answer("Некорректный ID.")
            return

    if m.chat.type != ChatType.PRIVATE:
        if not await allowed_chat(m.chat.id):
            return

        if is_owner(m) or await is_admin(m):
            if await moderation(m):
                return

        await check_filters(m)

    # АВТООТВЕТЫ — реплаем, для всех (включая владельца)
    await auto_reply(m)


# =========================
# RUN
# =========================

async def main():
    if not TOKEN:
        raise RuntimeError("Укажи BOT_TOKEN в переменных окружения.")

    init_db()

    me = await bot.get_me()
    logging.info("Смысловский запущен: @%s", me.username)

    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
