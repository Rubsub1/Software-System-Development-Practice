import pytest

from backend.contracts import RuleParameters, RunRequest


def test_run_request_with_default_gradient_step():
    request = RunRequest("sample-run", "sample-version", RuleParameters(492, 700))

    assert request.rules.gradient_step == 40


def test_first_gradient_may_equal_minimum_score():
    assert RuleParameters(492, 492).first_gradient == 492


@pytest.mark.parametrize(
    ("minimum_score", "first_gradient", "gradient_step"),
    [
        (492, 491, 40),
        (492, 700, 0),
        (492, 700, -1),
        (492, 700, True),
        (492, 700.5, 40),
        (-1, 700, 40),
        (492, 811, 40),
    ],
)
def test_invalid_rule_parameters_are_rejected(minimum_score, first_gradient, gradient_step):
    with pytest.raises(ValueError):
        RuleParameters(minimum_score, first_gradient, gradient_step)
