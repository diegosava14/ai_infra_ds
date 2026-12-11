"""v1 model: predict a Pokémon card's energy type from its game stats.

Reads the latest snapshot in bronze.raw_cards (Diego's ETL), turns each card's
JSON payload into a flat feature table, trains a random forest and reports how
well it does on Pokémon species it has never seen.

It is trained three times with fewer and fewer "giveaway" features, because
some fields almost spell out the type:
  - attack costs: a Fire card's attacks mostly cost Fire energy;
  - weakness / resistance: Grass cards are almost always weak to Fire.

Run from model/:  uv run src/train.py   (Postgres must be up: docker compose up -d db)
"""

import os
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # write image files, no window
import matplotlib.pyplot as plt
import pandas as pd
import psycopg
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import ConfusionMatrixDisplay, accuracy_score, f1_score
from sklearn.model_selection import GroupShuffleSplit

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"
SEED = 42

ENERGY_TYPES = [
    "Grass", "Fire", "Water", "Lightning", "Psychic", "Fighting",
    "Darkness", "Metal", "Fairy", "Dragon", "Colorless",
]
POCKET_SET_ID = re.compile(r"^(A\d|B\d|P-[AB]$)")
STAGES = ["Basic", "Stage1", "Stage2", "LEVEL-UP", "VSTAR", "VMAX", "MEGA", "BREAK"]

# Latest snapshot only, one row per card (bronze has one row per card per
# Pokémon queried, so cards featuring two Pokémon appear twice).
QUERY = """
    SELECT DISTINCT ON (card_id) card_id, payload
    FROM bronze.raw_cards
    WHERE run_date = (SELECT max(run_date) FROM bronze.raw_cards)
    ORDER BY card_id, dex_id
"""


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
def load_cards() -> list[dict]:
    conn = psycopg.connect(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        user=os.getenv("POSTGRES_USER", "tcg"),
        password=os.getenv("POSTGRES_PASSWORD", "tcg"),
        dbname=os.getenv("POSTGRES_DB", "tcg"),
        connect_timeout=10,
    )
    with conn:
        rows = conn.execute(QUERY).fetchall()
    return [payload for _, payload in rows]


def card_features(card: dict) -> dict:
    """Flatten one card's JSON payload into numeric features."""
    attacks = card.get("attacks") or []
    damages = [parse_damage(a.get("damage")) for a in attacks]
    costs = [energy for a in attacks for energy in (a.get("cost") or [])]
    weak = {w.get("type") for w in card.get("weaknesses") or []}
    resist = {r.get("type") for r in card.get("resistances") or []}
    stage = card.get("stage") or ""

    row = {
        # plain stats
        "hp": card.get("hp") or 0,
        "retreat": card.get("retreat") or 0,
        "n_attacks": len(attacks),
        "n_abilities": len(card.get("abilities") or []),
        "max_damage": max(damages, default=0),
        "total_damage": sum(damages),
        "total_attack_cost": len(costs),
        "evolves": int(bool(card.get("evolveFrom"))),
        **{f"stage_{s}": int(stage == s) for s in STAGES},
        # giveaway group 1: energy in attack costs
        **{f"cost_{t}": costs.count(t) for t in ENERGY_TYPES},
        # giveaway group 2: weakness / resistance
        **{f"weak_{t}": int(t in weak) for t in ENERGY_TYPES},
        **{f"resist_{t}": int(t in resist) for t in ENERGY_TYPES},
    }
    return row


def parse_damage(value) -> int:
    """Damage is a number or a string like '30+', '20×', '50-'. Keep the number."""
    if isinstance(value, (int, float)):
        return int(value)
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return int(digits) if digits else 0


def is_tcg_pocket(card: dict) -> bool:
    """TCG Pocket (the digital game) sets have ids like A1, A2a, B1, P-A.

    Bronze keeps them on purpose and leaves the choice to later stages. They follow
    different rules (smaller HP, cheaper attacks), so the model leaves them out.
    """
    return bool(POCKET_SET_ID.match((card.get("set") or {}).get("id", "")))


