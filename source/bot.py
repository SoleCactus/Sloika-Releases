import telebot as tb
import sloikaToken
import sqlite3
from telebot import types
import tempfile
import santa
from pathlib import Path
from contextlib import closing
from datetime import datetime
from threading import Thread, Event
from zoneinfo import ZoneInfo
from telebot.apihelper import ApiTelegramException
from db_config import DB_PATH

"""🥐 Слойка 1.0 — Закритий реліз для ШІ-13.

Жеребкування, підтвердження отримання, публічні wishlist-и та
динамічні суперкористувачі зберігаються у SQLite.
Конфігурація: sloikaToken.py, db_config.py; база має бути на persistent volume.
"""

with sqlite3.connect(DB_PATH) as conn:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS participants (
            user_id INTEGER PRIMARY KEY,
            surname TEXT NOT NULL,
            name TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS banlist (
                user_id INTEGER PRIMARY KEY)""")
    conn.execute("""
            CREATE TABLE IF NOT EXISTS birthdays (
                user_id INTEGER PRIMARY KEY,
                day INTEGER NOT NULL,
                month TEXT NOT NULL)""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS birthday_notifications (
            user_id INTEGER NOT NULL,
            event_date TEXT NOT NULL,
            PRIMARY KEY (user_id, event_date))""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS scheduled_backups (
            backup_date TEXT PRIMARY KEY)""")


santa.init_schema(DB_PATH, getattr(sloikaToken, "superUsers", ()),
                  sloikaToken.founder)


def addBirthday(userID, day, month):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            INSERT INTO birthdays (user_id, day, month) VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                day = excluded.day,
                month = excluded.month
        """, (userID, day, month))


def isParticipant(userID):
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.execute(
            "SELECT 1 FROM participants WHERE user_id = ?", (userID,))
        return cursor.fetchone() is not None


def banParticipant(userID):
    db_path = DB_PATH

    with sqlite3.connect(db_path, timeout=15) as conn:
        conn.execute("BEGIN IMMEDIATE")
        santa.assert_unlocked(conn)
        cursor = conn.execute(
            "INSERT OR IGNORE INTO banlist (user_id) VALUES (?)",
            (userID,)
        )

        conn.execute(
            "DELETE FROM participants WHERE user_id = ?",
            (userID,)
        )
        conn.execute("DELETE FROM birthdays WHERE user_id = ?", (userID,))
        conn.execute("DELETE FROM birthday_notifications WHERE user_id = ?", (userID,))
        conn.execute("DELETE FROM wishlists WHERE user_id = ?", (userID,))
        conn.execute("DELETE FROM superusers WHERE user_id = ?", (userID,))

        return cursor.rowcount


def unbanParticipant(userID):
    with sqlite3.connect(
        DB_PATH) as conn:
        cursor = conn.execute("DELETE FROM banlist WHERE user_id = ?",(userID,))
        return cursor.rowcount

def getBannedParticipants():
    db_path = DB_PATH

    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute("SELECT user_id FROM banlist")
        return cursor.fetchall()

def addParticipant(userID, surname, name):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute("BEGIN IMMEDIATE")
        santa.assert_unlocked(conn)
        conn.execute("INSERT INTO participants (user_id, surname, name) VALUES (?, ?, ?)",
            (userID, surname, name))

def getParticipants():
    db_path = DB_PATH

    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute("SELECT user_id, surname, name FROM participants")
        return cursor.fetchall()

def getBirthdays():
    with sqlite3.connect(DB_PATH) as conn:
        return conn.execute("""
            SELECT p.user_id, p.surname, p.name, b.day, b.month
            FROM birthdays b
            JOIN participants p ON p.user_id = b.user_id
            ORDER BY p.surname COLLATE NOCASE, p.name COLLATE NOCASE
        """).fetchall()

def removeParticipant(userID):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute("BEGIN IMMEDIATE")
        santa.assert_unlocked(conn)
        cursor = conn.execute("DELETE FROM participants WHERE user_id = ?", (userID,))
        conn.execute("DELETE FROM birthdays WHERE user_id = ?", (userID,))
        conn.execute("DELETE FROM birthday_notifications WHERE user_id = ?", (userID,))
        conn.execute("DELETE FROM wishlists WHERE user_id = ?", (userID,))
        conn.execute("DELETE FROM superusers WHERE user_id = ?", (userID,))
        return cursor.rowcount

def isBanned(userID):
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.execute(
            "SELECT 1 FROM banlist WHERE user_id = ?",
            (userID,)
        )
        return cursor.fetchone() is not None


bot = tb.TeleBot(sloikaToken.TOKEN)
KYIV_TZ = ZoneInfo("Europe/Kyiv")
print("Sloyka 1.0 initialized")

@bot.message_handler(commands=["start"])
def welcome(message):
    bot.send_message(message.chat.id, "👋 Вітаю! Я Слойка — бот групи ШІ-13. 🥐\n"
                     "Для реєстрації введи /join.\n"
                     "Для перегляду побажань — /wishlist 🎁\n"
                     "Для свого списку побажань — /setwishlist.\n"
                     "Поставити одне анонімне запитання — /ask.\n"
                     "Щоб вказати день народження — /birthday 🎂\n"
                     "Усі команди — /help.")

@bot.message_handler(commands=["help"])
def userHelp(message):
    bot.reply_to(message, (
        "🥐 Що я вмію?\n"
        "/start — привітання\n"
        "/join — записатися до Слойки\n"
        "/leave — вийти зі списку (до жеребкування)\n"
        "/birthday — встановити день народження\n"
        "/wishlist — переглянути побажання всіх учасників 🎁\n"
        "/setwishlist — написати або змінити свої побажання\n"
        "/clearwishlist — прибрати свої побажання\n"
        "/mydraw — хто тобі випав у Таємному Миколаї 🎅\n"
        "/confirmmember — підтвердити отримання призначення\n"
        "/ask — одне анонімне запитання людині, якій даруєш\n"
        "/answer — відповісти на отримане запитання (один раз)\n"
        "Адміністраторські команди — /sudohelp (за наявності прав)"
    ))

@bot.message_handler(commands=["join"])
def register(message):
    userID = message.from_user.id

    if message.chat.type != "private":
        bot.reply_to(message, "Для реєстрації напиши мені в особисті повідомлення🥐")
        return

    if isBanned(userID):
        bot.reply_to(message, f"Вам заборонено реєстрацію😥\n"
                              "Щоб дізнатися причину та чи можливий розбан, зверніться до Івана\n"
                              f"Ваш ID: {userID}")
        return

    if isParticipant(userID):
        bot.reply_to(message, "Ти вже зареєстрований! 🥐")
        return

    msg = bot.reply_to(message, "Напиши своє прізвище🥐")
    bot.register_next_step_handler(msg, enterSurname)


def enterSurname(message):
    if (message.text is None or len(message.text.split()) != 1
            or len(message.text.strip()) > 60 or message.text.strip().startswith("/")):
        bot.reply_to(message, "Введи тільки прізвище одним словом. Спробуй /join ще раз🥐")
        return

    surname = message.text.strip()
    msg = bot.reply_to(message, "Тепер напиши своє ім'я🥐")
    bot.register_next_step_handler(msg, enterName, surname)


