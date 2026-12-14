from decimal import Decimal as D

import pytest

from bluescholar.ai.schemas import GradeSuggestion, Rubric
from bluescholar.domain.review.tiering import InvalidOutput, combine, round_step, tolerance, validate_pass

RUBRIC = Rubric.model_validate({"criteria": [{"id": "c1", "description": "definition", "marks": 2},
                                             {"id": "c2", "description": "example", "marks": 3}], "step": 0.5})


def _pass(c1, c2, total=None, flags=(), conf=0.9):
    return validate_pass(GradeSuggestion.model_validate({
        "criteria": [{"id": "c1", "awarded": c1}, {"id": "c2", "awarded": c2}],
        "total": c1 + c2 if total is None else total, "flags": list(flags), "self_confidence": conf}), RUBRIC, D(5))


def test_round_step_and_tolerance():
    assert round_step(D("1.26"), D("0.5")) == D("1.50")
    assert tolerance(D(5)) == D("0.5") and tolerance(D(10)) == D(1)


def test_award_clamped_to_criterion_max():
    p = _pass(5, 1, total=6)
    assert p.total == D(3)


def test_total_must_match_sum():
    with pytest.raises(InvalidOutput):
        _pass(1, 1, total=4)


def test_unknown_criterion_rejected():
    with pytest.raises(InvalidOutput):
        validate_pass(GradeSuggestion.model_validate({"criteria": [{"id": "zz", "awarded": 1}], "total": 1,
                                                      "self_confidence": 1}), RUBRIC, D(5))


def test_agreeing_passes_are_high():
    v = combine([_pass(2, 2), _pass(2, 2.5)], D(5), D("0.5"))
    assert v.tier == "high" and v.suggested_total == D("4.50") or v.suggested_total == D("4.00")


def test_disagreeing_passes_are_low():
    v = combine([_pass(0, 0.5), _pass(2, 3)], D(5), D("0.5"))
    assert v.tier == "low" and v.pass_gap == D("4.5")


def test_blocking_flag_is_low():
    assert combine([_pass(2, 2, flags=["illegible"]), _pass(2, 2)], D(5), D("0.5")).tier == "low"


def test_failed_pass_is_low():
    v = combine([_pass(2, 2), None], D(5), D("0.5"))
    assert v.tier == "low" and v.suggested_total == D("4.00")