def build_table(cards: list[dict]) -> pd.DataFrame:
    rows = []
    for card in cards:
        if is_tcg_pocket(card):
            continue
        types = card.get("types") or []
        if len(types) != 1:  # a handful of dual-type cards: skip for a single-label model
            continue
        rows.append({
            "card_id": card["id"],
            "name": card.get("name"),
            "dex_id": (card.get("dexId") or [0])[0],  # species, used to split train/test
            "type": types[0],
            **card_features(card),
        })
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# Model
# --------------------------------------------------------------------------- #
FEATURE_SETS = {
    "all features": lambda c: True,
    "no weakness/resistance": lambda c: not c.startswith(("weak_", "resist_")),
    "stats only": lambda c: not c.startswith(("weak_", "resist_", "cost_")),
}


def evaluate(df: pd.DataFrame) -> None:
    feature_cols = [c for c in df.columns if c not in ("card_id", "name", "dex_id", "type")]

    # Split by species: every card of a given Pokémon is either in train or in
    # test. Otherwise the model sees "Turtwig = Grass" in training and just
    # recognises Turtwig again in the test set.
    split = GroupShuffleSplit(n_splits=1, test_size=0.25, random_state=SEED)
    train_idx, test_idx = next(split.split(df, df["type"], groups=df["dex_id"]))
    train, test = df.iloc[train_idx], df.iloc[test_idx]
    print(f"Train: {len(train)} cards / {train.dex_id.nunique()} species   "
          f"Test: {len(test)} cards / {test.dex_id.nunique()} species\n")

    baseline = DummyClassifier(strategy="most_frequent").fit(train[feature_cols], train["type"])
    pred = baseline.predict(test[feature_cols])
    print(f"{'baseline (most common type)':<26} accuracy {accuracy_score(test.type, pred):.1%}   "
          f"macro-F1 {f1_score(test.type, pred, average='macro', zero_division=0):.2f}")

    OUTPUT_DIR.mkdir(exist_ok=True)
    for name, keep in FEATURE_SETS.items():
        cols = [c for c in feature_cols if keep(c)]
        model = RandomForestClassifier(
            n_estimators=300, class_weight="balanced", random_state=SEED, n_jobs=-1
        ).fit(train[cols], train["type"])
        pred = model.predict(test[cols])
        print(f"{name:<26} accuracy {accuracy_score(test.type, pred):.1%}   "
              f"macro-F1 {f1_score(test.type, pred, average='macro', zero_division=0):.2f}   "
              f"({len(cols)} features)")

        top = pd.Series(model.feature_importances_, index=cols).nlargest(8)
        print("    top features: " + ", ".join(f"{k} {v:.2f}" for k, v in top.items()))

        slug = name.replace(" ", "_").replace("/", "_")
        labels = sorted(df["type"].unique())
        fig, ax = plt.subplots(figsize=(8, 7))
        ConfusionMatrixDisplay.from_predictions(
            test["type"], pred, labels=labels, ax=ax, xticks_rotation=45, colorbar=False
        )
        ax.set_title(f"Type classifier: {name}")
        fig.tight_layout()
        fig.savefig(OUTPUT_DIR / f"confusion_{slug}.png", dpi=120)
        plt.close(fig)

    print(f"\nConfusion matrices written to {OUTPUT_DIR}")


def main() -> None:
    cards = load_cards()
    if not cards:
        raise SystemExit("bronze.raw_cards is empty: run the ETL first (docker compose run --rm etl)")
    df = build_table(cards)
    pocket = sum(is_tcg_pocket(c) for c in cards)
    print(f"{len(cards)} cards in the latest snapshot: {pocket} TCG Pocket cards left out, "
          f"{len(df)} single-type cards used\n")
    print("Cards per type:")
    print(df["type"].value_counts().to_string(), "\n")
    evaluate(df)


if __name__ == "__main__":
    main()