def enterName(message, surname):
    if (message.text is None or len(message.text.split()) != 1
            or len(message.text.strip()) > 60 or message.text.strip().startswith("/")):
        bot.reply_to(message, "Введи тільки ім'я одним словом. Спробуй /join ще раз🥐")
        return

    name = message.text.strip()
    userID = message.from_user.id

    if isBanned(userID):
        bot.reply_to(message, "Вам заборонено реєстрацію😥")
        return

    try:
        addParticipant(userID, surname, name)
        bot.reply_to(message, f"Зареєстровано: {surname} {name} 🥐")
    except sqlite3.IntegrityError:
        bot.reply_to(message, "Ти вже зареєстрований!")
    except santa.RaffleLockedError:
        bot.reply_to(message, "🎅 Реєстрація закрита: жеребкування вже відбулося. Звернись до Івана.")

@bot.message_handler(commands=["leave"])
def leave(message):
    userID = message.from_user.id

    try:
        removed = removeParticipant(userID)
    except santa.RaffleLockedError:
        bot.reply_to(message, "🎅 Зараз не можна виходити: жеребкування вже відбулося. Звернись до Івана.")
        return
    bot.reply_to(message, "Тебе видалено зі списку учасників, але ти можеш повернутися знову🥐"
                 if removed else "Тебе немає у списку учасників🥐")


BIRTHDAY_MONTHS = (
    "січня", "лютого", "березня", "квітня", "травня", "червня",
    "липня", "серпня", "вересня", "жовтня", "листопада", "грудня"
)
MONTH_DAYS = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
if len(BIRTHDAY_MONTHS) != 12:
    raise ValueError("BIRTHDAY_MONTHS має містити рівно 12 місяців")


def monthNumber(value):
    try:
        number = int(value)
        return number if 1 <= number <= 12 else None
    except (ValueError, TypeError):
        for i, month in enumerate(BIRTHDAY_MONTHS, start=1):
            if str(value).casefold() == str(month).casefold():
                return i
        return None


def birthdayDateText(day, month):
    return f"{day} {BIRTHDAY_MONTHS[month - 1]}"


def birthdayMonthKeyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    buttons = [
        types.InlineKeyboardButton(
            text=month.capitalize(), callback_data=f"birthday:month:{i}")
        for i, month in enumerate(BIRTHDAY_MONTHS, start=1)
    ]
    for i in range(0, len(buttons), 2):
        markup.row(*buttons[i:i + 2])
    return markup


def birthdayDayKeyboard(month):
    markup = types.InlineKeyboardMarkup(row_width=7)
    buttons = [
        types.InlineKeyboardButton(
            text=str(day), callback_data=f"birthday:day:{month}:{day}")
        for day in range(1, MONTH_DAYS[month - 1] + 1)
    ]
    for i in range(0, len(buttons), 7):
        markup.row(*buttons[i:i + 7])
    markup.row(types.InlineKeyboardButton(
        text="◀️ До місяців", callback_data="birthday:months"))
    return markup


@bot.message_handler(commands=["birthday"])
def enterBirthday(message):
    userID = message.from_user.id

    if message.chat.type != "private":
        bot.reply_to(message, "Використовуй /birthday в особистому чаті зі Слойкою🥐")
        return
    if isBanned(userID) or not isParticipant(userID):
        bot.reply_to(message, "Спочатку зареєструйся через /join🥐")
        return

    bot.reply_to(
        message,
        "🎂 Обери місяць свого народження:",
        reply_markup=birthdayMonthKeyboard())


@bot.callback_query_handler(
    func=lambda call: bool(call.data) and call.data.startswith("birthday:"))
def birthdayCallback(call):
    # Клавіатура персональна: обирати дату можна лише у власному приватному чаті.
    if (call.message is None or call.message.chat.type != "private"
            or call.message.chat.id != call.from_user.id):
        bot.answer_callback_query(call.id, "Скористайся /birthday в особистому чаті", show_alert=True)
        return

    userID = call.from_user.id
    if isBanned(userID) or not isParticipant(userID):
        bot.answer_callback_query(call.id, "Спочатку зареєструйся через /join", show_alert=True)
        return

    parts = call.data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    try:
        if action == "months" and len(parts) == 2:
            text = "🎂 Обери місяць свого народження:"
            markup = birthdayMonthKeyboard()
        elif action in ("month", "days") and len(parts) == 3:
            month = int(parts[2])
            if not 1 <= month <= 12:
                raise ValueError("Invalid month")
            text = f"🎂 {BIRTHDAY_MONTHS[month - 1].capitalize()} — обери день:"
            markup = birthdayDayKeyboard(month)
        elif action in ("day", "save") and len(parts) == 4:
            month = int(parts[2])
            day = int(parts[3])
            if not (1 <= month <= 12 and 1 <= day <= MONTH_DAYS[month - 1]):
                raise ValueError("Invalid birthday")

            if action == "day":
                text = f"🎂 Твій день народження — {birthdayDateText(day, month)}?"
                markup = types.InlineKeyboardMarkup()
                markup.row(
                    types.InlineKeyboardButton(
                        "✅ Зберегти", callback_data=f"birthday:save:{month}:{day}"),
                    types.InlineKeyboardButton(
                        "◀️ Назад", callback_data=f"birthday:days:{month}")
                )
            else:
                addBirthday(userID, day, month)
                text = f"✅ День народження збережено: {birthdayDateText(day, month)}! 🥐"
                markup = None
        else:
            raise ValueError("Unknown callback")
    except (ValueError, IndexError, TypeError):
        bot.answer_callback_query(call.id, "Некоректна дата. Спробуй /birthday знову", show_alert=True)
        return

    bot.answer_callback_query(call.id)
    bot.edit_message_text(
        text,
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=markup)

@bot.message_handler(commands=["sudohelp"])
def sudoHelp(message):
    if not isSuperuser(message.from_user.id):
        bot.reply_to(message, "У вас немає права використовувати цю команду😥")
        return
    if message.chat.type != "private":
        bot.reply_to(message, "Команди адміністрування доступні лише в особистих🥐")
        return
    msg = (
        "🥖 Суперкористувачі\n"
        "/announce — повідомлення всім учасникам\n"
        "/ping — адресна розсилка\n"
        "/list — список учасників із позначками ролей\n"
        "/banlist — заблоковані\n"
        "/birthdays — дні народження\n\n"
        "👩‍🍳 Адміністратори\n"
        "/delete — видалити учасника за ID чи прізвищем\n"
        "/ban — заблокувати за ID чи прізвищем\n"
        "/unban — розблокувати за ID\n\n"
        "👑 Лише засновник\n"
        "/draw — провести жеребкування (із підтвердженням)\n"
        "/drawstatus — усі пари й підтвердження\n"
        "/resenddraw — повторно доставити призначення\n"
        "/resetdraw — скасувати поточний раунд (із підтвердженням)\n"
        "/grantsuperuser — надати права СК\n"
        "/revokesuperuser — забрати права СК\n"
        "/backup — SQLite snapshot\n"
        "/stop — зупинити бота\n\n"
        "🎁 Учасники: /wishlist, /setwishlist, /clearwishlist, "
        "/mydraw, /confirmmember, /ask, /answer, /birthday, /join, /leave"
    )
    bot.reply_to(message, msg)


