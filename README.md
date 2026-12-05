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

## Blind-judge saved answers

Select a saved run with at least two successful prompt variants and choose **Blind judge** beside the saved-run selector, or open the run and choose **Blind judge answers**. Each pair hides the prompt variant and model identities and varies answer placement. Vote on correctness, usefulness, and preference, or record a tie or skip. Votes are saved locally as you go, so reopening the run resumes the same session. Reveal the identities and review the per-criterion wins, ties, losses, skips, votes, and comparison counts when every pair has a decision for each criterion. The counts describe this judging session.

The bundled saved run can be judged without an API key or a running model:

```sh
uv run prompt-arena serve --config examples/blind_judging.yaml
```

Choose the December 3, 2026 run from **Saved runs**. After revealing, use **Export votes** for JSON or **Export results report** for a self-contained HTML report.

For comparing saved model configurations against a quality target and request budget, see the [Budget Picker walkthrough](examples/budget_picker/README.md).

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

## Compare wording choices with a prompt sweep

Create a JSON file with a base `template` and named `slots`. Each slot has candidate objects with a `label` and a `value`; use `{{slot.name}}` where that wording belongs in the template. The bundled invoice example varies two slots to produce four prompt combinations:

```sh
uv run prompt-arena sweep preview --config examples/ollama.yaml \
  --file examples/prompt_sweeps/invoice_extraction.json
uv run prompt-arena sweep run --config examples/ollama.yaml \
  --file examples/prompt_sweeps/invoice_extraction.json \
  --combination 1 --combination 2 --combination 3 --combination 4
```

Preview prints each combination, its rendered prompt for every selected case, and the total model-call count. Select the one-based combination numbers to run. Results use the configured cases and their existing checks, are saved with ordinary evaluations, and remain available for answer inspection. In the browser, open **Prompt sweeps**, preview and select combinations, then promote a result into the regular prompt editor when you want to keep it.

With a real provider configured, the end-to-end sweep smoke uses the web preview/run/reopen/promote flow and saves its result under `.prompt-arena/prompt-sweep-smoke-results`:

```sh
python scripts/smoke-prompt-sweeps.py --provider-config "$ARENA_PROVIDER_CONFIG"
```

## Compare prompts across a conversation

Conversation runs share an ordered list of user turns and give each candidate its own system prompt and assistant history. Put `turns` and `candidates` in a JSON file; each turn can include the same `exact`, `contains`, `regex`, or `json_parse` checks used by case runs. The bundled [preference and correction example](examples/conversation_runs/preference_correction.json) tests whether a prompt remembers a quiet-morning preference and follows a later time correction. Run it against the configured provider, save a transcript copy, and reopen saved runs in the workbench:

```sh
uv run prompt-arena conversation-run --config examples/ollama.yaml \
  --file examples/conversation_runs/preference_correction.json \
  --export-transcript .prompt-arena/preference-correction.json
uv run prompt-arena serve --config examples/ollama.yaml
```

Conversation JSON uses candidate `system_prompt` strings and ordered turn `user` messages, for example:

```json
{
  "candidates": [{"name": "Remember preferences", "system_prompt": "Remember earlier preferences and honor later corrections."}],
  "turns": [{"user": "I prefer quiet mornings.", "checks": [{"type": "contains", "expected": "morning"}]}]
}
```

The saved run includes each actual reply, the conversation history through each turn, and per-turn scores. `python examples/conversation_runs/smoke.py --model "$ARENA_TEST_MODEL"` runs both bundled candidates against a configured real model and checks the saved histories and transcript.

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

Add `--require-token-usage` to fail when a provider omits measured token counts. Add `--headless-open` to open and inspect the report in Chromium; run that option with `uv run --with playwright python scripts/smoke-conversation-scenarios.py`.

Run the editable instruction-following dataset from the dedicated CLI. Repeat `--model` to compare models; `--judge` adds a rubric outcome for each turn using the configured model, and `--judge-model` selects a separate judge model:

```sh
uv run prompt-eval conversations run --config examples/ollama.yaml \
  --dataset examples/conversation_eval/instruction_following.json --model llama3.2 --judge
```

The JSON dataset contains ordered user turns, objective checks, candidate system prompts, and an optional rubric. Copy it to write another evaluation. Each run is saved in the configured results directory and can be reopened from Conversation runs in the workbench.

## Development

```sh
uv run --with pytest pytest -q
uv build
```

The baseline smoke flow starts a local credential-free chat endpoint, creates and names a baseline through the app API, reruns its exact cases, opens the comparison route, and checks the Markdown export:

```sh
PYTHONPATH=src python3 scripts/regression_baseline_smoke.py
```

With the app and its real model running, optionally reproduce the browser workflow:

```sh
uv run --with playwright playwright install chromium
uv run --with playwright python scripts/browser_smoke.py
```

The credential-free blind-judging smoke launches the app with the shipped run, votes, restarts the server, resumes, reveals, and downloads both exports:

```sh
uv run --with playwright python -m playwright install chromium
uv run --with playwright python -m prompt_eval_arena.blind_judging.smoke
```

The smoke script runs both bundled extraction templates over every loaded case, inspects responses and checks, downloads an HTML report, reopens the saved run, and checks the mobile layout. Provider errors fail the check; a model's scoring failures do not. Use `--url` for another app address and `--output` for another artifact directory (default: `.prompt-arena/browser-smoke`). It saves the real evaluation, a readable JSON summary, the report, and a mobile screenshot.
