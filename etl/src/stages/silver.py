"""Silver stage: bronze raw JSON -> clean, typed tables joined by ids.

All the transformation is SQL that runs inside Postgres (database/silver_transform.sql);
this module only applies the schema, passes the run date and reports what changed.

Tables (database/silver.sql): pokemon, sets, cards, card_pokemon, card_prices.
Fixed data (cards, sets, Pokémon) is stored once; prices get one row per card,
market, variant and day. Bronze dates silver has not processed yet are picked
up automatically; force=True reprocesses every date. Everything runs in one
transaction, so a failure leaves silver untouched.
"""

import logging

from common import db
from common.config import Settings

log = logging.getLogger("silver")

SUMMARY = """
    SELECT
        (SELECT count(*) FROM silver.pokemon),
        (SELECT count(*) FROM silver.pokemon WHERE name IS NULL),
        (SELECT count(*) FROM silver.sets),
        (SELECT count(*) FROM silver.cards),
        (SELECT count(*) FROM silver.cards WHERE has_price),
        (SELECT count(*) FROM silver.card_pokemon),
        (SELECT count(*) FROM silver.card_prices WHERE price_date IN (SELECT run_date FROM _dates))
"""
SUMMARY_KEYS = ("pokemon", "pokemon_unnamed", "sets", "cards", "cards_with_price", "card_pokemon", "price_rows")


def run(settings: Settings, run_date: str, force: bool = False) -> dict:
    transform = (settings.database_dir / "silver_transform.sql").read_text(encoding="utf-8")

    with db.connect(settings) as conn:
        db.apply_schema(conn, settings, "silver.sql")
        with conn.transaction():
            conn.execute(
                "SELECT set_config('etl.run_date', %s, true), set_config('etl.force', %s, true)",
                (run_date, "true" if force else "false"),
            )
            conn.execute(transform)  # multi-statement script, no bind parameters
            dates = [d.isoformat() for (d,) in conn.execute("SELECT run_date FROM _dates ORDER BY 1")]
            counts = dict(zip(SUMMARY_KEYS, conn.execute(SUMMARY).fetchone()))

    log.info("Processed bronze dates: %s", ", ".join(dates) or "none")
    log.info(
        "silver.pokemon %d (%d without name), silver.sets %d, silver.cards %d (%d with price), "
        "silver.card_pokemon %d, silver.card_prices %d rows for the processed dates",
        counts["pokemon"], counts["pokemon_unnamed"], counts["sets"], counts["cards"],
        counts["cards_with_price"], counts["card_pokemon"], counts["price_rows"],
    )
    return {"stage": "silver", "run_date": run_date, "dates_processed": dates, **counts}