def isAdmin(userID):
    return userID == sloikaToken.founder or userID in getattr(sloikaToken, "admins", ())


def isSuperuser(userID):
    return isAdmin(userID) or santa.is_superuser(DB_PATH, userID)


def isFounder(message):
    if message.from_user.id != sloikaToken.founder:
        bot.reply_to(message, "Це команда лише для засновника🥐")
        return False
    if message.chat.type != "private":
        bot.reply_to(message, "Використовуй команду в особистому чаті зі Слойкою🥐")
        return False
    return True


def adminAccess(message):
    if not isAdmin(message.from_user.id):
        if isSuperuser(message.from_user.id):
            bot.reply_to(message, "Для цієї команди необхідні права адміністратора😥")
        else:
            bot.reply_to(message, "У вас немає права використовувати цю команду😥")
        return False
    if message.chat.type != "private":
        bot.reply_to(message, "Використовуй адміністративні команди в особистому чаті🥐")
        return False
    return True


def isPlainText(message):
    return (message.chat.type == "private" and message.text is not None
            and not message.text.strip().startswith("/"))

@bot.message_handler(commands=["announce"])
def announce(message):
    if not isSuperuser(message.from_user.id):
        bot.reply_to(message, "У вас немає права використовувати цю команду😥")
        return

    if message.chat.type != "private":
        bot.reply_to(message, "Використовуй команду в особистому чаті🥐")
        return

    msg = bot.reply_to(message, "Надішліть повідомлення для розсилки🥐")
    bot.register_next_step_handler(msg, sendAnnouncement)


def sendAnnouncement(message):
    if message.chat.type != "private" or not isSuperuser(message.from_user.id):
        return
    if message.text and message.text.startswith("/"):
        bot.reply_to(message, "Розсилку скасовано. Запусти /announce ще раз🥐")
        return
    sent = 0
    failed = 0
    for participant in getParticipants():
        if participant[0] == message.from_user.id:
            continue
        try:
            bot.copy_message(
                chat_id=participant[0],
                from_chat_id=message.chat.id,
                message_id=message.message_id
            )
            sent += 1
        except ApiTelegramException as error:
            failed += 1
            print(f"Не вдалося надіслати {participant[0]}: {error}")
    bot.reply_to(message, f"Розсилку завершено🥐\nНадіслано: {sent}\nПомилок: {failed}")

@bot.message_handler(commands=["ping"])
def ping(message):
    if not isSuperuser(message.from_user.id):
        bot.reply_to(message, "У вас немає права використовувати цю команду😥")
        return
    if message.chat.type != "private":
        bot.reply_to(message, "Використовуй /ping в особистому чаті зі Слойкою🥐")
        return
    msg = bot.reply_to(message, "Надішли або перешли повідомлення для отримувачів🥐")
    bot.register_next_step_handler(msg, enterMessage)


def enterMessage(message):
    if message.chat.type != "private" or not isSuperuser(message.from_user.id):
        return
    if message.text and message.text.startswith("/"):
        bot.reply_to(message, "Розсилку скасовано. Запусти /ping ще раз🥐")
        return
    msg = bot.reply_to(message, "Введи прізвища отримувачів через пробіл або їхні Telegram ID🥐")
    bot.register_next_step_handler(msg, pickUsers, message.chat.id, message.message_id)


def pickUsers(message, sourceChatID, sourceMessageID):
    if message.chat.type != "private" or not isSuperuser(message.from_user.id):
        return
    if not isPlainText(message) or not message.text.strip():
        bot.reply_to(message, "Введи прізвища або ID. Спробуй /ping ще раз🥐")
        return
    participants = getParticipants()
    queries = message.text.split()
    targets = {}
    missing = []
    for query in queries:
        matches = [p for p in participants if str(p[0]) == query or p[1].casefold() == query.casefold()]
        if not matches:
            missing.append(query)
        for p in matches:
            targets[p[0]] = p
    if missing:
        bot.reply_to(message, "Не знайдено: " + ", ".join(missing) + ". Перевір /list і повтори /ping🥐")
        return
    sent = failed = 0
    for userID in targets:
        try:
            bot.copy_message(chat_id=userID, from_chat_id=sourceChatID,
                             message_id=sourceMessageID)
            sent += 1
        except ApiTelegramException as error:
            failed += 1
            print(f"Не вдалося надіслати {userID}: {error}")
    bot.reply_to(message, f"Розсилку завершено🥐\nНадіслано: {sent}\nПомилок: {failed}")

@bot.message_handler(commands=["list"])
def userList(message):
    if not isSuperuser(message.from_user.id):
        bot.reply_to(message, "У вас немає права використовувати цю команду😥")
        return
    if message.chat.type != "private":
        bot.reply_to(message, "Переглядай /list лише в особистому чаті🥐")
        return
    participants = sorted(getParticipants(), key=lambda p: (p[1].casefold(), p[2].casefold()))
    privileged = santa.superuser_ids(DB_PATH)
    lines = []
    for i, (uid, surname, name) in enumerate(participants, 1):
        role = (" 👑 Власник" if uid == sloikaToken.founder else
                " 👩‍🍳 Адмін" if isAdmin(uid) else
                " ⭐ СК" if uid in privileged else "")
        lines.append(f"{i}. {uid} — {surname} {name}{role}")
    sendLongText(message.chat.id, "Список користувачів🥐", lines)


@bot.message_handler(commands=["banlist"])
def banList(message):
    if not isSuperuser(message.from_user.id):
        bot.reply_to(message, "У вас немає права використовувати цю команду😥")
        return
    if message.chat.type != "private":
        bot.reply_to(message, "Переглядай /banlist лише в особистому чаті🥐")
        return
    lines = [f"{i}: {p[0]}" for i, p in enumerate(getBannedParticipants(), 1)]
    sendLongText(message.chat.id, "Список заблокованих користувачів🥐", lines)


@bot.message_handler(commands=["birthdays"])
def birthdayList(message):
    if not isSuperuser(message.from_user.id):
        bot.reply_to(message, "У вас немає права використовувати цю команду😥")
        return
    if message.chat.type != "private":
        bot.reply_to(message, "Переглядай дні народження лише в особистому чаті зі Слойкою🥐")
        return
    birthdays = []
    for userID, surname, name, day, monthText in getBirthdays():
        month = monthNumber(monthText)
        if month and 1 <= day <= MONTH_DAYS[month - 1]:
            birthdays.append((month, day, surname, name))
    birthdays.sort(key=lambda row: (row[0], row[1], row[2].casefold()))
    lines = [f"{i}. {surname} {name} — {birthdayDateText(day, month)}"
             for i, (month, day, surname, name) in enumerate(birthdays, 1)]
    sendLongText(message.chat.id, "Список днів народження 🎂", lines)


