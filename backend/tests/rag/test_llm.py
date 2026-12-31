"""The Ollama client, against a stand-in server (httpx.MockTransport): what it sends and how it reads replies."""
import json

import httpx
import pytest

from app.core.config import settings
from app.generation.llm import LLMError, Ollama, OpenAICompatible, get_model


def _server(*replies):
    """Answers in turn with (status, body); every request body is kept."""
    seen, queue = [], list(replies)

    def handle(request):
        seen.append(json.loads(request.content))
        status, body = queue.pop(0)
        return httpx.Response(status, json=body) if isinstance(body, dict) else httpx.Response(status, text=body)

    return httpx.MockTransport(handle), seen


OK = (200, {"model": "qwen3.5:4b", "message": {"role": "assistant", "content": '{"questions": []}'},
            "prompt_eval_count": 812, "eval_count": 95})


def test_it_asks_for_the_json_shape_with_a_big_enough_context_and_no_thinking():
    transport, seen = _server(OK)
    model = Ollama("qwen3.5:4b", "http://ollama", 8192, False, transport=transport)
    reply = model.chat_json("sys", "user", {"type": "object"})
    body = seen[0]
    assert body["model"] == "qwen3.5:4b" and body["stream"] is False and body["format"] == {"type": "object"}
    assert body["options"]["num_ctx"] == 8192 and body["think"] is False
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert (reply.text, reply.prompt_tokens, reply.output_tokens) == ('{"questions": []}', 812, 95)
    assert reply.seconds >= 0


def test_a_model_without_a_thinking_switch_is_asked_again_without_it():
    transport, seen = _server((400, {"error": "\"m\" does not support thinking"}), OK)
    Ollama("m", "http://ollama", 4096, False, transport=transport).chat_json("s", "u", {})
    assert "think" in seen[0] and "think" not in seen[1]


def test_a_model_not_downloaded_says_how_to_get_it():
    transport, _ = _server((404, {"error": "model 'qwen3.5:9b' not found"}))
    with pytest.raises(LLMError, match="ollama pull qwen3.5:9b"):
        Ollama("qwen3.5:9b", "http://ollama", 4096, False, transport=transport).chat_json("s", "u", {})


def test_ollama_not_running_is_said_plainly():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(LLMError, match="Ollama is not running"):
        Ollama("m", "http://ollama", 4096, False, transport=httpx.MockTransport(refuse)).chat_json("s", "u", {})


API_OK = (200, {"model": "gpt-4o-mini",
                "choices": [{"message": {"role": "assistant", "content": '{"questions": []}'}}],
                "usage": {"prompt_tokens": 400, "completion_tokens": 50}})


def test_the_api_backend_sends_an_openai_request_and_reads_the_reply():
    transport, seen = _server(API_OK)
    model = OpenAICompatible("gpt-4o-mini", "http://api", "sk-test", transport=transport)
    reply = model.chat_json("sys", "user", {"type": "object"})
    body = seen[0]
    assert body["model"] == "gpt-4o-mini"
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["response_format"]["type"] == "json_schema"
    assert (reply.text, reply.prompt_tokens, reply.output_tokens) == ('{"questions": []}', 400, 50)
    assert reply.seconds >= 0


def test_the_api_falls_back_to_json_mode_when_a_json_schema_is_refused():
    transport, seen = _server((400, {"error": "response_format json_schema not supported"}), API_OK)
    OpenAICompatible("m", "http://api", "sk-test", transport=transport).chat_json("s", "u", {})
    assert seen[1]["response_format"] == {"type": "json_object"}


def test_the_api_backend_refuses_to_run_without_a_key():
    with pytest.raises(LLMError):
        OpenAICompatible("m", "http://api", "")


def test_a_bad_key_is_a_clear_error():
    transport, _ = _server((401, {"error": "invalid key"}))
    with pytest.raises(LLMError):
        OpenAICompatible("m", "http://api", "sk-bad", transport=transport).chat_json("s", "u", {})


def test_get_model_picks_the_backend_from_settings(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    assert isinstance(get_model(), Ollama)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "api")
    monkeypatch.setattr(settings, "API_KEY", "sk-test")
    assert isinstance(get_model(), OpenAICompatible)
