"""Silver stage: bronze raw JSON -> clean, typed tables joined by ids.

All the transformation is SQL that runs inside Postgres (database/silver_transform.sql);
this module only applies the schema, passes the run date and reports what changed.

Tables (database/silver.sql): pokemon, sets, cards, card_pokemon, card_prices, quality_issues.
Fixed data (cards, sets, Pokémon) is stored once; prices get one row per card,
market, variant and day. Bronze dates silver has not processed yet are picked
up automatically; force=True reprocesses every date. Everything runs in one
transaction, so a failure leaves silver untouched.

Quality checks: a card without a required field is rejected, a bad optional value
becomes NULL, and both are recorded in silver.quality_issues. If too many of today's
cards are rejected the API has probably changed, so the stage fails instead of
loading a half-empty day.
"""

import logging

from common import db
from common.config import Settings

log = logging.getLogger("silver")

# Fail when more than this share of today's cards is rejected (and at least this many cards).
MAX_REJECTED_SHARE = 0.10
MIN_REJECTED_TO_FAIL = 10

SUMMARY = """
    SELECT
        (SELECT count(*) FROM silver.pokemon),
        (SELECT count(*) FROM silver.pokemon WHERE name IS NULL),
        (SELECT count(*) FROM silver.sets),
        (SELECT count(*) FROM silver.cards),
        (SELECT count(*) FROM silver.cards WHERE has_price),
        (SELECT count(*) FROM silver.card_pokemon),
        (SELECT count(*) FROM silver.card_prices WHERE price_date IN (SELECT run_date FROM _dates)),
        (SELECT count(*) FROM _rejected),
        (SELECT count(*) FROM silver.quality_issues
         WHERE action = 'value set to NULL' AND run_date IN (SELECT run_date FROM _dates))
"""
SUMMARY_KEYS = ("pokemon", "pokemon_unnamed", "sets", "cards", "cards_with_price", "card_pokemon", "price_rows",
                "cards_rejected", "values_nulled")


def check_rejected(conn, run_date: str) -> None:
    """Stop the stage if today's extract is mostly unusable."""
    row = conn.execute("SELECT rejected, cards FROM _checked WHERE run_date = %s", (run_date,)).fetchone()
    rejected, cards = row or (0, 0)
    if rejected >= MIN_REJECTED_TO_FAIL and rejected > cards * MAX_REJECTED_SHARE:
        fields = [f for (f,) in conn.execute(
            "SELECT DISTINCT field FROM silver.quality_issues "
            "WHERE action = 'card rejected' AND run_date = %s ORDER BY 1", (run_date,))]
        raise RuntimeError(
            f"{run_date}: {rejected} of {cards} cards rejected (bad {', '.join(fields)}); "
            "has the API changed? Silver was left untouched"
        )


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
            check_rejected(conn, run_date)
            dates = [d.isoformat() for (d,) in conn.execute("SELECT run_date FROM _dates ORDER BY 1")]
            counts = dict(zip(SUMMARY_KEYS, conn.execute(SUMMARY).fetchone()))

    log.info("Processed bronze dates: %s", ", ".join(dates) or "none")
    log.info(
        "silver.pokemon %d (%d without name), silver.sets %d, silver.cards %d (%d with price), "
        "silver.card_pokemon %d, silver.card_prices %d rows for the processed dates",
        counts["pokemon"], counts["pokemon_unnamed"], counts["sets"], counts["cards"],
        counts["cards_with_price"], counts["card_pokemon"], counts["price_rows"],
    )
    if counts["cards_rejected"] or counts["values_nulled"]:
        log.warning("Quality checks: %d cards rejected, %d values set to NULL; see silver.quality_issues",
                    counts["cards_rejected"], counts["values_nulled"])
    return {"stage": "silver", "run_date": run_date, "dates_processed": dates, **counts}
