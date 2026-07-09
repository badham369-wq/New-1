import os
import random
import time
import logging
import threading
import dbm  # Urinishlarni bot o'chsa ham eslab qolish uchun baza
from flask import Flask

import telebot
from telebot import types

from words import WORDS_DATA

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
# Bot tokeni kodning o'ziga qat'iy qilib yozildi:
BOT_TOKEN = "8873408406:AAFQqzZrJ8UeVQNVT8j_M7qc7lHlPJwczTM"
TEACHER_CHAT_ID = 6455710768

# Ustozning ID si (buni o'zgartirmaymiz, hisobotlar shu ID ga boradi)
TEACHER_CHAT_IDS = {6455710768}

QUESTIONS_PER_TEST = 30    # Savollar soni
STUDENT_ATTEMPT_LIMIT = 3  # Oddiy foydalanuvchilar uchun har bir unitga 3 ta urinish
TEACHER_ATTEMPT_LIMIT = 10 # Ustoz uchun har bir unitga 10 ta urinish
QUESTION_TIMEOUT = 8.0     # Har bir savolga beriladigan vaqt (soniya)

# ---------------------------------------------------------------------------
# Logging & Bot Initialization
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

user_states: dict[int, dict] = {}
UNITS = list(WORDS_DATA.keys())

# ---------------------------------------------------------------------------
# Persistent Attempts DB Helpers (Urinishlarni saqlash tizimi)
# ---------------------------------------------------------------------------
DB_FILE = "user_attempts_db"

def get_attempts_count(user_id: int, unit: str) -> int:
    """Foydalanuvchining ma'lum bir unit bo'yicha urinishlar sonini qaytaradi"""
    key = f"{user_id}:{unit}"
    try:
        with dbm.open(DB_FILE, "c") as db:
            if key.encode() in db:
                return int(db[key.encode()].decode())
    except Exception as e:
        logger.error("DB read error: %s", e)
    return 0

def increment_attempts_count(user_id: int, unit: str) -> int:
    """Urinishlar sonini 1 taga oshiradi va bazaga yozib qo'yadi"""
    key = f"{user_id}:{unit}"
    current = get_attempts_count(user_id, unit) + 1
    try:
        with dbm.open(DB_FILE, "c") as db:
            db[key.encode()] = str(current).encode()
    except Exception as e:
        logger.error("DB write error: %s", e)
    return current

# ---------------------------------------------------------------------------
# Flask Web Server for Render Keep-Alive
# ---------------------------------------------------------------------------
app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is Active!", 200

def run_flask():
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)

# ---------------------------------------------------------------------------
# Core Helpers & Test Logic
# ---------------------------------------------------------------------------
def is_teacher_user(user: types.User) -> bool:
    """Foydalanuvchi ustoz ekanligini tekshirish"""
    return user.id in TEACHER_CHAT_IDS

def get_user_display_name(user: types.User) -> str:
    """Foydalanuvchining Telegram ismini olish"""
    if is_teacher_user(user):
        return "MsEzoza (Ustoz)"
    return user.first_name if user.first_name else "Noma'lum"

def get_unit_wrong_pool(unit: str, correct_answer: str, target_lang: str) -> list[str]:
    unit_words = list(WORDS_DATA[unit].items())
    if target_lang == "uzbek":
        pool = [u for e, u in unit_words if u != correct_answer]
    else:
        pool = [e for e, u in unit_words if e != correct_answer]
    return pool

def get_all_wrong_pool(correct_answer: str, target_lang: str) -> list[str]:
    pool = []
    for words in WORDS_DATA.values():
        for e, u in words.items():
            if target_lang == "uzbek":
                if u != correct_answer:
                    pool.append(u)
            else:
                if e != correct_answer:
                    pool.append(e)
    return pool

def build_choices(unit: str, correct_answer: str, target_lang: str) -> list[str]:
    wrong_pool = get_unit_wrong_pool(unit, correct_answer, target_lang)
    wrong_pool = list(dict.fromkeys(wrong_pool))
    wrong_pool = [w for w in wrong_pool if w != correct_answer]

    if len(wrong_pool) < 3:
        all_pool = get_all_wrong_pool(correct_answer, target_lang)
        all_pool = list(dict.fromkeys(all_pool))
        all_pool = [w for w in all_pool if w != correct_answer and w not in wrong_pool]
        random.shuffle(all_pool)
        wrong_pool += all_pool

    if len(wrong_pool) >= 3:
        wrong = random.sample(wrong_pool, 3)
    else:
        wrong = wrong_pool
        while len(wrong) < 3:
            wrong.append(correct_answer)

    choices = wrong + [correct_answer]
    random.shuffle(choices)
    return choices

