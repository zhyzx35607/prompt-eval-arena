"""Command line entry point."""

import argparse
from pathlib import Path

from .server import serve


def main() -> None:
    parser = argparse.ArgumentParser(prog="prompt-arena", description="Compare prompt variants against your own cases")
    commands = parser.add_subparsers(dest="command", required=True)
    serve_parser = commands.add_parser("serve", help="start the browser workbench")
    serve_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
    args = parser.parse_args()
    if args.command == "serve":
        if not args.config.is_file():
            parser.error(f"Config file not found: {args.config}")
        try:
            serve(args.config)
        except (OSError, ValueError) as error:
            parser.error(str(error))


if __name__ == "__main__":
    main()
