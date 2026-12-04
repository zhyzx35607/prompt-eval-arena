# Real-provider demonstration attempt

Date: 2026-12-03

Status: blocked before a model response. This is not a completed evaluation.

The browser demonstration was run against an isolated one-case dataset so it would not change the bundled example data. The configured provider was `openai-compatible`, using the fallback model `gpt-4o-mini`. Its real chat request returned HTTP 404 `model_not_found` because that model is unsupported by the configured account group. The browser smoke check stopped at the response assertion; it did not add a case, save edited expected text or tags, or run a tagged subset.

Additional availability checks found that `gpt-4.1-mini`, `gpt-4o`, `gpt-4.1`, and `gpt-5-mini` were also rejected by the configured endpoint. Direct access to OpenAI could not connect. No Ollama executable or local Ollama service was available, and no alternate provider credentials were configured.

Results: no real response was generated, no case was added or edited, and no tagged-subset evaluation exists. The existing `scripts/browser_smoke.py` contains the full live workflow and records provider, model, and evaluation results when a usable model is configured. Rerun it with the app pointed at an allowed OpenAI-compatible model or a running Ollama provider to complete the demonstration.