def build_test_questions(unit: str, count: int = QUESTIONS_PER_TEST) -> list[dict]:
    words = list(WORDS_DATA[unit].items())
    if len(words) < count:
        count = len(words)

    selected = random.sample(words, count)
    questions = []

    for english, uzbek in selected:
        direction = random.choice(["en_to_uz", "uz_to_en"])

        if direction == "en_to_uz":
            question_text = english
            correct_answer = uzbek
            choices = build_choices(unit, correct_answer, "uzbek")
        else:
            question_text = uzbek
            correct_answer = english
            choices = build_choices(unit, correct_answer, "english")

        questions.append({
            "question_text": question_text,
            "correct_answer": correct_answer,
            "choices": choices,
            "direction": direction,
            "english": english,
            "uzbek": uzbek,
        })
    return questions

def build_inline_markup(choices: list[str]) -> types.InlineKeyboardMarkup:
    labels = ["A", "B", "C", "D"]
    markup = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    for i, label in enumerate(labels):
        buttons.append(types.InlineKeyboardButton(f"{label}) {choices[i]}", callback_data=f"ans_{i}"))
    markup.add(*buttons)
    return markup

def send_main_menu(chat_id: int, user_id: int, is_teacher: bool, text: str = "Unitni tanlang:") -> None:
    """Menyuni unitlar yonida qolgan urinishlarni ko'rsatgan holda chiqaradi"""
    limit = TEACHER_ATTEMPT_LIMIT if is_teacher else STUDENT_ATTEMPT_LIMIT
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=1)
    buttons = []
    
    for unit in UNITS:
        used = get_attempts_count(user_id, unit)
        remaining = limit - used
        if remaining < 0:
            remaining = 0
            
        if is_teacher:
            btn_text = f"{unit} (Ustoz: {remaining}/{limit})"
        else:
            if remaining == 0:
                btn_text = f"{unit} (Tugagan ❌)"
            else:
                btn_text = f"{unit} (Imkoniyat: {remaining}/{limit})"
                
        buttons.append(types.KeyboardButton(btn_text))
        
    markup.add(*buttons)
    bot.send_message(chat_id, text, reply_markup=markup)

def send_question_edit(chat_id: int, message_id: int, state: dict) -> None:
    idx = state["index"]
    questions = state["questions"]
    if idx >= len(questions):
        return

    q = questions[idx]
    total = len(questions)
    progress = f"[{idx + 1}/{total}]"

    text = f"{progress} So'zni toping:\n\n<b>{q['question_text']}</b>\n\n⏱ <i>Vaqt: {int(QUESTION_TIMEOUT)} soniya</i>"
    markup = build_inline_markup(q["choices"])

    try:
        bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=markup)
    except Exception as e:
        logger.error("Failed to edit question message: %s", e)
        msg = bot.send_message(chat_id, text, reply_markup=markup)
        state["message_id"] = msg.message_id
    
    start_question_timer(chat_id, state["user_id"])

def send_question_new(chat_id: int, state: dict) -> int:
    idx = state["index"]
    questions = state["questions"]
    total = len(questions)
    progress = f"[{idx + 1}/{total}]"

    q = questions[idx]
    text = f"{progress} So'zni toping:\n\n<b>{q['question_text']}</b>\n\n⏱ <i>Vaqt: {int(QUESTION_TIMEOUT)} soniya</i>"
    markup = build_inline_markup(q["choices"])

    msg = bot.send_message(chat_id, text, reply_markup=markup)
    return msg.message_id

