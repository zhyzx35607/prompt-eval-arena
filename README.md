# Prompt Arena

Prompt Arena is a small local workbench for comparing prompt variants on your own examples. It sends real requests to an Ollama or OpenAI-compatible chat model, scores each response, and keeps the answers available for inspection and export.

## Quick start with Ollama

Install [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com/). Start Ollama (open its desktop app, or run `ollama serve` in another terminal), then fetch the example model:

```sh
ollama pull llama3.2
```

From the repository root, install the app and launch the workbench:

```sh
uv sync
uv run prompt-arena serve --config examples/ollama.yaml
```

Open <http://127.0.0.1:8000>. The six bundled invoice cases and two reusable extraction prompts are ready to run; click **Run shootout**. The leaderboard ranks prompts by case pass rate, then average measured latency. Choose a case under **Inspect answers** to compare actual responses and failed checks side by side. Reopen a previous evaluation from **Saved runs**, or use **Export HTML report** to download a self-contained report you can view offline.

The run makes live requests to the configured model; Prompt Arena does not supply or simulate model answers. Ollama must be running and the selected model must be available.

## OpenAI-compatible servers

Set `OPENAI_API_KEY` (and optionally `OPENAI_BASE_URL` or `OPENAI_MODEL` for another compatible endpoint or model), then run:

```sh
uv run prompt-arena serve --config examples/openai-compatible.yaml
```

The default URL and model target OpenAI's chat completions API. Keep credentials in environment variables; do not put secrets in a checked-in config file.

The Ollama example also accepts `PROMPT_ARENA_PROVIDER`, `PROMPT_ARENA_BASE_URL`, `PROMPT_ARENA_MODEL`, `PROMPT_ARENA_API_KEY`, and `PROMPT_ARENA_PORT` overrides. By default, Ollama is contacted on port 11434 and the workbench is served on port 8000.

## Your own cases and templates

The six-case JSONL benchmark at `examples/cases/extraction.jsonl` covers invoice extraction with varied date formats, a missing due date, and subtotal/tax distractors. Its checks require all five output fields and compare the values, including the final amount payable. Each non-empty line is one JSON object with an `id`, an `input` object, an optional `expected` value for reference, and a list of `checks`. Supported check types are `exact`, `contains`, `regex`, and `json_parse`:

```json
{"id":"invoice-1","input":{"text":"Invoice A-17 from Cedar, total $39.00"},"expected":{"invoice_number":"A-17"},"checks":[{"type":"json_parse"},{"type":"contains","expected":"A-17"}]}
```

A case passes only when every check passes. The top-level `expected` value is shown for reference; only `checks` affect the score. `exact` compares text after stripping leading and trailing whitespace; `contains` is a case-sensitive substring check; `regex` searches the response (set `ignore_case: true` when needed); and `json_parse` requires valid JSON, so markdown fences fail.

Prompt templates are reusable `.txt`, `.md`, or `.prompt` files in `examples/templates`. Placeholders such as `{{text}}` read from the case input; nested values can use paths such as `{{customer.name}}`. A missing placeholder value stops the run with a useful error before model requests are sent. Add, edit, or remove templates there; the app picks up changes when it lists templates.

To use a different benchmark, copy `examples/ollama.yaml` and set `cases` to your JSONL file and `templates_dir` to your templates folder. Paths are resolved from the directory where you launch Prompt Arena. Results are stored as JSON under `.prompt-arena/results` by default, and the HTML export is self-contained.

## Save answers as evaluation cases

After opening a saved run, choose a case under **Inspect answers** and click **Add to Dataset** on a response. The editor starts with that response as the expected answer and an exact-match check. Edit the input or expected answer, choose exact, contains, regex, or valid-JSON scoring, add comma-separated tags, and save. The case is appended to the configured JSONL dataset with a link back to its original run. Existing cases can also be edited from the case list.

Use the tag filters above the case list to choose a subset for a browser run. The CLI can clone the same saved response and run the tagged subset:

```sh
uv run prompt-arena cases clone-result --config examples/ollama.yaml \
  --evaluation-id 00000000-0000-0000-0000-000000000000 \
  --variant "Extract Concise" --case-id invoice-1 --tag regression
uv run prompt-arena run --config examples/ollama.yaml \
  --template "Extract Concise" --template "Extract Careful" --tag regression
```

Replace the example evaluation and case IDs with those from a saved run. Repeat `--tag` to select more tags; by default cases matching any selected tag are included. Use `--tag-match all` when a case must carry every selected tag. The run output includes its selected case IDs and evaluation ID.

## Compare prompts across conversations

Conversation scenarios are readable YAML files in `examples/conversation_scenarios`. Each one defines a system prompt, ordered user turns, and checks for each answer. The support example corrects an order number in a later turn; the writing-assistant example revises a quantity. Run a scenario from the CLI with two system-prompt versions:

```sh
uv run prompt-arena run-conversation --config examples/ollama.yaml \
  --scenario examples/conversation_scenarios/support.yaml \
  --variant Concise=examples/conversation_prompts/support_concise.txt \
  --variant Empathetic=examples/conversation_prompts/support_empathetic.txt
```

Each prompt variant gets an independent conversation history. Repeat `--model` to compare configured provider models against the same prompts; Prompt Arena runs every prompt/model combination. The command prints a conversation result ID. In the browser workspace, choose **Conversations**, select a scenario, edit the prompt variants, and run it. Saved conversations show side-by-side transcripts, per-turn checks, overall scores, measured latency, and token usage reported by the provider. Reopen a conversation from the saved-run list or its result link. Providers that omit usage data are shown as not reporting token counts.

Scenario files require a unique `id`, a `title`, a `system_prompt`, and at least one turn. Each turn has an `id`, `user` message, and one or more checks using the same `exact`, `contains`, `regex`, and `json_parse` checks as regular evaluation cases. The browser loads YAML files from `examples/conversation_scenarios` by default; set `conversation_scenarios_dir` in your config to use another folder.

With a configured live provider, run the conversation smoke through the same HTTP endpoints used by the workspace:

```sh
python scripts/smoke-conversation-scenarios.py --config examples/ollama.yaml
```

The script runs both support prompt variants, checks that later requests contain earlier turns, reopens the saved result and verifies the exported results page contains the provider's actual answers. It opens the saved HTML report when a browser is available.

## Development

```sh
uv run --with pytest pytest -q
uv build
```

With the app and its real model running, optionally reproduce the browser workflow:

```sh
uv run --with playwright playwright install chromium
uv run --with playwright python scripts/browser_smoke.py
```

The smoke script runs both bundled extraction templates over every loaded case, inspects responses and checks, downloads an HTML report, reopens the saved run, and checks the mobile layout. Provider errors fail the check; a model's scoring failures do not. Use `--url` for another app address and `--output` for another artifact directory (default: `.prompt-arena/browser-smoke`). It saves the real evaluation, a readable JSON summary, the report, and a mobile screenshot.
