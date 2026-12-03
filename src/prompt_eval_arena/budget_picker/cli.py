"""Command line interface for the saved-run Budget Picker."""

import argparse
from pathlib import Path

from .core import build_configurations, load_runs
from .report import render_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m prompt_eval_arena.budget_picker",
        description="Compare saved evaluation runs by case pass rate, estimated cost, and measured latency.",
    )
    parser.add_argument("--runs", required=True, type=Path, help="saved evaluation JSON file or directory of JSON files")
    parser.add_argument("--min-score", type=float, default=0.0, help="minimum case pass rate from 0 to 1")
    parser.add_argument("--input-price-per-million", "--input-price", dest="input_price", type=float,
                        help="input token price in dollars per 1,000,000 tokens")
    parser.add_argument("--output-price-per-million", "--output-price", dest="output_price", type=float,
                        help="output token price in dollars per 1,000,000 tokens")
    parser.add_argument("--request-budget", type=float,
                        help="maximum estimated dollars for 1,000 representative requests")
    parser.add_argument("--tag", action="append", help="filter cases by tag; repeat to match multiple tags")
    parser.add_argument("--tag-match", choices=("any", "all"), default="any",
                        help="whether filtered cases must match any or all requested tags")
    parser.add_argument("--output", required=True, type=Path, help="HTML report path to write")
    args = parser.parse_args(argv)
    try:
        configurations = build_configurations(
            load_runs(args.runs), input_price_per_million=args.input_price,
            output_price_per_million=args.output_price, min_score=args.min_score,
            request_budget=args.request_budget, tags=args.tag, tag_match=args.tag_match,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(render_report(configurations), encoding="utf-8")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"Budget Picker report written to {args.output}")
    return 0
