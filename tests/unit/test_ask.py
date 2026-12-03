import asyncio
import json
import logging
from unittest.mock import Mock

import httpx
import pytest

from ai_practice.ai import gemini

FAKE_API_KEY = "test-secret-key-never-expose"
MODEL_RESPONSE = {
    "candidates": [{"content": {"parts": [{"text": "A clear answer."}]}}],
    "usageMetadata": {
        "promptTokenCount": 11,
        "candidatesTokenCount": 7,
        "thoughtsTokenCount": 5,
        "totalTokenCount": 23,
    },
}
INVALID_REQUESTS = [
    {}, {"question": ""}, {"question": " \t\n"}, {"question": None},
    {"question": 123}, {"question": []}, [], None,
    {"question": "Hello", "api_key": FAKE_API_KEY},
    {"question": "Hello", FAKE_API_KEY: "extra field"},
]
EMPTY_RESPONSES = [
    {}, {"candidates": []}, {"candidates": [{}]},
    {"candidates": [{"content": {"parts": [{"text": " \n"}]}}]},
    {"candidates": [{"content": {"parts": [{"text": "Hidden thought", "thought": True}]}}]},
]


@pytest.fixture
def provider(monkeypatch, caplog):
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_API_KEY)
    monkeypatch.setenv("GEMINI_MODEL", "test-model")
    monkeypatch.setenv("GEMINI_TIMEOUT_SECONDS", "1")
    caplog.set_level(logging.INFO)
    real_client = gemini.genai.Client

    def install(handler):
        calls = []

        def client_factory(**kwargs):
            calls.append(kwargs)
            kwargs["http_options"].async_client_args = {"transport": httpx.MockTransport(handler)}
            return real_client(**kwargs)

        monkeypatch.setattr(gemini.genai, "Client", client_factory)
        return calls

    return install


def usage_log(caplog):
    return [record for record in caplog.records if record.name == gemini.__name__][-1]


def test_success_sends_model_system_instruction_and_timeout(client, provider, caplog):
    handler = Mock(return_value=httpx.Response(200, json=MODEL_RESPONSE))
    calls = provider(handler)
    response = client.post("/ask", json={"question": "  Explain inventory.  "})

    assert response.status_code == 200
    assert response.json() == {"answer": "A clear answer."}
    request = handler.call_args.args[0]
    body = json.loads(request.content)
    assert body["contents"][0]["parts"] == [{"text": "Explain inventory."}]
    assert body["systemInstruction"]["parts"] == [{"text": gemini.SYSTEM_INSTRUCTION}]
    assert "/models/test-model:generateContent" in str(request.url)
    assert calls[0]["http_options"].timeout == 1000
    assert calls[0]["http_options"].retry_options.attempts == 1
    assert FAKE_API_KEY not in response.text + caplog.text


def test_usage_and_latency_logs_preserve_provider_total(client, provider, caplog, monkeypatch):
    provider(lambda request: httpx.Response(200, json=MODEL_RESPONSE))
    times = iter([10.0, 10.25])
    monkeypatch.setattr(gemini, "perf_counter", lambda: next(times))

    assert client.post("/ask", json={"question": "Hello"}).status_code == 200

    record = usage_log(caplog)
    assert (record.input_tokens, record.output_tokens, record.total_tokens) == (11, 7, 23)
    assert record.latency_ms == 250
    assert record.status_code == 200
    assert "total_tokens=23" in record.message


@pytest.mark.parametrize("payload", INVALID_REQUESTS)
def test_invalid_input_never_calls_provider(client, provider, caplog, payload):
    handler = Mock()
    provider(handler)

    response = client.post("/ask", json=payload)

    assert response.status_code == 422
    assert response.json()["error"] == "Invalid request"
    handler.assert_not_called()
    assert FAKE_API_KEY not in response.text + caplog.text


