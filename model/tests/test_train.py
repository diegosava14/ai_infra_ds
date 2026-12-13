"""Tests for the type classifier's data handling (src/train.py). No database needed."""

import train


def pokemon_card(card_id="pl2-85", set_id="pl2", types=("Grass",)) -> dict:
    return {
        "id": card_id, "name": "Turtwig", "dexId": [387], "types": list(types),
        "set": {"id": set_id}, "hp": 90, "retreat": 3, "stage": "Basic",
        "attacks": [{"cost": ["Grass", "Colorless", "Colorless"], "damage": 30}],
        "weaknesses": [{"type": "Fire"}], "resistances": [{"type": "Water"}],
    }


def test_tcg_pocket_sets_are_recognised():
    assert train.is_tcg_pocket({"set": {"id": "A2"}})
    assert train.is_tcg_pocket({"set": {"id": "B1a"}})
    assert train.is_tcg_pocket({"set": {"id": "P-A"}})
    assert not train.is_tcg_pocket({"set": {"id": "pl2"}})
    assert not train.is_tcg_pocket({"set": {"id": "swsh11"}})


def test_card_features():
    row = train.card_features(pokemon_card())
    assert row["hp"] == 90
    assert row["cost_Grass"] == 1 and row["cost_Colorless"] == 2
    assert row["weak_Fire"] == 1 and row["resist_Water"] == 1
    assert row["stage_Basic"] == 1


def test_build_table_skips_pocket_and_dual_type():
    cards = [
        pokemon_card("pl2-85"),
        pokemon_card("A2-10", set_id="A2"),                         # TCG Pocket
        pokemon_card("dual", types=("Grass", "Psychic")),           # two types
    ]
    df = train.build_table(cards)
    assert list(df["card_id"]) == ["pl2-85"]
    assert df.loc[0, "type"] == "Grass"