def finish_test(chat_id: int, user_id: int) -> None:
    state = user_states.pop(user_id, {})
    if "timer" in state and state["timer"]:
        state["timer"].cancel()

    correct = state.get("correct", 0)
    incorrect = state.get("incorrect", 0)
    unit = state.get("unit", "?")
    attempt = state.get("attempt", 1)
    wrong_words = state.get("wrong_words", [])
    total_questions = len(state.get("questions", []))

    user_info = state.get("user_info", {})
    tg_name = user_info.get("tg_name", "Noma'lum")
    username = user_info.get("username", "yo'q")
    is_teacher = user_info.get("is_teacher", False)

    result_text = (
        f"✅ Test yakunlandi!\n\n"
        f"Unit: <b>{unit}</b>\n"
        f"Urinish: <b>{attempt}</b>\n"
        f"To'g'ri: <b>{correct}</b> / {total_questions}\n"
        f"Noto'g'ri: <b>{incorrect}</b> / {total_questions}\n\n"
        f"Natijangiz tekshirish uchun muvaffaqiyatli tarzda ustozga yuborildi! 🤝"
    )
    send_main_menu(chat_id, user_id, is_teacher, result_text)

    if wrong_words:
        wrong_lines = "\n".join(f"{i + 1}. {w}" for i, w in enumerate(wrong_words))
    else:
        wrong_lines = "Xatolar mavjud emas! Mukammal!"

    # Username havola shaklida yoki matn ko'rinishida:
    user_link = f"@{username}" if username != "yo'q" else "Username kiritilmagan"

    teacher_report = (
        f"📊 Yangi test natijalari\n\n"
        f"👤 Telegram Ismi: <b>{tg_name}</b>\n"
        f"🔗 Username: {user_link}\n"
        f"📚 Unit: <b>{unit}</b>\n"
        f"🔢 Urinish: <b>{attempt}</b>\n"
        f"✅ To'g'ri: <b>{correct} / {total_questions}</b>\n"
        f"❌ Noto'g'ri: <b>{incorrect} / {total_questions}</b>\n\n"
        f"❌ Xato qilingan so'zlar ro'yxati:\n"
        f"{wrong_lines}"
    )

    try:
        bot.send_message(TEACHER_CHAT_ID, teacher_report)
    except Exception as e:
        logger.error("Could not send report to teacher: %s", e)

# ---------------------------------------------------------------------------
# Auto-Timeout Logic (8 soniya tugaganda)
# ---------------------------------------------------------------------------
def handle_question_timeout(chat_id: int, user_id: int, current_index: int) -> None:
    state = user_states.get(user_id)
    if not state or state["index"] != current_index:
        return

    q = state["questions"][state["index"]]
    state["incorrect"] += 1
    
    wrong_entry = f"{q['question_text']} — (⏱ Vaqt tugadi! To'g'ri javob: {q['correct_answer']})"
    state["wrong_words"].append(wrong_entry)

    try:
        bot.send_message(chat_id, f"⏳ <b>{q['question_text']}</b> so'ziga vaqtingiz tugadi! Noto'g'ri deb hisoblandi.")
    except Exception:
        pass

    state["index"] += 1

    if state["index"] >= len(state["questions"]):
        finish_test(chat_id, user_id)
    else:
        send_question_edit(chat_id, state["message_id"], state)

def start_question_timer(chat_id: int, user_id: int) -> None:
    state = user_states.get(user_id)
    if not state:
        return

    if "timer" in state and state["timer"]:
        state["timer"].cancel()

    t = threading.Timer(
        QUESTION_TIMEOUT, 
        handle_question_timeout, 
        args=[chat_id, user_id, state["index"]]
    )
    state["timer"] = t
    t.start()

# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------
@bot.message_handler(commands=["start", "help"])
def handle_start(message: types.Message) -> None:
    # Eski test holatlarini tozalaymiz
    if message.from_user.id in user_states:
        old_state = user_states.pop(message.from_user.id)
        if "timer" in old_state and old_state["timer"]:
            old_state["timer"].cancel()

    tg_name = get_user_display_name(message.from_user)
    is_teacher = is_teacher_user(message.from_user)

    if is_teacher:
        welcome_text = (
            f"👋 Xush kelibsiz, ustoz MsEzoza!\n\n"
            f"O'quvchilar test topshirganida natijalar sizga avtomatik keladi.\n"
            f"Siz uchun har bir unitga <b>10 ta urinish</b> imkoniyati beriladi.\n\n"
            f"Testni boshlash uchun quyidagi unitlardan birini tanlang:"
        )
        send_main_menu(message.chat.id, message.from_user.id, True, welcome_text)
    else:
        welcome_text = (
            f"Salom, <b>{tg_name}</b>! 👋\n\n"
            f"⚠️ <b>Qoida:</b> Har bir Unit testi uchun sizga jami <b>3 ta urinish</b> imkoniyati beriladi! "
            f"Undan ko'p topshira olmaysiz.\n\n"
            f"Qaysi unitni test qilmoqchisiz? Quyidan tanlang (qolgan imkoniyatlaringiz yozilgan):"
        )
        send_main_menu(message.chat.id, message.from_user.id, False, welcome_text)

