"""SQLite storage and transactional Secret Santa logic for Sloyka.

No Telegram API calls happen here. In particular, no draw is regenerated when a
notification fails or the bot restarts.
"""
from datetime import datetime, timezone
from secrets import SystemRandom
import sqlite3
import re
import unicodedata


class RaffleLockedError(Exception):
    """Participants cannot join or leave while an active draw exists."""


class ActiveDrawError(Exception):
    """An active draw already exists."""


class NoDrawError(Exception):
    """There is no active draw."""


class TooFewParticipantsError(Exception):
    """At least three registered participants are required."""


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path):
    return sqlite3.connect(db_path, timeout=15)


def init_schema(db_path, legacy_superusers=(), founder=None):
    """Non-destructive migrations; import legacy roles only once."""
    with connect(db_path) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS superusers (
            user_id INTEGER PRIMARY KEY,
            granted_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS wishlists (
            user_id INTEGER PRIMARY KEY,
            wish TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS raffle_rounds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('active', 'reset')),
            reset_at TEXT
        )""")
        conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_active_raffle
            ON raffle_rounds(status) WHERE status='active'""")
        conn.execute("""CREATE TABLE IF NOT EXISTS raffle_assignments (
            round_id INTEGER NOT NULL,
            giver_id INTEGER NOT NULL,
            receiver_id INTEGER NOT NULL,
            giver_name TEXT NOT NULL,
            receiver_name TEXT NOT NULL,
            delivery_status TEXT NOT NULL DEFAULT 'pending'
                CHECK (delivery_status IN ('pending', 'sent', 'failed')),
            delivered_at TEXT,
            confirmed_at TEXT,
            last_error TEXT,
            telegram_message_id INTEGER,
            PRIMARY KEY (round_id, giver_id),
            UNIQUE (round_id, receiver_id),
            CHECK (giver_id <> receiver_id),
            FOREIGN KEY (round_id) REFERENCES raffle_rounds(id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS anonymous_questions (
            round_id INTEGER NOT NULL,
            giver_id INTEGER NOT NULL,
            receiver_id INTEGER NOT NULL,
            question TEXT NOT NULL,
            question_status TEXT NOT NULL DEFAULT 'pending'
                CHECK (question_status IN ('pending', 'sent', 'failed')),
            asked_at TEXT NOT NULL,
            question_sent_at TEXT,
            question_message_id INTEGER,
            answer TEXT,
            answer_status TEXT
                CHECK (answer_status IN ('pending', 'sent', 'failed')),
            answered_at TEXT,
            answer_sent_at TEXT,
            answer_message_id INTEGER,
            PRIMARY KEY (round_id, giver_id),
            UNIQUE (round_id, receiver_id),
            FOREIGN KEY (round_id, giver_id)
                REFERENCES raffle_assignments(round_id, giver_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS sloyka_migrations (
            key TEXT PRIMARY KEY, completed_at TEXT NOT NULL
        )""")
        # Keep existing permissions on upgrade, but revoked users must NOT be
        # re-imported after subsequent bot restarts.
        migrated = conn.execute(
            "SELECT 1 FROM sloyka_migrations WHERE key='legacy_superusers_v1'"
        ).fetchone()
        if not migrated:
            for user_id in set(legacy_superusers):
                if user_id != founder:
                    conn.execute(
                        "INSERT OR IGNORE INTO superusers VALUES (?, ?)",
                        (int(user_id), utc_now()))
            conn.execute("INSERT INTO sloyka_migrations VALUES (?, ?)",
                         ('legacy_superusers_v1', utc_now()))


def active_round(db_path):
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, created_at FROM raffle_rounds WHERE status='active'"
        ).fetchone()
        return row


def assert_unlocked(conn):
    if conn.execute(
        "SELECT 1 FROM raffle_rounds WHERE status='active'"
    ).fetchone():
        raise RaffleLockedError()


def superuser_ids(db_path):
    with connect(db_path) as conn:
        return {row[0] for row in conn.execute("SELECT user_id FROM superusers")}


def is_superuser(db_path, user_id):
    with connect(db_path) as conn:
        return conn.execute("SELECT 1 FROM superusers WHERE user_id=?", (user_id,)).fetchone() is not None


def set_superuser(db_path, user_id, grant):
    with connect(db_path) as conn:
        if grant:
            return conn.execute("INSERT OR IGNORE INTO superusers VALUES (?, ?)",
                                (user_id, utc_now())).rowcount > 0
        return conn.execute("DELETE FROM superusers WHERE user_id=?", (user_id,)).rowcount > 0


