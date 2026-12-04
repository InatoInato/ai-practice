import asyncio
import json
import logging
import sys
from contextlib import asynccontextmanager
from unittest.mock import Mock

import httpx
import pytest
from telegram import Update
from telegram.constants import MessageLimit
from telegram.request import HTTPXRequest

from ai_practice import telegram_bot

USER_ID = 12345
TOKEN = "123456:mock-telegram-token"
ASK_URL = httpx.URL("http://backend.test/ask")
TELEGRAM_BOT = {"id": 123456, "is_bot": True, "first_name": "Inventory", "username": "inventory_test_bot"}


@pytest.fixture
def telegram_requests(monkeypatch):
    calls = []

    async def mock_request(_self, url, method, request_data=None, **_timeouts):
        endpoint = url.rsplit("/", 1)[-1]
        params = request_data.parameters if request_data else {}
        calls.append((endpoint, params))
        if endpoint == "getMe":
            result = TELEGRAM_BOT
        elif endpoint == "sendChatAction":
            result = True
        elif endpoint == "sendMessage":
            result = {
                "message_id": 100, "date": 0, "text": params["text"],
                "chat": {"id": params["chat_id"], "type": "private"},
            }
        else:
            pytest.fail(f"Unexpected Telegram request: {endpoint}")
        return 200, json.dumps({"ok": True, "result": result}).encode()

    monkeypatch.setattr(HTTPXRequest, "do_request", mock_request)
    return calls


@asynccontextmanager
async def bot_session(backend_handler, *, timeout=2):
    settings = telegram_bot.Settings(TOKEN, frozenset({USER_ID}), ASK_URL, timeout)
    application = telegram_bot.build_application(settings)
    backend = httpx.AsyncClient(transport=httpx.MockTransport(backend_handler))
    async with application:
        application.bot_data["backend"] = backend
        try:
            yield application
        finally:
            await application.post_shutdown(application)
    assert backend.is_closed


async def deliver(application, text, *, user_id=USER_ID, chat_type="private"):
    message = {
        "message_id": 7,
        "date": 0,
        "from": {"id": user_id, "is_bot": False, "first_name": "User"},
        "chat": {"id": user_id if chat_type == "private" else -777, "type": chat_type},
        "text": text,
    }
    if text.startswith("/"):
        message["entities"] = [{"offset": 0, "length": len(text.split()[0]), "type": "bot_command"}]
    update = Update.de_json({"update_id": 1, "message": message}, application.bot)
    await application.process_update(update)


def process(backend_handler, text="What is low in stock?", *, timeout=2, **update_args):
    async def run():
        async with bot_session(backend_handler, timeout=timeout) as application:
            await deliver(application, text, **update_args)

    asyncio.run(run())


def replies(calls):
    return [params["text"] for name, params in calls if name == "sendMessage"]


def test_forwards_message_and_displays_typing_before_backend_request(telegram_requests):
    def backend(request):
        assert request.method == "POST"
        assert request.url == ASK_URL
        assert json.loads(request.content) == {"question": "What is low in stock?"}
        name, params = telegram_requests[-1]
        assert name == "sendChatAction"
        assert params["action"] == "typing"
        assert params["chat_id"] == USER_ID
        assert replies(telegram_requests) == []
        return httpx.Response(200, json={"answer": "There are 5 items left."})

    handler = Mock(side_effect=backend)
    process(handler)

    handler.assert_called_once()
    assert [name for name, _ in telegram_requests] == ["getMe", "sendChatAction", "sendMessage"]
    assert replies(telegram_requests) == ["There are 5 items left."]


def test_refreshes_typing_until_backend_completes(telegram_requests, monkeypatch):
    monkeypatch.setattr(telegram_bot, "TYPING_INTERVAL", 0)

    async def backend(_request):
        while [name for name, _ in telegram_requests].count("sendChatAction") < 2:
            await asyncio.sleep(0)
        return httpx.Response(200, json={"answer": "Ready."})

    async def run():
        async with bot_session(backend) as application:
            await deliver(application, "Check stock")
            count = len(telegram_requests)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert len(telegram_requests) == count

    asyncio.run(run())
    assert [name for name, _ in telegram_requests].count("sendChatAction") >= 2
    assert replies(telegram_requests) == ["Ready."]


def test_typing_failure_does_not_interrupt_backend_request(telegram_requests, monkeypatch):
    request = HTTPXRequest.do_request

    async def fail_typing(self, url, *args, **kwargs):
        if url.endswith("/sendChatAction"):
            return 500, b'{"ok":false,"description":"typing unavailable"}'
        return await request(self, url, *args, **kwargs)

    monkeypatch.setattr(HTTPXRequest, "do_request", fail_typing)
    backend = Mock(return_value=httpx.Response(200, json={"answer": "Ready."}))
    process(backend)

    backend.assert_called_once()
    assert replies(telegram_requests) == ["Ready."]


@pytest.mark.parametrize("message", ["Hello", "/start", "/help"])
def test_unauthorized_users_never_reach_backend(message, telegram_requests):
    backend = Mock()
    process(backend, message, user_id=98765)

    backend.assert_not_called()
    assert [name for name, _ in telegram_requests] == ["getMe", "sendMessage"]
    assert replies(telegram_requests) == [telegram_bot.DENIED]


