# Prompt Arena

Prompt Arena is a small local workbench for comparing prompt variants on your own examples. It sends real requests to an Ollama or OpenAI-compatible chat model, scores each response, and keeps the answers available for inspection and export.

## Quick start with Ollama

Install [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com/), then fetch the example model and start Ollama:

```sh
ollama pull llama3.2
```

From the repository root, install the app and launch the workbench:

```sh
uv sync
uv run prompt-arena serve --config examples/ollama.yaml
```

Open <http://127.0.0.1:8000>, select the bundled invoice cases and the two extraction templates, and run the evaluation. The leaderboard shows case pass rate and average model latency. Select a variant and case to inspect the actual response and each check. Use **Export HTML** to save a standalone report with the leaderboard, inputs, responses, latency, and failed checks.

The run makes live requests to the configured model; Prompt Arena does not supply or simulate model answers. Ollama must be running and the selected model must be available.

## OpenAI-compatible servers

Set `OPENAI_API_KEY` (and optionally `OPENAI_BASE_URL` or `OPENAI_MODEL` for another compatible endpoint or model), then run:

```sh
uv run prompt-arena serve --config examples/openai-compatible.yaml
```

The default URL and model target OpenAI's chat completions API. Keep credentials in environment variables; do not put secrets in a checked-in config file.

The Ollama example also accepts `PROMPT_ARENA_PROVIDER`, `PROMPT_ARENA_BASE_URL`, `PROMPT_ARENA_MODEL`, `PROMPT_ARENA_API_KEY`, and `PROMPT_ARENA_PORT` overrides. Its defaults continue to use local Ollama on port 8000.

## Your own cases and templates

The JSONL benchmark at `examples/cases/extraction.jsonl` is a small invoice extraction task. Each non-empty line is one JSON object with an `id`, an `input` object, an optional `expected` value for reference, and a list of `checks`. Supported check types are `exact`, `contains`, `regex`, and `json_parse`:

```json
{"id":"invoice-1","input":{"text":"Invoice A-17 from Cedar, total $39.00"},"expected":{"invoice_number":"A-17"},"checks":[{"type":"json_parse"},{"type":"contains","expected":"A-17"}]}
```

A case can have several checks; the case passes only when every check passes. Prompt templates are reusable `.txt`, `.md`, or `.prompt` files in `examples/templates`. Placeholders such as `{{text}}` read from the case input; nested values can use paths such as `{{customer.name}}`. Add, edit, or remove templates there; the app picks up changes when it lists templates.

To use a different benchmark, copy `examples/ollama.yaml` and set `cases` to your JSONL file and `templates_dir` to your templates folder. Paths are resolved from the directory where you launch Prompt Arena. Results are stored as JSON under `.prompt-arena/results` by default, and the HTML export is self-contained.

## Development

```sh
uv run --with pytest pytest -q
uv build
```
