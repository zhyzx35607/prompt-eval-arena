"""Direct clients for Ollama and OpenAI-compatible chat completion APIs."""

import json
import time
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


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
        return self.generate_messages([{"role": "user", "content": prompt}])

    def generate_messages(self, messages: list[dict[str, str]]) -> tuple[str, float]:
        """Generate a reply from a chat history, including prior assistant turns."""
        content, latency_ms, _ = self.generate_with_usage(messages)
        return content, latency_ms

    def generate_with_usage(self, messages: list[dict[str, str]]) -> tuple[str, float, dict[str, int | None]]:
        started = time.perf_counter()
        if self.kind == "ollama":
            url = self.base_url if self.base_url.endswith("/api/chat") else f"{self.base_url}/api/chat"
            payload = {"model": self.model, "messages": messages, "stream": False,
                       "options": {"temperature": self.temperature}}
        elif self.kind in {"openai-compatible", "openai", "openai-compat"}:
            url = self.base_url if self.base_url.endswith("/chat/completions") else f"{self.base_url}/chat/completions"
            payload = {"model": self.model, "messages": messages, "temperature": self.temperature}
        else:
            raise ProviderError(f"Unsupported provider type: {self.kind}")

        headers = {"Content-Type": "application/json", "User-Agent": "PromptArena/1.0"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        try:
            with urlopen(request, timeout=self.timeout) as response:
                data = json.loads(response.read())
        except HTTPError as error:
            body = error.read().decode("utf-8", "replace")[:1000]
            raise ProviderError(f"Provider returned HTTP {error.code}: {body}") from None
        except (URLError, TimeoutError, OSError, HTTPException) as error:
            raise ProviderError(f"Could not reach {self.kind} provider at {self.base_url}: {error}") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ProviderError("Provider returned invalid JSON") from None
        try:
            if self.kind == "ollama":
                content = data["message"]["content"]
                raw_usage = {
                    "input_tokens": data.get("prompt_eval_count"),
                    "output_tokens": data.get("eval_count"),
                }
            else:
                content = data["choices"][0]["message"]["content"]
                usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                raw_usage = {
                    "input_tokens": usage.get("prompt_tokens"),
                    "output_tokens": usage.get("completion_tokens"),
                }
        except (KeyError, IndexError, TypeError):
            raise ProviderError("Provider response did not include a chat message") from None
        if not isinstance(content, str):
            raise ProviderError("Provider response did not include text content")
        token_usage = {
            name: count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None
            for name, count in raw_usage.items()
        }
        return content, (time.perf_counter() - started) * 1000, token_usage
