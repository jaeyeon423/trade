"""Standalone CLI entrypoint for the 30-day Kiwoom Mock Investment automation loop."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.config import Settings  # noqa: E402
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

    args = parser.parse_args()
    result = asyncio.run(_dispatch(args))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