def sendLongText(chatID, heading, lines):
    if not lines:
        bot.send_message(chatID, heading + "\nПоки порожньо🥐")
        return
    text = heading
    for line in lines:
        if len(text) + len(line) + 1 > 3900:
            bot.send_message(chatID, text)
            text = heading + " (продовження)"
        text += "\n" + line
    bot.send_message(chatID, text)

# Admin commands
@bot.message_handler(commands=["delete"])
def delete(message):
    requestParticipantAction(message, "delete")


@bot.message_handler(commands=["ban"])
def ban(message):
    requestParticipantAction(message, "ban")


def requestParticipantAction(message, action):
    if not adminAccess(message):
        return
    msg = bot.reply_to(message, "Введи Telegram ID або прізвище користувача🥐")
    bot.register_next_step_handler(msg, processParticipantAction, action)


def processParticipantAction(message, action):
    if not adminAccess(message):
        return
    if not isPlainText(message) or len(message.text.split()) != 1:
        bot.reply_to(message, f"Введи одне прізвище або ID. Почни /{action} заново🥐")
        return
    query = message.text.strip()
    if query.isdecimal():
        performParticipantAction(message.chat.id, action, int(query))
        return

    matches = [p for p in getParticipants() if p[1].casefold() == query.casefold()]
    if not matches:
        bot.reply_to(message, f"Прізвища «{query}» немає в списку учасників🥐")
        return
    if len(matches) == 1:
        performParticipantAction(message.chat.id, action, matches[0][0])
        return
    keyboard = types.InlineKeyboardMarkup(row_width=1)
    for userID, surname, name in matches:
        keyboard.add(types.InlineKeyboardButton(
            f"{surname} {name} ({userID})",
            callback_data=f"admin:{action}:{message.from_user.id}:{userID}"))
    bot.reply_to(message, f"Є кілька учасників із прізвищем {query}. Обери потрібного:",
                 reply_markup=keyboard)


def performParticipantAction(chatID, action, userID):
    if action == "delete":
        if isAdmin(userID):
            text = "Засновника або адміністратора не можна видалити цією командою🥐"
        else:
            try:
                removed = removeParticipant(userID)
                text = ("Користувача видалено зі списку учасників🥐" if removed
                        else "Користувача не знайдено🤨")
            except santa.RaffleLockedError:
                text = "🎅 Список заморожений після жеребкування. Спершу /resetdraw."
    elif action == "ban":
        if isAdmin(userID):
            text = "Засновника або адміністратора не можна заблокувати цією командою🥐"
        else:
            try:
                changed = banParticipant(userID)
                text = ("Користувача успішно заблоковано🥐" if changed
                        else "Користувач уже заблокований🤨")
            except santa.RaffleLockedError:
                text = "🎅 Список заморожений після жеребкування. Спершу /resetdraw."
    else:
        return
    bot.send_message(chatID, text)


@bot.callback_query_handler(func=lambda call: bool(call.data) and call.data.startswith("admin:"))
def adminCallback(call):
    parts = call.data.split(":")
    if (len(parts) != 4 or parts[1] not in ("delete", "ban")
            or not parts[2].isdigit() or not parts[3].isdigit()
            or int(parts[2]) != call.from_user.id
            or not isAdmin(call.from_user.id)
            or call.message is None or call.message.chat.type != "private"
            or call.message.chat.id != call.from_user.id):
        bot.answer_callback_query(call.id, "Недостатньо прав або застаріла кнопка", show_alert=True)
        return
    bot.answer_callback_query(call.id)
    bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id,
                                  reply_markup=None)
    performParticipantAction(call.message.chat.id, parts[1], int(parts[3]))


@bot.message_handler(commands=["unban"])
def unban(message):
    if not adminAccess(message):
        return
    msg = bot.reply_to(message, "Введи Telegram ID користувача для розблокування🥐")
    bot.register_next_step_handler(msg, processUnban)


def processUnban(message):
    if not adminAccess(message):
        return
    if not isPlainText(message) or not message.text.strip().isdecimal():
        bot.reply_to(message, "Потрібен Telegram ID. Почни /unban заново🥐")
        return
    changed = unbanParticipant(int(message.text.strip()))
    bot.reply_to(message, "Користувача успішно розблоковано🥐" if changed
                 else "Користувача не знайдено в бан-листі🤨")

# Founder only commands
@bot.message_handler(commands=["backup"])
def manualBackup(message):
    if not isFounder(message):
        return
    try:
        sendBackup("Резервна копія Слойки🥐")
    except Exception as error:
        print(f"Ручне резервне копіювання не вдалося: {error}")
        bot.reply_to(message, "Не вдалося створити резервну копію. Дивись логи 😥")


def sendBackup(caption):
    with tempfile.TemporaryDirectory(dir=str(Path(DB_PATH).parent)) as folder:
        path = Path(folder) / "sloyka_snapshot.db"
        with closing(sqlite3.connect(DB_PATH)) as source:
            with closing(sqlite3.connect(path)) as target:
                source.backup(target)
        with open(path, "rb") as file:
            bot.send_document(sloikaToken.founder, file, caption=caption)


def claimOnce(table, userID, dateText):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        if table == "birthday_notifications":
            cursor = conn.execute(
                "INSERT OR IGNORE INTO birthday_notifications (user_id, event_date) VALUES (?, ?)",
                (userID, dateText))
        else:
            cursor = conn.execute("INSERT OR IGNORE INTO scheduled_backups (backup_date) VALUES (?)",
                                  (dateText,))
        return cursor.rowcount == 1


def releaseClaim(table, userID, dateText):
    with sqlite3.connect(DB_PATH) as conn:
        if table == "birthday_notifications":
            conn.execute("DELETE FROM birthday_notifications WHERE user_id = ? AND event_date = ?",
                         (userID, dateText))
        else:
            conn.execute("DELETE FROM scheduled_backups WHERE backup_date = ?", (dateText,))


def checkScheduledEvents(now=None):
    if now is None:
        now = datetime.now(KYIV_TZ)
    else:
        now = now.astimezone(KYIV_TZ)
    today = now.date().isoformat()

    # Щоденна резервна копія після 03:00 за Києвом.
    if now.hour >= 3 and claimOnce("scheduled_backups", None, today):
        try:
            sendBackup(f"Автоматична копія Слойки за {today} 🥐")
        except Exception as error:
            releaseClaim("scheduled_backups", None, today)
            print(f"Помилка автоматичного бекапу: {error}")

    if now.hour < 9:
        return
    for userID, surname, name, day, monthText in getBirthdays():
        if day != now.day or monthNumber(monthText) != now.month:
            continue
        if not claimOnce("birthday_notifications", userID, today):
            continue
        try:
            bot.send_message(userID, f"🎉 З днем народження, {name}! 🎂\n \
                             Бажаю міцного здоров'я, гарного настрою, веселих пригод і успішно закритої сесії! 🥐\n \
                             З любов'ю, твій Слойка❤️")
        except Exception as error:
            releaseClaim("birthday_notifications", userID, today)
            print(f"Привітання {userID} не доставлено: {error}")


