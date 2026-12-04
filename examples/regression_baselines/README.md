# Regression comparison example

These saved-run fixtures contain no credentials or live provider data. The candidate regresses on `invoice-number`, improves on `total-due`, and leaves `currency` unchanged. Run the CLI comparison from the repository root:

```sh
python -m prompt_eval_arena baseline compare base.json candidate.json --export release-summary.md
```

The files use the same saved evaluation shape written by Prompt Arena, including evaluated checks and case snapshots.
