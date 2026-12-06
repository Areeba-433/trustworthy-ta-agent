"""The language model: a local one, run by Ollama on this machine (http://localhost:11434). No API key, and no
course material leaves the computer.

chat_json() asks for an answer in a given JSON shape. Ollama turns the shape (a JSON schema) into a grammar, so a
small model's reply has the right fields; the caller still checks every value.
"""
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.core.config import settings


class LLMError(RuntimeError):
    """The model could not be asked: Ollama not running, the model not downloaded, or an error reply."""


@dataclass(frozen=True)
class Reply:
    text: str
    model: str
    seconds: float          # the whole round trip, measured here
    prompt_tokens: int      # as Ollama counted them (0 when it did not say)
    output_tokens: int


class ChatModel(Protocol):
    name: str

    def chat_json(self, system: str, user: str, schema: dict) -> Reply: ...


class Ollama:
    def __init__(self, model: str | None = None, url: str | None = None, num_ctx: int | None = None,
                 think: bool | None = None, timeout: float = 900.0, transport: httpx.BaseTransport | None = None):
        self.name = model or settings.OLLAMA_MODEL
        self.url = url or settings.OLLAMA_URL
        self.num_ctx = num_ctx or settings.OLLAMA_NUM_CTX
        self.think = settings.OLLAMA_THINK if think is None else think
        self._http = httpx.Client(base_url=self.url, timeout=timeout, transport=transport)

    def chat_json(self, system: str, user: str, schema: dict) -> Reply:
        body = {"model": self.name, "stream": False, "format": schema,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                # num_ctx: Ollama's default context is small; a prompt longer than it is cut without a word
                "options": {"temperature": 0.3, "num_ctx": self.num_ctx},
                "think": self.think}       # thinking costs minutes on a laptop; a quiz from given text needs little
        start = time.perf_counter()
        response = self._post(body)
        if response.status_code == 400 and "think" in response.text:     # a model that has no thinking switch
            body.pop("think")
            response = self._post(body)
        if response.status_code == 404:
            raise LLMError(f"the model {self.name} is not on this computer: run  ollama pull {self.name}")
        if response.status_code != 200:
            raise LLMError(f"Ollama answered {response.status_code}: {response.text[:300]}")
        data = response.json()
        return Reply(text=data.get("message", {}).get("content", ""), model=data.get("model", self.name),
                     seconds=time.perf_counter() - start, prompt_tokens=data.get("prompt_eval_count", 0),
                     output_tokens=data.get("eval_count", 0))

    def _post(self, body: dict) -> httpx.Response:
        try:
            return self._http.post("/api/chat", json=body)
        except httpx.ConnectError as error:
            raise LLMError(f"Ollama is not running at {self.url}: start the Ollama app, then try again") from error
        except httpx.TimeoutException as error:
            raise LLMError(f"{self.name} took longer than {self._http.timeout.read:.0f} s to answer") from error
