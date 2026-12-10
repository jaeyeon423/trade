"""Standalone CLI entrypoint for the 30-day Kiwoom Mock Investment automation loop."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.config import Settings  # noqa: E402
from app.experiment.cli_summary import build_terminal_summary  # noqa: E402
from app.experiment.manager import MockExperimentManager  # noqa: E402


async def _dispatch(args: argparse.Namespace) -> dict[str, Any]:
    settings = Settings()
    manager = MockExperimentManager(settings=settings)
    if args.command == "premarket":
        return await manager.run_premarket_briefing()
    if args.command == "trade":
        return await manager.run_trade_session(
            dry_run=args.dry_run,
            force_hours=args.force_hours,
        )
    if args.command == "review":
        return await manager.run_review_and_improve()
    if args.command == "publish":
        return await manager.publish_latest_snapshot()
    if args.command == "intel":
        return await manager.get_market_intel_snapshot()
    return manager.get_status()


async def _run_summary(args: argparse.Namespace) -> int:
    settings = Settings()
    manager = MockExperimentManager(settings=settings)
    use_color = (not args.no_color) and (not os.environ.get("NO_COLOR")) and sys.stdout.isatty()
    watch_sec = max(5, args.watch) if args.watch is not None else None

    if watch_sec is None:
        output = await build_terminal_summary(
            manager,
            live=args.live,
            show_all_logs=args.all,
            limit=max(1, args.limit),
            color=use_color,
        )
        print(output)
        return 0

    try:
        while True:
            output = await build_terminal_summary(
                manager,
                live=args.live,
                show_all_logs=args.all,
                limit=max(1, args.limit),
                color=use_color,
            )
            if use_color:
                sys.stdout.write("\x1b[2J\x1b[H")
            else:
                sys.stdout.write("\n")
            print(output)
            print(f"다음 갱신: {watch_sec}초 후 (종료: Ctrl+C)")
            sys.stdout.flush()
            await asyncio.sleep(watch_sec)
    except KeyboardInterrupt:
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="30-day Kiwoom Mock Investment trading, review, and tuning CLI."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser(
        "premarket",
        help="Generate pre-market investment strategy MD (1st daily update) & publish to Blob",
    )
    trade_p = sub.add_parser("trade", help="Run intraday trading session (mock only)")
    trade_p.add_argument("--dry-run", action="store_true", help="Simulate without placing orders")
    trade_p.add_argument(
        "--force-hours",
        action="store_true",
        help="Run even outside KRX 09:00-15:25 regular hours",
    )

    sub.add_parser("review", help="Run EOD review, Walk-Forward check, and guarded tuning")
    sub.add_parser("publish", help="Publish latest report snapshot to Private Vercel Blob")
    sub.add_parser("intel", help="Inspect live global macro, foreign news, and Kiwoom flows")
    sub.add_parser("status", help="Inspect current 30-day experiment status")

    sum_p = sub.add_parser(
        "summary",
        help="Show clean terminal summary of holdings, PnL, and buy/sell orders",
    )
    sum_p.add_argument(
        "-l",
        "--live",
        action="store_true",
        help="Fetch live market quotes via broker for real-time PnL",
    )
    sum_p.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Include HOLD and SKIP logs in recent history",
    )
    sum_p.add_argument(
        "-n",
        "--limit",
        type=int,
        default=10,
        help="Maximum recent log entries to show (default: 10)",
    )
    sum_p.add_argument(
        "-w",
        "--watch",
        nargs="?",
        const=30,
        type=int,
        default=None,
        help="Auto-refresh every N seconds (default 30 when flag passed)",
    )
    sum_p.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI terminal colors",
    )

    args = parser.parse_args()
    if args.command == "summary":
        return asyncio.run(_run_summary(args))
    result = asyncio.run(_dispatch(args))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
