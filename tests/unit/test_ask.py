import asyncio
import json
import logging
from decimal import Decimal
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy.exc import OperationalError, TimeoutError as DatabasePoolTimeout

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


def test_success_sends_model_system_instruction_and_timeout(client, provider, caplog, tool_handlers):
    handler = Mock(return_value=httpx.Response(200, json=MODEL_RESPONSE))
    calls = provider(handler)
    response = client.post("/ask", json={"question": "  Explain inventory.  "})

    assert response.status_code == 200
    assert response.json() == {"answer": "A clear answer."}
    request = handler.call_args.args[0]
    body = json.loads(request.content)
    assert body["contents"][0]["parts"] == [{"text": "Explain inventory."}]
    assert body["systemInstruction"]["parts"] == [{"text": gemini.SYSTEM_INSTRUCTION}]
    assert body["toolConfig"]["functionCallingConfig"]["mode"] == "AUTO"
    declarations = {tool["name"]: tool for tool in body["tools"][0]["functionDeclarations"]}
    assert set(declarations) == {"get_inventory_stats", "search_products", "get_low_stock"}
    for name in ("get_inventory_stats", "get_low_stock"):
        assert declarations[name]["parameters_json_schema"]["properties"] == {}
    search_schema = declarations["search_products"]["parameters_json_schema"]
    assert not search_schema.get("required")
    assert search_schema["properties"]["name"]["type"] == "string"
    assert search_schema["properties"]["category"]["type"] == "string"
    assert search_schema["properties"]["min_price"]["type"] == "number"
    assert search_schema["properties"]["max_price"]["type"] == "number"
    assert search_schema["properties"]["min_stock"]["type"] == "integer"
    assert search_schema["properties"]["max_stock"]["type"] == "integer"
    for field in ("min_price", "max_price", "min_stock", "max_stock"):
        assert search_schema["properties"][f"{field}_inclusive"]["type"] == "boolean"
    assert search_schema["additionalProperties"] is False
    assert handler.call_count == 1
    for tool in tool_handlers.values():
        tool.assert_not_called()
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


def tool_part(name, args=None):
    call = {"name": name, "id": "call-17"}
    if args is not None:
        call["args"] = args
    return {"functionCall": call, "thoughtSignature": "c2lnbmF0dXJl"}


def model_tool_response(*parts):
    return {
        "candidates": [{"content": {"role": "model", "parts": list(parts)}}],
        "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 8, "totalTokenCount": 30},
    }


@pytest.fixture
def tool_handlers(monkeypatch):
    handlers = {}
    for name, (description, arguments, _) in gemini.INVENTORY_TOOLS.items():
        handler = Mock()
        monkeypatch.setitem(gemini.INVENTORY_TOOLS, name, (description, arguments, handler))
        handlers[name] = handler
    return handlers


@pytest.mark.parametrize("name,raw_args,arguments,result", [
    ("get_inventory_stats", None, {}, {"total_products": 3, "total_inventory_value": "12.3400"}),
    ("search_products", {"name": "  Lens  "}, {"name": "Lens"}, {
        "products": [{"id": 1, "title": "Camera lens", "price": "12.3400", "stock": 9}],
        "total_count": 1,
        "truncated": False,
    }),
    ("search_products", {"min_price": 10000, "min_price_inclusive": False}, {
        "min_price": Decimal("10000"), "min_price_inclusive": False,
    }, {"products": [], "total_count": 0, "truncated": False}),
    ("get_low_stock", {}, {}, {"products": [], "truncated": False}),
])
def test_tool_dispatch_preserves_context_and_logs_both_turns(
    client, provider, caplog, tool_handlers, name, raw_args, arguments, result
):
    selected = model_tool_response({"text": "Private reasoning.", "thought": True}, tool_part(name, raw_args))
    handler = Mock(side_effect=[httpx.Response(200, json=selected), httpx.Response(200, json=MODEL_RESPONSE)])
    provider(handler)
    tool_handlers[name].return_value = result

    response = client.post("/ask", json={"question": "Check our products."})

    assert response.status_code == 200
    assert response.json() == {"answer": "A clear answer."}
    assert handler.call_count == 2
    for tool_name, tool in tool_handlers.items():
        if tool_name == name:
            tool.assert_called_once_with(**arguments)
        else:
            tool.assert_not_called()

    first, second = [json.loads(call.args[0].content) for call in handler.call_args_list]
    user_turn, model_turn, tool_turn = second["contents"]
    assert first["contents"] == [user_turn]
    assert user_turn == {"role": "user", "parts": [{"text": "Check our products."}]}
    assert model_turn == selected["candidates"][0]["content"]
    assert tool_turn == {"role": "user", "parts": [{"functionResponse": {
        "name": name, "id": "call-17", "response": {"output": result},
    }}]}
    assert second["toolConfig"]["functionCallingConfig"]["mode"] == "NONE"

    records = [record for record in caplog.records if getattr(record, "tool_name", None) == name]
    assert len(records) == 2
    assert records[1].tool_status == "success"
    assert records[1].tool_latency_ms >= 0
    assert all(text not in caplog.text for text in (
        "Check our products.", "Private reasoning.", "A clear answer.", "12.3400", "Lens", FAKE_API_KEY,
    ))
    usage = usage_log(caplog)
    assert usage.gemini_turn_usage == [
        {"input_tokens": 20, "output_tokens": 8, "total_tokens": 30},
        {"input_tokens": 11, "output_tokens": 7, "total_tokens": 23},
    ]
    assert (usage.input_tokens, usage.output_tokens, usage.total_tokens) == (31, 15, 53)