# Wishlist
WISHLIST_LIMIT = 1200
WISHLIST_PAGE_SIZE = 10


def wishlistMenu(page):
    participants = sorted(getParticipants(), key=lambda p: (p[1].casefold(), p[2].casefold()))
    pages = max(1, (len(participants) + WISHLIST_PAGE_SIZE - 1) // WISHLIST_PAGE_SIZE)
    page = max(0, min(int(page), pages - 1))
    members = participants[page * WISHLIST_PAGE_SIZE:(page + 1) * WISHLIST_PAGE_SIZE]
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    buttons = [types.InlineKeyboardButton(
        f"{surname} {name}", callback_data=f"wish:view:{uid}:{page}"
    ) for uid, surname, name in members]
    for i in range(0, len(buttons), 2):
        keyboard.row(*buttons[i:i + 2])
    nav = []
    if page > 0:
        nav.append(types.InlineKeyboardButton("◀️", callback_data=f"wish:page:{page - 1}"))
    if page + 1 < pages:
        nav.append(types.InlineKeyboardButton("▶️", callback_data=f"wish:page:{page + 1}"))
    if nav:
        keyboard.row(*nav)
    text = f"🎁 Wishlists групи ШІ-13 · сторінка {page + 1}/{pages}\nОбери одногрупника:"
    if not participants:
        text = "🎁 Зареєстрованих учасників поки немає."
    return text, keyboard


@bot.message_handler(commands=["wishlist"])
def showWishlists(message):
    text, markup = wishlistMenu(0)
    bot.reply_to(message, text, reply_markup=markup)


@bot.callback_query_handler(func=lambda call: bool(call.data) and call.data.startswith("wish:"))
def wishCallback(call):
    if call.message is None:
        bot.answer_callback_query(call.id, "Повідомлення вже недоступне")
        return
    parts = call.data.split(":")
    try:
        if len(parts) == 3 and parts[1] == "page":
            page = int(parts[2])
            text, markup = wishlistMenu(page)
        elif len(parts) == 4 and parts[1] == "view":
            uid, page = int(parts[2]), int(parts[3])
            person = santa.participant(DB_PATH, uid)
            if person is None:
                bot.answer_callback_query(call.id, "Учасника вже немає в списку", show_alert=True)
                return
            wishes = santa.wishlist(DB_PATH, uid)
            text = f"🎁 Побажання {person[1]} {person[2]}:\n\n{wishes or 'Поки немає побажань 🥐'}"
            markup = types.InlineKeyboardMarkup()
            markup.add(types.InlineKeyboardButton("◀️ До списку", callback_data=f"wish:page:{page}"))
        else:
            raise ValueError('Invalid callback')
        bot.answer_callback_query(call.id)
        try:
            bot.edit_message_text(text, call.message.chat.id, call.message.message_id,
                                  reply_markup=markup)
        except ApiTelegramException as error:
            if "message is not modified" not in str(error).lower():
                raise
    except (ValueError, IndexError):
        bot.answer_callback_query(call.id, "Некоректна кнопка", show_alert=True)


@bot.message_handler(commands=["setwishlist"])
def requestWishlist(message):
    if message.chat.type != "private":
        bot.reply_to(message, "Писати wishlist можна лише в особистому чаті зі Слойкою🥐")
        return
    if not isParticipant(message.from_user.id) or isBanned(message.from_user.id):
        bot.reply_to(message, "Спершу зареєструйся через /join🥐")
        return
    old = santa.wishlist(DB_PATH, message.from_user.id)
    if old:
        bot.reply_to(message, f"Твої чинні побажання:\n{old}")
    msg = bot.reply_to(message,
        f"🎁 Напиши свої побажання одним повідомленням (до {WISHLIST_LIMIT} символів).\n"
        "Їх зможе побачити кожен через /wishlist.\n"
        "Для скасування надішли /cancel.")
    bot.register_next_step_handler(msg, processWishlist)


def processWishlist(message):
    if not isPlainText(message):
        bot.reply_to(message, "Зміни скасовано. Спробуй /setwishlist ще раз🥐")
        return
    if not isParticipant(message.from_user.id) or isBanned(message.from_user.id):
        bot.reply_to(message, "Тебе немає в списку учасників🥐")
        return
    wish = message.text.strip()
    if not wish or len(wish) > WISHLIST_LIMIT:
        bot.reply_to(message, f"Напиши від 1 до {WISHLIST_LIMIT} символів. /setwishlist — повторити.")
        return
    santa.save_wishlist(DB_PATH, message.from_user.id, wish)
    bot.reply_to(message, "🎁 Побажання збережено! Їх уже видно через /wishlist 🥐")


@bot.message_handler(commands=["clearwishlist"])
def clearWishlist(message):
    if message.chat.type != "private":
        bot.reply_to(message, "Змінюй wishlist тільки в особистому чаті🥐")
        return
    removed = santa.delete_wishlist(DB_PATH, message.from_user.id)
    bot.reply_to(message, "🎁 Побажання видалено." if removed else "У тебе ще немає wishlist-а🥐")


def drawMessage(assignment):
    draw_id, _, receiver_id, _, receiver_name, _, _ = assignment
    wishes = santa.wishlist(DB_PATH, receiver_id)
    text = (f"🎅 Таємний Миколай · жеребкування №{draw_id}!\n\n"
            f"🎁 Ти готуєш подарунок для: {receiver_name}\n\n"
            "🤫 Тримай це в таємниці, щоб сюрприз вдався!\n"
            "Коли прочитаєш своє призначення — натисни кнопку нижче.\n\n")
    if wishes:
        text += f"📝 Побажання отримувача:\n{wishes}\n\n"
    else:
        text += "📝 У цієї людини ще немає wishlist-а. Перевір /wishlist пізніше.\n\n"
    text += "Ти можеш подивитися призначення через /mydraw, побажання — через /wishlist, а один раз анонімно уточнити деталі подарунка — через /ask."
    keyboard = types.InlineKeyboardMarkup()
    keyboard.add(types.InlineKeyboardButton(
        "✅ Я отримав призначення", callback_data=f"draw:confirm:{draw_id}"))
    return text, keyboard


def deliverDraw(giver_id):
    """Resend *the saved assignment*; never re-shuffle."""
    assignment = santa.assignment_for(DB_PATH, giver_id)
    if not assignment:
        return False, "Не знайдено призначення в активному жеребкуванні"
    draw_id = assignment[0]
    text, keyboard = drawMessage(assignment)
    try:
        sent = bot.send_message(giver_id, text, reply_markup=keyboard)
    except ApiTelegramException as error:
        santa.update_delivery(DB_PATH, draw_id, giver_id, "failed", str(error)[:500])
        print(f"Не доставлено жеребкування {draw_id} учаснику {giver_id}: {error}")
        return False, str(error)
    except Exception as error:
        santa.update_delivery(DB_PATH, draw_id, giver_id, "failed", str(error)[:500])
        print(f"Помилка відправки жеребкування {draw_id} учаснику {giver_id}: {error}")
        return False, str(error)
    santa.update_delivery(DB_PATH, draw_id, giver_id, "sent", message_id=sent.message_id)
    return True, "Доставлено"


@bot.message_handler(commands=["draw"])
def requestDraw(message):
    if not isFounder(message):
        return
    if santa.active_round(DB_PATH):
        bot.reply_to(message, "🎅 Жеребкування вже проведене. Дивись /drawstatus.\n"
                     "Повторний запуск можливий лише через /resetdraw.")
        return
    participants = getParticipants()
    if len(participants) < 3:
        bot.reply_to(message, "Для жеребкування потрібно щонайменше 3 учасники🥐")
        return
    keyboard = types.InlineKeyboardMarkup()
    keyboard.row(types.InlineKeyboardButton("🎲 ЖЕРЕБКУВАТИ", callback_data="draw:start"),
                 types.InlineKeyboardButton("❌ Скасувати", callback_data="draw:cancel"))
    bot.reply_to(message,
        f"🎅 Підтвердити початок Таємного Миколая для {len(participants)} учасників?\n"
        "Список після початку заморозиться. Кожен отримає особисте повідомлення.",
        reply_markup=keyboard)


@bot.message_handler(commands=["drawstatus"])
def drawStatus(message):
    if not isFounder(message):
        return
    active = santa.active_round(DB_PATH)
    if not active:
        bot.reply_to(message, "🎅 Активного жеребкування ще немає.")
        return
    assignments = santa.assignments(DB_PATH, active[0])
    confirmed = sum(bool(a['confirmed_at']) for a in assignments)
    sent = sum(a['delivery_status'] == 'sent' for a in assignments)
    failed = sum(a['delivery_status'] == 'failed' for a in assignments)
    pending = sum(a['delivery_status'] == 'pending' for a in assignments)
    heading = (f"🎅 Жеребкування №{active[0]} · {active[1]}\n"
               f"Відправлено {sent}/{len(assignments)}, підтверджено {confirmed}/{len(assignments)}, "
               f"помилки {failed}, очікують {pending}.\n"
               "✅ підтверджено · 📨 доставлено · ❌ помилка · ⏳ очікує")
    anon = santa.anonymous_stats(DB_PATH)
    heading += (f"\n❔ Анонімні запитання: {anon['sent']} доставлено, "
                f"{anon['answered']} відповідей, помилки доставки "
                f"{anon['failed'] + anon['answer_failed']}.")
    lines = []
    for a in assignments:
        badge = ('✅' if a['confirmed_at'] else
                 '📨' if a['delivery_status'] == 'sent' else
                 '❌' if a['delivery_status'] == 'failed' else '⏳')
        lines.append(f"{badge} {a['giver_name']} ({a['giver_id']}) → {a['receiver_name']}")
        if a['last_error']:
            lines.append(f"   ⚠️ {a['last_error'][:130]}")
    sendLongText(message.chat.id, heading, lines)


@bot.message_handler(commands=["mydraw"])
def myDraw(message):
    if message.chat.type != "private":
        bot.reply_to(message, "🎅 Призначення — секрет. Напиши /mydraw Слойці в особисті.")
        return
    if not santa.active_round(DB_PATH):
        bot.reply_to(message, "🎅 Жеребкування ще не розпочалося.")
        return
    if not santa.assignment_for(DB_PATH, message.from_user.id):
        bot.reply_to(message, "Ти не брав участі в цьому жеребкуванні🥐")
        return
    success, reason = deliverDraw(message.from_user.id)
    if not success:
        bot.reply_to(message, "Не вдалося надіслати призначення. Спробуй ще раз🥐")


@bot.message_handler(commands=["confirmmember", "confirmMember"])
def confirmMember(message):
    if message.chat.type != "private":
        bot.reply_to(message, "Підтверджуй отримання лише в особистому чаті🥐")
        return
    assignment = santa.assignment_for(DB_PATH, message.from_user.id)
    if not assignment:
        bot.reply_to(message, "Активного призначення для тебе немає🥐")
        return
    if assignment[6]:
        bot.reply_to(message, "✅ Ти вже підтвердив отримання. Дякую!")
        return
    if assignment[5] != 'sent':
        bot.reply_to(message, "Спершу отримай своє призначення через /mydraw🥐")
        return
    confirmed = santa.confirm_delivery(DB_PATH, message.from_user.id)
    bot.reply_to(message, "✅ Отримання підтверджено, дякую! Бережи таємницю 🎁"
                 if confirmed else "Не вдалося підтвердити. Спробуй /confirmmember ще раз🥐")


@bot.message_handler(commands=["resetdraw"])
def requestResetDraw(message):
    if not isFounder(message):
        return
    active = santa.active_round(DB_PATH)
    if not active:
        bot.reply_to(message, "Активного жеребкування немає🥐")
        return
    keyboard = types.InlineKeyboardMarkup()
    keyboard.row(types.InlineKeyboardButton(
        "⚠️ СКИНУТИ", callback_data=f"draw:reset:{active[0]}"),
        types.InlineKeyboardButton("❌ Скасувати", callback_data="draw:cancel"))
    bot.reply_to(message,
        f"⚠️ Справді скинути жеребкування №{active[0]}?\n"
        "Старі повідомлення залишаться в людей! Новий випадковий розподіл потребуватиме "
        "окремого /draw. Старий раунд залишиться в історії БД.", reply_markup=keyboard)


@bot.callback_query_handler(func=lambda call: bool(call.data) and call.data.startswith("draw:"))
def drawCallback(call):
    parts = call.data.split(":")
    if not call.message or call.message.chat.type != "private" or call.message.chat.id != call.from_user.id:
        bot.answer_callback_query(call.id, "Тільки в особистому чаті", show_alert=True)
        return
    action = parts[1] if len(parts) >= 2 else ""
    if action == "confirm" and len(parts) == 3:
        assignment = santa.assignment_for(DB_PATH, call.from_user.id)
        if assignment is None or not parts[2].isdigit() or assignment[0] != int(parts[2]):
            bot.answer_callback_query(call.id, "Ця кнопка від старого жеребкування", show_alert=True)
            return
        confirmed = santa.confirm_delivery(DB_PATH, call.from_user.id)
        bot.answer_callback_query(call.id,
            "✅ Отримання підтверджено!" if confirmed or assignment[6] else
            "Не вдалося підтвердити, спробуй /confirmmember", show_alert=True)
        if confirmed:
            bot.send_message(call.from_user.id, "🥐 Дякую! Тримай інтригу до обміну подарунками 🎁")
        return
    if call.from_user.id != sloikaToken.founder:
        bot.answer_callback_query(call.id, "Це може зробити лише засновник", show_alert=True)
        return
    if action == "cancel" and len(parts) == 2:
        bot.answer_callback_query(call.id, "Скасовано")
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        return
    if action == "start" and len(parts) == 2:
        bot.answer_callback_query(call.id, "Запускаю жеребкування")
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        try:
            draw_id, total = santa.begin_draw(DB_PATH)
        except santa.ActiveDrawError:
            bot.send_message(call.from_user.id, "Жеребкування вже було проведено. /drawstatus")
            return
        except santa.TooFewParticipantsError:
            bot.send_message(call.from_user.id, "Замало учасників для жеребкування (потрібно 3+).")
            return
        sent, failed = 0, 0
        for a in santa.assignments(DB_PATH, draw_id):
            success, _ = deliverDraw(a['giver_id'])
            if success:
                sent += 1
            else:
                failed += 1
        bot.send_message(call.from_user.id,
            f"🎲 Жеребкування №{draw_id} створено для {total} учасників!\n"
            f"📨 Доставлено: {sent}; ❌ помилки: {failed}.\n"
            "Перевір пари та підтвердження: /drawstatus\n"
            "При помилках скористайся /resenddraw. Жеребкування НЕ перезапускається автоматично.")
        return
    if action == "reset" and len(parts) == 3 and parts[2].isdigit():
        bot.answer_callback_query(call.id)
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        if santa.reset_draw(DB_PATH, int(parts[2])):
            bot.send_message(call.from_user.id,
                f"⚠️ Раунд №{parts[2]} скинуто. Учасники можуть знову реєструватись; новий розподіл — /draw.\n"
                "Нагадай усім про скасування старих повідомлень!")
        else:
            bot.send_message(call.from_user.id, "Цей раунд уже не активний. /drawstatus")
        return
    bot.answer_callback_query(call.id, "Невідома кнопка", show_alert=True)


# Founder-only management of saved superusers and failed draw messages.
@bot.message_handler(commands=["grantsuperuser"])
def grantSuperuser(message):
    requestOwnerTarget(message, "grant")


@bot.message_handler(commands=["revokesuperuser"])
def revokeSuperuser(message):
    requestOwnerTarget(message, "revoke")


@bot.message_handler(commands=["resenddraw"])
def resendDraw(message):
    requestOwnerTarget(message, "resend")


def requestOwnerTarget(message, action):
    if not isFounder(message):
        return
    if action == "resend" and not santa.active_round(DB_PATH):
        bot.reply_to(message, "Активного жеребкування немає🥐")
        return
    label = {"grant": "кому надати права суперкористувача",
             "revoke": "у кого забрати права суперкористувача",
             "resend": "кому повторно надіслати результат жеребкування"}[action]
    msg = bot.reply_to(message, f"Введи ID або прізвище користувача, {label}: 🥐")
    bot.register_next_step_handler(msg, processOwnerTarget, action)


def processOwnerTarget(message, action):
    if not isFounder(message):
        return
    if not isPlainText(message) or len(message.text.split()) != 1:
        bot.reply_to(message, "Введи один ID або одне прізвище. Спробуй команду знову🥐")
        return
    query = message.text.strip()
    if action == "resend":
        active = santa.active_round(DB_PATH)
        people = [(a['giver_id'], *a['giver_name'].split(' ', 1))
                  for a in santa.assignments(DB_PATH, active[0])] if active else []
    else:
        people = getParticipants()
    matches = [p for p in people if str(p[0]) == query or p[1].casefold() == query.casefold()]
    if not matches:
        bot.reply_to(message, f"Не знайдено «{query}». Перевір /list або /drawstatus🥐")
        return
    if len(matches) == 1:
        performOwnerAction(message.chat.id, action, matches[0][0])
        return
    keyboard = types.InlineKeyboardMarkup(row_width=1)
    for uid, surname, name in matches:
        keyboard.add(types.InlineKeyboardButton(
            f"{surname} {name} ({uid})", callback_data=f"owner:{action}:{uid}"))
    bot.reply_to(message, "Знайшов кількох. Обери потрібного:", reply_markup=keyboard)


def performOwnerAction(chat_id, action, user_id):
    if action in ("grant", "revoke"):
        person = santa.participant(DB_PATH, user_id)
        if person is None:
            bot.send_message(chat_id, "СК можна призначити лише зареєстрованому учаснику🥐")
            return
        if isAdmin(user_id):
            bot.send_message(chat_id, "👑 Ця людина вже адмін/власник; її права захищені.")
            return
        changed = santa.set_superuser(DB_PATH, user_id, grant=(action == "grant"))
        if changed:
            bot.send_message(chat_id,
                f"{'⭐ Призначено СК' if action == 'grant' else '✅ Права СК відкликано'}: {person[1]} {person[2]}.")
        else:
            bot.send_message(chat_id,
                "Ця людина вже має роль СК." if action == "grant" else "Ця людина не є СК.")
    elif action == "resend":
        success, reason = deliverDraw(user_id)
        bot.send_message(chat_id, ("📨 Призначення надіслано повторно." if success else
                                   f"❌ Не вдалося доставити: {reason[:300]}"))


@bot.callback_query_handler(func=lambda call: bool(call.data) and call.data.startswith("owner:"))
def ownerTargetCallback(call):
    parts = call.data.split(":")
    if (call.from_user.id != sloikaToken.founder or call.message is None or
            call.message.chat.type != "private" or call.message.chat.id != sloikaToken.founder or
            len(parts) != 3 or parts[1] not in ("grant", "revoke", "resend") or
            not parts[2].isdigit()):
        bot.answer_callback_query(call.id, "Недостатньо прав", show_alert=True)
        return
    bot.answer_callback_query(call.id)
    bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
    performOwnerAction(call.message.chat.id, parts[1], int(parts[2]))



# Anonymous questions
def deliverAnonymousQuestion(record):
    if record is None or not santa.active_round(DB_PATH) or record['round_id'] != santa.active_round(DB_PATH)[0]:
        return False
    if record['question_status'] == 'sent':
        return True
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(
        '✉️ Відповісти один раз', callback_data=f"anon:answer:{record['round_id']}"))
    try:
        sent = bot.send_message(record['receiver_id'],
            '🎅 Твій Таємний Миколай має одне анонімне запитання!\n\n'
            f"❔ {record['question']}\n\n"
            'Можеш дати одну коротку відповідь через кнопку або /answer. '
            'Слойка не показує особу дарувальника.',
            reply_markup=markup)
    except Exception as error:
        santa.record_question_delivery(DB_PATH, record['round_id'], record['giver_id'], False)
        print(f"Не вдалося доставити анонімне запитання у раунді {record['round_id']}: {type(error).__name__}")
        return False
    santa.record_question_delivery(DB_PATH, record['round_id'], record['giver_id'], True, sent.message_id)
    return True


