"""Price model prototype: what should a card cost, and which cards cost more or less than that?

Predicts each card's Cardmarket price (EUR) from what the card is: rarity, set era,
Pokémon, stats, attacks and print variants. Comparing the prediction with the real
price says whether a card is over- or under-priced *for what it is*.

Target: each card's MEDIAN price_eur over the snapshots of the last PRICE_WINDOW_DAYS days.
The API only gives today's price and it moves about 5% in a few days, so one day's price
is noisy. One row per card: several days are summarised, never stacked as separate rows
(the same card on two days in train and test would make the scores look too good).

Data:
  - gold.price_evolution:  price_eur per card and day (the target); is_outlier and price_usd on the
                           latest day (an outlier stays out of training unless the USD price confirms it)
  - gold.cards:            rarity, set, types, stage, HP, Pokémon
  - bronze.raw_cards:      attacks, abilities, retreat, variants, card number (joined by card_id,
                           as the team agreed: silver/gold leave these fields in bronze)
  - bronze.raw_pokemon:    legendary / mythical flags from PokéAPI

Every card gets an out-of-fold prediction (5-fold cross-validation): the model that
predicts a card never saw that card's price. Results go to ml.model_runs and
ml.predictions (schema in database/ml.sql) for the dashboard.

Run:  docker compose run --rm model          (runs the ETL first, then this)
      or from model/: uv run src/price.py   (after the ETL, Postgres on localhost)
"""

import os
import re
from datetime import datetime, timezone
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # write image files, no window
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.inspection import permutation_importance
from sklearn.metrics import r2_score
from sklearn.model_selection import KFold

import db

# v2: target is the median price over PRICE_WINDOW_DAYS
# v3: outliers confirmed by the USD price stay in training; years for '30th' and McDonald's sets
MODEL_VERSION = "price-v3"
PRICE_WINDOW_DAYS = 7
SEED = 42
N_FOLDS = 5
# actual / predicted beyond these is labelled over- / under-priced
OVER, UNDER = 2.0, 0.5
# A gold outlier (price far from its 7-day average) is a real price, not an odd sale, when
# TCGPlayer agrees: USD per EUR in this range (it is about 1.2-1.3 for cards over 1 EUR).
USD_CONFIRMS = (0.5, 2.5)

# Defaults fit the repository layout; the Docker image sets both (see model/Dockerfile).
ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = Path(os.getenv("MODEL_OUTPUT_DIR", ROOT / "model" / "output"))
ML_SCHEMA = Path(os.getenv("DATABASE_DIR", ROOT / "database")) / "ml.sql"

# Rough first year of each TCG series (set id prefix), to give the model a sense of age.
# Promo series ('xyp', 'smp'…) share the year of their series.
SERIES_YEAR = {
    "base": 1999, "pop": 2004, "ex": 2003, "dp": 2007, "pl": 2009, "hgss": 2010, "col": 2011,
    "bw": 2011, "dv": 2012, "xy": 2014, "g": 2016, "sm": 2017, "det": 2017, "cel": 2021,
    "swsh": 2020, "sv": 2023, "me": 2025, "ru": 2001, "tk": 2010, "dpp": 2007,
}

CATEGORICAL = ["rarity", "series", "first_type", "stage", "pokemon"]
NUMERIC = [
    "era_year", "is_promo", "hp", "retreat", "n_attacks", "max_damage", "total_attack_cost",
    "n_abilities", "n_pokemon", "is_legendary", "is_mythical", "secret_number",
    "set_size", "first_edition", "holo", "reverse", "normal",
]

# One row per card: the median EUR price over the last PRICE_WINDOW_DAYS days of snapshots.
CARDS_QUERY = """
    WITH latest AS (
        SELECT max(price_date) AS day FROM gold.price_evolution WHERE price_eur IS NOT NULL
    ),
    window_prices AS (
        SELECT pe.card_id,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY pe.price_eur) AS target_eur,
               count(*) AS price_days
        FROM gold.price_evolution AS pe, latest
        WHERE pe.price_eur IS NOT NULL
          AND pe.price_date > latest.day - %(window)s
        GROUP BY pe.card_id
    )
    SELECT c.card_id, c.name, c.set_id, c.set_name, c.rarity, c.types, c.stage, c.hp,
           c.dex_ids, c.price_date, c.price_eur AS latest_eur,
           w.target_eur, w.price_days,
           COALESCE(pe.is_outlier, false) AS is_outlier,
           pe.price_usd AS latest_usd
    FROM gold.cards AS c
    JOIN window_prices AS w USING (card_id)
    LEFT JOIN gold.price_evolution AS pe USING (card_id, price_date)
    ORDER BY c.card_id  -- fixed order: the cross-validation folds depend on it
"""

