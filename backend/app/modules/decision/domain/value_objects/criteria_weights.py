"""Objeto de valor para los pesos del modelo de decisión multicriterio."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class CriteriaWeights:
    """Pondera costo total de canasta (price) y distancia, sin ponderar el ahorro."""

    price: Decimal = Decimal("0.7")
    distance: Decimal = Decimal("0.3")

    def __post_init__(self) -> None:
        """Valida que los pesos sean no negativos y sumen exactamente uno."""
        weights = (self.price, self.distance)
        if any(not weight.is_finite() for weight in weights):
            raise ValueError("Criteria weights must be finite.")
        if any(weight < Decimal("0") for weight in weights):
            raise ValueError("Criteria weights must be greater than or equal to 0.")
        if sum(weights, Decimal("0")) != Decimal("1"):
            raise ValueError("Criteria weights must sum to 1.")
