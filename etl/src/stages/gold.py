"""Gold stage: silver tables -> three general-purpose materialized views for the dashboard and the model.

The views are defined in database/gold.sql: gold.cards, gold.price_evolution and
gold.pokemon_value. Running that file rebuilds them from silver in one transaction, which is
their daily refresh; readers keep the previous version until it commits. This stage then
checks that each one has a single row per key (unique indexes in gold.sql enforce it too).
"""

import logging

from common import db
from common.config import Settings

log = logging.getLogger("gold")

VIEW_KEYS = {
    "cards": "card_id",
    "price_evolution": "card_id, price_date",
    "pokemon_value": "dex_id, price_date",
}


def check_unique(conn, view: str, key: str) -> int:
    """Return the view's row count; fail if two rows share the same key."""
    total, distinct = conn.execute(
        f"SELECT count(*), count(DISTINCT ({key})) FROM {view}"
    ).fetchone()
    if total != distinct:
        raise RuntimeError(f"{view}: {total} rows but only {distinct} distinct ({key})")
    return total


def run(settings: Settings, run_date: str, force: bool = False) -> dict:
    with db.connect(settings) as conn:
        db.apply_schema(conn, settings, "gold.sql")
        counts = {view: check_unique(conn, f"gold.{view}", key) for view, key in VIEW_KEYS.items()}
    return {"stage": "gold", "run_date": run_date, **counts}