# Game data from the latest bronze day, one row per card.
BRONZE_QUERY = """
    SELECT DISTINCT ON (card_id) card_id, payload
    FROM bronze.raw_cards
    WHERE run_date = (SELECT max(run_date) FROM bronze.raw_cards)
    ORDER BY card_id, dex_id
"""

SPECIES_QUERY = """
    SELECT dex_id,
           COALESCE((payload->>'is_legendary')::boolean, false),
           COALESCE((payload->>'is_mythical')::boolean, false)
    FROM bronze.raw_pokemon
"""


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
def load() -> tuple[pd.DataFrame, dict, dict]:
    with db.connect() as conn:
        cur = conn.execute(CARDS_QUERY, {"window": PRICE_WINDOW_DAYS})
        cards = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
        payloads = dict(conn.execute(BRONZE_QUERY).fetchall())
        species = {dex: (leg, myth) for dex, leg, myth in conn.execute(SPECIES_QUERY).fetchall()}
    return cards, payloads, species


def parse_damage(value) -> int:
    """Damage is a number or a string like '30+', '20×'. Keep the number."""
    if isinstance(value, (int, float)):
        return int(value)
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return int(digits) if digits else 0


def set_series(set_id: str) -> tuple[str, float]:
    """A set's series and its rough first year, from the set id.

    'swsh12pt5' -> ('swsh', 2020), 'xyp' -> ('xy', 2014), 'tk-dp-l' -> ('tk', 2010).
    Ids starting with a number: '2021swsh' (McDonald's collections are named by year)
    -> ('mcdonalds', 2021); '30th' and '30th-c' (30th anniversary, 1996 + 30) -> ('30th', 2026).
    """
    set_id = set_id or ""
    if set_id.startswith("30th"):
        return "30th", 2026
    year = re.match(r"(\d{4})[a-z]", set_id)
    if year:
        return "mcdonalds", int(year.group(1))
    prefix = re.match(r"[a-z]+", set_id)
    series = prefix.group(0) if prefix else "other"
    if series not in SERIES_YEAR and series.endswith("p") and series[:-1] in SERIES_YEAR:
        series = series[:-1]
    return series, SERIES_YEAR.get(series, np.nan)


def usd_confirms(usd, eur) -> bool:
    """True if the TCGPlayer USD price backs up the EUR price (see USD_CONFIRMS)."""
    if usd is None or eur is None or float(eur) <= 0:
        return False
    low, high = USD_CONFIRMS
    return low <= float(usd) / float(eur) <= high


def build_table(cards: pd.DataFrame, payloads: dict, species: dict) -> pd.DataFrame:
    rows = []
    for card in cards.itertuples(index=False):
        p = payloads.get(card.card_id, {})
        attacks = p.get("attacks") or []
        variants = p.get("variants") or {}
        count = (p.get("set") or {}).get("cardCount") or {}
        local_id, official = p.get("localId"), count.get("official")
        dex_ids = list(card.dex_ids or [])
        series, era_year = set_series(card.set_id)
        rows.append({
            "card_id": card.card_id,
            "name": card.name,
            "set_name": card.set_name,
            "price_date": card.price_date,
            "price_eur": float(card.target_eur),     # the target: median over the window
            "latest_eur": float(card.latest_eur),
            "price_days": int(card.price_days),
            "is_outlier": bool(card.is_outlier),
            "usd_confirms": usd_confirms(card.latest_usd, card.latest_eur),
            # categorical
            "rarity": card.rarity or "None",
            "series": series,
            "first_type": (card.types or ["None"])[0],
            "stage": card.stage or "None",
            "pokemon": str(dex_ids[0]) if dex_ids else "None",
            # numeric
            "era_year": era_year,
            "is_promo": int(bool(re.match(r"^[a-z]+p$", card.set_id or "")) or card.rarity == "Promo"),
            "hp": card.hp if card.hp is not None else np.nan,
            "retreat": p.get("retreat", np.nan),
            "n_attacks": len(attacks),
            "max_damage": max((parse_damage(a.get("damage")) for a in attacks), default=0),
            "total_attack_cost": sum(len(a.get("cost") or []) for a in attacks),
            "n_abilities": len(p.get("abilities") or []),
            "n_pokemon": len(dex_ids),
            "is_legendary": int(any(species.get(d, (False, False))[0] for d in dex_ids)),
            "is_mythical": int(any(species.get(d, (False, False))[1] for d in dex_ids)),
            # numbered above the set's official count = secret rare / special print
            "secret_number": int(bool(local_id and str(local_id).isdigit() and official
                                      and int(local_id) > int(official))),
            "set_size": count.get("total", np.nan),
            "first_edition": int(bool(variants.get("firstEdition"))),
            "holo": int(bool(variants.get("holo"))),
            "reverse": int(bool(variants.get("reverse"))),
            "normal": int(bool(variants.get("normal"))),
        })
    df = pd.DataFrame(rows)
    # Odd sales stay out of training (they still get a prediction); confirmed jumps stay in.
    df["used_in_training"] = ~df["is_outlier"] | df["usd_confirms"]
    if df["card_id"].duplicated().any():  # one row per card, or the cross-validation leaks
        raise RuntimeError("build_table: a card appears more than once")
    for col in CATEGORICAL:
        df[col] = df[col].astype("category")
    return df


