import asyncio
import logging
from pathlib import Path

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
)

from telethon import TelegramClient
from telethon.errors import (
    SessionPasswordNeededError,
    PhoneCodeInvalidError,
    PhoneCodeExpiredError,
    FloodWaitError,
    PeerFloodError,
    UsernameNotOccupiedError
)

# ================== НАСТРОЙКИ ==================
BOT_TOKEN = "8655885539:AAFB5tKpPtGdq1sZ3M5xfuDTpRH7KDfhlSg"
API_ID = 27491055
API_HASH = "09732ede5d069b58ef921b06ac0b7600"

SESSIONS_DIR = Path("sessions")
SESSIONS_DIR.mkdir(exist_ok=True)

ALLOWED_USERS = []  # оставь пустым, если всем можно

bot = Bot(token=BOT_TOKEN)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)

active_clients = {}   # {user_id: TelegramClient}
user_templates = {}   # {user_id: шаблон}


# ================== СОСТОЯНИЯ ==================
class AuthStates(StatesGroup):
    phone = State()
    code = State()
    password = State()


class SendStates(StatesGroup):
    waiting_for_usernames = State()


# ================== ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ==================
def get_session_path(user_id: int):
    return str(SESSIONS_DIR / f"{user_id}.session")


def clean_code(raw_code: str) -> str:
    """Удаляем всё, кроме цифр"""
    return ''.join(c for c in raw_code if c.isdigit())


def get_code_keyboard():
    """Клавиатура с примерами ввода кода"""
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="1 2 3 4 5")],
            [KeyboardButton(text="12 34 56")],
            [KeyboardButton(text="1-2-3-4-5")],
            [KeyboardButton(text="Отмена")],
        ],
        resize_keyboard=True,
        one_time_keyboard=False
    )
    return keyboard


# ================== КЛАВИАТУРЫ ==================
def get_confirm_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да, отправить", callback_data="confirm_send"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_send")
    ]])


# ================== КОМАНДЫ ==================
@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    if ALLOWED_USERS and user_id not in ALLOWED_USERS:
        await message.answer("Доступ запрещён.")
        return

    if Path(get_session_path(user_id)).exists():
        await message.answer(
            "✅ Вы уже авторизованы!\n\n"
            "Доступные команды:\n"
            "/template — изменить шаблон\n"
            "/send — запустить рассылку"
        )
        return

    await message.answer(
        "👋 Привет! Для работы рассылки нужно авторизовать твой Telegram-аккаунт.\n\n"
        "Отправь свой номер телефона в международном формате:\n"
        "Пример: <code>+79161234567</code>",
        parse_mode="HTML"
    )
    await state.set_state(AuthStates.phone)


# ===================== АВТОРИЗАЦИЯ =====================
@dp.message(AuthStates.phone)
async def process_phone(message: types.Message, state: FSMContext):
    phone = message.text.strip()
    user_id = message.from_user.id

    client = TelegramClient(get_session_path(user_id), API_ID, API_HASH)
    active_clients[user_id] = client

    await message.answer("🔄 Подключаюсь к Telegram...")

    try:
        await client.connect()
        if not await client.is_user_authorized():
            await client.send_code_request(phone)

            await state.update_data(phone=phone, client=client)

            await message.answer(
                "✅ Код подтверждения отправлен в официальное приложение Telegram.\n\n"
                "⚠️ <b>Очень важно!</b>\n"
                "Если ты находишься в том же аккаунте — Telegram может сделать код недействительным при прямой пересылке.\n\n"
                "Пришли код <b>с пробелами</b> или дефисами между цифрами.\n\n"
                "Примеры правильного ввода:\n"
                "• <code>1 2 3 4 5</code>\n"
                "• <code>12 34 5</code>\n"
                "• <code>1-2-3-4-5</code>",
                parse_mode="HTML",
                reply_markup=get_code_keyboard()
            )
            await state.set_state(AuthStates.code)
        else:
            await message.answer("✅ Ты уже авторизован!")
            await state.clear()
            await show_main_menu(message)
    except Exception as e:
        await message.answer(f"❌ Ошибка подключения: {e}")
        await state.clear()


@dp.message(AuthStates.code)
async def process_code(message: types.Message, state: FSMContext):
    if message.text == "Отмена":
        await cancel_auth(message, state)
        return

    raw_code = message.text.strip()
    code = clean_code(raw_code)

    if len(code) < 4 or len(code) > 10:
        await message.answer(
            "❌ Код выглядит неверно.\n\n"
            "Пришли его с пробелами, например:\n"
            "<code>1 2 3 4 5</code> или <code>12 34 5</code>",
            parse_mode="HTML",
            reply_markup=get_code_keyboard()
        )
        return

    data = await state.get_data()
    client = data.get("client")
    phone = data.get("phone")

    if not client or not phone:
        await message.answer("Сессия потеряна. Начни заново — /start")
        await state.clear()
        return

    try:
        await client.sign_in(phone=phone, code=code)
        await message.answer("✅ Авторизация прошла успешно!")
        await show_main_menu(message)
        await state.clear()

    except SessionPasswordNeededError:
        await message.answer("🔐 Введи пароль двухфакторной аутентификации (2FA):")
        await state.set_state(AuthStates.password)

    except PhoneCodeInvalidError:
        await message.answer(
            "❌ Неверный код.\n\n"
            "Попробуй ещё раз и обязательно добавь пробелы между цифрами."
        )

    except PhoneCodeExpiredError:
        await message.answer("❌ Код истёк. Начни авторизацию заново — /start")
        await state.clear()
        if user_id := message.from_user.id in active_clients:
            del active_clients[user_id]

    except Exception as e:
        await message.answer(f"❌ Ошибка при входе: {e}")
        await state.clear()


