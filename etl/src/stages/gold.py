"""Gold stage (placeholder): silver tables -> analytics / business tables.

Planned: price evolution per card and per set, most valuable cards,
biggest price movers between runs, USD vs EUR comparison.
"""

import logging

from common.config import Settings

log = logging.getLogger("gold")


def run(settings: Settings, run_date: str, force: bool = False) -> dict:
    log.warning("Gold stage not implemented yet, skipping")
    return {"stage": "gold", "run_date": run_date, "status": "not_implemented"}