def save_wishlist(db_path, user_id, wish):
    with connect(db_path) as conn:
        conn.execute("""INSERT INTO wishlists VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
            wish=excluded.wish, updated_at=excluded.updated_at""",
            (user_id, wish, utc_now()))


def delete_wishlist(db_path, user_id):
    with connect(db_path) as conn:
        return conn.execute("DELETE FROM wishlists WHERE user_id=?", (user_id,)).rowcount


def wishlist(db_path, user_id):
    with connect(db_path) as conn:
        row = conn.execute("SELECT wish FROM wishlists WHERE user_id=?", (user_id,)).fetchone()
        return row[0] if row else None


def participant(db_path, user_id):
    with connect(db_path) as conn:
        return conn.execute("SELECT user_id, surname, name FROM participants WHERE user_id=?",
                            (user_id,)).fetchone()


def begin_draw(db_path):
    """Atomically snapshot every participant and save a bijective derangement."""
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM raffle_rounds WHERE status='active'").fetchone():
            raise ActiveDrawError()
        users = conn.execute("""SELECT user_id, surname, name FROM participants
                              ORDER BY user_id""").fetchall()
        if len(users) < 3:
            raise TooFewParticipantsError()
        ids = [user[0] for user in users]
        recipients = ids[:]
        generator = SystemRandom()
        for _ in range(200):
            generator.shuffle(recipients)
            if all(giver != receiver for giver, receiver in zip(ids, recipients)):
                break
        else:
            # Guaranteed permutation without fixed points.
            shift = generator.randrange(1, len(ids))
            recipients = ids[shift:] + ids[:shift]
        names = {uid: f"{surname} {name}" for uid, surname, name in users}
        row = conn.execute(
            "INSERT INTO raffle_rounds (created_at, status) VALUES (?, 'active')",
            (utc_now(),))
        draw_id = row.lastrowid
        conn.executemany("""INSERT INTO raffle_assignments
            (round_id, giver_id, receiver_id, giver_name, receiver_name)
            VALUES (?, ?, ?, ?, ?)""", [
            (draw_id, uid, recipient_id, names[uid], names[recipient_id])
            for uid, recipient_id in zip(ids, recipients)
        ])
        return draw_id, len(ids)


def assignments(db_path, draw_id=None):
    if draw_id is None:
        active = active_round(db_path)
        if not active:
            return []
        draw_id = active[0]
    with connect(db_path) as conn:
        rows = conn.execute("""SELECT round_id, giver_id, receiver_id,
                giver_name, receiver_name, delivery_status, delivered_at,
                confirmed_at, last_error
            FROM raffle_assignments WHERE round_id=?
            ORDER BY giver_name COLLATE NOCASE, giver_id""", (draw_id,)).fetchall()
        return [{
            'round_id': r[0], 'giver_id': r[1], 'receiver_id': r[2],
            'giver_name': r[3], 'receiver_name': r[4], 'delivery_status': r[5],
            'delivered_at': r[6], 'confirmed_at': r[7], 'last_error': r[8]
        } for r in rows]


def assignment_for(db_path, giver_id):
    with connect(db_path) as conn:
        row = conn.execute("""SELECT a.round_id, a.giver_id, a.receiver_id,
                a.giver_name, a.receiver_name, a.delivery_status, a.confirmed_at
            FROM raffle_assignments a JOIN raffle_rounds r ON r.id=a.round_id
            WHERE r.status='active' AND a.giver_id=?""", (giver_id,)).fetchone()
        return row


def update_delivery(db_path, draw_id, giver_id, status, error=None, message_id=None):
    if status not in ('sent', 'failed'):
        raise ValueError('Invalid delivery status')
    with connect(db_path) as conn:
        # A failed *resend* must not erase the fact that the first message was
        # already delivered (and perhaps acknowledged).
        if status == 'failed':
            return conn.execute("""UPDATE raffle_assignments SET
                delivery_status=CASE WHEN delivery_status='sent' THEN 'sent' ELSE 'failed' END,
                last_error=? WHERE round_id=? AND giver_id=?""",
                (error, draw_id, giver_id)).rowcount
        return conn.execute("""UPDATE raffle_assignments SET
            delivery_status='sent', delivered_at=?, last_error=NULL, telegram_message_id=?
            WHERE round_id=? AND giver_id=?""",
            (utc_now(), message_id, draw_id, giver_id)).rowcount


def confirm_delivery(db_path, giver_id):
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return conn.execute("""UPDATE raffle_assignments SET confirmed_at=?
            WHERE giver_id=? AND confirmed_at IS NULL AND delivery_status='sent'
              AND round_id IN (SELECT id FROM raffle_rounds WHERE status='active')""",
            (utc_now(), giver_id)).rowcount == 1