def test_malformed_json_does_not_echo_submitted_secrets(client, provider, caplog):
    handler = Mock()
    provider(handler)
    response = client.post(
        "/ask", content='{"question": "' + FAKE_API_KEY,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert FAKE_API_KEY not in response.text + caplog.text
    handler.assert_not_called()


@pytest.mark.parametrize("code", [400, 401, 403, 429, 500, 502, 503, 504])
def test_provider_errors_are_safe_and_not_retried(client, provider, caplog, code):
    handler = Mock(return_value=httpx.Response(
        code, json={"error": {"code": code, "message": f"Provider leaked {FAKE_API_KEY}"}},
    ))
    provider(handler)

    response = client.post("/ask", json={"question": "Hello"})

    expected = 429 if code == 429 else 504 if code == 504 else 502
    assert response.status_code == expected
    assert FAKE_API_KEY not in response.text + caplog.text
    assert handler.call_count == 1
    assert any(getattr(record, "provider_status", None) == code for record in caplog.records)
    record = usage_log(caplog)
    assert record.status_code == expected
    assert record.total_tokens is None
    assert record.latency_ms >= 0


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectError])
def test_transport_errors_are_safe(client, provider, caplog, error):
    def handler(request):
        raise error(FAKE_API_KEY, request=request)

    provider(handler)
    response = client.post("/ask", json={"question": "Hello"})

    assert response.status_code == (504 if error is httpx.ReadTimeout else 502)
    assert FAKE_API_KEY not in response.text + caplog.text


def test_request_deadline_cancels_a_slow_provider(client, provider, monkeypatch, caplog):
    cancelled = []

    async def handler(request):
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.append(True)

    provider(handler)
    monkeypatch.setenv("GEMINI_TIMEOUT_SECONDS", "0.02")
    response = client.post("/ask", json={"question": "Hello"})

    assert response.status_code == 504
    assert response.json() == {"error": "AI provider timed out"}
    assert cancelled == [True]
    assert usage_log(caplog).latency_ms < 1000


@pytest.mark.parametrize("body", EMPTY_RESPONSES)
def test_empty_model_responses_return_bad_gateway(client, provider, caplog, body):
    provider(lambda request: httpx.Response(200, json=body))

    response = client.post("/ask", json={"question": "Hello"})

    assert response.status_code == 502
    assert response.json() == {"error": "AI provider returned an empty response"}
    assert usage_log(caplog).status_code == 502


def test_missing_usage_is_logged_as_unknown(client, provider, caplog):
    provider(lambda request: httpx.Response(200, json={"candidates": MODEL_RESPONSE["candidates"]}))

    assert client.post("/ask", json={"question": "Hello"}).status_code == 200

    record = usage_log(caplog)
    assert record.input_tokens is None
    assert record.output_tokens is None
    assert record.total_tokens is None


def test_empty_response_still_logs_received_token_usage(client, provider, caplog):
    body = {"usageMetadata": MODEL_RESPONSE["usageMetadata"]}
    provider(lambda request: httpx.Response(200, json=body))

    assert client.post("/ask", json={"question": "Hello"}).status_code == 502
    assert usage_log(caplog).total_tokens == 23


def test_malformed_provider_json_returns_safe_error(client, provider, caplog):
    provider(lambda request: httpx.Response(200, text=FAKE_API_KEY))

    response = client.post("/ask", json={"question": "Hello"})

    assert response.status_code == 502
    assert FAKE_API_KEY not in response.text + caplog.text


def test_secret_in_provider_answer_is_redacted(client, provider, caplog):
    body = {"candidates": [{"content": {"parts": [{"text": f"Secret {FAKE_API_KEY}"}]}}]}
    provider(lambda request: httpx.Response(200, json=body))

    response = client.post("/ask", json={"question": "Hello"})

    assert response.json() == {"answer": "Secret [REDACTED]"}
    assert FAKE_API_KEY not in response.text + caplog.text


@pytest.mark.parametrize("variable,value", [
    ("GEMINI_API_KEY", ""), ("GEMINI_MODEL", ""),
    ("GEMINI_TIMEOUT_SECONDS", "bad"), ("GEMINI_TIMEOUT_SECONDS", "0"),
    ("GEMINI_TIMEOUT_SECONDS", "NaN"),
])
def test_invalid_configuration_returns_service_unavailable(client, provider, monkeypatch, variable, value):
    handler = Mock()
    provider(handler)
    monkeypatch.setenv(variable, value)

    response = client.post("/ask", json={"question": "Hello"})

    assert response.status_code == 503
    assert response.json() == {"error": "AI provider is not configured"}
    handler.assert_not_called()
