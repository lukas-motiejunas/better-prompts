"""Command line: `uv run better-prompts serve [--port 8770] [--db PATH] [--fake]`.

AXIOM: the server binds to 127.0.0.1 only. There is deliberately no --host option: the
database holds private prompts and every pass spends the owner's Claude usage.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from .app import create_app
from .engine import ClaudeCliEngine, FakeEngine
from .store import Store

HOST = "127.0.0.1"
DEFAULT_PORT = 8770
# ASSUMED: the database lives under ./data (gitignored) of the directory you start from.
DEFAULT_DB = Path("data") / "better-prompts.sqlite3"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="better-prompts", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help=f"run the app on http://{HOST}:{DEFAULT_PORT}/")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"SQLite file (default: {DEFAULT_DB})")
    serve.add_argument("--fake", action="store_true",
                       help="use the deterministic FakeEngine (no CLI calls, no cost): demos and screenshots")
    serve.add_argument("--max-budget-usd", type=float, default=None,
                       help="pass --max-budget-usd to every CLI call (a per-call cap)")
    serve.add_argument("--timeout", type=float, default=600, help="seconds before a CLI call is killed")
    args = parser.parse_args(argv)

    store = Store(args.db)
    engine = FakeEngine() if args.fake else ClaudeCliEngine(timeout_s=args.timeout,
                                                            max_budget_usd=args.max_budget_usd)
    app = create_app(store=store, engine=engine)
    print(f"Better Prompts on http://{HOST}:{args.port}/  (db: {args.db}, engine: {type(engine).__name__})")
    uvicorn.run(app, host=HOST, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
