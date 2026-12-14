"""Servicio de dominio que implementa el modelo de suma ponderada."""

from decimal import ROUND_HALF_UP, Decimal

from ..entities.alternative import Alternative
from ..entities.ranking_result import RankingResult
from ..value_objects.criteria_weights import CriteriaWeights
from .criteria_normalizer import CriteriaNormalizer


class WeightedSumModel:
    """Calcula un ranking de alternativas a partir de criterios normalizados."""

    SCORE_QUANTUM = Decimal("0.000000000001")

    def __init__(self, normalizer: CriteriaNormalizer | None = None) -> None:
        """Permite utilizar un normalizador específico o el normalizador por defecto."""
        self._normalizer = normalizer or CriteriaNormalizer()

    def rank(
        self,
        alternatives: list[Alternative],
        weights: CriteriaWeights,
    ) -> list[RankingResult]:
        """Pondera costo y distancia; conserva el ahorro únicamente como salida."""
        if not alternatives:
            raise ValueError("At least one alternative is required for ranking.")

        price_scores = self._normalizer.normalize_cost_values(
            [alternative.total_cost for alternative in alternatives]
        )
        distance_scores = self._normalizer.normalize_cost_values(
            [alternative.distance_km for alternative in alternatives]
        )
        scored_alternatives: list[tuple[Alternative, Decimal]] = []
        for alternative, price_score, distance_score in zip(
            alternatives,
            price_scores,
            distance_scores,
            strict=True,
        ):
            score = (
                weights.price * price_score
                + weights.distance * distance_score
            ).quantize(self.SCORE_QUANTUM, rounding=ROUND_HALF_UP)
            scored_alternatives.append((alternative, score))

        # El identificador solo estabiliza la presentación dentro de un empate.
        scored_alternatives.sort(key=lambda item: (-item[1], str(item[0].branch_id)))
        results: list[RankingResult] = []
        previous_score: Decimal | None = None
        position = 0
        for index, (alternative, score) in enumerate(scored_alternatives, start=1):
            if score != previous_score:
                position = index
            results.append(
                RankingResult(
                    position=position,
                    branch_id=alternative.branch_id,
                    supermarket_name=alternative.supermarket_name,
                    branch_name=alternative.branch_name,
                    total_cost=alternative.total_cost,
                    distance_km=alternative.distance_km,
                    saving=alternative.saving,
                    score=score,
                    missing_products_count=alternative.missing_products_count,
                )
            )
            previous_score = score
        return results
