import asyncio
import logging
import math
import os
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass, field

import httpx
from telegram import Message, Update
from telegram.constants import ChatAction, MessageLimit
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

logger = logging.getLogger(__name__)

HELP = "Send a question as a message. For example: Which products are low in stock?"
DENIED = "This bot is restricted. Your Telegram account is not on the allowlist."
UNAVAILABLE = "The AI service is unavailable right now. Please try again later."
TIMED_OUT = "The AI service took too long to respond. Please try again."
INVALID_ANSWER = "The AI service returned an invalid answer. Please try again later."
TYPING_INTERVAL = 4


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    allowed_ids: frozenset[int]
    ask_url: httpx.URL
    timeout: float


class TokenRedactingFormatter(logging.Formatter):
    def __init__(self, token: str):
        super().__init__("%(asctime)s %(levelname)s: %(message)s")
        self.token = token

    def format(self, record: logging.LogRecord) -> str:
        return super().format(record).replace(self.token, "[REDACTED]")


def load_settings() -> Settings:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise ValueError("Set TELEGRAM_BOT_TOKEN")

    ids = [part.strip() for part in os.getenv("TELEGRAM_ALLOWED_USER_IDS", "").split(",")]
    if any(not item.isascii() or not item.isdecimal() or len(item) > 16 or int(item) < 1 for item in ids):
        raise ValueError("Set TELEGRAM_ALLOWED_USER_IDS to comma separated positive numeric user IDs")

    try:
        ask_url = httpx.URL(os.getenv("ASK_API_URL", "http://127.0.0.1:8000/ask").strip())
    except httpx.InvalidURL:
        raise ValueError("Set ASK_API_URL to an absolute HTTP or HTTPS endpoint") from None
    if ask_url.scheme not in {"http", "https"} or not ask_url.host or ask_url.userinfo:
        raise ValueError("Set ASK_API_URL to an absolute HTTP or HTTPS endpoint without credentials")

    try:
        timeout = float(os.getenv("ASK_TIMEOUT_SECONDS", "75"))
    except ValueError:
        raise ValueError("Set ASK_TIMEOUT_SECONDS to a positive number") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Set ASK_TIMEOUT_SECONDS to a positive number")
    return Settings(token, frozenset(map(int, ids)), ask_url, timeout)


def answer_chunks(answer: str) -> Iterator[str]:
    start = size = 0
    for index, char in enumerate(answer):
        units = 2 if ord(char) > 0xFFFF else 1
        if size + units > MessageLimit.MAX_TEXT_LENGTH:
            chunk = answer[start:index]
            if chunk.strip():
                yield chunk
            start, size = index, 0
        size += units
    if answer[start:].strip():
        yield answer[start:]


async def send_typing(message: Message) -> None:
    try:
        await message.reply_chat_action(ChatAction.TYPING, read_timeout=2, connect_timeout=2)
    except TelegramError as exc:
        logger.warning("Could not send Telegram typing indicator (%s)", type(exc).__name__)


async def refresh_typing(message: Message) -> None:
    while True:
        await asyncio.sleep(TYPING_INTERVAL)
        await send_typing(message)


async def allowed_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> Message | None:
    message = update.message
    if message is None:
        return None
    user = update.effective_user
    if user is None or user.id not in context.bot_data["allowed_ids"]:
        await message.reply_text(DENIED)
        return None
    return message


async def show_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if message := await allowed_message(update, context):
        await message.reply_text(HELP)


async def handle_question(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = await allowed_message(update, context)
    if message is None or not message.text or not message.text.strip():
        return

    await send_typing(message)
    typing_task = asyncio.create_task(refresh_typing(message))
    try:
        async with asyncio.timeout(context.bot_data["timeout"]):
            response = await context.bot_data["backend"].post(
                context.bot_data["ask_url"], json={"question": message.text},
            )
        response.raise_for_status()
        payload = response.json()
        answer = payload.get("answer") if isinstance(payload, dict) else None
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("Missing answer text")
        answer.encode("utf-8")  # Reject malformed Unicode before sending any chunks.
    except (TimeoutError, httpx.TimeoutException):
        logger.warning("Telegram assistant backend request timed out")
        answer = TIMED_OUT
    except httpx.HTTPStatusError as exc:
        logger.warning("Telegram assistant backend returned HTTP %s", exc.response.status_code)
        answer = TIMED_OUT if exc.response.status_code == 504 else UNAVAILABLE
    except httpx.RequestError as exc:
        logger.warning("Telegram assistant backend request failed (%s)", type(exc).__name__)
        answer = UNAVAILABLE
    except ValueError:
        logger.warning("Telegram assistant backend returned an invalid answer")
        answer = INVALID_ANSWER
    finally:
        typing_task.cancel()
        with suppress(asyncio.CancelledError):
            await typing_task

    for chunk in answer_chunks(answer):
        await message.reply_text(chunk)


async def open_backend(application: Application) -> None:
    application.bot_data["backend"] = httpx.AsyncClient(timeout=application.bot_data["timeout"], trust_env=False)


async def close_backend(application: Application) -> None:
    if backend := application.bot_data.pop("backend", None):
        await backend.aclose()


async def log_telegram_error(_update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Telegram update or polling failed (%s)", type(context.error).__name__)


def build_application(settings: Settings) -> Application:
    application = (
        Application.builder()
        .token(settings.token)
        .concurrent_updates(8)
        .post_init(open_backend)
        .post_shutdown(close_backend)
        .build()
    )
    application.bot_data.update(allowed_ids=settings.allowed_ids, ask_url=settings.ask_url, timeout=settings.timeout)
    private_message = filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE
    application.add_handler(CommandHandler(["start", "help"], show_help, filters=private_message))
    application.add_handler(MessageHandler(private_message & filters.TEXT & ~filters.COMMAND, handle_question))
    application.add_error_handler(log_telegram_error)
    return application


def main() -> None:
    try:
        settings = load_settings()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None

    # The SDK may log a rejected token in its bootstrap traceback.
    handler = logging.StreamHandler()
    handler.setFormatter(TokenRedactingFormatter(settings.token))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        build_application(settings).run_polling(allowed_updates=[Update.MESSAGE])
    except TelegramError as exc:
        raise SystemExit(f"Telegram bot stopped ({type(exc).__name__})") from None


if __name__ == "__main__":
    main()
