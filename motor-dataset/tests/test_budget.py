import pytest

from motor_dataset.calculator.budget import (
    GB,
    Assumptions,
    Limits,
    SizeSample,
    candidates_needed,
    estimate,
    item_cost,
    select_within_budget,
)

PLAIN = Assumptions(failure_rate=0, duplicate_rate=0, acceptance_rate=1, latency_s=0,
                    max_requests_per_s=1000, bandwidth_mbps=8)


def entry(size, assumptions=PLAIN, upper=None):
    return item_cost(size, assumptions, upper), assumptions


def test_retry_factor():
    assumptions = Assumptions(failure_rate=0.5, max_retries=2, failed_transfer_fraction=0.5)
    assert assumptions.expected_attempts == pytest.approx(1.75)
    assert assumptions.success_probability == pytest.approx(0.875)
    cost = item_cost(1000, assumptions)
    assert cost.requests == pytest.approx(1.75)
    assert cost.transfer_bytes == pytest.approx(1000 * (0.875 + 0.875 * 0.5))
    assert cost.storage_bytes == pytest.approx(875)


def test_total_failure_still_costs_requests():
    result = estimate([entry(1000, Assumptions(failure_rate=1, max_retries=2))])
    assert result.expected_requests == 3
    assert result.useful_items == 0
    assert result.cost_usd_per_useful_item is None


def test_time_and_cost():
    assumptions = Assumptions(**{**PLAIN.__dict__, "storage_usd_per_gb_month": 0.02,
                                 "egress_usd_per_gb": 0.1, "storage_months": 2, "egress_reads": 3})
    result = estimate([entry(GB, assumptions)])
    assert result.download_seconds == pytest.approx(1000)
    assert result.storage_cost_usd == pytest.approx(0.04)
    assert result.egress_cost_usd == pytest.approx(0.3)
    assert result.useful_items_per_gb == pytest.approx(1)


def test_rate_limit_bounds_time():
    slow = Assumptions(**{**PLAIN.__dict__, "max_requests_per_s": 0.1})
    assert estimate([entry(1, slow)]).download_seconds == pytest.approx(10)


def test_size_sample_upper_bound():
    assert SizeSample.from_sizes([100, 100, 100]).upper_bytes == 100
    assert SizeSample.from_sizes([100]).upper_bytes == 200
    spread = SizeSample.from_sizes([50, 100, 150])
    assert spread.mean_bytes == 100 < spread.upper_bytes
    with pytest.raises(ValueError):
        SizeSample.from_sizes([])


def test_selection_stops_at_target():
    selection = select_within_budget([entry(10) for _ in range(5)], Limits(), target_useful_items=2)
    assert selection.selected == [0, 1]
    assert selection.target_met is True
    assert selection.rejected[2] == ["meta_ja_atingida"]


def test_selection_skips_oversized_but_keeps_smaller():
    selection = select_within_budget(
        [entry(60), entry(60), entry(30)], Limits(max_transfer_bytes=100), target_useful_items=3
    )
    assert selection.selected == [0, 2]
    assert selection.rejected[1] == ["orcamento:max_transfer_bytes"]
    assert selection.target_met is False


def test_limits_use_upper_bound():
    selection = select_within_budget([entry(50, upper=150)], Limits(max_transfer_bytes=100))
    assert selection.selected == []


def test_candidates_needed():
    assert candidates_needed(80, Assumptions(failure_rate=0, duplicate_rate=0.2, acceptance_rate=1)) == 100
    assert candidates_needed(1, Assumptions(acceptance_rate=0)) is None


@pytest.mark.parametrize(
    "values",
    [{"failure_rate": 1.5}, {"bandwidth_mbps": 0}, {"latency_s": -1}, {"storage_ratio": float("nan")}],
)
def test_invalid_assumptions(values):
    with pytest.raises(ValueError):
        Assumptions(**values)


def test_selection_caps_group():
    selection = select_within_budget(
        [entry(10) for _ in range(4)], Limits(), groups=["a", "a", "a", "b"], max_per_group=2
    )
    assert selection.selected == [0, 1, 3]
    assert selection.rejected == {2: ["limite_por_dominio"]}


def test_selection_reserves_audit_from_outside_top():
    selection = select_within_budget(
        [entry(10) for _ in range(8)], Limits(), target_useful_items=4,
        audit_order=[0, 7, 6, 5, 4, 3, 2, 1], audit_fraction=0.5,
    )
    assert selection.selected == [0, 1, 6, 7]
    assert selection.audit == (6, 7)
    assert selection.target_met is True
    assert selection.rejected[2] == ["meta_ja_atingida"]


def test_audit_respects_limits_and_returns_unused_slots():
    selection = select_within_budget(
        [entry(10), entry(10), entry(500)], Limits(max_transfer_bytes=20),
        audit_order=[2, 1, 0], audit_fraction=0.5,
    )
    assert selection.selected == [0, 1]
    assert selection.audit == ()
    assert selection.rejected[2] == ["orcamento:max_transfer_bytes"]


def test_audit_respects_group_cap():
    selection = select_within_budget(
        [entry(10) for _ in range(4)], Limits(max_requests=2), groups=["a", "b", "a", "c"],
        max_per_group=1, audit_order=[2, 3, 1, 0], audit_fraction=0.5,
    )
    assert selection.selected == [0, 3]
    assert selection.audit == (3,)
    assert selection.rejected[2] == ["limite_por_dominio"]


@pytest.mark.parametrize(
    "values", [{"audit_fraction": 2}, {"audit_fraction": 0.5}, {"max_per_group": 1}]
)
def test_invalid_selection_arguments(values):
    with pytest.raises(ValueError):
        select_within_budget([entry(1)], Limits(), **values)