def deliverAnonymousAnswer(record):
    if record is None or not santa.active_round(DB_PATH) or record['round_id'] != santa.active_round(DB_PATH)[0]:
        return False
    if record['answer'] is None:
        return False
    if record['answer_status'] == 'sent':
        return True
    try:
        sent = bot.send_message(record['giver_id'],
            '✉️ Відповідь на твоє анонімне запитання:\n\n'
            f"💬 {record['answer']}\n\n"
            '🎁 Тепер планувати подарунок буде простіше!')
    except Exception as error:
        santa.record_answer_delivery(DB_PATH, record['round_id'], record['giver_id'], False)
        print(f"Не вдалося доставити анонімну відповідь у раунді {record['round_id']}: {type(error).__name__}")
        return False
    santa.record_answer_delivery(DB_PATH, record['round_id'], record['giver_id'], True, sent.message_id)
    return True


@bot.message_handler(commands=['ask'])
def askAnonymous(message):
    if message.chat.type != 'private':
        bot.reply_to(message, '🤫 Такі запитання можна ставити лише Слойці в особистих повідомленнях.')
        return
    assignment = santa.assignment_for(DB_PATH, message.from_user.id)
    if assignment is None:
        bot.reply_to(message, 'Спершу потрібно взяти участь у жеребкуванні та отримати призначення.')
        return
    record = santa.question_by_giver(DB_PATH, message.from_user.id)
    if record is not None:
        if record['question_status'] == 'failed':
            success = deliverAnonymousQuestion(record)
            bot.reply_to(message, '✅ Твоє попереднє запитання надіслано ще раз.' if success
                         else '❌ Telegram поки не приймає повідомлення. Спробуй /ask пізніше.')
        else:
            bot.reply_to(message, '🎅 Ти вже використав своє єдине анонімне запитання в цьому жеребкуванні.')
        return
    prompt = bot.reply_to(message,
        f'🎁 Напиши ОДНЕ запитання (до {santa.QUESTION_LIMIT} символів) людині, '
        'якій ти даруєш подарунок.\n\n'
        'Слойка передасть лише текст — без твоєї особи. Не пиши імена, '
        'прізвища, @нікнейми та посилання. Запитання після відправлення змінити не можна.\n'
        'Для скасування — /cancel.')
    bot.register_next_step_handler(prompt, submitAnonymousQuestion, assignment[0])