@pytest.mark.parametrize("command", ["/start", "/help@inventory_test_bot"])
def test_allowed_commands_reply_without_backend(command, telegram_requests):
    backend = Mock()
    process(backend, command)

    backend.assert_not_called()
    assert replies(telegram_requests) == [telegram_bot.HELP]


@pytest.mark.parametrize("message,chat_type", [
    ("Hi", "group"), ("/help", "group"), ("/unknown", "private"), ("  \n", "private"),
])
def test_group_messages_unknown_commands_and_blank_text_are_ignored(message, chat_type, telegram_requests):
    backend = Mock()
    process(backend, message, chat_type=chat_type)

    backend.assert_not_called()
    assert [name for name, _ in telegram_requests] == ["getMe"]


@pytest.mark.parametrize("status", [None, 400, 429, 502, 503, 504])
def test_backend_errors_are_safe_and_not_retried(status, telegram_requests, caplog):
    detail = "private backend diagnostic"
    backend = Mock(
        side_effect=httpx.ConnectError(detail) if status is None else None,
        return_value=httpx.Response(status or 503, json={"error": detail}),
    )
    process(backend)

    backend.assert_called_once()
    assert replies(telegram_requests) == [telegram_bot.TIMED_OUT if status == 504 else telegram_bot.UNAVAILABLE]
    assert detail not in caplog.text


def test_network_timeout_returns_friendly_message(telegram_requests):
    backend = Mock(side_effect=httpx.ReadTimeout("unavailable"))
    process(backend)

    backend.assert_called_once()
    assert replies(telegram_requests) == [telegram_bot.TIMED_OUT]


def test_total_deadline_cancels_backend_request(telegram_requests):
    cancelled = []

    async def backend(_request):
        try:
            await asyncio.Future()
        finally:
            cancelled.append(True)

    process(backend, timeout=0.05)

    assert cancelled == [True]
    assert replies(telegram_requests) == [telegram_bot.TIMED_OUT]


@pytest.mark.parametrize("body", [
    b"not JSON", b"{}", b"[]", b'{"answer":5}', b'{"answer":"  "}', b'{"answer":"\\ud800"}',
])
def test_invalid_backend_responses_have_a_safe_fallback(body, telegram_requests):
    backend = Mock(return_value=httpx.Response(200, content=body))
    process(backend)

    backend.assert_called_once()
    assert replies(telegram_requests) == [telegram_bot.INVALID_ANSWER]


def test_long_unicode_answer_sends_ordered_plain_text_chunks(telegram_requests):
    answer = "x" * 4095 + "🙂" * 3500 + "\nA plain _message_ <with markup>."
    backend = Mock(return_value=httpx.Response(200, json={"answer": answer}))
    process(backend)

    chunks = replies(telegram_requests)
    assert len(chunks) == 3
    assert "".join(chunks) == answer
    assert all(0 < len(chunk.encode("utf-16-le")) // 2 <= MessageLimit.MAX_TEXT_LENGTH for chunk in chunks)
    assert all("parse_mode" not in params for name, params in telegram_requests if name == "sendMessage")


@pytest.fixture
def bot_environment(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "12345, 67890")
    monkeypatch.delenv("ASK_API_URL", raising=False)
    monkeypatch.delenv("ASK_TIMEOUT_SECONDS", raising=False)


def test_settings_and_separate_polling_entrypoint(monkeypatch, bot_environment):
    application = Mock()
    build = Mock(return_value=application)
    monkeypatch.setattr(telegram_bot, "build_application", build)

    telegram_bot.main()

    settings = build.call_args.args[0]
    assert settings.token == TOKEN and TOKEN not in repr(settings)
    assert settings.allowed_ids == frozenset({12345, 67890})
    assert settings.ask_url == httpx.URL("http://127.0.0.1:8000/ask")
    assert settings.timeout == 75
    application.run_polling.assert_called_once_with(allowed_updates=[Update.MESSAGE])


@pytest.mark.parametrize("key,value", [
    ("TELEGRAM_BOT_TOKEN", ""), ("TELEGRAM_ALLOWED_USER_IDS", ""), ("TELEGRAM_ALLOWED_USER_IDS", "12,bad"),
    ("TELEGRAM_ALLOWED_USER_IDS", "0"), ("ASK_API_URL", "/ask"), ("ASK_TIMEOUT_SECONDS", "NaN"),
])
def test_invalid_settings_fail_before_starting_polling(key, value, monkeypatch, bot_environment):
    monkeypatch.setenv(key, value)
    build = Mock()
    monkeypatch.setattr(telegram_bot, "build_application", build)

    with pytest.raises(SystemExit, match=key):
        telegram_bot.main()

    build.assert_not_called()


def test_token_is_redacted_from_telegram_log_messages_and_tracebacks():
    try:
        raise RuntimeError(f"The token {TOKEN} was rejected")
    except RuntimeError:
        record = logging.LogRecord(
            "telegram", logging.ERROR, __file__, 1, "Bad URL /bot%s/getMe", (TOKEN,), sys.exc_info(),
        )
    rendered = telegram_bot.TokenRedactingFormatter(TOKEN).format(record)

    assert TOKEN not in rendered
    assert rendered.count("[REDACTED]") == 2
