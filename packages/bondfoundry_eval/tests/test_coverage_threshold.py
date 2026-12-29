import pytest
from bondfoundry_eval.coverage import coverage_for, coverage_meets_threshold


@pytest.mark.parametrize("threshold", [85, -0.1, float("nan"), float("inf"), float("-inf")])
def test_invalid_threshold(threshold: float) -> None:
    with pytest.raises(ValueError, match="threshold"):
        coverage_meets_threshold(coverage_for([]), threshold=threshold)


@pytest.mark.parametrize("threshold", [0, 0.85, 1])
def test_valid_threshold(threshold: float) -> None:
    coverage_meets_threshold(coverage_for([]), threshold=threshold)
