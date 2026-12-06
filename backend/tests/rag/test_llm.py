"""The Ollama client, against a stand-in server (httpx.MockTransport): what it sends and how it reads replies."""
import json

import httpx
import pytest

from app.generation.llm import LLMError, Ollama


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
