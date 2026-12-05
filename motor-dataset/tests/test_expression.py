import pytest

from motor_dataset.calculator.expression import CalculationError, calculate, run_tool


def test_download_time_with_units():
    value, unit = calculate("500 * GB / (100 * Mbps)", to="h")
    assert value == pytest.approx(500e9 / 12.5e6 / 3600)
    assert unit == "h"


def test_decimal_and_binary_prefixes_differ():
    assert calculate("1 * GiB", to="MB")[0] == pytest.approx(1073.741824)


def test_canonical_unit_and_functions():
    assert calculate("max(1 * KB, 2 * KB)") == (2000.0, "B")
    assert calculate("ceil(10 / 3)") == (4.0, "")


@pytest.mark.parametrize(
    "expression",
    [
        "1 * GB + 1 * s",
        "__import__('os')",
        "(1).real",
        "1 if 1 else 2",
        "True + 1",
        "1 / 0",
        "9 ** 9 ** 9",
        "((9 ** 6) ** 6) ** 6 ** 6",
        "0 ** -1",
        "(-1) ** 0.5",
        "1e308 * 10",
        "parsec",
        "1 +",
        "-" * 400 + "1" * 200,
    ],
)
def test_rejects_unsafe_or_invalid(expression):
    with pytest.raises(CalculationError):
        calculate(expression)


def test_conversion_checks_dimensions():
    with pytest.raises(CalculationError):
        calculate("1 * GB", to="h")


def test_tool_returns_errors_as_data():
    assert run_tool({"expression": "2 * h", "to": "min"}) == {"ok": True, "value": 120.0, "unit": "min"}
    assert run_tool({"expression": "1 * GB + 1"})["ok"] is False
    assert run_tool({})["ok"] is False