# --------------------------------------------------------------------------- #
# Model
# --------------------------------------------------------------------------- #
def new_model() -> HistGradientBoostingRegressor:
    return HistGradientBoostingRegressor(
        categorical_features="from_dtype",  # the CATEGORICAL columns
        max_iter=400, learning_rate=0.05, min_samples_leaf=10,
        l2_regularization=1.0, random_state=SEED,
    )


def out_of_fold(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, object]:
    """Predict log(price) for every card with a model that never saw it.

    Cards with used_in_training = False (odd sales) are left out of training but still
    get a prediction.
    Returns the model predictions, a rarity-median baseline, and the feature importance
    averaged over the folds (drop in R² on the held-out cards when a feature is shuffled).
    """
    features = CATEGORICAL + NUMERIC
    y = np.log(df["price_eur"].to_numpy())
    pred, base = np.zeros(len(df)), np.zeros(len(df))
    importances = []

    for train_idx, test_idx in KFold(N_FOLDS, shuffle=True, random_state=SEED).split(df):
        train = df.iloc[train_idx]
        keep = train["used_in_training"].to_numpy()
        model = new_model().fit(train.loc[keep, features], y[train_idx][keep])
        pred[test_idx] = model.predict(df.iloc[test_idx][features])

        # baseline: the median log-price of the card's rarity in the training folds
        medians = pd.Series(y[train_idx][keep]).groupby(train["rarity"].to_numpy()[keep]).median()
        overall = np.median(y[train_idx][keep])
        base[test_idx] = df.iloc[test_idx]["rarity"].astype(str).map(medians).fillna(overall).to_numpy()

        held_out = permutation_importance(model, df.iloc[test_idx][features], y[test_idx],
                                          scoring="r2", n_repeats=5, random_state=SEED)
        importances.append(held_out.importances_mean)
    importance = pd.Series(np.mean(importances, axis=0), index=features).sort_values(ascending=False)
    return pred, base, importance


