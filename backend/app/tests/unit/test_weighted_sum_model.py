import csv
import json
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest

from app.modules.decision.domain.entities import Alternative
from app.modules.decision.domain.services import CriteriaNormalizer, WeightedSumModel
from app.modules.decision.domain.value_objects import CriteriaWeights


def test_weighted_sum_prefers_the_lower_cost_when_price_has_full_weight() -> None:
    alternatives = [
        Alternative(uuid4(), "A", "Centro", Decimal("120"), Decimal("1"), Decimal("0")),
        Alternative(uuid4(), "B", "Norte", Decimal("100"), Decimal("5"), Decimal("20")),
    ]

    ranking = WeightedSumModel().rank(
        alternatives,
        CriteriaWeights(price=Decimal("1"), distance=Decimal("0")),
    )

    assert ranking[0].supermarket_name == "B"
    assert ranking[0].position == 1


def alternative(index: int, cost: str, distance: str, saving: str = "0") -> Alternative:
    return Alternative(UUID(int=index), str(index), "Centro", Decimal(cost),
                       Decimal(distance), Decimal(saving))


def test_default_weights_preserve_effective_economic_preference() -> None:
    assert CriteriaWeights() == CriteriaWeights(Decimal("0.7"), Decimal("0.3"))


@pytest.mark.parametrize("price,distance", [
    ("-0.1", "1.1"), ("0.6", "0.3"), ("NaN", "0"),
    ("Infinity", "0"), ("0", "-Infinity"),
])
def test_invalid_weights_are_rejected(price: str, distance: str) -> None:
    with pytest.raises(ValueError):
        CriteriaWeights(Decimal(price), Decimal(distance))


def test_distance_only_prefers_nearest_alternative() -> None:
    results = WeightedSumModel().rank(
        [alternative(1, "100", "3"), alternative(2, "120", "1")],
        CriteriaWeights(Decimal("0"), Decimal("1")),
    )
    assert results[0].branch_id == UUID(int=2)


def test_savings_do_not_change_scores_positions_or_tie_order() -> None:
    candidates = [alternative(2, "120", "1", "20"), alternative(1, "100", "3")]
    weights = CriteriaWeights(Decimal("0.5"), Decimal("0.5"))
    original = WeightedSumModel().rank(candidates, weights)
    changed = WeightedSumModel().rank(
        [replace(item, saving=Decimal("999") - item.saving) for item in candidates], weights
    )
    assert [(r.branch_id, r.score, r.position) for r in original] == [
        (r.branch_id, r.score, r.position) for r in changed
    ]
    assert [r.saving for r in original] != [r.saving for r in changed]


def test_equal_scores_share_competition_positions_and_uuid_order() -> None:
    results = WeightedSumModel().rank(
        [alternative(3, "120", "3"), alternative(2, "120", "1"),
         alternative(1, "100", "3")],
        CriteriaWeights(Decimal("0.5"), Decimal("0.5")),
    )
    assert [r.position for r in results] == [1, 1, 3]
    assert [r.branch_id.int for r in results] == [1, 2, 3]
    assert [r.score for r in results] == [Decimal("0.5"), Decimal("0.5"), Decimal("0")]


def test_score_rounding_is_half_up_at_twelve_decimal_places() -> None:
    results = WeightedSumModel().rank(
        [alternative(1, "100", "3"), alternative(2, "120", "1")],
        CriteriaWeights(Decimal("0.5000000000005"), Decimal("0.4999999999995")),
    )
    assert [str(r.score) for r in results] == ["0.500000000001", "0.500000000000"]
    assert [r.position for r in results] == [1, 2]


def test_scores_that_canonicalize_equal_share_position() -> None:
    results = WeightedSumModel().rank(
        [alternative(1, "100", "3"), alternative(2, "120", "1")],
        CriteriaWeights(Decimal("0.5000000000001"), Decimal("0.4999999999999")),
    )
    assert [r.position for r in results] == [1, 1]


@pytest.mark.parametrize("costs,distances", [(["100", "100"], ["1", "2"]),
                                                 (["100", "120"], ["1", "1"])])
def test_constant_criterion_remains_finite(costs: list[str], distances: list[str]) -> None:
    results = WeightedSumModel().rank(
        [alternative(i + 1, c, d) for i, (c, d) in enumerate(zip(costs, distances))],
        CriteriaWeights(),
    )
    assert all(r.score.is_finite() and Decimal("0") <= r.score <= Decimal("1") for r in results)
    assert results[0].branch_id.int == 1


def test_single_alternative_and_empty_input_contract() -> None:
    result = WeightedSumModel().rank([alternative(1, "100", "1")], CriteriaWeights())[0]
    assert result.position == 1
    assert result.score == Decimal("1")
    with pytest.raises(ValueError, match="At least one"):
        WeightedSumModel().rank([], CriteriaWeights())


def test_all_legacy_scenarios_preserve_scores_after_effective_weight_conversion() -> None:
    path = Path(__file__).resolve().parents[3] / "experiments/ranking_sensitivity_scenario.csv"
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    candidates = [Alternative(uuid5(NAMESPACE_URL, row["alternative_key"]),
                              row["supermarket_name"], row["branch_name"],
                              Decimal(row["total_cost"]), Decimal(row["distance_km"]),
                              Decimal(row["saving"])) for row in rows]
    normalizer = CriteriaNormalizer()
    prices = normalizer.normalize_cost_values([a.total_cost for a in candidates])
    distances = normalizer.normalize_cost_values([a.distance_km for a in candidates])
    savings = normalizer.normalize_benefit_values([a.saving for a in candidates])
    assert prices == savings
    for price_units in range(21):
        for distance_units in range(21 - price_units):
            wp, wd = Decimal(price_units) / 20, Decimal(distance_units) / 20
            ws = Decimal("1") - wp - wd
            expected = {
                a.branch_id: (wp * p + wd * d + ws * s).quantize(
                    WeightedSumModel.SCORE_QUANTUM, rounding=ROUND_HALF_UP
                ) for a, p, d, s in zip(candidates, prices, distances, savings)
            }
            actual = WeightedSumModel().rank(candidates, CriteriaWeights(wp + ws, wd))
            assert {r.branch_id: r.score for r in actual} == expected


@pytest.mark.parametrize("case", json.loads((
    Path(__file__).resolve().parents[4] / "frontend/src/lib/rankingScore.fixtures.json"
).read_text(encoding="utf-8")), ids=lambda case: case["name"])
def test_backend_matches_shared_frontend_score_and_tie_fixtures(case: dict) -> None:
    candidates = [alternative(i + 1, cost, distance)
                  for i, (cost, distance) in enumerate(zip(case["costs"], case["distances"]))]
    results = WeightedSumModel().rank(
        candidates, CriteriaWeights(Decimal(case["weights"]["price"]),
                                   Decimal(case["weights"]["distance"])),
    )
    by_id = {result.branch_id.int: result for result in results}
    assert [format(by_id[i + 1].score, ".12f") for i in range(len(candidates))] == case["scores"]
    assert [by_id[i + 1].position for i in range(len(candidates))] == case["positions"]
