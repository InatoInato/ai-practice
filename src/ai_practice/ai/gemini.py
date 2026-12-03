import asyncio
import logging
from time import perf_counter

import httpx
from google import genai
from google.genai import errors, types
from pydantic import ValidationError

from ai_practice.ai.config import GeminiSettings, get_settings

SYSTEM_INSTRUCTION = (
    "You are a helpful assistant. Give clear, concise answers in plain English. "
    "Say when you are unsure. You have no access to the inventory database. "
    "Never invent current product prices, stock levels, or database results."
)
logger = logging.getLogger(__name__)


class AskError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def load_settings() -> GeminiSettings:
    try:
        return get_settings()
    except ValidationError:
        raise AskError(503, "AI provider is not configured") from None


def create_client(settings: GeminiSettings) -> genai.Client:
    return genai.Client(
        api_key=settings.api_key.get_secret_value(),
        vertexai=False,
        http_options=types.HttpOptions(
            timeout=max(1, int(settings.timeout_seconds * 1000)),
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )


def provider_error(code: int) -> AskError:
    if code == 429:
        return AskError(429, "AI provider rate limit reached")
    if code in {408, 504}:
        return AskError(504, "AI provider timed out")
    return AskError(502, "AI provider request failed")


async def generate_content(question: str, settings: GeminiSettings) -> types.GenerateContentResponse:
    try:
        async with asyncio.timeout(settings.timeout_seconds):
            async with create_client(settings).aio as client:
                return await client.models.generate_content(
                    model=settings.model,
                    contents=question,
                    config=types.GenerateContentConfig(system_instruction=SYSTEM_INSTRUCTION),
                )
    except (TimeoutError, httpx.TimeoutException):
        raise AskError(504, "AI provider timed out") from None
    except errors.APIError as exc:
        logger.warning("Gemini provider error status=%s", exc.code, extra={"provider_status": exc.code})
        raise provider_error(exc.code) from None
    except httpx.RequestError:
        raise AskError(502, "AI provider is unavailable") from None
    except ValueError:
        raise AskError(502, "AI provider returned an invalid response") from None


def read_answer(response: types.GenerateContentResponse, settings: GeminiSettings) -> str:
    candidates = response.candidates or []
    content = candidates[0].content if candidates else None
    parts = content.parts if content and content.parts else []
    answer = "".join(part.text for part in parts if part.text and not part.thought).strip()
    if not answer:
        raise AskError(502, "AI provider returned an empty response")
    return answer.replace(settings.api_key.get_secret_value(), "[REDACTED]")


def log_usage(started: float, status: int, response: types.GenerateContentResponse | None) -> None:
    usage = response.usage_metadata if response else None
    fields = {
        "latency_ms": round((perf_counter() - started) * 1000, 3),
        "status_code": status,
        "input_tokens": usage.prompt_token_count if usage else None,
        "output_tokens": usage.candidates_token_count if usage else None,
        "total_tokens": usage.total_token_count if usage else None,
    }
    logger.info(
        "Gemini request status=%s latency_ms=%s input_tokens=%s output_tokens=%s total_tokens=%s",
        status, fields["latency_ms"], fields["input_tokens"],
        fields["output_tokens"], fields["total_tokens"], extra=fields,
    )


async def ask(question: str) -> str:
    started = perf_counter()
    response = None
    status = 502
    try:
        settings = load_settings()
        response = await generate_content(question, settings)
        answer = read_answer(response, settings)
        status = 200
        return answer
    except AskError as exc:
        status = exc.status_code
        raise
    finally:
        log_usage(started, status, response)
