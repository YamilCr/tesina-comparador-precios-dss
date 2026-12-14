"""Contrato de dos pesos: defaults solo al omitir el objeto completo."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.modules.decision.interfaces.http.schemas import RankingRequest


def payload() -> dict:
    return {"city_id": str(uuid4()),
            "items": [{"product_id": str(uuid4()), "quantity": "1"}]}


def test_omitted_weights_default_to_seventy_thirty() -> None:
    request = RankingRequest.model_validate(payload())
    assert request.weights.model_dump(mode="json") == {"price": "0.7", "distance": "0.3"}


@pytest.mark.parametrize("weights", [
    {}, {"price": "0.7"}, {"distance": "0.3"},
    {"price": "0.6", "distance": "0.3", "saving": "0.1"},
    {"price": "0.7", "distance": "0.3", "saving": "0"},
    {"price": "NaN", "distance": "0.3"},
    {"price": "Infinity", "distance": "0"},
    {"price": "-0.1", "distance": "1.1"},
    {"price": "0.7", "distance": "0.2"},
])
def test_invalid_or_legacy_weights_are_rejected(weights: dict) -> None:
    with pytest.raises(ValidationError):
        RankingRequest.model_validate({**payload(), "weights": weights})


@pytest.mark.parametrize("weights", [
    {"price": "0.7", "distance": "0.3"},
    {"price": "1", "distance": "0"},
    {"price": "0", "distance": "1"},
    {"price": "0.333", "distance": "0.667"},
])
def test_two_explicit_weights_are_accepted(weights: dict) -> None:
    request = RankingRequest.model_validate({**payload(), "weights": weights})
    assert set(request.weights.model_dump()) == {"price", "distance"}