def reset_draw(db_path, draw_id):
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return conn.execute("""UPDATE raffle_rounds SET status='reset', reset_at=?
            WHERE id=? AND status='active'""", (utc_now(), draw_id)).rowcount == 1


# Anonymous questions
QUESTION_LIMIT = 140
ANSWER_LIMIT = 180


class AnonymousMessageError(ValueError):
    '''A question/answer contains forbidden identity clues or is too long.'''


class QuestionUnavailableError(Exception):
    '''No active assignment, already asked, or no question to answer.'''


# Latin characters that visually resemble common Cyrillic letters.
_VISUAL_TWINS = str.maketrans({
    'a': 'а', 'b': 'в', 'c': 'с', 'e': 'е', 'h': 'н', 'i': 'і',
    'k': 'к', 'm': 'м', 'o': 'о', 'p': 'р', 't': 'т', 'x': 'х', 'y': 'у',
})
_IGNORABLE = re.compile(r'[\u200b-\u200f\u202a-\u202e\u2060\ufeff]')
_PERSONAL_LINK = re.compile(r'(?i)(?:https?://|www\.|t\.me/|telegram\.me/|@[\w]{2,})')
_LETTER = r'[^\W\d_]'


def _normalize_for_names(value):
    value = unicodedata.normalize('NFKC', value).casefold()
    value = _IGNORABLE.sub('', value)
    # Unify visually identical Latin/Cyrillic letters, incl. simple mixed-script spoofs.
    return value.translate(_VISUAL_TWINS)


def _has_registered_name(conn, draw_id, text):
    normalized = _normalize_for_names(text)
    rows = conn.execute('''SELECT giver_name FROM raffle_assignments
                           WHERE round_id=?''', (draw_id,)).fetchall()
    suffixes = ('', 'а', 'у', 'ом', 'ем', 'ові', 'еві', 'ів', 'і', 'и',
                'ою', 'ею', 'я', 'ю', 'ах', 'ам', 'ами')
    for (fullname,) in rows:
        # A registration has one surname and one given name.
        for name in fullname.split():
            base = _normalize_for_names(name)
            variants = {base}
            # Common Ukrainian cases (e.g. Іван → Івану, Олена → Олени,
            # Петренко → Петренка). No dictionary can detect every disguise.
            if len(re.findall(_LETTER, base)) >= 4:
                variants.update(base + ending for ending in suffixes)
                variants.update(base[:-1] + ending for ending in suffixes)
            for candidate in variants:
                letters = re.findall(_LETTER, candidate)
                if len(letters) < 2:
                    continue
                # Prevent simple punctuated spellings such as І-в-а-н.
                separator = r'[\W_]*'
                pattern = (r'(?<!' + _LETTER + r')'
                           + separator.join(map(re.escape, letters))
                           + r'(?!' + _LETTER + r')')
                if re.search(pattern, normalized):
                    return True
    return False


def validate_anonymous_message(conn, draw_id, value, limit):
    if not isinstance(value, str):
        raise AnonymousMessageError('Надішли текстове повідомлення.')
    clean = value.strip()
    if not clean or len(clean) > limit or any(ord(c) < 32 and c not in '\n\t' for c in clean):
        raise AnonymousMessageError(f'Повідомлення повинно містити від 1 до {limit} символів.')
    if _PERSONAL_LINK.search(clean):
        raise AnonymousMessageError('Анонімні повідомлення не можуть містити посилання чи @нікнейми.')
    if _has_registered_name(conn, draw_id, clean):
        raise AnonymousMessageError('У тексті є ім’я або прізвище когось із учасників. Перефразуй без імен.')
    return clean


def _anon_record(row):
    if row is None:
        return None
    keys = ('round_id', 'giver_id', 'receiver_id', 'question', 'question_status',
            'asked_at', 'question_sent_at', 'question_message_id', 'answer',
            'answer_status', 'answered_at', 'answer_sent_at', 'answer_message_id')
    return dict(zip(keys, row))


_ANON_SELECT = '''SELECT q.round_id, q.giver_id, q.receiver_id, q.question,
        q.question_status, q.asked_at, q.question_sent_at, q.question_message_id,
        q.answer, q.answer_status, q.answered_at, q.answer_sent_at, q.answer_message_id
    FROM anonymous_questions q JOIN raffle_rounds r ON r.id=q.round_id
    WHERE r.status='active' AND '''


def question_by_giver(db_path, giver_id):
    with connect(db_path) as conn:
        return _anon_record(conn.execute(_ANON_SELECT + 'q.giver_id=?', (giver_id,)).fetchone())