def metrics(df: pd.DataFrame, log_pred: np.ndarray) -> dict:
    actual = df["price_eur"].to_numpy()
    predicted = np.exp(log_pred)
    ratio = actual / predicted
    return {
        "r2_log": r2_score(np.log(actual), log_pred),
        "median_abs_eur": float(np.median(np.abs(actual - predicted))),
        "within_2x": float(np.mean((ratio <= 2) & (ratio >= 0.5))),
    }


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def save(df: pd.DataFrame, m: dict, base_m: dict) -> None:
    """Write the run and its predictions in one transaction; a rerun replaces them."""
    with db.connect() as conn:
        conn.execute(ML_SCHEMA.read_text(encoding="utf-8"))
        with conn.transaction():
            conn.execute("DELETE FROM ml.model_runs WHERE model_version = %s", (MODEL_VERSION,))
            conn.execute(
                """INSERT INTO ml.model_runs (model_version, trained_at, price_date, price_window_days,
                       price_days_max, cards_used, cards_trained, r2_log, median_abs_eur, within_2x,
                       baseline_r2_log)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (MODEL_VERSION, datetime.now(timezone.utc), df["price_date"].max(), PRICE_WINDOW_DAYS,
                 int(df["price_days"].max()), len(df),
                 int(df["used_in_training"].sum()), round(m["r2_log"], 4), round(m["median_abs_eur"], 2),
                 round(m["within_2x"], 4), round(base_m["r2_log"], 4)),
            )
            with conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO ml.predictions (card_id, model_version, price_date, actual_eur,
                           latest_eur, price_days, predicted_eur, ratio, valuation, is_outlier,
                           used_in_training)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    [(r.card_id, MODEL_VERSION, r.price_date, round(r.price_eur, 2),
                      round(r.latest_eur, 2), r.price_days,
                      round(r.predicted_eur, 2), round(r.ratio, 3), r.valuation, r.is_outlier,
                      r.used_in_training)
                     for r in df.itertuples(index=False)],
                )


def valuation(ratio) -> np.ndarray:
    """actual / predicted -> 'overpriced' (> OVER), 'underpriced' (< UNDER) or 'fair'."""
    ratio = np.asarray(ratio, dtype=float)
    return np.select([ratio > OVER, ratio < UNDER], ["overpriced", "underpriced"], "fair")


def plot(df: pd.DataFrame) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    colors = df["valuation"].map({"overpriced": "#d62728", "fair": "#7f7f7f", "underpriced": "#1f77b4"})
    fig, ax = plt.subplots(figsize=(7, 7))
    ax.scatter(df["predicted_eur"], df["price_eur"], s=8, alpha=0.5, c=colors)
    lo, hi = 0.01, df[["price_eur", "predicted_eur"]].max().max() * 1.2
    ax.plot([lo, hi], [lo, hi], color="black", lw=1)
    ax.plot([lo, hi], [lo * OVER, hi * OVER], color="black", lw=0.5, ls="--")
    ax.plot([lo, hi], [lo * UNDER, hi * UNDER], color="black", lw=0.5, ls="--")
    ax.set(xscale="log", yscale="log", xlim=(lo, hi), ylim=(lo, hi),
           xlabel="Predicted price (EUR)", ylabel="Actual price (EUR)",
           title="Price model: actual vs predicted (dashed: 2x either way)")
    fig.tight_layout()
    path = OUTPUT_DIR / "price_actual_vs_predicted.png"
    fig.savefig(path, dpi=120)
    plt.close(fig)
    return path


def show(df: pd.DataFrame, title: str) -> None:
    print(title)
    cols = ["name", "set_name", "rarity", "price_eur", "predicted_eur", "ratio"]
    print(df[cols].to_string(index=False, float_format=lambda v: f"{v:,.2f}"), "\n")


def main() -> None:
    cards, payloads, species = load()
    if cards.empty:
        raise SystemExit("gold has no prices: run the full ETL first (docker compose run --rm etl)")
    df = build_table(cards, payloads, species)
    days = df["price_days"].value_counts().sort_index()
    print(f"{len(df)} priced cards, latest price date {df['price_date'].max()}. Target: median price "
          f"over the last {PRICE_WINDOW_DAYS} days (" +
          ", ".join(f"{n} cards with {d} day{'s' if d > 1 else ''}" for d, n in days.items()) + ")")
    print(f"{int(df['is_outlier'].sum())} price outliers: {int((~df['used_in_training']).sum())} left out "
          f"of training, {int((df['is_outlier'] & df['usd_confirms']).sum())} kept (USD price confirms them)\n")

    log_pred, log_base, importance = out_of_fold(df)
    m, base_m = metrics(df, log_pred), metrics(df, log_base)
    print(f"{'':<28}{'R² log-price':>14}{'median error':>15}{'within 2x':>12}")
    for label, x in [("baseline (rarity median)", base_m), ("price model", m)]:
        print(f"{label:<28}{x['r2_log']:>14.2f}{'€' + format(x['median_abs_eur'], '.2f'):>15}"
              f"{x['within_2x']:>12.0%}")

    print(f"\nWhat drives the prediction (drop in R² when a feature is shuffled, mean of {N_FOLDS} folds):")
    print(importance.head(10).round(3).to_string(), "\n")

    df["predicted_eur"] = np.exp(log_pred)
    df["ratio"] = df["price_eur"] / df["predicted_eur"]
    df["valuation"] = valuation(df["ratio"])
    print(df["valuation"].value_counts().to_string(), "\n")

    # Rankings: only cards worth at least €1 and not treated as odd sales
    ranked = df[(df["price_eur"] >= 1) & df["used_in_training"]]
    show(ranked.nlargest(10, "ratio"), "Most overpriced for what they are:")
    show(ranked.nsmallest(10, "ratio"), "Most underpriced for what they are:")

    save(df, m, base_m)
    print(f"Wrote {len(df)} rows to ml.predictions ({MODEL_VERSION}) and a run to ml.model_runs")
    print(f"Chart: {plot(df)}")


if __name__ == "__main__":
    main()
