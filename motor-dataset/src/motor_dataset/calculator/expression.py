"""Avaliador seguro de expressões com análise dimensional (tool-use do agente).

Nunca usa ``eval``: a expressão é convertida em AST e só os nós listados aqui
são interpretados. Dimensões: bytes, segundos e dólares.
"""

from __future__ import annotations

import ast
import math
from dataclasses import dataclass

MAX_LENGTH = 500
MAX_EXPONENT = 6
DIMENSION_NAMES = ("B", "s", "USD")
DIMENSIONLESS = (0, 0, 0)


class CalculationError(ValueError):
    """Expressão inválida, unidade desconhecida ou dimensões incompatíveis."""


@dataclass(frozen=True)
class Quantity:
    """Valor na unidade base de cada dimensão."""

    value: float
    dims: tuple[int, int, int] = DIMENSIONLESS

    @property
    def unit(self) -> str:
        return " ".join(
            name if power == 1 else f"{name}^{power}"
            for name, power in zip(DIMENSION_NAMES, self.dims)
            if power
        )


def _units() -> dict[str, Quantity]:
    data, time, money = (1, 0, 0), (0, 1, 0), (0, 0, 1)
    rate = (1, -1, 0)
    units = {
        "B": Quantity(1, data),
        "bit": Quantity(1 / 8, data),
        "s": Quantity(1, time),
        "ms": Quantity(0.001, time),
        "min": Quantity(60, time),
        "h": Quantity(3600, time),
        "day": Quantity(86400, time),
        "bps": Quantity(1 / 8, rate),
        "USD": Quantity(1, money),
    }
    for power, prefix in enumerate(("K", "M", "G", "T"), start=1):
        decimal = 1000**power
        small = "k" if prefix == "K" else prefix
        units[f"{prefix}B"] = Quantity(decimal, data)
        units[f"{prefix}iB"] = Quantity(1024**power, data)
        units[f"{small}bit"] = Quantity(decimal / 8, data)
        units[f"{small}bps"] = Quantity(decimal / 8, rate)
    return units


UNITS = _units()


def _same_dims(a: Quantity, b: Quantity, operation: str) -> None:
    if a.dims != b.dims:
        raise CalculationError(
            f"dimensões incompatíveis em {operation}: "
            f"'{a.unit or 'adimensional'}' e '{b.unit or 'adimensional'}'"
        )


def _combine(a: Quantity, b: Quantity, sign: int) -> tuple[int, int, int]:
    return tuple(x + sign * y for x, y in zip(a.dims, b.dims))


def _evaluate(node: ast.AST) -> Quantity:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return Quantity(float(node.value))
    if isinstance(node, ast.Name):
        if node.id not in UNITS:
            raise CalculationError(f"unidade desconhecida: {node.id}")
        return UNITS[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        operand = _evaluate(node.operand)
        sign = -1 if isinstance(node.op, ast.USub) else 1
        return Quantity(sign * operand.value, operand.dims)
    if isinstance(node, ast.BinOp):
        return _binary(node.op, _evaluate(node.left), _evaluate(node.right))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        return _call(node.func.id, [_evaluate(arg) for arg in node.args])
    raise CalculationError("construção não permitida na expressão")


def _binary(op: ast.operator, left: Quantity, right: Quantity) -> Quantity:
    if isinstance(op, (ast.Add, ast.Sub)):
        _same_dims(left, right, "soma/subtração")
        sign = 1 if isinstance(op, ast.Add) else -1
        return Quantity(left.value + sign * right.value, left.dims)
    if isinstance(op, ast.Mult):
        return Quantity(left.value * right.value, _combine(left, right, 1))
    if isinstance(op, ast.Div):
        if right.value == 0:
            raise CalculationError("divisão por zero")
        return Quantity(left.value / right.value, _combine(left, right, -1))
    if isinstance(op, ast.Pow):
        exponent = right.value
        if right.dims != DIMENSIONLESS:
            raise CalculationError("expoente deve ser adimensional")
        if abs(exponent) > MAX_EXPONENT:
            raise CalculationError(f"expoente limitado a ±{MAX_EXPONENT}")
        if left.dims != DIMENSIONLESS and not exponent.is_integer():
            raise CalculationError("grandeza com unidade exige expoente inteiro")
        if left.value == 0 and exponent < 0:
            raise CalculationError("divisão por zero")
        if left.value < 0 and not exponent.is_integer():
            raise CalculationError("resultado não é um número real")
        dims = tuple(int(power * exponent) for power in left.dims)
        return Quantity(left.value**exponent, dims)
    raise CalculationError("operador não permitido")


def _call(name: str, args: list[Quantity]) -> Quantity:
    if name in ("min", "max") and args:
        for other in args[1:]:
            _same_dims(args[0], other, name)
        pick = min if name == "min" else max
        return pick(args, key=lambda quantity: quantity.value)
    if name in ("ceil", "floor") and len(args) == 1:
        if args[0].dims != DIMENSIONLESS:
            raise CalculationError(f"{name} só aceita valores adimensionais")
        rounding = math.ceil if name == "ceil" else math.floor
        return Quantity(float(rounding(args[0].value)))
    raise CalculationError(f"função não permitida: {name}")


def _parse(expression: str) -> Quantity:
    if len(expression) > MAX_LENGTH:
        raise CalculationError(f"expressão maior que {MAX_LENGTH} caracteres")
    try:
        result = _evaluate(ast.parse(expression.strip(), mode="eval").body)
    except CalculationError:
        raise
    except (SyntaxError, ValueError, OverflowError, RecursionError) as error:
        raise CalculationError(f"expressão inválida: {error}") from error
    if not math.isfinite(result.value):
        raise CalculationError("resultado não finito")
    return result


def calculate(expression: str, to: str | None = None) -> tuple[float, str]:
    """Retorna ``(valor, unidade)``; ``to`` converte para a unidade pedida."""
    result = _parse(expression)
    if to is None:
        return result.value, result.unit
    target = _parse(to)
    _same_dims(result, target, "conversão")
    if target.value == 0:
        raise CalculationError("unidade de destino nula")
    return result.value / target.value, to


TOOL_SPEC = {
    "name": "calculadora",
    "description": (
        "Calcula expressões numéricas com unidades (B, KB, MiB, GB, bit, Mbps, "
        "s, min, h, day, USD). Use para validar qualquer métrica antes de citá-la."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "expression": {"type": "string", "description": "Ex.: 500 * GB / (100 * Mbps)"},
            "to": {"type": "string", "description": "Unidade de destino. Ex.: h"},
        },
        "required": ["expression"],
    },
}


def run_tool(arguments: dict) -> dict:
    """Adaptador de tool-use: erros voltam como dados, nunca como exceção."""
    expression, to = arguments.get("expression"), arguments.get("to")
    if not isinstance(expression, str) or not (to is None or isinstance(to, str)):
        return {"ok": False, "error": "'expression' e 'to' devem ser strings"}
    try:
        value, unit = calculate(expression, to)
    except CalculationError as error:
        return {"ok": False, "error": str(error)}
    return {"ok": True, "value": value, "unit": unit}
