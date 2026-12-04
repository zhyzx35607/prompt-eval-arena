# Failure workbench example

`saved-results/11111111-2222-4333-8444-555555555555.json` is a small saved run with two failed answers. The original cases are in `cases.jsonl`.

Run the end-to-end smoke from the repository root with:

```sh
python3 scripts/smoke-failure-workbench.py
```

The smoke starts the browser API and a local OpenAI-compatible provider, creates a focused repair dataset from the saved run, downloads and reloads its JSONL, and evaluates it through `EvaluationRunner`.