@dp.message(AuthStates.password)
async def process_password(message: types.Message, state: FSMContext):
    password = message.text.strip()
    data = await state.get_data()
    client = data.get("client")

    try:
        await client.sign_in(password=password)
        await message.answer("✅ Авторизация с 2FA успешно завершена!")
        await show_main_menu(message)
        await state.clear()
    except Exception as e:
        await message.answer(f"❌ Неверный пароль: {e}")


async def cancel_auth(message: types.Message, state: FSMContext):
    await message.answer("Авторизация отменена.", reply_markup=ReplyKeyboardRemove())
    await state.clear()


async def show_main_menu(message: types.Message):
    await message.answer(
        "✅ Главное меню:\n\n"
        "/template — задать шаблон сообщения\n"
        "/send — запустить рассылку"
    )


# ===================== ШАБЛОН =====================
@dp.message(Command("template"))
async def cmd_template(message: types.Message, state: FSMContext):
    if message.from_user.id not in active_clients:
        await message.answer("Сначала авторизуйся через /start")
        return

    await message.answer("Отправь новый текст шаблона сообщения:")
    await state.set_state("waiting_template")


@dp.message(F.text, lambda m: m.text and not m.text.startswith('/'))
async def save_template(message: types.Message, state: FSMContext):
    current_state = await state.get_state()
    if current_state == "waiting_template":
        user_id = message.from_user.id
        user_templates[user_id] = message.text
        await message.answer(f"✅ Шаблон сохранён:\n\n{message.text}")
        await state.clear()


# ===================== РАССЫЛКА =====================
@dp.message(Command("send"))
async def cmd_send(message: types.Message):
    user_id = message.from_user.id
    if user_id not in active_clients:
        await message.answer("Сначала войди через /start")
        return

    template = user_templates.get(user_id)
    if not template:
        await message.answer("Сначала задай шаблон командой /template")
        return

    await message.answer(
        f"Отправить рассылку по шаблону?\n\nШаблон:\n{template}",
        reply_markup=get_confirm_keyboard()
    )


@dp.callback_query(F.data == "confirm_send")
async def confirm_send(callback: types.CallbackQuery, state: FSMContext):
    await callback.message.edit_text(
        "✅ Рассылка подтверждена.\n\n"
        "Теперь отправь список @юзернеймов (каждый с новой строки или через запятую):"
    )
    await state.set_state(SendStates.waiting_for_usernames)
    await callback.answer()


@dp.callback_query(F.data == "cancel_send")
async def cancel_send(callback: types.CallbackQuery):
    await callback.message.edit_text("❌ Рассылка отменена.")
    await callback.answer()


@dp.message(SendStates.waiting_for_usernames)
async def process_usernames(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    client = active_clients.get(user_id)
    template = user_templates.get(user_id)

    if not client or not template:
        await message.answer("Ошибка сессии. Начни заново /start")
        await state.clear()
        return

    # Парсинг юзернеймов
    raw = message.text.strip()
    usernames = []
    for line in raw.splitlines():
        for item in line.split(','):
            u = item.strip().lstrip('@')
            if u:
                usernames.append(u)

    if not usernames:
        await message.answer("Список юзернеймов пуст.")
        await state.clear()
        return

    await message.answer(f"🚀 Начинаю рассылку на {len(usernames)} аккаунтов...")

    sent = 0
    for username in usernames:
        try:
            await client.send_message(username, template)
            sent += 1
            await asyncio.sleep(35)  # безопасная задержка
            await message.answer(f"✅ Отправлено → @{username}")
        except UsernameNotOccupiedError:
            await message.answer(f"❌ Юзернейм не существует: @{username}")
        except PeerFloodError:
            await message.answer("🚫 Flood limit! Аккаунт временно ограничен.")
            break
        except FloodWaitError as e:
            await message.answer(f"⏳ Нужно подождать {e.seconds} секунд...")
            await asyncio.sleep(e.seconds + 10)
        except Exception as e:
            await message.answer(f"⚠️ Ошибка с @{username}: {str(e)[:120]}")

    await message.answer(f"🎉 Рассылка завершена!\nУспешно отправлено: {sent}/{len(usernames)}")
    await state.clear()


# ===================== ЗАПУСК =====================
async def main():
    logging.basicConfig(level=logging.INFO)
    print("🤖 Бот авто-рассылки запущен...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())