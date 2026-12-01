"""Silver stage (placeholder): bronze raw JSON -> clean, typed, normalised tables.

Planned: read <BRONZE_DIR>/<run_date>/pokemon/*.json, de-duplicate cards by id,
unpack nested fields (types, attacks, weaknesses) and turn the `pricing` block
into one row per card / market / variant / date.
"""

import logging

from common.config import Settings

log = logging.getLogger("silver")


def run(settings: Settings, run_date: str, force: bool = False) -> dict:
    log.warning("Silver stage not implemented yet, skipping")
    return {"stage": "silver", "run_date": run_date, "status": "not_implemented"}
