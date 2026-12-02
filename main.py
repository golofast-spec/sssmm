
import asyncio
import logging
import os
import re
import sqlite3
import time
import json

from datetime import datetime
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import (
    Message, CallbackQuery, ChatMemberUpdated,
    InlineKeyboardMarkup, InlineKeyboardButton
)
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest

load_dotenv()

TOKEN = os.getenv("BOT_TOKEN")
OWNER_ID = 6522216599
OWNER_SENDER_CHAT_ID = 2979939566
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
# OWNER CHECK
# =========================

def is_owner(m):
    if m.from_user and m.from_user.id == OWNER_ID:
        return True
    if m.sender_chat and m.sender_chat.id == OWNER_SENDER_CHAT_ID:
        return True
    return False


async def is_admin(m):
    if is_owner(m):
        return True

    if not m.from_user:
        return False

    try:
        member = await bot.get_chat_member(
            m.chat.id, m.from_user.id
        )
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
    matches = re.findall(
        r"(\d+)\s*([а-яА-Я]+)",
        text.lower()
    )

    for number, unit in matches:
        if unit not in UNITS:
            continue
        total += int(number) * UNITS[unit]

    return total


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
        db.execute(
            """INSERT OR REPLACE INTO chats
            (chat_id,title,approved)
            VALUES(?,?,0)""",
            (event.chat.id, event.chat.title or "Без названия")
        )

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
            db.execute(
                "DELETE FROM chats WHERE chat_id=?",
                (chat_id,)
            )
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

def get_target(m):
    if m.reply_to_message and m.reply_to_message.from_user:
        return m.reply_to_message.from_user.id

    return None


# =========================
# MODERATION
# =========================

async def moderation(m):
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

    if command in ("тишина", "снятьтишину"):
        duration = parse_duration(" ".join(parts[1:]))
        if command == "тишина" and duration <= 0:
            await m.reply("Укажи длительность. Например: Тишина 2 часа")
            return True

        permissions = None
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
                "Режим тишины включён."
                if command == "тишина"
                else "Режим тишины отключён."
            )
        except Exception as e:
            await m.reply(f"Не удалось изменить права чата: {e}")
        return True

    if command == "удалить":
        if m.reply_to_message:
            try:
                await m.reply_to_message.delete()
                await m.reply("Сообщение удалено.")
            except Exception:
                await m.reply("Не удалось удалить сообщение.")
        else:
            await m.reply("Ответь на сообщение командой «Удалить».")
        return True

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
            await m.reply(
                "Формат:\nНаградить\nНазвание награды"
            )
            return True

        with connect() as db:
            db.execute(
                "INSERT INTO awards(chat_id,user_id,name,created) VALUES(?,?,?,?)",
                (m.chat.id, target, award_name, int(time.time()))
            )

        await m.reply("🏅 Награда выдана!")
        return True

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
            f"Статистика чата:\nПредупреждения: {warnings}\nНаграды: {awards}"
        )
        return True

    if command == "лог":
        with connect() as db:
            rows = db.execute(
                "SELECT action,reason FROM logs WHERE chat_id=? ORDER BY id DESC LIMIT 10",
                (m.chat.id,)
            ).fetchall()

        await m.reply(
            "Последние действия:\n" + (
                "\n".join(f"{r['action']}: {r['reason']}" for r in rows)
                if rows else "История пуста."
            )
        )
        return True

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
            await m.reply("Пользователь назначен администратором.")
        except Exception:
            await m.reply("Не удалось повысить. Проверь права бота.")
        return True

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
            await m.reply("Права администратора сняты.")
        except Exception:
            await m.reply("Не удалось снять права.")
        return True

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

    if command == "снять":
        if not target:
            await m.reply("Ответь на сообщение пользователя.")
            return True
        with connect() as db:
            db.execute(
                "DELETE FROM warnings WHERE chat_id=? AND user_id=?",
                (m.chat.id, target)
            )
        await m.reply("Предупреждения сняты.")
        return True

    if command in ("мут", "бан", "варн", "кик", "размут", "разбан"):
        if not target:
            await m.reply("Ответь на сообщение пользователя.")
            return True

        duration = parse_duration(" ".join(parts[1:]))
        reason = "\n".join(lines[1:]).strip() or "Причина не указана"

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

            elif command == "бан":
                await bot.ban_chat_member(m.chat.id, target)

            elif command == "разбан":
                await bot.unban_chat_member(m.chat.id, target)

            elif command == "кик":
                await bot.ban_chat_member(m.chat.id, target)
                await bot.unban_chat_member(m.chat.id, target)

            elif command == "варн":
                with connect() as db:
                    db.execute(
                        "INSERT INTO warnings(chat_id,user_id,reason,created) VALUES(?,?,?,?)",
                        (m.chat.id, target, reason, int(time.time()))
                    )

            log_action(m.chat.id, target, command, reason)
            await m.reply(f"Выполнено: {command}\nПричина: {reason}")

        except Exception as e:
            await m.reply(f"Ошибка выполнения. Проверь права бота.\n{e}")

        return True

    return True


# =========================
# PERSONAL AND GLOBAL FILTERS
# =========================

async def check_filters(m):
    if not m.text or m.chat.type == ChatType.PRIVATE:
        return

    if not await allowed_chat(m.chat.id):
        return

    with connect() as db:
        rows = db.execute(
            """SELECT * FROM filters
            WHERE chat_id=? AND (user_id=0 OR user_id=?)""",
            (m.chat.id, m.from_user.id if m.from_user else 0)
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
                    m.from_user.id,
                    permissions={"can_send_messages": False},
                    until_date=int(time.time()) + duration
                )
                await m.delete()

            elif action == "бан":
                await bot.ban_chat_member(
                    m.chat.id, m.from_user.id
                )

            log_action(
                m.chat.id,
                m.from_user.id if m.from_user else 0,
                "банворд: " + action,
                reason
            )

        except Exception:
            logging.exception("Ошибка фильтра")

        return


# =========================
# OWNER PRIVATE COMMANDS
# =========================

async def owner_private(m):
    if m.chat.type != ChatType.PRIVATE or not is_owner(m):
        return False

    lines = m.text.splitlines()
    first = lines[0].strip().lower()

    # Добавление общего или персонального банворда:
    # Банворд
    # ID чата
    # ID пользователя или 0
    # Слово
    # действие
    # срок
    # причина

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
                    (chat_id,user_id,phrase,action,duration,reason)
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

    return False


# =========================
# AUTOMATIC REPLIES
# =========================

async def auto_reply(m):
    if not m.text:
        return False

    with connect() as db:
        row = db.execute(
            "SELECT answer FROM replies WHERE phrase=?",
            (norm(m.text),)
        ).fetchone()

    if row:
        await m.answer(row["answer"])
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
                await m.answer(
                    "Формат:\nДобавить ответ\nФраза\nОтвет"
                )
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

    if is_owner(m):
        return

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