def submitAnonymousQuestion(message, expected_round_id):
    if not isPlainText(message):
        bot.reply_to(message, 'Запитання не надіслано. Використай /ask знову.')
        return
    try:
        record = santa.create_question(DB_PATH, message.from_user.id, message.text, expected_round_id)
    except santa.AnonymousMessageError as error:
        bot.reply_to(message, f'❌ {error}\nВиправ текст через /ask.')
        return
    except santa.QuestionUnavailableError as error:
        bot.reply_to(message, str(error))
        return
    if deliverAnonymousQuestion(record):
        bot.reply_to(message, '✅ Слойка передав твоє запитання анонімно! Ліміт використано. 🎅')
    else:
        bot.reply_to(message, '⚠️ Запитання збережено, але Telegram не зміг його доставити. '
                     'Повтори /ask пізніше — Слойка надішле той самий текст.')


@bot.message_handler(commands=['answer'])
def answerAnonymous(message):
    if message.chat.type != 'private':
        bot.reply_to(message, '🤫 Відповісти можна лише в особистому чаті зі Слойкою.')
        return
    record = santa.question_by_receiver(DB_PATH, message.from_user.id)
    if record is None or record['question_status'] != 'sent':
        bot.reply_to(message, 'У тебе поки немає анонімного запитання.')
        return
    if record['answer'] is not None:
        if record['answer_status'] == 'failed':
            success = deliverAnonymousAnswer(record)
            bot.reply_to(message, '✅ Попередня відповідь доставлена.' if success
                         else '⚠️ Не вдалося доставити. Повтори /answer пізніше.')
        else:
            bot.reply_to(message, '✅ Ти вже використав свою єдину відповідь.')
        return
    prompt = bot.reply_to(message,
        f"🎅 Запитання до тебе:\n\n❔ {record['question']}\n\n"
        f'Напиши коротку відповідь до {santa.ANSWER_LIMIT} символів. '
        'Імена/прізвища, @нікнейми та посилання заборонені.\n'
        'Відповісти можна лише один раз. Скасувати — /cancel.')
    bot.register_next_step_handler(prompt, submitAnonymousAnswer, record['round_id'])