def question_by_receiver(db_path, receiver_id):
    with connect(db_path) as conn:
        return _anon_record(conn.execute(_ANON_SELECT + 'q.receiver_id=?', (receiver_id,)).fetchone())


def create_question(db_path, giver_id, text, expected_round_id=None):
    '''Reserve ONE question in an immediate transaction before attempting delivery.'''
    with connect(db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        assignment = conn.execute('''SELECT a.round_id, a.receiver_id
            FROM raffle_assignments a JOIN raffle_rounds r ON r.id=a.round_id
            WHERE a.giver_id=? AND r.status='active' ''', (giver_id,)).fetchone()
        if assignment is None:
            raise QuestionUnavailableError('Ти не маєш призначення в активному жеребкуванні.')
        draw_id, receiver_id = assignment
        if expected_round_id is not None and expected_round_id != draw_id:
            raise QuestionUnavailableError('Жеребкування змінилося. Почни /ask заново.')
        clean = validate_anonymous_message(conn, draw_id, text, QUESTION_LIMIT)
        try:
            conn.execute('''INSERT INTO anonymous_questions
                (round_id, giver_id, receiver_id, question, asked_at)
                VALUES (?, ?, ?, ?, ?)''', (draw_id, giver_id, receiver_id, clean, utc_now()))
        except sqlite3.IntegrityError:
            raise QuestionUnavailableError('Своє єдине запитання ти вже використав.') from None
    return question_by_giver(db_path, giver_id)


def record_question_delivery(db_path, round_id, giver_id, success, message_id=None):
    status = 'sent' if success else 'failed'
    with connect(db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        return conn.execute('''UPDATE anonymous_questions SET question_status=?,
            question_sent_at=CASE WHEN ?='sent' THEN ? ELSE question_sent_at END,
            question_message_id=COALESCE(?, question_message_id)
            WHERE round_id=? AND giver_id=? AND question_status!='sent' ''',
            (status, status, utc_now(), message_id, round_id, giver_id)).rowcount == 1


def save_answer(db_path, receiver_id, text, expected_round_id=None):
    '''Claim one answer atomically, so simultaneous taps cannot send two.'''
    with connect(db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute(_ANON_SELECT + 'q.receiver_id=?', (receiver_id,)).fetchone()
        record = _anon_record(row)
        if record is None or record['question_status'] != 'sent':
            raise QuestionUnavailableError('Для тебе зараз немає доставленого запитання.')
        if expected_round_id is not None and expected_round_id != record['round_id']:
            raise QuestionUnavailableError('Жеребкування змінилося. Почни /answer заново.')
        if record['answer'] is not None:
            raise QuestionUnavailableError('На це запитання ти вже відповів.')
        clean = validate_anonymous_message(conn, record['round_id'], text, ANSWER_LIMIT)
        changed = conn.execute('''UPDATE anonymous_questions
            SET answer=?, answer_status='pending', answered_at=?
            WHERE round_id=? AND receiver_id=? AND answer IS NULL''',
            (clean, utc_now(), record['round_id'], receiver_id)).rowcount
        if changed != 1:
            raise QuestionUnavailableError('На це запитання вже є відповідь.')
    return question_by_receiver(db_path, receiver_id)


def record_answer_delivery(db_path, round_id, giver_id, success, message_id=None):
    status = 'sent' if success else 'failed'
    with connect(db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        return conn.execute('''UPDATE anonymous_questions SET answer_status=?,
            answer_sent_at=CASE WHEN ?='sent' THEN ? ELSE answer_sent_at END,
            answer_message_id=COALESCE(?, answer_message_id)
            WHERE round_id=? AND giver_id=? AND answer IS NOT NULL
              AND answer_status!='sent' ''',
            (status, status, utc_now(), message_id, round_id, giver_id)).rowcount == 1


def anonymous_stats(db_path):
    active = active_round(db_path)
    if active is None:
        return {'asked': 0, 'sent': 0, 'failed': 0, 'answered': 0, 'answer_failed': 0}
    with connect(db_path) as conn:
        row = conn.execute('''SELECT COUNT(*),
            SUM(CASE WHEN question_status='sent' THEN 1 ELSE 0 END),
            SUM(CASE WHEN question_status='failed' THEN 1 ELSE 0 END),
            SUM(CASE WHEN answer IS NOT NULL THEN 1 ELSE 0 END),
            SUM(CASE WHEN answer_status='failed' THEN 1 ELSE 0 END)
            FROM anonymous_questions WHERE round_id=?''', (active[0],)).fetchone()
    return dict(zip(('asked', 'sent', 'failed', 'answered', 'answer_failed'),
                    (value or 0 for value in row)))
