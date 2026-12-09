# Model v1: card type classifier

A first, simple model to show the bronze data being used: given a Pokémon card's
game data, predict its energy type (Grass, Water, Fire, … 11 classes).

## Run it

Postgres needs data in `bronze.raw_cards` (see the root README). From the repository root:

```bash
docker compose up -d db               # start Postgres
docker compose run --rm etl           # only if bronze is empty

cd model
uv run src/train.py
```

`uv run` creates `model/.venv` from `uv.lock` the first time. Confusion matrices are
written to `model/output/` (git-ignored).

## What it does

1. **Data:** reads the latest snapshot from `bronze.raw_cards`, one row per card
   (silver doesn't exist yet, so it reads the raw JSON `payload` directly).
   It leaves out **TCG Pocket** cards (the digital game, set ids like `A2`, `B1`, `P-A`):
   bronze keeps them on purpose, but they follow different rules. The handful of
   dual-type cards are skipped too.
2. **Features** (all from the payload):
   - stats: HP, retreat cost, number of attacks and abilities, max and total damage,
     total attack cost, evolution stage;
   - energy in attack costs: how many Grass, Fire, … energies the attacks need;
   - weakness and resistance types.
3. **Split by species:** every card of the same Pokémon goes to either train or test
   (75 / 25). Otherwise the model would just memorise "Turtwig is Grass".
4. **Model:** a random forest (300 trees, class-balanced), compared against a
   baseline that always predicts the most common type.

It is trained three times, dropping the features that nearly give the answer away.

## Results (2026-12-09 snapshot, 1,876 cards)

| Features | Accuracy | Macro-F1 |
|---|---|---|
| Baseline (most common type) | 11.5% | 0.02 |
| All features | 93.2% | 0.84 |
| No weakness / resistance | 85.4% | 0.64 |
| Stats only (no energy costs either) | 9.5% | 0.06 |

What this shows:

- **Attack costs carry the signal.** A card's attacks mostly cost its own energy type,
  so with them the model is right 85–94% of the time.
- **Weakness adds the rest** (Grass is weak to Fire, Water to Lightning, …).
- **Raw stats alone say almost nothing about type.** HP, damage and retreat cost look
  similar across types, so that version is no better than guessing.
- Most remaining mistakes are cards predicted as **Colorless**, which is also the type
  whose attacks use Colorless energy that any card can pay.

## Limits of v1

- **One random split, few test species** (28 Pokémon). Some types barely appear in the
  test set (1 Fire card, no Dragon), so the numbers move a lot with the seed.
  Cross-validation by species would give steadier numbers.
- **Attack and ability text isn't used.** Effects like "the Defending Pokémon is now
  Burned" would help the stats-only version.
- **Reads bronze directly.** Once silver exists, `load_cards` and `card_features`
  should read `silver.cards` instead.