def submitAnonymousAnswer(message, expected_round_id):
    if not isPlainText(message):
        bot.reply_to(message, 'Відповідь не надіслано. Спробуй /answer знову.')
        return
    try:
        record = santa.save_answer(DB_PATH, message.from_user.id, message.text, expected_round_id)
    except (santa.AnonymousMessageError, santa.QuestionUnavailableError) as error:
        bot.reply_to(message, f'❌ {error}\nВиправ текст через /answer.')
        return
    if deliverAnonymousAnswer(record):
        bot.reply_to(message, '✅ Слойка доставив відповідь! Дякую, і зберігай інтригу 🎁')
    else:
        bot.reply_to(message, '⚠️ Відповідь збережена, але Telegram її не доставив. '
                     'Повтори /answer пізніше, щоб надіслати цей самий текст.')


@bot.callback_query_handler(func=lambda call: bool(call.data) and call.data.startswith('anon:'))
def anonymousCallback(call):
    parts = call.data.split(':')
    if (len(parts) != 3 or parts[1] != 'answer' or not parts[2].isdigit()
            or call.message is None or call.message.chat.type != 'private'
            or call.message.chat.id != call.from_user.id):
        bot.answer_callback_query(call.id, 'Дія доступна лише в особистому чаті', show_alert=True)
        return
    record = santa.question_by_receiver(DB_PATH, call.from_user.id)
    if record is None or record['round_id'] != int(parts[2]):
        bot.answer_callback_query(call.id, 'Це запитання вже неактуальне', show_alert=True)
        return
    bot.answer_callback_query(call.id)
    if record['answer'] is not None:
        if record['answer_status'] == 'failed':
            success = deliverAnonymousAnswer(record)
            bot.send_message(call.from_user.id,
                '✅ Попередня відповідь доставлена.' if success else
                '⚠️ Не вдалося доставити. Повтори /answer пізніше.')
        else:
            bot.send_message(call.from_user.id, '✅ Ти вже використав свою єдину відповідь.')
        return
    prompt = bot.send_message(call.from_user.id,
        f"🎅 Запитання до тебе:\n\n❔ {record['question']}\n\n"
        f'Напиши відповідь до {santa.ANSWER_LIMIT} символів. '
        'Не пиши імена/прізвища, @нікнейми чи посилання. Скасування — /cancel.')
    bot.register_next_step_handler(prompt, submitAnonymousAnswer, record['round_id'])


def scheduledWorker():
    while True:
        try:
            checkScheduledEvents()
        except Exception as error:
            print(f"Помилка планувальника: {error}")
        Event().wait(300)

# Stop command, made for localhost tests
@bot.message_handler(commands=["stop"])
def stop(message):
    if(message.from_user.id != sloikaToken.founder):
        bot.reply_to(message, "Чудова спроба, але мене може вимкнути лише Іван🙂")
        return
    
    bot.reply_to(message, "Слойка іде спати🥐")
    bot.stop_polling()


if __name__ == "__main__":
    Thread(target=scheduledWorker, daemon=True, name="SloykaScheduler").start()
    try:
        bot.send_message(sloikaToken.founder, "Слойка 1.0 прокинувся🥐")
    except Exception as error:
        print(f"Не вдалося повідомити засновника про запуск: {error}")
    print("Bot is running. \nVersion 1.0")
    bot.infinity_polling()