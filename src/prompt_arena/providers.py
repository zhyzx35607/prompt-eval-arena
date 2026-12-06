"""Direct clients for Ollama and OpenAI-compatible chat completion APIs."""

import json
import time
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

_RETRYABLE_HTTP_STATUS = {408, 429, 500, 502, 503, 504}
_MAX_HTTP_ATTEMPTS = 3


class ProviderError(RuntimeError):
    """A generation request failed or returned an invalid response."""


class Provider:
    def __init__(self, config: dict[str, Any]):
        self.kind = str(config.get("type", "openai-compatible")).lower().replace("_", "-")
        self.base_url = str(config.get("base_url", "http://localhost:11434" if self.kind == "ollama" else "https://api.openai.com/v1")).rstrip("/")
        self.model = str(config.get("model", "llama3.2" if self.kind == "ollama" else "gpt-4o-mini"))
        self.api_key = str(config.get("api_key", ""))
        self.temperature = float(config.get("temperature", 0))
        self.timeout = float(config.get("timeout", 120))

    def generate(self, prompt: str) -> tuple[str, float]:
        content, latency_ms, _ = self.generate_messages([{"role": "user", "content": prompt}])
        return content, latency_ms

    def generate_messages(self, messages: list[dict[str, str]], model: str | None = None) -> tuple[str, float, dict[str, int | None]]:
        """Send a chat history and return its answer, measured latency, and reported token counts."""
        started = time.perf_counter()
        selected_model = model or self.model
        if self.kind == "ollama":
            url = self.base_url if self.base_url.endswith("/api/chat") else f"{self.base_url}/api/chat"
            payload = {"model": selected_model, "messages": messages, "stream": False,
                       "options": {"temperature": self.temperature}}
        elif self.kind in {"openai-compatible", "openai", "openai-compat"}:
            url = self.base_url if self.base_url.endswith("/chat/completions") else f"{self.base_url}/chat/completions"
            payload = {"model": selected_model, "messages": messages, "temperature": self.temperature}
        else:
            raise ProviderError(f"Unsupported provider type: {self.kind}")

        headers = {"Content-Type": "application/json", "User-Agent": "PromptArena/1.0"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        for attempt in range(_MAX_HTTP_ATTEMPTS):
            request = Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    data = json.loads(response.read())
                break
            except HTTPError as error:
                body = error.read().decode("utf-8", "replace")[:1000]
                status = error.code
                error.close()
                if status in _RETRYABLE_HTTP_STATUS and attempt + 1 < _MAX_HTTP_ATTEMPTS:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise ProviderError(f"Provider returned HTTP {status}: {body}") from None
            except (URLError, TimeoutError, OSError, HTTPException) as error:
                raise ProviderError(f"Could not reach {self.kind} provider at {self.base_url}: {error}") from None
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise ProviderError("Provider returned invalid JSON") from None
        if not isinstance(data, dict):
            raise ProviderError("Provider returned invalid JSON") from None
        try:
            if self.kind == "ollama":
                content = data["message"]["content"]
            else:
                content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ProviderError("Provider response did not include a chat message") from None
        if not isinstance(content, str):
            raise ProviderError("Provider response did not include text content")
        latency_ms = (time.perf_counter() - started) * 1000
        if self.kind == "ollama":
            prompt_tokens = data.get("prompt_eval_count")
            completion_tokens = data.get("eval_count")
            total_tokens = prompt_tokens + completion_tokens if isinstance(prompt_tokens, int) and isinstance(completion_tokens, int) else None
        else:
            usage = data.get("usage") or {}
            prompt_tokens = usage.get("prompt_tokens")
            completion_tokens = usage.get("completion_tokens")
            total_tokens = usage.get("total_tokens")
        token_usage = {
            "prompt_tokens": prompt_tokens if isinstance(prompt_tokens, int) else None,
            "completion_tokens": completion_tokens if isinstance(completion_tokens, int) else None,
            "total_tokens": total_tokens if isinstance(total_tokens, int) else None,
        }
        return content, latency_ms, token_usage
