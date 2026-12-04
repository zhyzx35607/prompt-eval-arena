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

Open a saved run with at least two successful prompt variants, then choose **Blind judge answers**. Each pair hides the prompt variant and model identities and varies answer placement. Vote on correctness, usefulness, and preference, or record a tie or skip. Votes are saved locally as you go, so reopening the run resumes the same session. Reveal the identities and review the per-criterion wins, ties, losses, skips, votes, and comparison counts when every pair has a decision for each criterion. The counts describe this judging session.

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

## Set a regression baseline

Mark a completed run variant as a named baseline. Prompt Arena saves the exact case definitions with it, so later edits to the live dataset do not change what a baseline rerun measures:

```sh
uv run prompt-arena baseline create "May release" --config examples/ollama.yaml \
  --evaluation-id 00000000-0000-0000-0000-000000000000 --variant "Extract Concise"
uv run prompt-arena baseline list --config examples/ollama.yaml
uv run prompt-arena baseline run "May release" --config examples/ollama.yaml \
  --template-text 'Return only the requested invoice fields as JSON.' --prompt-name "Candidate prompt" \
  --model llama3.2 --export .prompt-arena/release-summary.md
```

The rerun uses the configured provider and the baseline's saved cases. Open the comparison in the browser's saved-run controls, or compare two exported evaluation JSON files directly. The JSON and Markdown release summaries show answer and pass-label changes, per-case score deltas, regressions, improvements, unchanged cases, and the overall pass-rate delta. Use `baseline archive` to hide an old baseline from the active list without deleting its history.

The bundled `examples/regression_baselines/base.json` and `candidate.json` are credential-free sample evaluations. Compare and export them with:

```sh
python -m prompt_eval_arena baseline compare \
  examples/regression_baselines/base.json examples/regression_baselines/candidate.json \
  --export .prompt-arena/example-release-summary.md
```

The alternate `prompt_eval_arena` module namespace runs the same CLI as `prompt-arena`.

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
