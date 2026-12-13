"""ETL orchestrator: runs the bronze -> silver -> gold stages in order.

Usage:
    python etl.py                          # bronze + silver + gold (default)
    python etl.py --stages bronze,silver,gold
    python etl.py --force                  # re-extract today's data from scratch
"""

import argparse
import logging
import sys
import time
from datetime import datetime, timezone

from common.config import Settings
from stages import bronze, gold, silver

STAGES = {"bronze": bronze.run, "silver": silver.run, "gold": gold.run}

log = logging.getLogger("etl")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TCGdex Pokémon card ETL")
    parser.add_argument(
        "--stages",
        default="bronze,silver,gold",
        help="comma-separated stages to run, in order (default: bronze,silver,gold)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="redo work already done today instead of resuming",
    )
    args = parser.parse_args()
    args.stages = [s.strip() for s in args.stages.split(",") if s.strip()]
    unknown = [s for s in args.stages if s not in STAGES]
    if unknown:
        parser.error(f"unknown stage(s): {', '.join(unknown)}; choose from {', '.join(STAGES)}")
    return args


def main() -> int:
    args = parse_args()
    settings = Settings.from_env()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-6s %(message)s",
    )
    run_date = datetime.now(timezone.utc).date().isoformat()
    log.info("ETL run %s, stages: %s", run_date, " -> ".join(args.stages))

    exit_code = 0
    for name in args.stages:
        t0 = time.monotonic()
        log.info("=== %s: start", name)
        try:
            result = STAGES[name](settings, run_date, force=args.force)
        except Exception:
            log.exception("=== %s: crashed, stopping the pipeline", name)
            return 1
        log.info("=== %s: done in %.1fs", name, time.monotonic() - t0)

        if name == "bronze":
            log.info(
                "bronze summary: %d Pokémon written, %d skipped, %d failed, "
                "%d cards, %d HTTP requests, %d rows loaded",
                result["pokemon_written"], result["pokemon_skipped"], result["pokemon_failed"],
                result["cards_fetched"], result["http_requests"],
                result["rows_loaded"],
            )
            if result["pokemon_failed"]:
                log.error("bronze: %d Pokémon failed, rerun today to retry them", result["pokemon_failed"])
                exit_code = 1
            if result.get("species_failed"):
                log.warning("bronze: PokéAPI failed for dex %s, retried on the next run", result["species_failed"])

        if name == "silver":
            log.info(
                "silver summary: dates %s, %d cards (%d with price), %d price rows, "
                "%d Pokémon (%d without name), %d sets, %d cards rejected, %d bad values set to NULL",
                ", ".join(result["dates_processed"]) or "none", result["cards"], result["cards_with_price"],
                result["price_rows"], result["pokemon"], result["pokemon_unnamed"], result["sets"],
                result["cards_rejected"], result["values_nulled"],
            )

        if name == "gold":
            log.info(
                "gold summary: %d cards, %d card prices by day, %d Pokémon values by day",
                result["cards"], result["price_evolution"], result["pokemon_value"],
            )

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