@bot.message_handler(func=lambda m: any(m.text.startswith(u) for u in UNITS))
def handle_unit_selection(message: types.Message) -> None:
    user_id = message.from_user.id
    chat_id = message.chat.id
    is_teacher = is_teacher_user(message.from_user)

    # ANTI-SPAM: Foydalanuvchi allaqachon test ichida bo'lsa, tugmani qayta bosishni taqiqlaymiz
    if user_id in user_states:
        bot.send_message(chat_id, "⚠️ <b>Sizda hozir faol test jarayoni ketmoqda!</b>\nIltimos, avval joriy testni yakunlang yoki vaqt tugashini kuting.")
        return

    unit = None
    for u in UNITS:
        if message.text.startswith(u):
            unit = u
            break

    if not unit or not WORDS_DATA[unit]:
        bot.send_message(chat_id, "Bu unit testlari hozircha mavjud emas.")
        send_main_menu(chat_id, user_id, is_teacher)
        return

    limit = TEACHER_ATTEMPT_LIMIT if is_teacher else STUDENT_ATTEMPT_LIMIT
    
    used_attempts = get_attempts_count(user_id, unit)
    if used_attempts >= limit:
        bot.send_message(
            chat_id, 
            f"Siz <b>{unit}</b> uchun ajratilgan maksimal <b>{limit} ta</b> urinishdan to'liq foydalanib bo'lgansiz! ❌\nBoshqa topshira olmaysiz."
        )
        send_main_menu(chat_id, user_id, is_teacher)
        return

    attempt_num = increment_attempts_count(user_id, unit)
    questions = build_test_questions(unit, QUESTIONS_PER_TEST)
    
    tg_name = get_user_display_name(message.from_user)
    username = message.from_user.username or "yo'q"

    user_states[user_id] = {
        "user_id": user_id,
        "unit": unit,
        "questions": questions,
        "index": 0,
        "correct": 0,
        "incorrect": 0,
        "wrong_words": [],
        "attempt": attempt_num,
        "message_id": None,
        "timer": None,
        "user_info": {
            "tg_name": tg_name,
            "username": username,
            "full_name": message.from_user.full_name,
            "is_teacher": is_teacher
        },
    }

    bot.send_message(chat_id, f"<b>{unit}</b> testi boshlanmoqda... Har bir savolga {int(QUESTION_TIMEOUT)} soniya beriladi! 🚀\nUrinish raqamingiz: {attempt_num}", reply_markup=types.ReplyKeyboardRemove())
    msg_id = send_question_new(chat_id, user_states[user_id])
    user_states[user_id]["message_id"] = msg_id
    
    start_question_timer(chat_id, user_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith("ans_"))
def handle_inline_answer(call: types.CallbackQuery) -> None:
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    state = user_states.get(user_id)

    if not state or not state.get("questions"):
        bot.answer_callback_query(call.id, "Xatolik yuz berdi yoki test vaqti tugagan.")
        return

    if "timer" in state and state["timer"]:
        state["timer"].cancel()

    idx = int(call.data.split("_")[1])
    
    if state["index"] >= len(state["questions"]):
        bot.answer_callback_query(call.id, "Test yakunlangan.")
        return

    q = state["questions"][state["index"]]
    user_answer = q["choices"][idx]
    correct = user_answer == q["correct_answer"]

    if correct:
        state["correct"] += 1
        feedback = "✅ To'g'ri!"
    else:
        state["incorrect"] += 1
        wrong_entry = f"{q['question_text']} — {user_answer} (To'g'ri javob: {q['correct_answer']})"
        state["wrong_words"].append(wrong_entry)
        feedback = "❌ Noto'g'ri!"

    bot.answer_callback_query(call.id, feedback)
    state["index"] += 1

    if state["index"] >= len(state["questions"]):
        finish_test(chat_id, user_id)
    else:
        send_question_edit(chat_id, state["message_id"], state)

@bot.message_handler(func=lambda m: True)
def handle_unknown(message: types.Message) -> None:
    if message.from_user.id in user_states:
        bot.send_message(message.chat.id, "Iltimos, testni davom ettirish uchun savol ostidagi inline tugmalardan foydalaning.")
        return

    is_teacher = is_teacher_user(message.from_user)
    send_main_menu(message.chat.id, message.from_user.id, is_teacher, "Iltimos, menyudan unitni tanlang.")

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    logger.info("Starting Flask keep-alive server...")
    threading.Thread(target=run_flask, daemon=True).start()

    logger.info("Bot started. Polling...")
    while True:
        try:
            bot.infinity_polling(timeout=30, long_polling_timeout=20)
        except Exception as e:
            logger.error("Polling crashed: %s — restarting in 5 seconds...", e)
            time.sleep(5)