@pytest.mark.parametrize("name,args", [
    ("unregistered-" + FAKE_API_KEY, {}),
    ("search_products", {"min_price_inclusive": False}),
    ("search_products", {"max_stock_inclusive": True}),
    ("search_products", {"name": " \t "}),
    ("search_products", {"name": "x" * 201}),
    ("search_products", {"name": 12}),
    ("search_products", {"name": None}),
    ("search_products", ["Lens"]),
    ("search_products", {"name": "a\0b"}),
    ("search_products", {"name": "Lens", "extra": FAKE_API_KEY}),
    ("search_products", {"category": "  "}),
    ("search_products", {"min_price": -1}),
    ("search_products", {"min_price": True}),
    ("search_products", {"max_price": "NaN"}),
    ("search_products", {"max_price": "Infinity"}),
    ("search_products", {"min_price": "1e101"}),
    ("search_products", {"min_price": 12, "max_price": 11.99}),
    ("search_products", {"min_price": 1, "min_price_inclusive": "false"}),
    ("search_products", {"min_stock": -1}),
    ("search_products", {"min_stock": 1.5}),
    ("search_products", {"max_stock": 2**63}),
    ("search_products", {"min_stock": 5, "max_stock": 2}),
    ("get_low_stock", {"threshold": 25}),
    ("get_inventory_stats", {"extra": FAKE_API_KEY}),
])
def test_invalid_tool_never_reaches_database(client, provider, caplog, tool_handlers, name, args):
    handler = Mock(return_value=httpx.Response(200, json=model_tool_response(tool_part(name, args))))
    provider(handler)

    response = client.post("/ask", json={"question": "Check our products."})

    assert response.status_code == 502
    assert handler.call_count == 1
    assert FAKE_API_KEY not in caplog.text + response.text
    for tool in tool_handlers.values():
        tool.assert_not_called()


def test_multiple_first_turn_tool_calls_are_rejected_before_dispatch(client, provider, tool_handlers):
    body = model_tool_response(tool_part("get_inventory_stats"), tool_part("get_low_stock"))
    handler = Mock(return_value=httpx.Response(200, json=body))
    provider(handler)

    response = client.post("/ask", json={"question": "Check our products."})

    assert response.status_code == 502
    assert response.json() == {"error": "AI provider requested more than one tool"}
    assert handler.call_count == 1
    for tool in tool_handlers.values():
        tool.assert_not_called()


def test_repeated_tool_is_rejected_even_if_second_turn_contains_text(client, provider, tool_handlers):
    first = model_tool_response(tool_part("get_inventory_stats"))
    second = model_tool_response({"text": "Partial answer"}, tool_part("get_low_stock"))
    handler = Mock(side_effect=[httpx.Response(200, json=first), httpx.Response(200, json=second)])
    provider(handler)
    tool_handlers["get_inventory_stats"].return_value = {"total_products": 3}

    response = client.post("/ask", json={"question": "Check our products."})

    assert response.status_code == 502
    assert response.json() == {"error": "AI provider requested another tool"}
    assert handler.call_count == 2
    tool_handlers["get_inventory_stats"].assert_called_once_with()
    tool_handlers["get_low_stock"].assert_not_called()


@pytest.mark.parametrize("error", [
    OperationalError("SELECT private_data", {}, ValueError(FAKE_API_KEY)),
    DatabasePoolTimeout(FAKE_API_KEY),
])
def test_database_failure_ends_request_without_sending_error_to_gemini(
    client, provider, caplog, tool_handlers, error
):
    body = model_tool_response(tool_part("get_low_stock"))
    handler = Mock(return_value=httpx.Response(200, json=body))
    provider(handler)
    tool_handlers["get_low_stock"].side_effect = error

    response = client.post("/ask", json={"question": "What is low in stock?"})

    assert response.status_code == 503
    assert response.json() == {"error": "Database unavailable"}
    assert handler.call_count == 1
    tool_handlers["get_low_stock"].assert_called_once_with()
    assert any(getattr(record, "tool_status", None) == "database_unavailable" for record in caplog.records)
    assert FAKE_API_KEY not in caplog.text + response.text
    assert "private_data" not in caplog.text + response.text
    assert usage_log(caplog).total_tokens == 30


@pytest.mark.parametrize("provider_code,expected", [(429, 429), (500, 502), (504, 504), (200, 502)])
def test_second_provider_failure_never_reexecutes_tool(client, provider, caplog, tool_handlers, provider_code, expected):
    body = model_tool_response(tool_part("get_low_stock"))
    final = {"error": {"code": provider_code, "message": FAKE_API_KEY}} if provider_code != 200 else {}
    handler = Mock(side_effect=[httpx.Response(200, json=body), httpx.Response(provider_code, json=final)])
    provider(handler)
    tool_handlers["get_low_stock"].return_value = {"products": [], "truncated": False}

    response = client.post("/ask", json={"question": "What is low in stock?"})

    assert response.status_code == expected
    assert handler.call_count == 2
    tool_handlers["get_low_stock"].assert_called_once_with()
    assert FAKE_API_KEY not in caplog.text + response.text
    usage = usage_log(caplog)
    assert usage.gemini_turn_usage[0]["total_tokens"] == 30
    assert usage.status_code == expected
