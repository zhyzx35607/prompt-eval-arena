# Budget Picker walkthrough

Budget Picker compares saved Prompt Arena evaluations against a quality target and request budget. It uses the cases' existing pass/fail scores, provider token usage, and measured request latency. Keep the cases and scoring checks the same across runs so the scores are comparable.

## 1. Save real evaluations

Install the project with `uv sync`, then run the bundled cases against a real provider. For Ollama, start the service and fetch the example model first:

```sh
ollama pull llama3.2
uv run prompt-arena run --config examples/ollama.yaml
```

For an OpenAI-compatible provider, export credentials and run its config:

```sh
export OPENAI_API_KEY=...
uv run prompt-arena run --config examples/openai-compatible.yaml
```

Run once for each model configuration you want to compare, keeping the same cases and checks. For Ollama, set `PROMPT_ARENA_MODEL` to select another installed model; for the OpenAI-compatible config, set `OPENAI_MODEL` (and `OPENAI_BASE_URL` if needed). Saved evaluations go to `.prompt-arena/results` by default. Provider calls are real and may incur charges. Older saved evaluations without token usage remain usable for quality and latency, but their cost is shown as unknown.

## 2. Choose a configuration

Open the browser workbench against the same results directory. If you ran more than one model from a single shell, set the corresponding model variable when opening it so the selected configuration in the header remains accurate; the picker itself reads the saved model identity from each run.

```sh
uv run prompt-arena serve --config examples/ollama.yaml
```

In **Budget Picker**, choose the saved evaluations, set the minimum score and request budget, and optionally filter by case tags. Enter the input and output prices using the units shown beside the fields. Review the qualifying configurations, estimated cost per 1,000 representative requests, and measured latency; inspect the supporting cases before selecting and exporting a configuration. A missing token count or price is unknown, not zero.

You can also generate the standalone report from the saved JSON files. Replace the sample prices with the provider's current input and output rates (dollars per million tokens); the command leaves costs unknown when either price or any measured case usage is missing:

```sh
mkdir -p artifacts/budget-picker-runs
cp .prompt-arena/results/*.json artifacts/budget-picker-runs/
uv run python -m prompt_eval_arena.budget_picker \
  --runs artifacts/budget-picker-runs --min-score 0.8 --output /tmp/model-choice.html
```

Add `--input-price-per-million PRICE --output-price-per-million PRICE` to calculate costs. Add `--request-budget USD` to require that per-1,000-request estimate to fit the entered budget.

Open `/tmp/model-choice.html` in a browser to review the recommendation and its supporting case results.
